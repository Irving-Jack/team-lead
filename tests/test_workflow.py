"""Run directly or with python -X utf8 -m unittest discover -s tests."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


HUMAN = "表头标明了单位，读者能按示例复算总数"
CHECKS = (
    "开头解释了有效样本的含义",
    "总数和分组之间有明确的加总关系",
    "删去了重复的统计口径说明",
    "摘要先给总数，再列各组明细",
    "柱状图标注了各组数量和单位",
    "示例给出了筛选和复算步骤",
    "图例紧邻数据，无需来回翻页",
)
RETELL = (
    "要确定本轮有多少有效样本",
    "本轮共计三十份",
    "两组各有十份和二十份",
    "不含未提交的记录",
    "按提交状态筛选后汇总两组",
    "附录没有说明跨周记录归在哪一轮",
)


def reader_evidence(thread, checks=CHECKS, retell=RETELL):
    return ("--checks", *checks, "--reader", thread, "--retell", *retell)


class WorkflowTests(unittest.TestCase):
    script = Path(__file__).resolve().parents[1] / "scripts" / "lead.py"

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cwd = Path(directory.name)
        self.root = self.cwd / "project store"
        self.root.mkdir()
        self.project = "alpha"
        self.python_args = ()

    def cli(self, *args, rev=None, reject=False, snapshot=True, invalid_option=None):
        command = [
            sys.executable, "-X", "utf8", "-B", *self.python_args, str(self.script),
            "--root", str(self.root), "--project", self.project,
        ]
        if rev is not None:
            command.extend(["--rev", str(rev)])
        command.extend(args)
        result = subprocess.run(
            command, cwd=self.cwd, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", timeout=20,
        )
        detail = (f"{command!r} exited {result.returncode}\n"
                  f"stdout: {result.stdout}\nstderr: {result.stderr}")
        if reject:
            self.assertNotEqual(result.returncode, 0, detail)
            # Only deliberately malformed argument lists may fail in argparse.
            if invalid_option and result.returncode == 2:
                self.assertIn(invalid_option, result.stderr.strip().split("\n")[-1], detail)
                return
        else:
            self.assertEqual(result.returncode, 0, detail)
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            self.fail(f"{exc}\n{detail}")
        if reject:
            self.assertIsInstance(data, dict, detail)
            self.assertTrue(data.get("error"), detail)
            return data["error"]
        if not snapshot:
            return data
        self.assertIsInstance(data, dict, detail)
        self.assertIs(type(data.get("rev")), int, detail)
        self.assertIn(data.get("status"), ("active", "paused", "done"), detail)
        self.assertIsInstance(data.get("tasks"), dict, detail)
        for task in data["tasks"].values():
            self.assertIsInstance(task, dict, detail)
            self.assertIn(task.get("state"),
                          ("pending", "running", "review", "passed", "blocked"), detail)
        return data

    def start(self, *options):
        self.last = self.cli("init", "交付报告", "--accept", "全部复核通过", *options)
        self.expect()

    def write(self, *args):
        rev = self.last["rev"]
        self.last = self.cli(*args, rev=rev)
        self.assertGreater(self.last["rev"], rev, args)

    def add(self, task_id, *after, review=None):
        deps = ("--after", *after) if after else ()
        level = ("--review", review) if review else ()
        self.write("add", task_id, f"任务 {task_id}", "--accept", "可复现", *deps, *level)
        self.assertEqual(self.last["tasks"][task_id]["state"], "pending")
        self.assertEqual(self.last["tasks"][task_id]["review"], review or "light")

    @staticmethod
    def states(data):
        return {key: task["state"] for key, task in data["tasks"].items()}

    def expect(self, status="active", **states):
        self.assertEqual(self.last["status"], status)
        self.assertEqual(self.states(self.last), states)

    def check_stored(self, expected=None):
        if expected is None:
            expected = self.last
        actual = self.cli("status")
        self.assertEqual(actual["rev"], expected["rev"])
        self.assertEqual(actual["status"], expected["status"])
        self.assertEqual(self.states(actual), self.states(expected))
        for field in ("tasks", "readers", "audience", "lessons"):
            self.assertEqual(actual[field], expected[field], field)
        return actual

    def reject(self, *args, invalid_option=None):
        error = self.cli(*args, rev=self.last["rev"], reject=True, invalid_option=invalid_option)
        self.check_stored()
        return error

    def submit_for_review(self, task_id, result="样本统计表"):
        self.write("dispatch", task_id)
        self.write("submit", task_id, result)
        self.assertEqual(self.last["tasks"][task_id]["state"], "review")

    def approve(self, task_id):
        self.write("submit", task_id, "产出文件")
        self.assertEqual(self.last["tasks"][task_id]["state"], "review")
        self.write("pass", task_id, "独立复核通过", "--human", HUMAN)
        self.assertEqual(self.last["tasks"][task_id]["state"], "passed")

    def start_reader(self, thread, task=None, *, lease=None):
        target = ("--task", task) if task else ()
        brief = self.cli("reader-brief", *target, snapshot=False)
        self.assertTrue(brief)
        self.check_stored()
        auth = ("--lease", lease) if lease else ()
        self.write(*auth, "reader-start", thread, *target)
        self.assertIn(thread, self.last["readers"])
        return brief

    def finish(self, detail, *, lease=None):
        self.start_reader("final-reader", lease=lease)
        auth = ("--lease", lease) if lease else ()
        self.write(*auth, "finish", detail, *reader_evidence("final-reader"))
        self.assertEqual(self.last["readers"], {})

    def reject_early_finish(self, detail):
        # Final readers cannot register yet. Verify the task-state error specifically.
        error = self.reject("finish", detail, *reader_evidence(f"early-{self.last['rev']}"))
        self.assertIn("all tasks must pass", error)

    def check_review_history(self):
        event, = self.cli("history", "--limit", "1", snapshot=False)
        self.assertEqual(event["checks"], list(CHECKS))
        self.assertEqual(event["retell"], list(RETELL))

    def watch_task(self, *, review=None):
        self.start()
        self.add("A", review=review)
        key = self.cli("watch-plan", snapshot=False)["key"]
        self.write("watch-on", "test-job", key)
        return key

    def advance_one_day(self):
        # Shift only subsequent CLI processes, without sleeping or editing the ledger.
        self.python_args = ("-c", """
import datetime, runpy, sys, time
class Tomorrow(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return super().now(tz) + datetime.timedelta(days=1)
datetime.datetime = Tomorrow
clock = time.time
time.time = lambda: clock() + 86400
runpy.run_path(sys.argv.pop(1), run_name="__main__")
""")

    def check_stopped(self, key):
        self.assertFalse(self.check_stored()["watch"]["enabled"])
        result = self.cli("wake", key, rev=self.last["rev"], snapshot=False)
        self.assertEqual(result["wake"], "stopped")
        self.assertEqual(self.check_stored()["tasks"], self.last["tasks"])

    def test_watch_plan_is_private_read_only_and_project_specific(self):
        self.start("--constraints", "内部限制")
        self.add("A")
        self.write("note", "未公开的交接内容")
        plan = self.cli("watch-plan", snapshot=False)
        self.assertTrue(plan["name"].strip())
        self.assertTrue(plan["key"].strip())
        self.assertEqual(plan["minutes"], 30)
        prompt = plan["prompt"].replace("\\\\", "\\").replace("\\", "/")
        for required in ("$team-lead", self.root.resolve().as_posix(), self.project):
            self.assertIn(required, prompt)
        for private in ("交付报告", "全部复核通过", "内部限制", "任务 A", "未公开的交接内容"):
            self.assertNotIn(private, plan["prompt"])
        self.check_stored()
        self.project = "beta"
        self.start()
        other = self.cli("watch-plan", "--minutes", "15", snapshot=False)
        self.assertNotEqual(other["key"], plan["key"])
        self.assertEqual(other["minutes"], 15)
        self.write("watch-on", "test-job", other["key"], "--minutes", "15")
        expected = dict(enabled=True, id="test-job", key=other["key"], minutes=15)
        for field, value in expected.items():
            self.assertEqual(self.last["watch"][field], value)

    def test_watch_dispatch_collect_and_finish_across_wakes(self):
        key = self.watch_task()
        self.write("wake", key)
        self.assertEqual(self.last["wake"], "acquired")
        self.assertEqual(self.last["next"]["action"], "dispatch")
        self.expect(A="pending")
        first = self.last["lease"]
        self.assertIsInstance(first, str)
        self.assertTrue(first)
        self.write("--lease", first, "dispatch", "A")
        self.write("--lease", first, "assign", "A", "test-worker")
        self.write("--lease", first, "release")
        self.reject("--lease", first, "note", "已释放")
        self.write("note", "等待执行者提交")
        self.advance_one_day()
        self.write("wake", key)
        self.assertEqual(self.last["wake"], "acquired")
        self.assertEqual(self.last["next"]["action"], "check_running")
        self.assertEqual(self.last["tasks"]["A"]["attempts"], 1)
        second = self.last["lease"]
        self.assertNotEqual(first, second)
        self.reject("--lease", first, "submit", "A", "旧执行者迟交的结果")
        self.write("--lease", second, "submit", "A", "报告及复查步骤")
        self.write("--lease", second, "pass", "A", "复核通过", "--human", HUMAN)
        self.assertEqual(self.last["next"]["action"], "verify_final")
        self.finish("终验通过", lease=second)
        self.expect("done", A="passed")
        self.check_stopped(key)

    def test_competing_wakes_grant_one_private_lease(self):
        key = self.watch_task()
        rev = self.last["rev"]
        for invalid in (None, rev - 1):
            self.cli("wake", key, rev=invalid, reject=True)
            self.check_stored()
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(self.cli, "wake", key, rev=rev, snapshot=False)
                     for _ in range(2)]
            responses = [call.result() for call in calls]
        results = {r["wake"]: r for r in responses}
        self.assertEqual(set(results), {"acquired", "busy"})
        token = results["acquired"]["lease"]
        self.last = self.cli("status")
        self.assertEqual(self.last["rev"], rev + 1)
        self.assertNotIn(token, json.dumps(self.last))
        self.expect(A="pending")
        self.reject("dispatch", "A")
        self.reject("release")
        self.write("--lease", token, "note", "仍持有租约")
        for output in (results["busy"], self.last, self.check_stored(),
                       self.cli("history", snapshot=False), self.cli("list", snapshot=False)):
            self.assertNotIn(token, json.dumps(output, ensure_ascii=False))

    def test_expired_lease_cannot_write_or_release_successor(self):
        key = self.watch_task()
        self.write("wake", key)
        old = self.last["lease"]
        self.advance_one_day()
        self.reject("--lease", old, "dispatch", "A")
        self.write("wake", key)
        self.assertEqual(self.last["wake"], "acquired")
        self.assertNotEqual(self.last["lease"], old)
        self.reject("--lease", old, "release")
        self.write("--lease", self.last["lease"], "dispatch", "A")
        self.expect(A="running")

    def test_missing_or_expired_lease_cannot_consume_a_reader(self):
        key = self.watch_task(review="full")
        self.submit_for_review("A")
        self.write("wake", key)
        old = self.last["lease"]
        self.reject("reader-start", "no-lease", "--task", "A")
        self.start_reader("leased-reader", "A", lease=old)
        approval = ("pass", "A", "复算一致", *reader_evidence("leased-reader"),
                    "--lesson", "先说明如何划分统计周期")
        self.reject(*approval)
        self.advance_one_day()
        self.reject("--lease", old, *approval)
        self.write("wake", key)
        current = self.last["lease"]
        self.assertNotEqual(current, old)
        self.reject("--lease", old, "reader-stop", "leased-reader", "旧执行者尝试中止")
        self.reject("--lease", old, *approval)
        self.write("--lease", current, *approval)
        self.expect(A="passed")
        self.assertEqual(self.last["readers"], {})

    def test_reschedule_keeps_cooldown_and_rejects_old_callbacks(self):
        key = self.watch_task()
        self.write("wake", key)
        token = self.last["lease"]
        self.write("--lease", token, "renew")
        self.write("--lease", token, "release")
        plan = self.cli("watch-plan", "--minutes", "60", snapshot=False)
        self.assertEqual((plan["key"], plan["id"]), (key, "test-job"))
        self.reject("watch-on", "duplicate", key)
        self.write("watch-on", "test-job", key, "--minutes", "60")
        self.assertEqual(self.last["watch"]["minutes"], 60)
        early = self.cli("wake", key, rev=self.last["rev"], snapshot=False)
        self.assertEqual(early["wake"], "early")
        self.check_stored()
        self.write("watch-off")
        self.reject("watch-on", "test-job", key)
        new_key = self.cli("watch-plan", snapshot=False)["key"]
        self.write("watch-on", "test-job", new_key)
        self.assertEqual(self.cli("wake", key, rev=self.last["rev"],
                                  snapshot=False)["wake"], "stopped")
        self.write("wake", new_key)
        self.assertEqual(self.last["wake"], "acquired")
        active = self.last["lease"]
        self.write("watch-off")
        self.reject("--lease", active, "dispatch")
        self.check_stopped(new_key)

    def test_watch_off_and_pause_stop_pending_work(self):
        key = self.watch_task()
        self.write("watch-off")
        self.expect(A="pending")
        self.check_stopped(key)
        key = self.cli("watch-plan", snapshot=False)["key"]
        self.write("watch-on", "another-job", key)
        self.write("wake", key)
        self.write("--lease", self.last["lease"], "pause", "等待确认")
        self.expect("paused", A="pending")
        self.check_stopped(key)
        self.write("resume")
        self.expect(A="pending")
        self.check_stopped(key)

    def test_rework_then_finish(self):
        self.start("--retries", "1")
        self.add("A")
        self.add("B", "A")
        self.write("dispatch")
        self.expect(A="running", B="pending")
        self.write("submit", "A", "初稿")
        self.expect(A="review", B="pending")
        self.write("fail", "A", "缺少数据")
        self.check_stored()
        if self.last["tasks"]["A"]["state"] == "pending":
            self.write("dispatch")
        self.expect(A="running", B="pending")
        self.approve("A")
        self.write("dispatch")
        self.expect(A="passed", B="running")
        self.approve("B")
        self.finish("已复算并核对完整报告")
        self.expect("done", A="passed", B="passed")
        self.check_stored()

    def test_pause_resume_across_processes(self):
        self.start()
        self.add("A")
        self.add("B")
        self.write("dispatch", "A")
        self.write("submit", "A", "待审稿")
        self.write("pause", "等待确认")
        self.expect("paused", A="review", B="pending")
        self.check_stored()
        self.reject("dispatch", "B")
        self.write("resume")
        self.expect(A="review", B="pending")
        self.check_stored()
        self.write("pass", "A", "已复查", "--human", HUMAN)
        self.write("dispatch", "B")
        self.expect(A="passed", B="running")

    def test_status_is_read_only_and_writes_require_current_rev(self):
        self.start()
        old = self.last["rev"]
        self.add("A")
        self.check_stored()
        self.check_stored()
        for rev in (None, old):
            with self.subTest(rev=rev):
                self.cli("dispatch", "A", rev=rev, reject=True)
                self.check_stored()
        self.write("dispatch", "A")
        self.expect(A="running")

    def test_no_early_approval_or_finish(self):
        self.start()
        self.add("A")
        self.reject_early_finish("尚未派单")
        self.write("dispatch", "A")
        error = self.reject("pass", "A", "尚未提交", "--human", HUMAN)
        self.assertIn("running", error)
        self.reject_early_finish("仍在执行")
        self.write("submit", "A", "初稿")
        self.reject("reader-start", "premature-final")
        self.reject_early_finish("仍待审核")
        self.write("pass", "A", "审核通过", "--human", HUMAN)
        self.finish("总验收通过")
        self.expect("done", A="passed")

    def use_v11_snapshot(self):
        # Only the legacy fixture touches SQLite, in this test's temporary root.
        legacy = {key: self.last[key] for key in (
            "project", "goal", "accept", "constraints", "version", "rev", "status",
            "round", "parallel", "retries", "handoff", "updated",
        )}
        legacy["tasks"] = {}
        for key, task in self.last["tasks"].items():
            legacy["tasks"][key] = {k: v for k, v in task.items() if k != "review"}
        store = self.root / ".team-lead" / "state.sqlite3"
        with closing(sqlite3.connect(store)) as db, db:
            updated = db.execute("UPDATE projects SET state=? WHERE name=?",
                                 (json.dumps(legacy), self.project))
            self.assertEqual(updated.rowcount, 1)

    def test_new_and_v11_projects_default_to_light_review(self):
        for project in ("new", "legacy"):
            with self.subTest(project=project):
                self.project = project
                self.start()
                self.add("A")
                if project == "legacy":
                    self.use_v11_snapshot()
                stored = self.check_stored()
                self.assertEqual(stored["tasks"]["A"]["review"], "light")
                self.submit_for_review("A")
                self.reject("pass", "A", "总数已复算")
                self.reject("pass", "A", "总数已复算", "--human", " ", invalid_option="--human")
                self.write("pass", "A", "总数已复算", "--human", HUMAN)
                self.expect(A="passed")

    def test_machine_intermediate_does_not_waive_final_reader(self):
        self.start()
        self.add("A", review="machine")
        self.submit_for_review("A", "仅供汇总脚本读取的 samples.json")
        self.write("pass", "A", "已校验 JSON 结构及记录总数")
        self.expect(A="passed")
        final = ("finish", "已核对汇总报告与输入文件")
        self.reject(*final)
        self.reject(*final, "--human", HUMAN)
        self.reject(*final, *reader_evidence("unregistered"))
        self.start_reader("summary-reader")
        self.reject(*final, "--reader", "summary-reader", "--checks", *CHECKS)
        self.reject(*final, "--reader", "summary-reader", "--retell", *RETELL)
        self.write(*final, *reader_evidence("summary-reader"))
        self.expect("done", A="passed")
        self.assertEqual(self.last["readers"], {})
        self.check_review_history()

    def test_full_requires_all_checks_and_an_independent_retelling(self):
        self.start()
        self.add("A")
        self.write("replan", "A", "改为对外发布，增加独立阅读", "--review", "full")
        self.assertEqual(self.last["tasks"]["A"]["review"], "full")
        self.write("dispatch", "A")
        self.write("assign", "A", "author")
        self.write("submit", "A", "对外报告")
        approval = ("pass", "A", "分组统计与总数相符")
        self.reject(*approval)
        self.reject(*approval, "--human", HUMAN)
        self.reject(*approval, *reader_evidence("unregistered"))
        self.reject("reader-start", "author", "--task", "A")
        self.start_reader("reader-A", "A")
        self.reject(*approval, *reader_evidence("other-reader"))
        self.reject(*approval, "--checks", *CHECKS, "--retell", *RETELL)
        self.reject(*approval, "--reader", "reader-A", "--checks", *CHECKS)
        self.reject(*approval, "--reader", "reader-A", "--retell", *RETELL)
        for option, checks, retell in (
            ("--checks", CHECKS[:-1], RETELL),
            ("--checks", (*CHECKS[:-1], " "), RETELL),
            ("--retell", CHECKS, RETELL[:-1]),
            ("--retell", CHECKS, (*RETELL[:-1], " ")),
        ):
            with self.subTest(option=option, checks=checks, retell=retell):
                self.reject(*approval, *reader_evidence("reader-A", checks, retell),
                            invalid_option=option)
        self.write(*approval, *reader_evidence("reader-A"))
        self.expect(A="passed")
        self.assertEqual(self.last["readers"], {})
        self.check_review_history()
        self.reject("reader-start", "reader-A")

    def test_reader_slots_task_binding_stop_and_fail(self):
        self.start("--parallel", "1")
        self.add("A", review="full")
        self.add("B", review="full")
        self.add("C")
        self.submit_for_review("A")
        self.write("dispatch", "B")
        self.reject("reader-start", "no-slot", "--task", "A")
        self.write("submit", "B", "另一份报告")
        self.start_reader("interrupted", "A")
        self.reject("reader-start", "also-full", "--task", "B")
        self.reject("dispatch", "C")
        self.reject("pass", "B", "已复算", *reader_evidence("interrupted"))
        self.write("reader-stop", "interrupted", "读者未返回，已确认中止")
        self.assertEqual(self.last["readers"], {})
        self.reject("reader-start", "interrupted", "--task", "A")
        self.start_reader("reader-B", "B")
        self.write("fail", "B", "补充跨周规则后请新读者复述", *reader_evidence("reader-B"))
        self.assertEqual(self.last["readers"], {})
        self.expect(A="review", B="pending", C="pending")
        self.write("dispatch", "C")
        self.expect(A="review", B="pending", C="running")

    def test_full_task_can_fail_on_technical_evidence_alone(self):
        self.start()
        self.add("A", review="full")
        self.submit_for_review("A")
        feedback = "分组和与总数不符，修正重复计数后重新加总"
        self.write("fail", "A", feedback)
        self.expect(A="pending")
        self.assertIn(feedback, json.dumps(self.check_stored()["tasks"]["A"], ensure_ascii=False))

    def test_task_and_final_reader_briefs_hide_answers_and_feedback(self):
        self.start("--audience", "beginner", "--background", "首次接触样本统计",
                   "--scenario", "在周会前查看报表", "--preferences", "偏好紫色柱状图",
                   "--constraints", "内部约束只统计直营店")
        self.assertEqual(self.last["audience"]["mode"], "beginner")
        self.assertEqual(self.last["audience"]["preferences"], "偏好紫色柱状图")
        self.add("A")
        self.add("B", "A", review="full")
        self.submit_for_review("A")
        self.write("pass", "A", "已核对门店清单", "--human", HUMAN)
        self.submit_for_review("B")
        self.write("fail", "B", "补上分母再复测", "--human", "误把占比看成总数",
                   "--lesson", "百分比旁写明基数")
        self.submit_for_review("B", "修订稿及内部核算过程")
        task_brief = self.start_reader("report-reader", "B")
        self.write("pass", "B", "已核对分母", *reader_evidence("report-reader"))
        final_brief = self.start_reader("integrated-reader")
        for scope, brief in (("task", task_brief), ("final", final_brief)):
            with self.subTest(scope=scope):
                text = json.dumps(brief, ensure_ascii=False)
                self.assertIn("首次接触样本统计", text)
                self.assertIn("在周会前查看报表", text)
                for private in ("交付报告", "全部复核通过", "内部约束只统计直营店", "可复现",
                                "偏好紫色柱状图", "已核对门店清单", HUMAN, "补上分母再复测",
                                "误把占比看成总数", "百分比旁写明基数", "修订稿及内部核算过程",
                                "已核对分母", *CHECKS, *RETELL):
                    self.assertNotIn(private, text)

    def test_audience_and_lessons_survive_new_processes_and_wake(self):
        key = self.watch_task()
        self.write("audience", "周会改由管理层决策", "--audience", "decision-maker",
                   "--background", "熟悉业务指标", "--scenario", "晨会决定是否补采",
                   "--preferences", "先给结论和风险")
        lessons = ["在摘要里写清数据范围", "给出可直接复算的例子", "写明补采门槛"]
        self.submit_for_review("A")
        self.write("fail", "A", "补充时间范围后复读", "--human", "读者不清楚数据覆盖哪一周",
                   "--lesson", lessons[0])
        self.submit_for_review("A")
        self.write("pass", "A", "周次和总数已核对", "--human", HUMAN, "--lesson", lessons[1])
        self.write("reject-final", "A", "补上决策条件后复核", "--human", "无法判断是否补采",
                   "--lesson", lessons[2])
        stored = self.cli("status")
        compact = self.cli("--compact", "status")
        self.write("wake", key)
        self.assertEqual(self.last["wake"], "acquired")
        for state in (stored, compact, self.last):
            audience = state["audience"]
            self.assertEqual(audience["mode"], "decision-maker")
            self.assertEqual(audience["background"], "熟悉业务指标")
            self.assertEqual(audience["scenario"], "晨会决定是否补采")
            self.assertEqual(audience["preferences"], "先给结论和风险")
            self.assertEqual(state["lessons"], lessons)

    def test_audience_change_invalidates_light_and_full_approvals(self):
        self.start("--audience", "engineer")
        self.add("A")
        self.add("B", review="full")
        self.write("dispatch", "A")
        self.approve("A")
        self.submit_for_review("B")
        self.start_reader("engineer-reader", "B")
        self.write("pass", "B", "数据已复算", *reader_evidence("engineer-reader"))
        self.expect(A="passed", B="passed")
        self.write("audience", "改供第一次使用的读者阅读", "--audience", "beginner")
        stored = self.check_stored()
        self.assertEqual(stored["audience"]["mode"], "beginner")
        for task in ("A", "B"):
            self.assertNotEqual(stored["tasks"][task]["state"], "passed")
        self.reject_early_finish("沿用工程师的阅读结论")

    def test_reject_final_resets_descendants_and_enforces_retry_limit(self):
        self.start("--retries", "1")
        self.add("A")
        self.add("B", "A")
        self.add("C", "B")
        self.add("D")
        for task in ("A", "B", "C", "D"):
            self.write("dispatch", task)
            self.approve(task)
        self.write("reject-final", "A", "源表有重复行，去重后复算总数")
        self.expect(A="pending", B="pending", C="pending", D="passed")
        self.reject("dispatch", "B")
        self.reject("reject-final", "D", "尚未回到终验阶段")
        for task in ("A", "B", "C"):
            self.write("dispatch", task)
            self.approve(task)
        self.start_reader("retry-reader")
        self.reject("reject-final", "unknown", "无效的退回目标", *reader_evidence("retry-reader"),
                    "--lesson", "无效退回不能留下经验")
        self.write("reject-final", "A", "补充跨周归属说明后重新核算",
                   *reader_evidence("retry-reader"), "--lesson", "明确跨周归属")
        self.expect(A="blocked", B="pending", C="pending", D="passed")
        self.assertEqual(self.last["readers"], {})
        self.assertEqual(self.last["lessons"], ["明确跨周归属"])
        self.reject("recover", "A", "试图绕过终验返工上限")
        self.reject("dispatch", "A")
        self.reject_early_finish("目标仍阻塞")

    def test_finished_project_is_read_only(self):
        self.start()
        self.add("A")
        self.write("dispatch", "A")
        self.approve("A")
        self.finish("核对整合报告及复算结果")
        self.expect("done", A="passed")
        before = self.check_stored()
        history = self.cli("history", snapshot=False)
        for command in (
            ("note", "更新交接"),
            ("add", "B", "新任务", "--accept", "可复算"),
            ("replan", "A", "改为完整审核", "--review", "full"),
            ("audience", "交付对象变化", "--audience", "researcher"),
            ("reader-start", "late-reader"),
            ("reject-final", "A", "修订后复测"),
        ):
            with self.subTest(command=command[0]):
                self.reject(*command)
        self.assertEqual(self.cli("status"), before)
        self.assertEqual(self.cli("history", snapshot=False), history)

    def test_retry_brief_transfers_reader_findings_and_blocks_previous_workers(self):
        self.start("--audience", "beginner", "--scenario", "复查周报")
        self.add("A", review="full")
        self.add("B", review="machine")
        self.write("dispatch", "A")
        self.write("assign", "A", "editor-1")
        self.write("submit", "A", "初稿")
        self.start_reader("reader-1", "A")
        self.reject("replan", "A", "读者仍在核对")
        self.reject("reader-start", "duplicate", "--task", "A")
        self.reject("fail", "A", "未核对复述")
        self.reject("audience", "读者仍在核对", "--audience", "general")
        self.write("fail", "A", "注明跨周归属", *reader_evidence("reader-1"),
                   "--lesson", "注明统计周期")
        self.write("--compact", "dispatch", "A", "B")
        brief = self.last["briefs"]["A"]
        self.assertEqual(brief["feedback"], "注明跨周归属")
        self.assertEqual(brief["review_feedback"]["retell"]["confusion"], RETELL[-1])
        self.assertEqual(brief["audience"]["scenario"], "复查周报")
        self.assertEqual(brief["lessons"], ["注明统计周期"])
        self.assertNotIn("lessons", self.last["briefs"]["B"])
        self.reject("assign", "A", "reader-1")
        self.write("assign", "A", "editor-2")
        self.write("submit", "A", "修订稿")
        self.reject("reader-start", "editor-1", "--task", "A")
        self.start_reader("reader-2", "A")
        self.write("pass", "A", "复查通过", *reader_evidence("reader-2"),
                   "--lesson", "注明统计周期")
        self.assertEqual(self.last["lessons"], ["注明统计周期"])
        self.assertNotIn("review_feedback", self.last["tasks"]["A"])
        self.project = "separate"
        self.start()
        self.assertEqual(self.last["lessons"], [])
        self.assertEqual(self.last["audience"]["mode"], "auto")

    def test_final_reader_survives_pause_and_atomic_rollback(self):
        self.start()
        self.add("A")
        self.write("dispatch")
        self.approve("A")
        self.start_reader("final-1")
        self.write("pause", "等待读者复述")
        self.reject("finish", "还在暂停", *reader_evidence("final-1"))
        self.write("resume")
        self.reject("reader-start", "duplicate")
        self.reject("add", "B", "新范围", "--accept", "待验")
        self.reject("amend", "新要求", "--accept", "不同条件")
        self.reject("replan", "A", "改变材料")
        self.reject("reject-final", "unknown", "无效任务", *reader_evidence("final-1"),
                    "--lesson", "不应写入")
        self.assertIn("final-1", self.cli("--compact", "status")["readers"])
        self.write("finish", "复查通过", *reader_evidence("final-1"))
        current = self.check_stored()
        self.assertEqual(current["final_review"]["reader"], "final-1")
        self.assertEqual(current["final_review"]["checks"]["logic"], CHECKS[1])
        self.assertEqual(current["final_review"]["retell"]["limits"], RETELL[3])
        self.assertEqual(current["lessons"], [])

    def test_all_dependencies_must_pass(self):
        self.start("--parallel", "3")
        self.add("A")
        self.add("B")
        self.add("C", "A", "B")
        self.reject("dispatch", "C")
        self.write("dispatch")
        self.expect(A="running", B="running", C="pending")
        self.approve("A")
        self.write("submit", "B", "待复核")
        self.reject("dispatch", "C")
        self.write("pass", "B", "已核对", "--human", HUMAN)
        self.write("dispatch")
        self.expect(A="passed", B="passed", C="running")

    def test_parallel_limit_and_refill(self):
        self.start("--parallel", "2")
        for key in ("A", "B", "C"):
            self.add(key)
        self.write("dispatch")
        states = self.states(self.last)
        self.assertEqual(set(states), {"A", "B", "C"})
        self.assertCountEqual(states.values(), ["running", "running", "pending"])
        waiting = next(key for key in states if states[key] == "pending")
        self.reject("dispatch", waiting)
        finished = next(key for key in states if states[key] == "running")
        self.approve(finished)
        self.write("dispatch")
        states.update({finished: "passed", waiting: "running"})
        self.expect(**states)

    def test_blocked_only_after_retry_budget_is_exceeded(self):
        self.start("--retries", "1")
        self.add("A")
        self.write("dispatch", "A")
        self.write("submit", "A", "第一稿")
        self.write("fail", "A", "第一处错误")
        if self.last["tasks"]["A"]["state"] == "pending":
            self.write("dispatch", "A")
        self.expect(A="running")
        self.write("submit", "A", "第二稿")
        self.write("fail", "A", "仍有错误")
        self.expect(A="blocked")
        self.check_stored()
        self.reject("dispatch", "A")
        self.reject_early_finish("仍有阻塞")

    def test_project_and_root_isolation(self):
        self.start()
        self.add("A")
        self.write("dispatch", "A")
        original_root, alpha = self.root, self.last

        self.project = "beta"
        self.start()
        self.add("A")
        self.write("pause", "等待资料")
        self.expect("paused", A="pending")
        beta = self.last

        self.project = "alpha"
        self.root = self.cwd / "other"
        self.root.mkdir()
        self.start()
        self.add("B")
        self.expect(B="pending")
        self.check_stored()

        self.root = original_root
        self.check_stored(alpha)
        self.project = "beta"
        self.check_stored(beta)

    def test_replan_resets_only_target_and_all_descendants(self):
        self.start()
        self.add("A")
        self.add("B", "A")
        self.add("C", "B")
        self.add("D", "A")
        self.add("E")
        self.add("F")
        for key in ("A", "B", "C", "D", "E"):
            self.write("dispatch", key)
            self.approve(key)
        self.write("replan", "A", "先补采样数据", "--after", "F")
        self.expect(A="pending", B="pending", C="pending", D="pending",
                    E="passed", F="pending")
        stored = self.check_stored()
        self.assertEqual(stored["tasks"]["A"]["after"], ["F"])
        self.reject("dispatch", "A")
        self.write("dispatch")
        self.expect(A="pending", B="pending", C="pending", D="pending",
                    E="passed", F="running")

    def test_replan_rejects_cycles_and_running_descendants(self):
        self.start()
        self.add("A")
        self.add("B", "A")
        self.add("C", "B")
        self.reject("replan", "A", "引入环路", "--after", "C")
        self.assertEqual(self.cli("status")["tasks"]["A"]["after"], [])
        for key in ("A", "B"):
            self.write("dispatch", key)
            self.approve(key)
        self.write("dispatch", "C")
        self.expect(A="passed", B="passed", C="running")
        self.reject("replan", "C", "执行中调整当前任务")
        self.reject("replan", "A", "执行中调整上游任务")

    def test_recover_running_and_blocked_respects_retry_limit(self):
        self.start("--retries", "1")
        self.add("A")
        self.write("dispatch", "A")
        self.write("block", "A", "缺少输入文件")
        self.expect(A="blocked")
        self.write("recover", "A", "输入文件已补齐，阻塞解除")
        self.expect(A="pending")
        self.check_stored()
        self.write("dispatch", "A")
        self.write("submit", "A", "初稿")
        self.write("fail", "A", "缺少复核数据")
        if self.last["tasks"]["A"]["state"] == "pending":
            self.write("dispatch", "A")
        self.expect(A="running")
        self.write("recover", "A", "确认旧执行者已停止")
        self.expect(A="pending")
        self.check_stored()
        self.write("dispatch", "A")
        self.write("submit", "A", "返工稿")
        self.write("fail", "A", "复核仍未通过")
        self.expect(A="blocked")
        self.reject("recover", "A", "尝试绕过重试上限")

    def test_assign_running_task_and_update_handoff(self):
        self.start()
        self.add("A")
        self.reject("assign", "A", "未派单的责任人")
        self.write("dispatch", "A")
        self.write("assign", "A", "张三")
        self.assertEqual(self.check_stored()["tasks"]["A"]["owner"], "张三")
        self.write("note", "等待初稿")
        self.assertEqual(self.check_stored()["handoff"], "等待初稿")
        self.write("note", "初稿整理中，接班后核对数据")
        self.expect(A="running")
        stored = self.check_stored()
        self.assertEqual(stored["handoff"], "初稿整理中，接班后核对数据")
        self.assertEqual(stored["tasks"]["A"]["owner"], "张三")

    def test_amend_goal_increments_version_and_resets_all_approvals(self):
        self.start()
        for key in ("A", "B"):
            self.add(key)
            self.write("dispatch", key)
            self.approve(key)
        self.expect(A="passed", B="passed")
        version = self.check_stored()["version"]
        self.write("amend", "用户要求增加对比分析", "--goal", "交付对比报告")
        self.expect(A="pending", B="pending")
        stored = self.check_stored()
        self.assertEqual(stored["goal"], "交付对比报告")
        self.assertEqual(stored["version"], version + 1)
        self.reject_early_finish("沿用旧目标的验收结论")

    def test_competing_dispatchers(self):
        self.start()
        self.add("A")
        command = [sys.executable, "-X", "utf8", str(self.script),
                   "--root", str(self.root), "--project", self.project,
                   "--rev", str(self.last["rev"]), "dispatch", "A"]
        with subprocess.Popen(command, stdout=subprocess.PIPE) as first, \
             subprocess.Popen(command, stdout=subprocess.PIPE) as second:
            outputs = [json.loads(p.communicate(timeout=20)[0]) for p in (first, second)]
            self.assertCountEqual([first.returncode, second.returncode], [0, 1])
        self.assertTrue(any("stale" in d.get("error", "") for d in outputs))
        current = self.cli("status")
        self.assertEqual(current["rev"], self.last["rev"] + 1)
        self.assertEqual(current["tasks"]["A"]["attempts"], 1)

    def test_compact_focus_and_transaction_rollback(self):
        self.start()
        self.add("A")
        self.add("B", "A")
        self.write("dispatch")
        self.approve("A")
        current = self.cli("--compact", "status")
        self.assertEqual(list(current["tasks"]), ["B"])
        self.assertEqual(current["counts"]["passed"], 1)
        self.assertEqual(current["next"]["action"], "dispatch")
        focused = self.cli("--focus", "A", "status")
        self.assertEqual(list(focused["tasks"]), ["A"])
        self.reject("--focus", "unknown", "dispatch", "B")
        self.write("dispatch", "B")
        self.assertEqual(self.last["tasks"]["B"]["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
