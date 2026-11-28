import json
import os

import pytest
from starlette.testclient import TestClient

from hihive.pool import PoolManager
from hihive.protocol import ClaudeStreamProtocol
from hihive.server import create_app


def make_pool(directory):
    config = os.path.join(directory, "config.json")
    with open(config, "w") as file:
        json.dump({"work_dir": directory, "default_harness": "pi",
                   "harnesses": [{"id": "pi", "name": "Pi", "type": "pi", "command": "pi", "args": []}]}, file)
    return PoolManager(config_file=config, persist_file=os.path.join(directory, "state.json"))


class Runner:
    def __init__(self, state="idle", pending=False):
        self.state = state
        self.pending = pending
        self.events = []

    def project_work_snapshot(self):
        return {"state": self.state, "pending": self.pending}

    def background_activity(self):
        return {"task_count": 0, "preparing_reply": False}

    def stop_snapshot(self):
        return {"state": self.state, "background_activity": self.background_activity(), "stop_token": "token"}

    def drain(self):
        events, self.events = self.events, []
        return events


@pytest.mark.parametrize("kind, expected", [
    ("queued", False), ("terminal", False), ("idle", False), ("idle_closing", False),
    ("running", True), ("reviewing", True), ("result_followup", True), ("pending_input", True),
    ("starting", True), ("active", True), ("background", True), ("handoff", True), ("stopping", True),
    ("stopped", False),
])
def test_working_project_uses_actual_work_not_queue_or_retained_process(test_dir, kind, expected):
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    task_id = pool.add_task("work", project_id=project)
    task = pool._tasks[task_id]
    task["status"] = kind if kind in ("queued", "running", "reviewing") else "completed"
    if kind == "result_followup":
        task["status"] = "running"
        task["result_placement"] = {"status": "completed", "completed_at": None}
    if kind == "pending_input":
        task["messages"][0]["settled"] = False
    if kind in ("idle", "idle_closing", "starting", "active", "background", "handoff", "stopping", "stopped"):
        state = {"idle": "idle", "idle_closing": "closing", "starting": "starting", "active": "active",
                 "background": "idle", "handoff": "idle", "stopping": "closing", "stopped": "exited"}[kind]
        task["runner"] = Runner(state, pending=kind in ("background", "handoff"))
        task["stopping_work"] = kind in ("stopping", "stopped")
    state = pool.state()
    assert state["working_by_project"] == {project: expected}
    if kind == "result_followup":
        assert any(item["id"] == task_id for item in state["results"])


def test_claude_pending_reply_handoff_counts_as_work():
    protocol = ClaudeStreamProtocol()
    protocol._background_tasks = ["task"]
    runner = type("Runner", (), {"touch_activity": lambda self: None})()
    protocol.background_tasks_changed(runner, {"tasks": []})
    assert not protocol.background_activity()["preparing_reply"]
    assert protocol.project_work_pending()
    protocol._background_reply_pending = False
    assert not protocol.project_work_pending()


def test_working_project_lifecycle_bumps_state_version(test_dir):
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    task_id = pool.add_task("work", project_id=project)
    task = pool._tasks[task_id]
    task["status"] = "completed"
    runner = task["runner"] = Runner()
    baseline = pool.state()
    since = f"{baseline['instance']}:{baseline['version']}"
    runner.pending = True
    runner.events.append(("project_work", True))
    with pool._lock:
        pool._poll_live_runners()
    active = pool.state_since(since)
    assert active is not None and active["working_by_project"][project]
    since = f"{active['instance']}:{active['version']}"
    runner.pending = False
    runner.events.append(("project_work", False))
    with pool._lock:
        pool._poll_live_runners()
    quiet = pool.state_since(since)
    assert quiet is not None and not quiet["working_by_project"][project]


def test_stopping_and_cleanup_exit_update_state_version(test_dir):
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    task_id = pool.add_task("work", project_id=project)
    task = pool._tasks[task_id]
    task["status"] = "completed"
    runner = task["runner"] = Runner(state="closing")
    baseline = pool.state()
    task["stopping_work"] = True
    with pool._lock:
        pool._bump_version()
    stopping = pool.state_since(f"{baseline['instance']}:{baseline['version']}")
    assert stopping is not None and stopping["working_by_project"][project]
    runner.state = "exited"
    runner.events.append(("exited", {"reason": "Conversation run stopped"}))
    with pool._lock:
        pool._poll_live_runners()
    after = pool.state_since(f"{stopping['instance']}:{stopping['version']}")
    assert after is not None and not after["working_by_project"][project]


def test_working_map_is_project_scoped_for_agent_tokens(test_dir):
    pool = make_pool(test_dir)
    first = next(iter(pool._projects))
    second = pool.create_project("Other", test_dir)
    first_task = pool.add_task("queued", project_id=first)
    second_task = pool.add_task("running", project_id=second)
    pool._tasks[second_task]["status"] = "running"
    full = pool.state()["working_by_project"]
    assert full == {first: False, second: True}
    token = pool._agent_tokens.issue(first, first_task, runner=Runner())
    client = TestClient(create_app(pool, "secret", manage_pool=False), base_url="http://localhost")
    state = client.get("/api/state", headers={"Authorization": f"Bearer {token}"}).json()
    assert state["working_by_project"] == {first: False}
