import asyncio
import os
import threading
import time

from starlette.testclient import TestClient

from hihive import sound
from hihive.server import create_app
from test_project_sound import make_pool


def test_generated_sound_honors_volume():
    import io
    import struct
    import wave
    def peak(volume):
        with wave.open(io.BytesIO(sound._tone(volume))) as audio:
            raw = audio.readframes(audio.getnframes())
        return max(abs(value[0]) for value in struct.iter_unpack("<h", raw))
    assert 0 < peak(10) < peak(60) < peak(100)


def test_queued_sound_is_dropped_when_last_tab_disconnects(monkeypatch):
    presence = sound.BrowserPresence()
    connection = presence.connect()
    results = []
    player = sound.SoundPlayer(results.append, presence.present, lambda: 60)
    launches = []
    monkeypatch.setattr(sound, "_players", lambda: [("paplay", "/fake/player")])
    monkeypatch.setattr(sound.subprocess, "Popen", lambda *a, **k: launches.append(a))
    player._play_lock.acquire()
    try:
        assert player.submit(lambda: True)
        deadline = time.monotonic() + 2
        while not player._queue.empty() and time.monotonic() < deadline:
            time.sleep(0.01)
        presence.disconnect(connection)
    finally:
        player._play_lock.release()
    deadline = time.monotonic() + 2
    while player._queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.01)
    player.close()
    assert launches == []
    assert results == []


def test_sound_queue_is_bounded_and_playback_serialized(monkeypatch):
    monkeypatch.setattr(sound, "MAX_PENDING_SOUNDS", 1)
    presence = sound.BrowserPresence()
    presence.connect()
    entered, release = threading.Event(), threading.Event()
    playing, max_playing, calls = [0], [0], []
    def play(volume, present):
        assert present()
        playing[0] += 1
        max_playing[0] = max(max_playing[0], playing[0])
        calls.append(volume)
        entered.set()
        assert release.wait(3)
        playing[0] -= 1
        return None
    monkeypatch.setattr(sound.SoundPlayer, "_play", staticmethod(play))
    results = []
    volume = [60]
    player = sound.SoundPlayer(results.append, presence.present, lambda: volume[0])
    assert player.submit(lambda: True) and entered.wait(2)
    volume[0] = 80
    assert player.submit(lambda: True)
    assert not player.submit(lambda: True)
    assert results == [sound.BUSY]
    release.set()
    deadline = time.monotonic() + 3
    while player._queue.unfinished_tasks and time.monotonic() < deadline:
        time.sleep(0.01)
    player.close()
    assert calls == [60, 80]
    assert max_playing == [1]


def test_test_playback_does_not_overlap_automatic_sound(monkeypatch):
    presence = sound.BrowserPresence()
    presence.connect()
    player = sound.SoundPlayer(lambda result: None, presence.present, lambda: 60)
    player._play_lock.acquire()
    try:
        assert player.test(60) == sound.BUSY
    finally:
        player._play_lock.release()


def test_player_selection_for_supported_and_headless_platforms(monkeypatch):
    monkeypatch.setattr(sound, "_trusted_player", lambda path: path)
    monkeypatch.setattr(sound.sys, "platform", "darwin")
    assert [name for name, _ in sound._players()] == ["afplay"]
    monkeypatch.setattr(sound.sys, "platform", "linux")
    assert [name for name, _ in sound._players()] == ["pw-play", "paplay", "aplay"]
    monkeypatch.setattr(sound, "_trusted_player", lambda path: None)
    assert sound.SoundPlayer._play(60, lambda: True) == ('no_player', 'no audio player found; install pw-play, paplay or aplay')
    monkeypatch.setattr(sound.sys, 'platform', 'darwin')
    assert sound.SoundPlayer._play(60, lambda: True) == ('no_player', 'no audio player found')
    monkeypatch.setattr(sound.sys, 'platform', 'win32')
    assert sound.unavailable() == ('no_player', 'no audio player found')


def test_player_path_requires_safe_root_owned_binary_and_ancestors(monkeypatch):
    import stat
    from types import SimpleNamespace
    info = {
        "/usr/bin/paplay": (0, stat.S_IFLNK | 0o777),
        "/usr/bin/pacat": (0, stat.S_IFREG | 0o755),
        "/usr/bin": (0, stat.S_IFDIR | 0o755),
        "/usr": (0, stat.S_IFDIR | 0o755),
        "/": (0, stat.S_IFDIR | 0o755),
    }
    monkeypatch.setattr(sound.os.path, "realpath", lambda path: "/usr/bin/pacat")
    monkeypatch.setattr(sound.os, "lstat", lambda path: SimpleNamespace(st_uid=info[path][0], st_mode=info[path][1]))
    assert sound._trusted_player("/usr/bin/paplay") == "/usr/bin/pacat"
    info["/usr/bin"] = (0, stat.S_IFDIR | 0o775)
    assert sound._trusted_player("/usr/bin/paplay") is None
    info["/usr/bin"] = (0, stat.S_IFDIR | 0o755)
    info["/usr/bin/pacat"] = (123, stat.S_IFREG | 0o755)
    assert sound._trusted_player("/usr/bin/paplay") is None
    info["/usr/bin/pacat"] = (0, stat.S_IFREG | 0o777)
    assert sound._trusted_player("/usr/bin/paplay") is None


def test_presence_is_rechecked_immediately_before_player_launch(monkeypatch):
    checks = iter((True, False))
    launches = []
    monkeypatch.setattr(sound, "_players", lambda: [("paplay", "/fake/player")])
    monkeypatch.setattr(sound.subprocess, "Popen", lambda *a, **k: launches.append(a))
    assert sound.SoundPlayer._play(60, lambda: next(checks)) is sound.SUPPRESSED
    assert launches == []


def test_player_is_shell_free_and_reports_failure(monkeypatch):
    calls = []
    class Process:
        pid = 123
        def __init__(self, argv, **kwargs):
            calls.append((argv, kwargs))
        def wait(self, timeout):
            return 1
    monkeypatch.setattr(sound, "_players", lambda: [("paplay", "/usr/bin/paplay")])
    monkeypatch.setattr(sound.subprocess, "Popen", Process)
    monkeypatch.setattr(sound.os, "killpg", lambda *_args: None)
    monkeypatch.setenv("HIVE_TOKEN", "secret")
    monkeypatch.setenv("PI_SESSION_ID", "private")
    monkeypatch.setenv("UNRELATED_SECRET", "secret")
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/test")
    assert sound.SoundPlayer._play(60, lambda: True) == sound.FAILED
    assert calls[0][0][0] == "/usr/bin/paplay"
    assert calls[0][1].get("shell") is None
    assert calls[0][1]["start_new_session"] is True
    assert calls[0][1]["env"]["XDG_RUNTIME_DIR"] == "/run/user/test"
    assert not {"HIVE_TOKEN", "PI_SESSION_ID", "UNRELATED_SECRET"} & calls[0][1]["env"].keys()
    assert not os.path.exists(calls[0][0][-1])


def test_timed_out_player_process_group_is_killed(monkeypatch):
    signals = []
    class Process:
        pid = 123
        calls = 0
        def __init__(self, *args, **kwargs):
            pass
        def wait(self, timeout):
            self.calls += 1
            if self.calls == 1:
                raise sound.subprocess.TimeoutExpired("player", timeout)
            return -9
    monkeypatch.setattr(sound, "_players", lambda: [("paplay", "/fake/player")])
    monkeypatch.setattr(sound.subprocess, "Popen", Process)
    monkeypatch.setattr(sound.os, "killpg", lambda pid, sig: signals.append((pid, sig)))
    assert sound.SoundPlayer._play(60, lambda: True) == sound.FAILED
    assert signals == [(123, sound.signal.SIGKILL)]


def test_player_group_cleanup_stops_child_after_success(tmp_path, monkeypatch):
    import sys
    marker = tmp_path / "survived"
    child = "import time,pathlib; time.sleep(0.7); pathlib.Path(" + repr(str(marker)) + ").write_text('alive')"
    parent = "import subprocess,sys; subprocess.Popen([sys.executable,'-c'," + repr(child) + "])"
    real_popen = sound.subprocess.Popen
    def spawn(_argv, **kwargs):
        return real_popen([sys.executable, "-c", parent], **kwargs)
    monkeypatch.setattr(sound, "_players", lambda: [("paplay", "/fake/player")])
    monkeypatch.setattr(sound.subprocess, "Popen", spawn)
    assert sound.SoundPlayer._play(60, lambda: True) is None
    time.sleep(1)
    assert not marker.exists()


def test_presence_bound_and_reconnect_overlap(monkeypatch):
    monkeypatch.setattr(sound, "MAX_BROWSER_CONNECTIONS", 2)
    presence = sound.BrowserPresence()
    one, two = presence.connect(), presence.connect()
    assert one is not None and two is not None
    assert presence.connect() is None
    presence.disconnect(one)
    assert presence.present()
    three = presence.connect()
    assert three is not None
    presence.disconnect(two)
    assert presence.present()
    presence.disconnect(three)
    assert not presence.present()


def test_presence_and_test_routes_reject_bearer_and_agent_tokens(test_dir):
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    runner = type("Runner", (), {"state": "idle"})()
    agent = pool._agent_tokens.issue(project, "task", runner)
    client = TestClient(create_app(pool, "secret", manage_pool=False), base_url="http://localhost")
    assert client.get("/api/sound/presence").status_code == 401
    for token in ("secret", agent):
        headers = {"Authorization": f"Bearer {token}", "Origin": "http://localhost"}
        assert client.get("/api/sound/presence", headers=headers).status_code == 403
        assert client.post("/api/sound/test", json={"volume": 60}, headers=headers).status_code == 403
    headers = {"Origin": "http://localhost"}
    client.cookies.set("hive_token", "secret")
    assert client.get("/api/sound/presence", headers={"Authorization": "Bearer secret", "Origin": "http://localhost"}).status_code == 403
    assert client.get("/api/sound/presence", headers={"Origin": "http://elsewhere"}).status_code == 403
    response = client.post("/api/sound/test", json={"volume": 60}, headers=headers)
    assert response.json()["reason"] == "not_present"
    assert not pool.browser_presence.present()


def test_volume_and_test_apis_are_scoped_and_do_not_save_test_volume(test_dir, monkeypatch):
    pool = make_pool(test_dir)
    project = next(iter(pool._projects))
    runner = type("Runner", (), {"state": "idle"})()
    agent = pool._agent_tokens.issue(project, "task", runner)
    client = TestClient(create_app(pool, "secret", manage_pool=False), base_url="http://localhost")
    agent_headers = {"Authorization": f"Bearer {agent}", "Origin": "http://localhost"}
    assert client.put("/api/sound/volume", json={"volume": 80}, headers=agent_headers).status_code == 403
    assert "server_sound" not in client.get("/api/state", headers=agent_headers).json()
    user_headers = {"Authorization": "Bearer secret", "Origin": "http://localhost"}
    assert client.put("/api/sound/volume", json={"volume": 11}, headers=user_headers).status_code == 400
    assert client.put("/api/sound/volume", json={"volume": 80}, headers=user_headers).json() == {"volume": 80}
    assert make_pool(test_dir).sound_volume() == 80
    client.cookies.set("hive_token", "secret")
    pool.browser_presence.connect()
    monkeypatch.setattr(pool._sound_player, "test", lambda value: None)
    response = client.post("/api/sound/test", json={"volume": 30}, headers={"Origin": "http://localhost"})
    assert response.json()["ok"] and pool.sound_volume() == 80


def test_presence_cleans_up_if_client_disconnects_before_stream_starts(test_dir):
    pool = make_pool(test_dir)
    app = create_app(pool, "secret", manage_pool=False)
    async def exercise():
        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"}, "http_version": "1.1",
                 "method": "GET", "scheme": "http", "path": "/api/sound/presence",
                 "raw_path": b"/api/sound/presence", "query_string": b"", "root_path": "",
                 "client": ("127.0.0.1", 1234), "server": ("localhost", 80),
                 "headers": [(b"host", b"localhost"), (b"referer", b"http://localhost/"),
                             (b"cookie", b"hive_token=secret")]}
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        async def send(message):
            raise OSError("client disconnected")
        try:
            await app(scope, receive, send)
        except Exception:
            pass
        assert not pool.browser_presence.present()
    asyncio.run(exercise())


def test_presence_stream_tracks_two_full_user_connections(test_dir):
    pool = make_pool(test_dir)
    app = create_app(pool, "secret", manage_pool=False)
    async def exercise():
        async def open_stream():
            incoming, outgoing = asyncio.Queue(), asyncio.Queue()
            await incoming.put({"type": "http.request", "body": b"", "more_body": False})
            scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
                     "scheme": "http", "path": "/api/sound/presence", "raw_path": b"/api/sound/presence",
                     "query_string": b"", "root_path": "", "client": ("127.0.0.1", 1234),
                     "server": ("localhost", 80), "headers": [(b"host", b"localhost"),
                     (b"referer", b"http://localhost/"), (b"cookie", b"hive_token=secret")]}
            task = asyncio.create_task(app(scope, incoming.get, outgoing.put))
            start = await asyncio.wait_for(outgoing.get(), 2)
            body = await asyncio.wait_for(outgoing.get(), 2)
            assert start["status"] == 200 and b"event: connected" in body["body"]
            return incoming, task
        first, task1 = await open_stream()
        second, task2 = await open_stream()
        assert pool.browser_presence.present()
        await first.put({"type": "http.disconnect"})
        await asyncio.wait_for(task1, 2)
        assert pool.browser_presence.present()
        await second.put({"type": "http.disconnect"})
        await asyncio.wait_for(task2, 2)
        assert not pool.browser_presence.present()
    asyncio.run(exercise())
