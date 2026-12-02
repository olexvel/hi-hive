# Setup details

## Install

Use the [one-line installer](install.md), or install manually with uv:

```bash
uv tool install --python 3.14 git+https://github.com/olexvel/hi-hive
hihive setup-harnesses --fresh
```

This installs the `hihive` command and `hih`, the same command with a shorter name.
Use Claude Code 2.1.283 or newer, or Pi 0.87.1 or newer.
The setup command detects only supported commands already installed in the login-shell environment and does not check authentication.
A configuration with no harnesses is valid, so hi-hive can start before Claude Code or Pi is installed, but it cannot run tasks yet.
Rerun the installer after installing Claude Code or Pi, or add a harness manually in Settings.

## Imported sessions

Hive can import a local Pi or Claude Code session that belongs to the project working directory.
Import requires a Pi or Claude Code harness and the full session ID.
Shell wrappers are allowed, but Hive must be able to find and read the session files.
For Pi, set the harness's Sessions Directory to the sessions root if the wrapper uses a different location.
The session's recorded working directory must match the project working directory.
Hive may leave the initial prompt or answer empty when it cannot identify them safely.
Follow-ups continue the original harness session, so do not use the same session in another process at the same time.
Hive checks file ownership and permissions, but does not verify access control lists or protect against another process running as the same user.
When Hive can safely identify the harness executable, a change to that executable requires you to delete the Hive task and import the session again before continuing.
Retry is unavailable for imported sessions.
Deleting an imported task from Hive never deletes or changes the original harness session file.

## Background service

```bash
hihive service install              # port 4567
hihive service install --port 8080  # another port
hihive service status
hihive service restart
hihive service uninstall
```

On macOS, these commands manage a launchd user service.
Logs are in `~/.hihive/logs/`.

On Linux systems with systemd, these commands manage a user service.
This setup has been tested on Ubuntu 24.04.
Other modern Linux distributions may also work, but have not been tested yet.
The unit is installed under `~/.config/systemd/user/`, starts with the user session, restarts after failure, and keeps the server and all child processes in one control group.
Read its logs with `journalctl --user -u com.hihive.service -f`.
Users who need the service before login can configure systemd user lingering separately with their system administrator.

Both service backends run the installed `hihive` executable directly and load the login shell environment once at startup, so agents and output actions can find the same commands as in a terminal.
Restart the service after changing shell setup.
The Settings restart button appears only when the server reports that launchd or systemd supervises it.

## Foreground server

Run the server in a terminal instead of as a service:

```bash
hihive serve              # http://localhost:4567
hihive serve --port 8080  # or PORT=8080 hihive serve
```

The server records its port in `~/.hihive/server.lock`, so the CLI finds it on any port.
Only one server can use a data folder at a time; a second one exits with a message.
The Settings restart button is hidden in foreground mode because no service manager would bring the process back.

## Opening from Linux or SSH

`hihive open` uses the desktop browser when one is available.
In a headless or SSH session it prints a loopback-only SSH tunnel example and the login URL.
That URL grants full hi-hive access.
Keep it private and do not paste it into logs, issues, or chat messages.
The server still binds only to `127.0.0.1`; Linux support does not expose hi-hive publicly.

## Sleep prevention

On macOS, sleep prevention uses `caffeinate`.
On Linux, sleep prevention uses `systemd-inhibit` and requires an active `systemd-logind` session.
The existing five-minute grace period applies on both platforms.

## Logging in

Every API request needs the secret hi-hive keeps in `~/.hihive/token`.
The `hihive` CLI sends it automatically.
Agents started by hi-hive get a separate token limited to their task's project instead; see [Projects](features.md#a-project-for-sandboxed-agents).
`hihive open` logs in the default browser using a link that contains the full secret.
Keep that link private.
To log in another browser, open Settings > All projects in a browser already logged in and choose **Copy one-time login link**.
Paste the link into your other browser within five minutes.
Anyone with the link can get full access to hi-hive until it is used or expires.
Only the newest link works, and restarting the server invalidates unused links.
See [adr/0002-local-authentication.md](adr/0002-local-authentication.md) for why.

## Data location

hi-hive keeps its settings in `~/.hihive/config.json` and its tasks in `~/.hihive/data/`.
Set `HIVE_HOME` to use another folder.
On first start, hi-hive creates `config.json` from the defaults, and a first project named "My project" that uses the `work_dir` from `config.json` as its working directory.
Configure harnesses, projects, and templates in the settings panel (gear icon).

## Development

```bash
git clone https://github.com/olexvel/hi-hive.git
cd hi-hive
uv tool install --editable .   # the hihive command runs your checkout
./tests/run                     # Python and UI tests
```

Server sound presence follows authenticated browser streaming connections.
An abrupt network loss may take a short time to appear as a disconnected stream.
The server uses `afplay` on macOS, or `pw-play`, `paplay`, then `aplay` on Linux.
On Linux, Hive detects players only in trusted system paths such as `/usr/bin`, not custom `PATH` installations.
A launchd or systemd user service needs access to a working audio session and output device.
Playback passes only `HOME`, `XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME`, `PULSE_SERVER`, `PULSE_COOKIE`, `PIPEWIRE_REMOTE`, `DBUS_SESSION_BUS_ADDRESS`, `DISPLAY`, `WAYLAND_DISPLAY`, and `ALSA_CONFIG_PATH` from the service environment.
A headless host or a host without a supported player may not be able to play sounds.
