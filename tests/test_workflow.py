"""Run with python -X utf8 test_workflow.py [-v]."""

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

    def cli(self, *args, rev=None, reject=False):
        command = [
            sys.executable, "-X", "utf8", "-B", str(self.script),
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
