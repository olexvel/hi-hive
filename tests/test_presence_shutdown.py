import asyncio
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time

import pytest

from hihive.sound import BrowserPresence
from hihive.server import create_app
from starlette.testclient import TestClient
from test_project_sound import make_pool


def test_uvicorn_shutdown_clears_presence_before_draining(monkeypatch):
    import uvicorn
    from hihive.server import HiveUvicornServer
    presence = BrowserPresence()
    presence.connect()
    calls = []
    async def drain(_server, sockets=None):
        calls.append((presence.present(), presence.shutting_down(), sockets))
    monkeypatch.setattr(uvicorn.Server, "shutdown", drain)
    server = HiveUvicornServer(uvicorn.Config(lambda scope: None), presence)
    asyncio.run(server.shutdown())
    assert calls == [(False, True, None)]


def test_presence_shutdown_clears_all_connections_and_rejects_new_ones():
    presence = BrowserPresence()
    first, second = presence.connect(), presence.connect()
    assert first is not None and second is not None and presence.present()
    presence.shutdown()
    assert presence.shutting_down() and not presence.present()
    assert presence.connect() is None
    presence.disconnect(first)
    presence.disconnect(second)
    assert not presence.present()


def test_presence_request_racing_shutdown_ends_with_reconnectable_stream(test_dir):
    pool = make_pool(test_dir)
    pool.browser_presence.shutdown()
    client = TestClient(create_app(pool, "secret", manage_pool=False), base_url="http://localhost")
    client.cookies.set("hive_token", "secret")
    response = client.get("/api/sound/presence", headers={"Referer": "http://localhost/"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == "retry: 1000\n\n"
    assert not pool.browser_presence.present()


@pytest.mark.parametrize("count", [1, 3])
def test_sigterm_closes_live_presence_streams_and_replacement_can_connect(tmp_path, count):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.json").write_text(json.dumps({"work_dir": str(tmp_path), "harnesses": []}))
    (home / "token").write_text("isolated-test-token\n")
    os.chmod(home / "token", 0o600)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = dict(os.environ, HIVE_HOME=str(home))
    for key in ("HIVE_TOKEN", "HIVE_TASK_ID", "HIVE_PROJECT", "HIVE_CONFIG_FILE", "HIVE_STATE_FILE"):
        env.pop(key, None)
    processes = []
    connections = []

    def start_server():
        process = subprocess.Popen([sys.executable, "-m", "hihive.cli", "serve", "--port", str(port)],
                                   env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        processes.append(process)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise AssertionError("isolated server exited during startup")
            try:
                conn = http.client.HTTPConnection("localhost", port, timeout=1)
                conn.request("GET", "/")
                response = conn.getresponse()
                response.read()
                conn.close()
                if response.status == 200:
                    return process
            except OSError:
                pass
            time.sleep(0.05)
        raise AssertionError("isolated server did not start")

    def open_presence():
        conn = http.client.HTTPConnection("localhost", port, timeout=4)
        connections.append(conn)
        conn.request("GET", "/api/sound/presence", headers={
            "Cookie": "hive_token=isolated-test-token", "Referer": f"http://localhost:{port}/"})
        response = conn.getresponse()
        assert response.status == 200
        assert response.readline() == b"event: connected\n"
        assert response.readline() == b"data: {}\n"
        assert response.readline() == b"\n"
        return response

    try:
        process = start_server()
        responses = [open_presence() for _ in range(count)]
        started = time.monotonic()
        process.send_signal(signal.SIGTERM)
        process.wait(timeout=4)
        assert time.monotonic() - started < 4
        for response in responses:
            # All active streams must reach EOF without the client closing them.
            assert response.read().replace(b": heartbeat\n\n", b"") == b""
        for conn in connections:
            conn.close()
        connections.clear()
        replacement = start_server()
        response = open_presence()
        replacement.send_signal(signal.SIGTERM)
        replacement.wait(timeout=4)
        assert response.read().replace(b": heartbeat\n\n", b"") == b""
    finally:
        for conn in connections:
            conn.close()
        for process in processes:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=4)
