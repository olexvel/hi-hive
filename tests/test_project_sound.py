import json
import os
from concurrent.futures import ThreadPoolExecutor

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


def advance_quiet(pool, clock):
    with pool._lock:
        pool._tick_project_sounds()
        clock[0] += 2.1
        pool._tick_project_sounds()


def test_project_sound_cycles_are_stable_and_server_owned(test_dir, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    assert pool.set_project_sound(project, True) == {"enabled": True, "event_id": 0, "claimable": False}
    advance_quiet(pool, clock)
    assert pool.state()["project_sounds"][project]["event_id"] == 0
    task = pool.add_task("work", project_id=project)
    with pool._lock:
        pool._tasks[task]["status"] = "completed"
        pool._bump_version()
        pool._tick_project_sounds()
        clock[0] += 1.9
        pool._tick_project_sounds()
    assert not pool.state()["project_sounds"][project]["claimable"]
    with pool._lock:
        clock[0] += 0.2
        pool._tick_project_sounds()
    assert pool.state()["project_sounds"][project] == {"enabled": True, "event_id": 1, "claimable": False}
    with ThreadPoolExecutor(max_workers=8) as workers:
        claims = list(workers.map(lambda _: pool.claim_project_sound(project, 1), range(20)))
    assert not any(claims)
    second = pool.add_task("more", project_id=project)
    with pool._lock:
        pool._tasks[second]["status"] = "failed"
        pool._bump_version()
    advance_quiet(pool, clock)
    assert pool.state()["project_sounds"][project]["event_id"] == 2


def test_sound_ignores_other_projects_and_survives_restart_without_replay(test_dir, monkeypatch):
    clock = [50.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    first = next(iter(pool._projects))
    second = pool.create_project("Other", test_dir)
    pool.set_project_sound(first, True)
    a = pool.add_task("first", project_id=first)
    pool.add_task("second", project_id=second)
    with pool._lock:
        pool._tasks[a]["status"] = "completed"
        pool._bump_version()
    advance_quiet(pool, clock)
    assert pool.state()["project_sounds"][first]["event_id"] == 1
    restored = make_pool(test_dir)
    sound = restored.state()["project_sounds"][first]
    assert sound == {"enabled": True, "event_id": 1, "claimable": False}
    advance_quiet(restored, clock)
    assert restored.state()["project_sounds"][first]["event_id"] == 1


def test_restored_queue_is_busy_without_a_restart_event(test_dir, monkeypatch):
    clock = [50.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    pool.set_project_sound(project, True)
    task = pool.add_task("queued", project_id=project)
    pool._save_state(strict=True)
    restored = make_pool(test_dir)
    advance_quiet(restored, clock)
    assert restored.state()["project_sounds"][project]["event_id"] == 0
    assert restored.cancel_task(task)
    advance_quiet(restored, clock)
    assert restored.state()["project_sounds"][project]["event_id"] == 1


def test_new_work_resets_grace_and_clears_old_claim(test_dir, monkeypatch):
    clock = [5.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    pool.set_project_sound(project, True)
    task = pool.add_task("work", project_id=project)
    with pool._lock:
        pool._tasks[task]["status"] = "completed"
        pool._bump_version()
        pool._tick_project_sounds()
        clock[0] += 1
    other = pool.add_task("new", project_id=project)
    with pool._lock:
        pool._tasks[other]["status"] = "completed"
        pool._bump_version()
        pool._tick_project_sounds()
        clock[0] += 1.5
        pool._tick_project_sounds()
        assert pool._sound_state(project)["event_id"] == 0
        clock[0] += 0.6
        pool._tick_project_sounds()
    assert pool._sound_state(project)["event_id"] == 1
    pool.add_task("again", project_id=project)
    assert not pool.claim_project_sound(project, 1)


@pytest.mark.parametrize("kind", ["queued", "running", "reviewing", "pending_input", "pending_review", "runner_starting", "runner_active", "background", "stopping"])
def test_project_sound_waits_for_known_work_and_cleanup(test_dir, monkeypatch, kind):
    clock = [10.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    task_id = pool.add_task("work", project_id=project)
    task = pool._tasks[task_id]
    pool.set_project_sound(project, True)
    task["status"] = kind if kind in ("queued", "running", "reviewing") else "completed"
    if kind == "pending_input":
        task["messages"][0]["settled"] = False
    if kind == "pending_review":
        task["pending_review"] = "review"
    if kind in ("runner_starting", "runner_active", "background", "stopping"):
        state = {"runner_starting": "starting", "runner_active": "active", "background": "idle", "stopping": "closing"}[kind]
        runner = type("Runner", (), {"state": state, "project_work_snapshot": lambda self: {
            "state": self.state, "pending": kind == "background"}})()
        task["runner"] = runner
    advance_quiet(pool, clock)
    assert pool._sound_state(project)["event_id"] == 0
    task["status"] = "completed"
    task["messages"][0].pop("settled", None)
    task.pop("pending_review", None)
    task.pop("runner", None)
    advance_quiet(pool, clock)
    assert pool._sound_state(project)["event_id"] == 1


def test_idle_runner_cleanup_does_not_create_a_new_busy_cycle(test_dir, monkeypatch):
    clock = [1.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    task_id = pool.add_task("work", project_id=project)
    task = pool._tasks[task_id]
    task["status"] = "completed"
    pool.set_project_sound(project, True)
    runner = type("Runner", (), {"state": "closing", "project_work_snapshot": lambda self: {"state": self.state, "pending": False}})()
    task["runner"] = runner
    with pool._lock:
        pool._bump_version()
    advance_quiet(pool, clock)
    task.pop("runner")
    advance_quiet(pool, clock)
    assert pool.state()["project_sounds"][project]["event_id"] == 0


def test_brief_runner_work_event_is_not_lost_between_polls(test_dir, monkeypatch):
    clock = [30.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    task_id = pool.add_task("work", project_id=project)
    task = pool._tasks[task_id]
    task["status"] = "completed"
    pool.set_project_sound(project, True)
    with pool._lock:
        pool._apply_runner_event(task, None, "project_work", True)
        pool._apply_runner_event(task, None, "project_work", False)
    advance_quiet(pool, clock)
    assert pool._sound_state(project)["event_id"] == 1


def test_disable_and_restart_never_replay_an_unclaimed_event(test_dir, monkeypatch):
    clock = [40.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    pool.set_project_sound(project, True)
    task = pool.add_task("work", project_id=project)
    with pool._lock:
        pool._tasks[task]["status"] = "completed"
        pool._bump_version()
    advance_quiet(pool, clock)
    assert not pool._sound_state(project)["claimable"]
    pool.set_project_sound(project, False)
    assert not pool.claim_project_sound(project, 1)
    pool.set_project_sound(project, True)
    assert not pool.claim_project_sound(project, 1)
    restored = make_pool(test_dir)
    assert restored.state()["project_sounds"][project] == {"enabled": True, "event_id": 1, "claimable": False}


def test_claude_background_handoff_is_known_work():
    protocol = ClaudeStreamProtocol()
    protocol._background_tasks = ["task"]
    class Runner:
        def touch_activity(self):
            pass
    protocol.background_tasks_changed(Runner(), {"tasks": []})
    assert protocol.background_activity() == {"task_count": 0, "preparing_reply": False}
    assert protocol.project_work_pending()
    protocol._background_reply_pending = False
    assert not protocol.project_work_pending()


def test_sound_toggle_storage_failure_rolls_back_and_retries(test_dir, monkeypatch):
    from hihive import HiveError, pool as pool_module
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    write = pool_module._write_json_atomic
    def fail(*_args):
        raise OSError("storage unavailable")
    monkeypatch.setattr(pool_module, "_write_json_atomic", fail)
    with pytest.raises(HiveError, match="Cannot persist"):
        pool.set_project_sound(project, True)
    assert pool.state()["project_sounds"][project] == {"enabled": False, "event_id": 0, "claimable": False}
    monkeypatch.setattr(pool_module, "_write_json_atomic", write)
    assert pool.set_project_sound(project, True) == {"enabled": True, "event_id": 0, "claimable": False}
    assert make_pool(test_dir).state()["project_sounds"][project]["enabled"]


def test_quiet_event_storage_failure_never_claims_and_retries(test_dir, monkeypatch):
    from hihive import pool as pool_module
    clock = [100.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    pool.set_project_sound(project, True)
    task = pool.add_task("work", project_id=project)
    with pool._lock:
        pool._tasks[task]["status"] = "completed"
        pool._bump_version()
        pool._tick_project_sounds()
        clock[0] += 2.1
        write = pool_module._write_json_atomic
        def fail(*_args):
            raise OSError("storage unavailable")
        monkeypatch.setattr(pool_module, "_write_json_atomic", fail)
        pool._tick_project_sounds()
    assert pool.state()["project_sounds"][project] == {"enabled": True, "event_id": 0, "claimable": False}
    assert not pool.claim_project_sound(project, 1)
    monkeypatch.setattr(pool_module, "_write_json_atomic", write)
    with pool._lock:
        pool._tick_project_sounds()
    assert pool.state()["project_sounds"][project] == {"enabled": True, "event_id": 1, "claimable": False}
    assert not pool.claim_project_sound(project, 1)
    assert make_pool(test_dir).state()["project_sounds"][project] == {"enabled": True, "event_id": 1, "claimable": False}


def test_server_sound_requires_a_browser_and_consumes_suppressed_events(test_dir, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    calls = []
    monkeypatch.setattr(pool._sound_player, "submit", lambda valid: calls.append(pool.sound_volume()) if valid() else None)
    pool.set_project_sound(project, True)
    def cycle():
        task = pool.add_task("work", project_id=project)
        with pool._lock:
            pool._tasks[task]["status"] = "completed"
            pool._bump_version()
        advance_quiet(pool, clock)
    cycle()
    assert calls == []
    assert pool._sound_state(project)["event_id"] == 1
    one = pool.browser_presence.connect()
    two = pool.browser_presence.connect()
    cycle()
    assert calls == [60]
    pool.browser_presence.disconnect(one)
    assert pool.browser_presence.present()
    pool.set_sound_volume(80)
    cycle()
    assert calls == [60, 80]
    pool.browser_presence.disconnect(two)
    cycle()
    assert calls == [60, 80]
    assert pool._sound_state(project)["event_id"] == 4
    restored = make_pool(test_dir)
    assert restored.sound_volume() == 80
    assert restored._sound_state(project)["event_id"] == 4
    restored.browser_presence.connect()
    advance_quiet(restored, clock)
    assert restored._sound_state(project)["event_id"] == 4


def test_failed_playback_is_not_retried_by_polling_or_restart(test_dir, monkeypatch):
    from hihive import sound
    clock = [30.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    pool.browser_presence.connect()
    attempts = []
    def fail(valid):
        assert valid()
        attempts.append(True)
        pool._record_sound_result(sound.FAILED)
    monkeypatch.setattr(pool._sound_player, "submit", fail)
    pool.set_project_sound(project, True)
    task = pool.add_task("work", project_id=project)
    with pool._lock:
        pool._tasks[task]["status"] = "completed"
        pool._bump_version()
    advance_quiet(pool, clock)
    assert attempts == [True]
    assert pool.state()["server_sound"]["reason"] == "play_failed"
    for _ in range(5):
        advance_quiet(pool, clock)
    assert attempts == [True]
    restored = make_pool(test_dir)
    restored.browser_presence.connect()
    advance_quiet(restored, clock)
    assert restored._sound_state(project)["event_id"] == 1
    assert not restored._sound_state(project)["claimable"]


def test_queued_event_is_invalid_after_bell_disabled_or_work_resumes(test_dir, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr("hihive.pool.time.monotonic", lambda: clock[0])
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    pool.browser_presence.connect()
    predicates = []
    monkeypatch.setattr(pool._sound_player, "submit", lambda valid: predicates.append(valid))
    pool.set_project_sound(project, True)
    task = pool.add_task("work", project_id=project)
    with pool._lock:
        pool._tasks[task]["status"] = "completed"
        pool._bump_version()
    advance_quiet(pool, clock)
    assert len(predicates) == 1 and predicates[0]()
    pool.set_project_sound(project, False)
    assert not predicates[0]()
    pool.set_project_sound(project, True)
    another = pool.add_task("work again", project_id=project)
    with pool._lock:
        pool._tasks[another]["status"] = "completed"
        pool._bump_version()
    advance_quiet(pool, clock)
    assert len(predicates) == 2 and predicates[1]()
    pool.add_task("new work", project_id=project)
    assert not predicates[1]()


def test_global_volume_save_failure_rolls_back(test_dir, monkeypatch):
    from hihive import HiveError, pool as pool_module
    pool = make_pool(test_dir)
    write = pool_module._write_json_atomic
    def fail(*_args):
        raise OSError("storage unavailable")
    monkeypatch.setattr(pool_module, "_write_json_atomic", fail)
    with pytest.raises(HiveError, match="Volume was not saved"):
        pool.set_sound_volume(80)
    assert pool.sound_volume() == 60
    monkeypatch.setattr(pool_module, "_write_json_atomic", write)
    assert pool.set_sound_volume(80) == 80
    assert make_pool(test_dir).sound_volume() == 80


def test_server_sound_volume_and_test_result_are_global(test_dir, monkeypatch):
    from hihive import HiveError, sound
    pool = make_pool(test_dir)
    for value in (0, 5, 11, 101, True, "60"):
        with pytest.raises(HiveError):
            pool.set_sound_volume(value)
    assert pool.test_server_sound(60)["reason"] == "not_present"
    pool.browser_presence.connect()
    monkeypatch.setattr(pool._sound_player, "available", lambda: True)
    monkeypatch.setattr(pool._sound_player, "test", lambda volume: sound.FAILED)
    result = pool.test_server_sound(70)
    assert result == {"ok": False, "reason": "play_failed", "message": sound.FAILED[1]}
    assert pool.state()["server_sound"] == {"volume": 60, "available": False,
                                             "reason": "play_failed", "message": sound.FAILED[1]}
    assert pool.sound_volume() == 60  # Testing does not save.
    monkeypatch.setattr(pool._sound_player, "test", lambda volume: None)
    assert pool.test_server_sound(70)["ok"]
    assert pool.state()["server_sound"]["available"]
    assert pool.state()["server_sound"]["reason"] is None


def test_sound_routes_are_full_user_only(test_dir):
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    runner = type("Runner", (), {"state": "idle"})()
    agent = pool._agent_tokens.issue(project, "task", runner)
    client = TestClient(create_app(pool, "secret", manage_pool=False), base_url="http://localhost")
    headers = {"Authorization": f"Bearer {agent}", "Origin": "http://localhost"}
    assert client.put(f"/api/projects/{project}/sound", json={"enabled": True}, headers=headers).status_code == 403
    assert client.post(f"/api/projects/{project}/sound/claim", json={"event_id": 1}, headers=headers).status_code == 403
    headers["Authorization"] = "Bearer secret"
    assert client.put(f"/api/projects/{project}/sound", json={"enabled": True}, headers=headers).status_code == 200
    assert client.post(f"/api/projects/{project}/sound/claim", json={"event_id": 1}, headers=headers).json() == {"claimed": False}
