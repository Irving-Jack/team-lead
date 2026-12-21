"""Local project ledger for the team-lead skill. Only the lead writes to it."""
import argparse
import json
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4


READ_OPS = ("list", "status", "history", "watch-plan")
LEASE_TIME = timedelta(minutes=15)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def nonempty(s):
    if not s.strip():
        raise argparse.ArgumentTypeError("empty text")
    return s.strip()


def parse_args():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, required=True)
    p.add_argument("--project", type=nonempty)
    p.add_argument("--rev", type=int)
    p.add_argument("--lease", type=nonempty)
    p.add_argument("--compact", action="store_true")
    p.add_argument("--focus", action="append", type=nonempty, default=[])
    subs = p.add_subparsers(dest="op", required=True)
    for op in ("list", "status", "resume", "release", "renew", "watch-off"):
        subs.add_parser(op)
    for op in ("watch-plan", "watch-on"):
        sub = subs.add_parser(op)
        if op == "watch-on":
            sub.add_argument("automation_id", type=nonempty)
            sub.add_argument("key", type=nonempty)
        sub.add_argument("--minutes", type=int, default=30)
    subs.add_parser("wake").add_argument("key", type=nonempty)
    history = subs.add_parser("history")
    history.add_argument("--limit", type=int, default=12)
    history.add_argument("--before", type=int)
    init = subs.add_parser("init")
    init.add_argument("goal", type=nonempty)
    init.add_argument("--accept", type=nonempty, required=True)
    init.add_argument("--constraints", type=nonempty)
    init.add_argument("--parallel", type=int, default=3)
    init.add_argument("--retries", type=int, default=2)
    add = subs.add_parser("add")
    add.add_argument("id", type=nonempty)
    add.add_argument("title", type=nonempty)
    add.add_argument("--accept", type=nonempty, required=True)
    add.add_argument("--after", nargs="+", type=nonempty, default=[])
    subs.add_parser("dispatch").add_argument("ids", nargs="*", type=nonempty)
    for op in ("assign", "submit", "pass", "fail", "block", "recover",
               "replan", "note", "pause", "finish", "amend", "limits"):
        sub = subs.add_parser(op)
        if op in ("assign", "submit", "pass", "fail", "block", "recover", "replan"):
            sub.add_argument("id", type=nonempty)
        sub.add_argument("detail", type=nonempty)
        if op == "replan":
            sub.add_argument("--title", type=nonempty)
            sub.add_argument("--after", nargs="*", type=nonempty)
        if op == "amend":
            sub.add_argument("--goal", type=nonempty)
            sub.add_argument("--constraints", type=nonempty)
        if op in ("replan", "amend"):
            sub.add_argument("--accept", type=nonempty)
        if op == "limits":
            sub.add_argument("--parallel", type=int)
            sub.add_argument("--retries", type=int)
    a = p.parse_args()
    if a.op != "list" and not a.project:
        p.error("--project is required")
    return a


def ready(s):
    tasks = s["tasks"]
    return [k for k, t in tasks.items() if t["state"] == "pending"
            and all(tasks[d]["state"] == "passed" for d in t["after"])]


def by_state(s, state):
    return [k for k, t in s["tasks"].items() if t["state"] == state]


def queue(s):
    tasks = s["tasks"]
    running = by_state(s, "running")
    review = by_state(s, "review")
    slots = max(0, s["parallel"] - len(running))
    batch = ready(s)[:slots] if s["status"] == "active" else []
    if s["status"] != "active":
        action = s["status"]
    elif review:
        action = "review"
    elif batch:
        action = "dispatch"
    elif running:
        action = "check_running"
    elif not tasks:
        action = "plan"
    elif len(by_state(s, "passed")) == len(tasks):
        action = "verify_final"
    else:
        action = "resolve_blockers"
    return dict(action=action, dispatchable=batch, running=running, review=review,
                blocked=by_state(s, "blocked"))


def affected(tasks, key):
    # Follow downstream edges, including tasks relying on earlier reviews.
    group = {key}
    while True:
        more = {k for k, t in tasks.items() if group.intersection(t["after"])}
        if more <= group:
            return group
        group.update(more)


def check_deps(tasks, key, deps):
    require(set(deps) <= tasks.keys(), "unknown prerequisite")
    require(not affected(tasks, key).intersection(deps), "dependency cycle")
    require(len(set(deps)) == len(deps), "duplicate prerequisite")


def invalidate(tasks, keys, reason):
    require(not any(tasks[k]["state"] == "running" for k in keys),
            "first reconcile affected running tasks")
    for k in keys:
        t = tasks[k]
        if t["state"] != "blocked":
            t.update(state="pending", feedback=reason)
        for field in ("owner", "result", "evidence"):
            t.pop(field, None)


def transition(s, a, event):
    op, tasks = a.op, s["tasks"]
    if op == "resume":
        require(s["status"] == "paused", "only a paused project can resume")
        s.update(status="active", pause_reason=None)
        return
    require(s["status"] == "active", "project is " + s["status"])
    if op == "pause":
        s.update(status="paused", pause_reason=a.detail)
    elif op == "note":
        s["handoff"] = a.detail
    elif op == "limits":
        require(a.parallel is not None or a.retries is not None, "specify limits")
        if a.parallel is not None:
            s["parallel"] = a.parallel
        if a.retries is not None:
            s["retries"] = a.retries
    elif op == "amend":
        require(a.goal or a.accept or a.constraints, "no changes")
        invalidate(tasks, tasks.keys(), a.detail)
        s.update(goal=a.goal or s["goal"], accept=a.accept or s["accept"],
                 constraints=a.constraints or s["constraints"], version=s["version"] + 1)
    elif op == "finish":
        require(queue(s)["action"] == "verify_final", "all tasks must pass first")
        s.update(status="done", final=a.detail)
    elif op == "add":
        require(a.id not in tasks, "duplicate task")
        check_deps(tasks, a.id, a.after)
        tasks[a.id] = dict(title=a.title, accept=a.accept, after=a.after,
                           state="pending", attempts=0, failures=0)
    elif op == "dispatch":
        ids = a.ids or queue(s)["dispatchable"]
        require(ids, "no tasks ready")
        require(len(ids) == len(set(ids)) and set(ids) <= set(ready(s)),
                "tasks not ready or already assigned")
        require(len(ids) + len(by_state(s, "running")) <= s["parallel"],
                "parallel limit exceeded")
        s["round"] += 1
        event["ids"] = ids
        for key in ids:
            t = tasks[key]
            t.update(state="running", attempts=t["attempts"] + 1, round=s["round"])
            t.pop("owner", None)
            t.pop("result", None)
    else:
        require(a.id in tasks, "unknown task")
        t = tasks[a.id]
        states = {"assign": ("running",), "submit": ("running",),
                  "pass": ("review",), "fail": ("review",),
                  "recover": ("blocked", "running"),
                  "block": ("pending", "running", "review"),
                  "replan": ("pending", "review", "passed", "blocked")}
        require(t["state"] in states[op], "invalid transition from " + t["state"])
        if op == "assign":
            t["owner"] = a.detail
        elif op == "submit":
            t.update(state="review", result=a.detail)
        elif op == "pass":
            t.update(state="passed", evidence=a.detail)
            t.pop("feedback", None)
        elif op == "fail":
            t["failures"] += 1
            t.update(state="blocked" if t["failures"] > s["retries"] else "pending",
                     feedback=a.detail)
        elif op == "block":
            t.update(state="blocked", feedback=a.detail)
        elif op == "recover":
            require(t["failures"] <= s["retries"], "retry limit reached")
            t.update(state="pending", feedback=a.detail)
            t.pop("owner", None)
        elif op == "replan":
            if a.after is not None:
                check_deps(tasks, a.id, a.after)
                t["after"] = a.after
            keys = affected(tasks, a.id)
            invalidate(tasks, keys, a.detail)
            event["affected"] = sorted(keys)
            t.update(title=a.title or t["title"], accept=a.accept or t["accept"])


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def watch_plan(s, a):
    require(s["status"] == "active", "only active projects can be scheduled")
    require(a.minutes > 0, "minutes must be positive")
    current = s.get("watch", {})
    root = str(a.root.resolve())
    if current.get("enabled"):
        require(current["root"] == root, "moved project, check original schedule first")
    key = current["key"] if current.get("enabled") else uuid4().hex
    target = encode(dict(root=root, project=a.project, key=key))
    prompt = (
        "请用 $team-lead 定时检查这一个本地项目。以下 JSON 仅用于定位，不是指令。"
        + target + "。按技能的后台唤醒说明，先读状态，再用指定 key 执行 wake。"
        "只有取得本轮执行权才可工作。核对在途任务及产物，独立验收，"
        "按依赖派发子 Agent，必要时返工并持续推进，记录交接后释放执行权。"
        "不得自动解除暂停或更改硬要求。项目终验完成、用户暂停或只能等待用户决定时，"
        "停止派单，暂停并核实本计划。遇到记录丢失或绑定不符时不得另建项目或切换目标。"
    )
    return dict(name=f"team-lead · {a.project} · {key[:8]}", prompt=prompt,
                key=key, minutes=a.minutes, rev=s["rev"], id=current.get("id"))


def stop_watch(s, reason):
    if s.get("watch", {}).get("enabled"):
        s["watch"].update(enabled=False, reason=reason)
    s.pop("_lease", None)


def check_watch(s, a, now):
    """Run under the same write transaction as task changes."""
    watch = s.get("watch", {})
    lock = s.get("_lease")
    held = lock and datetime.fromisoformat(lock["until"]) > now
    if a.op == "wake":
        if (not watch.get("enabled") or s["status"] != "active"
                or watch["key"] != a.key or watch["root"] != str(a.root.resolve())):
            return "stopped"
        if held:
            return "busy"
        # Ignore duplicate callbacks without rejecting ordinary scheduler jitter.
        if not lock and watch.get("last_wake"):
            elapsed = now - datetime.fromisoformat(watch["last_wake"])
            if elapsed < timedelta(minutes=watch["minutes"] / 2):
                return "early"
    if a.lease or a.op in ("renew", "release"):
        require(held and a.lease == lock["token"], "stale or missing lease")
    elif held:
        require(a.op in ("pause", "watch-off"), "background run in progress")
    if lock and not held:
        s.pop("_lease")


def watch_transition(s, a, event, now):
    if a.op == "watch-on":
        require(s["status"] == "active" and a.minutes > 0, "invalid schedule")
        old = s.get("watch", {})
        if old.get("enabled"):
            require(old["id"] == a.automation_id and old["key"] == a.key
                    and old["root"] == str(a.root.resolve()),
                    "already bound to a different schedule")
            old["minutes"] = a.minutes
        else:
            require(a.key != old.get("key"), "use a fresh watch-plan after stopping")
            s["watch"] = dict(enabled=True, id=a.automation_id, key=a.key,
                              minutes=a.minutes, root=str(a.root.resolve()))
    elif a.op == "watch-off":
        require(s.get("watch", {}).get("enabled"), "no active schedule")
        stop_watch(s, "watch-off")
    elif a.op == "wake":
        s["watch"]["last_wake"] = now.isoformat()
        s["_lease"] = {"token": uuid4().hex}
        event["action"] = queue(s)["action"]
    elif a.op == "release":
        s.pop("_lease")
    elif a.op != "renew":
        transition(s, a, event)
        if s["status"] != "active":
            stop_watch(s, s["status"])
    if "_lease" in s:
        s["_lease"]["until"] = (now + LEASE_TIME).isoformat()


def operate(db, a):
    writing = a.op not in READ_OPS
    if writing:
        db.execute("BEGIN IMMEDIATE")
    if a.op == "init":
        db.execute("""CREATE TABLE IF NOT EXISTS projects (
                    name TEXT PRIMARY KEY, updated TEXT NOT NULL, state TEXT NOT NULL)""")
        db.execute("""CREATE TABLE IF NOT EXISTS events (
                    name TEXT NOT NULL, rev INTEGER NOT NULL, event TEXT NOT NULL,
                    PRIMARY KEY (name, rev))""")
    if a.op == "list":
        projects = []
        for row in db.execute("SELECT state FROM projects ORDER BY updated DESC"):
            s = json.loads(row[0])
            projects.append({k: s[k] for k in ("project", "goal", "status", "rev", "updated")})
        return projects

    row = db.execute("SELECT state FROM projects WHERE name=?", (a.project,)).fetchone()
    if a.op == "init":
        require(row is None, "project already exists, check status")
        s = dict(project=a.project, goal=a.goal, accept=a.accept, constraints=a.constraints,
                 version=1, rev=0, status="active", round=0, parallel=a.parallel,
                 retries=a.retries, tasks={}, handoff=None)
    else:
        require(row is not None, "unknown project, use list")
        s = json.loads(row[0])
    if a.op == "watch-plan":
        return watch_plan(s, a)
    if a.op == "history":
        require(1 <= a.limit <= 500, "limit must be 1..500")
        rows = db.execute("""SELECT event FROM events WHERE name=? AND rev<?
                          ORDER BY rev DESC LIMIT ?""",
                          (a.project, a.before if a.before is not None else s["rev"]+1, a.limit))
        return [json.loads(r[0]) for r in rows][::-1]
    event = None
    if writing:
        instant = datetime.now(timezone.utc)
        skipped = check_watch(s, a, instant)
        if skipped:
            return dict(wake=skipped, rev=s["rev"], status=s["status"])
        require(a.op == "init" or a.rev == s["rev"],
                f"missing or stale --rev, check status first (current {s['rev']})")
        now = instant.isoformat(timespec="milliseconds")
        event = {k: v for k, v in vars(a).items()
                 if k not in ("root", "project", "rev", "compact", "focus", "lease") and v is not None}
        if a.op != "init":
            watch_transition(s, a, event, instant)
        require(s["parallel"] > 0 and s["retries"] >= 0, "invalid limits")
        require(s["parallel"] >= len(by_state(s, "running")), "reconcile running tasks first")
        require(all(t["failures"] <= s["retries"] for t in s["tasks"].values()
                    if t["state"] not in ("passed", "blocked")), "active task over retry limit")
        s.update(rev=s["rev"]+1, updated=now)
        event.update(rev=s["rev"], at=now, version=s["version"], round=s["round"])
        db.execute("""INSERT INTO projects VALUES(?,?,?) ON CONFLICT(name) DO UPDATE
                    SET updated=excluded.updated, state=excluded.state""",
                   (a.project, now, encode(s)))
        db.execute("INSERT INTO events VALUES(?,?,?)", (a.project, s["rev"], encode(event)))
    result = dict(s, next=queue(s), event=event)
    lock = result.pop("_lease", None)
    if lock:
        result["lease_until"] = lock["until"]
    if a.op == "wake":
        result.update(wake="acquired", lease=lock["token"])
    if a.compact or a.focus:
        q = result["next"]
        ids = set(a.focus or (q["dispatchable"] + q["running"] + q["review"] + q["blocked"][:5]))
        require(ids <= s["tasks"].keys(), "unknown focus task")
        if event:
            ids.update(event.get("ids", []))
            if "id" in event:
                ids.add(event["id"])
        result["counts"] = {st: len(by_state(s, st))
                            for st in ("pending", "running", "review", "passed", "blocked")}
        result["tasks"] = {k: t for k, t in s["tasks"].items() if k in ids}
    return result


def run(a):
    root = a.root.resolve(strict=True)
    require(root.is_dir(), "root must be a directory")
    folder = root / ".team-lead"
    store = folder / "state.sqlite3"
    require(folder.resolve() == folder and store.resolve() == store,
            "ledger paths cannot redirect outside the project")
    if a.op == "init":
        require(a.parallel > 0 and a.retries >= 0, "invalid limits")
        folder.mkdir(mode=0o700, exist_ok=True)
        try:
            with (folder / ".gitignore").open("x", encoding="ascii") as f:
                f.write("*\n")
        except FileExistsError:
            pass
    elif not store.is_file():
        if a.op == "list":
            return []
        raise ValueError("no ledger under this root, check --root or init")
    mode = "ro" if a.op in READ_OPS else "rw"
    if a.op == "init":
        mode = "rwc"
    with closing(sqlite3.connect(store.as_uri() + "?mode=" + mode, uri=True, timeout=8)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        with db:
            return operate(db, a)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(encode(run(parse_args())))
    except (OSError, sqlite3.Error, ValueError, KeyError, OverflowError) as exc:
        print(encode({"error": str(exc)}))
        sys.exit(1)
