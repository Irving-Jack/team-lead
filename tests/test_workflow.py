"""Run with python -X utf8 test_workflow.py [-v]."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.cwd = Path(directory.name)
        self.root = self.cwd / "project store"
        self.root.mkdir()
        self.project = "alpha"
        self.python_args = ()

    def cli(self, *args, rev=None, reject=False, snapshot=True):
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
            return
        self.assertEqual(result.returncode, 0, detail)
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            self.fail(f"{exc}\n{detail}")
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

    def add(self, task_id, *after):
        deps = ("--after", *after) if after else ()
        self.write("add", task_id, f"任务 {task_id}", "--accept", "可复现", *deps)
        self.assertEqual(self.last["tasks"][task_id]["state"], "pending")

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
        return actual

    def reject(self, *args):
        self.cli(*args, rev=self.last["rev"], reject=True)
        self.check_stored()

    def approve(self, task_id):
        self.write("submit", task_id, "产出文件")
        self.assertEqual(self.last["tasks"][task_id]["state"], "review")
        self.write("pass", task_id, "独立复核通过")
        self.assertEqual(self.last["tasks"][task_id]["state"], "passed")

    def watch_task(self):
        self.start()
        self.add("A")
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
        self.write("--lease", second, "pass", "A", "复核通过")
        self.assertEqual(self.last["next"]["action"], "verify_final")
        self.write("--lease", second, "finish", "终验通过")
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
        self.write("finish", "已复算并核对完整报告")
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
        self.write("pass", "A", "已复查")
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
        self.reject("finish", "尚未派单")
        self.write("dispatch", "A")
        self.reject("pass", "A", "尚未提交")
        self.reject("finish", "仍在执行")
        self.write("submit", "A", "初稿")
        self.reject("finish", "仍待审核")
        self.write("pass", "A", "审核通过")
        self.write("finish", "总验收通过")
        self.expect("done", A="passed")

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
        self.write("pass", "B", "已核对")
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
        self.reject("finish", "仍有阻塞")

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
        self.reject("finish", "沿用旧目标的验收结论")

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
    WorkflowTests.script = Path(__file__).resolve().parents[1] / "scripts" / "lead.py"
    unittest.main()
