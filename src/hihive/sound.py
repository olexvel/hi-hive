"""Bounded, shell-free playback on the machine running Hive."""

import io
import math
import os
import queue
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave


PLAYER_TIMEOUT = 2.5
MAX_PENDING_SOUNDS = 64
MAX_BROWSER_CONNECTIONS = 128
FAILED = ("play_failed", "the audio player could not use an output device")
BUSY = ("busy", "the sound player is busy")
NO_BROWSER = ("not_present", "this browser is not connected")
SUPPRESSED = object()


def unavailable():
    message = "no audio player found"
    if sys.platform.startswith("linux"):
        message += "; install pw-play, paplay or aplay"
    return ("no_player", message)


class BrowserPresence:
    def __init__(self):
        self._lock = threading.Lock()
        self._connections = set()
        self._shutting_down = threading.Event()

    def connect(self):
        connection = object()
        with self._lock:
            if self._shutting_down.is_set() or len(self._connections) >= MAX_BROWSER_CONNECTIONS:
                return None
            self._connections.add(connection)
        return connection

    def disconnect(self, connection):
        with self._lock:
            self._connections.discard(connection)

    def present(self):
        with self._lock:
            return bool(self._connections)

    def shutdown(self):
        self._shutting_down.set()
        with self._lock:
            self._connections.clear()

    def shutting_down(self):
        return self._shutting_down.is_set()


def _tone(volume):
    rate = 22050
    samples = int(rate * 0.22)
    amplitude = int(12000 * volume / 100)
    frames = bytearray()
    for i in range(samples):
        envelope = min(1.0, i / (rate * 0.015), (samples - i) / (rate * 0.06))
        frames.extend(struct.pack("<h", int(amplitude * envelope * math.sin(2 * math.pi * 660 * i / rate))))
    output = io.BytesIO()
    with wave.open(output, "wb") as sound:
        sound.setnchannels(1)
        sound.setsampwidth(2)
        sound.setframerate(rate)
        sound.writeframes(frames)
    return output.getvalue()


def _trusted_player(path):
    """Use only root-owned, non-writable system binaries and ancestors."""
    try:
        original = os.lstat(path)
        if original.st_uid != 0 or not (stat.S_ISREG(original.st_mode) or stat.S_ISLNK(original.st_mode)):
            return None
        resolved = os.path.realpath(path)
        if not resolved.startswith("/usr/"):
            return None
        info = os.lstat(resolved)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or not info.st_mode & 0o111:
            return None
        for original_dir in (os.path.dirname(path), os.path.dirname(resolved)):
            directory = original_dir
            while True:
                info = os.lstat(directory)
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                    return None
                if directory == "/":
                    break
                directory = os.path.dirname(directory)
        return resolved
    except OSError:
        return None


def _players():
    if sys.platform == "darwin":
        names = ("afplay",)
    elif sys.platform.startswith("linux"):
        names = ("pw-play", "paplay", "aplay")
    else:
        return []
    return [(name, path) for name in names if (path := _trusted_player(f"/usr/bin/{name}"))]


def _player_env():
    # Desktop audio clients need the user session and server addresses, not
    # Hive credentials, harness state, virtualenv settings or unrelated secrets.
    names = ("HOME", "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "PULSE_SERVER", "PULSE_COOKIE",
             "PIPEWIRE_REMOTE", "DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY", "ALSA_CONFIG_PATH")
    env = {name: os.environ[name] for name in names if name in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    return env


class SoundPlayer:
    """One worker serializes automatic sounds; test playback never overlaps it."""

    def __init__(self, on_result, browser_present, get_volume):
        self._on_result = on_result
        self._browser_present = browser_present
        self._get_volume = get_volume
        self._queue = queue.Queue(maxsize=MAX_PENDING_SOUNDS)
        self._play_lock = threading.Lock()
        self._worker_lock = threading.Lock()
        self._stopping = threading.Event()
        self._worker = None

    def available(self):
        # Executable availability does not guarantee an audio device or session.
        return bool(_players())

    def submit(self, event_valid):
        if self._stopping.is_set():
            self._on_result(BUSY)
            return False
        try:
            self._queue.put_nowait(event_valid)
        except queue.Full:
            self._on_result(BUSY)
            return False
        with self._worker_lock:
            if self._worker is None:
                self._worker = threading.Thread(target=self._run, name="hive-sound", daemon=True)
                try:
                    self._worker.start()
                except RuntimeError:
                    self._worker = None
                    while True:
                        try:
                            self._queue.get_nowait()
                            self._queue.task_done()
                        except queue.Empty:
                            break
                    self._on_result(FAILED)
                    return False
        return True

    def test(self, volume):
        if self._stopping.is_set() or not self._queue.empty() or not self._play_lock.acquire(blocking=False):
            return BUSY
        try:
            result = self._play(volume, self._browser_present)
            return NO_BROWSER if result is SUPPRESSED else result
        finally:
            self._play_lock.release()

    def close(self):
        self._stopping.set()
        if self._worker:
            self._worker.join(PLAYER_TIMEOUT + 1)

    def _run(self):
        while not self._stopping.is_set():
            try:
                event_valid = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                if self._stopping.is_set():
                    continue
                with self._play_lock:
                    error = self._play(self._get_volume(), lambda: event_valid() and self._browser_present())
                if error is not SUPPRESSED:
                    self._on_result(error)
            finally:
                self._queue.task_done()

    @staticmethod
    def _play(volume, browser_present):
        if not browser_present():
            return SUPPRESSED
        players = _players()
        if not players:
            return unavailable()
        path = None
        try:
            fd, path = tempfile.mkstemp(prefix="hive-sound-", suffix=".wav")
            with os.fdopen(fd, "wb") as file:
                file.write(_tone(volume))
            deadline = time.monotonic() + PLAYER_TIMEOUT
            for name, executable in players:
                if not browser_present():
                    return SUPPRESSED
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                argv = [executable, "-q", path] if name == "aplay" else [executable, path]
                process = None
                try:
                    process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                               stderr=subprocess.DEVNULL, start_new_session=True, env=_player_env())
                    if process.wait(timeout=remaining) == 0:
                        return None
                except (OSError, subprocess.TimeoutExpired):
                    pass
                finally:
                    if process is not None:
                        # A player may exit while its own children remain in its group.
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except OSError:
                            pass
                        try:
                            process.wait(timeout=0.25)
                        except (OSError, subprocess.TimeoutExpired):
                            pass
            return FAILED
        except OSError:
            return FAILED
        finally:
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass
