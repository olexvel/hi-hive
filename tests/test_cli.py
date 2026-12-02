import json
import os
import subprocess
import sys
import webbrowser

import pytest

from hihive import cli as cli_module
from hihive import paths, service
from hihive.cli import HiHiveCLI, Exit


def run_with_closed_stdout(code):
    process = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    process.stdout.close()  # Close the read end before the child can flush its buffered output.
    stderr = process.stderr.read()
    return process.wait(timeout=10), stderr.decode()


@pytest.mark.parametrize('expression', ["'short output'", "'x' * 200000"])
def test_cli_closed_pipe_is_quiet_for_buffered_and_large_output(expression):
    code = ('from hihive.cli import main, HiHiveCLI\n'
            f'HiHiveCLI.run = lambda self, argv: print({expression})\n'
            'main([])\n')
    status, stderr = run_with_closed_stdout(code)
    assert status == 0
    assert stderr == ''


def test_show_followup_closed_pipe_is_quiet():
    code = ('from hihive.cli import main, HiHiveCLI\n'
            'HiHiveCLI.resolve_task_id = lambda self, value: value\n'
            'HiHiveCLI.get = lambda self, path: {"messages": ['
            '{"role": "user", "kind": "follow_up", "content": "hello"}, '
            '{"role": "assistant", "kind": "follow_up", "content": "answer"}]}\n'
            'main(["show", "task", "--followup", "--no-header"])\n')
    status, stderr = run_with_closed_stdout(code)
    assert status == 0
    assert stderr == ''


def test_cli_closed_pipe_does_not_mask_an_existing_command_failure():
    code = ('from hihive.cli import main, HiHiveCLI, Exit\n'
            'def run(self, argv):\n'
            '    print("buffered output")\n'
            '    raise Exit(3)\n'
            'HiHiveCLI.run = run\n'
            'main([])\n')
    status, stderr = run_with_closed_stdout(code)
    assert status == 3
    assert stderr == ''


def test_cli_preserves_non_pipe_flush_errors():
    code = ('import sys\n'
            'from hihive.cli import main, HiHiveCLI\n'
            'class BadOutput:\n'
            '    def __init__(self): self.failed = False\n'
            '    def flush(self):\n'
            '        if not self.failed:\n'
            '            self.failed = True\n'
            '            raise OSError(5, "output failure")\n'
            'HiHiveCLI.run = lambda self, argv: None\n'
            'sys.stdout = BadOutput()\n'
            'main([])\n')
    result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True, timeout=10)
    assert result.returncode != 0
    assert 'output failure' in result.stderr


def test_pager_early_exit_stays_quiet_and_restores_stdout():
    code = ('import sys\n'
            'from hihive.cli import with_pager\n'
            'original = sys.stdout\n'
            'with_pager(lambda: print("x" * 200000))\n'
            'assert sys.stdout is original\n'
            'print("after pager")\n')
    result = subprocess.run([sys.executable, '-c', code], env={**os.environ, 'PAGER': 'exit 0'},
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0
    assert result.stdout == 'after pager\n'
    assert result.stderr == ''


class FakeCLI(HiHiveCLI):
    def __init__(self, snapshots):
        super().__init__()
        self.snapshots = list(snapshots)
        self.posts = []

    def resolve_task_id(self, prefix):
        return "task-id"

    def get(self, path):
        if not self.snapshots:
            raise AssertionError("No more task snapshots")
        return self.snapshots.pop(0)

    def post(self, path, body=None):
        self.posts.append((path, body))
        return {"message": {"id": "input-id"}}

    def sleep(self, seconds):
        pass


@pytest.mark.parametrize('argv', [
    ['projects', 'extra'], ['status', '--unknown'], ['templates', 'extra'],
    ['harnesses', '--bad'], ['queue', 'extra'], ['open', 'extra'],
    ['start', '-p', 'hello', '--stdin'], ['start', 'template', 'one', 'two'],
    ['start', '-p', 'hello', '--label'], ['start', '-p', 'hello', '-p', 'again'],
    ['start', 'template', '--label', 'no'], ['import', 'id', '--harness', 'Pi', 'extra'],
    ['import', 'id', '--harness', '--label', 'label'], ['results', '--all', '--limit', '3'],
    ['results', '--limit', '3', '--limit', '4'], ['show', 'id', 'extra'],
    ['show', 'id', '--review', '--full'], ['wait', 'id', 'extra'],
    ['label', 'id', 'name', 'extra'], ['followup', 'id', '--stdin'],
    ['followup', 'id', 'message', '--unknown'], ['followup', 'id', 'message', 'extra'],
    ['followup', 'id', '--cancel', '--wait'], ['followup', 'id', '--cancel', 'message'],
    ['cancel', 'id', 'extra'], ['retry', 'id', '--harness'],
    ['fork', 'id', 'prompt', '--label', 'a', '--label', 'b'],
    ['fork', 'id', 'prompt', '--unknown'], ['help', 'extra'],
    ['--project', 'p', 'queue', '--project', 'q'], ['--project', '--bad', 'queue'],
    ['queue', '--project'], ['--version', '--bad'],
])
def test_invalid_cli_arguments_never_make_a_request(argv, monkeypatch, capsys):
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    cli = HiHiveCLI()
    cli.get = lambda *args: pytest.fail('invalid arguments must not make a request')
    cli.post = lambda *args: pytest.fail('invalid arguments must not mutate')
    with pytest.raises(Exit) as failure:
        cli.run(argv)
    assert failure.value.code != 0
    assert capsys.readouterr().err.strip()


@pytest.mark.parametrize('argv', [
    ['serve', '--port'], ['serve', '--shell-env', '--shell-env'], ['serve', 'extra'],
    ['health', '--bad'], ['setup-harnesses', '--fresh', '--offer'],
    ['setup-harnesses', '--fresh', '--plain', '--plain'],
    ['service', 'install', '--port', '9999', 'extra'], ['service', 'status', '--port', '9999'],
    ['service', 'uninstall', '--unknown'], ['service', 'available', 'extra'],
    ['service', 'installed', '--bad'], ['service', 'restart', 'extra'],
])
def test_invalid_server_arguments_do_not_execute_commands(argv, monkeypatch):
    from hihive import cli as cli_module, service
    for name in ('install', 'uninstall', 'status', 'restart', 'available', 'installed'):
        monkeypatch.setattr(service, name, lambda *args: pytest.fail('invalid service command executed'))
    monkeypatch.setattr(cli_module, 'serve', lambda *args: pytest.fail('invalid serve executed'))
    monkeypatch.setattr(cli_module, 'health', lambda *args: pytest.fail('invalid health executed'))
    monkeypatch.setattr(cli_module, 'setup_coding_agents', lambda *args: pytest.fail('invalid setup executed'))
    with pytest.raises(SystemExit) as failure:
        cli_module.main(argv)
    assert failure.value.code != 0


def test_followup_separator_preserves_literal_option_and_quoted_message(monkeypatch):
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    cli = FakeCLI([{'status':'completed', 'messages':[]}])
    cli.run(['followup', 'task-id', '--', '--stdin'])
    assert cli.posts[-1][1] == {'message':'--stdin'}
    cli.snapshots = [{'status':'completed', 'messages':[]}]
    cli.run(['followup', 'task-id', 'quoted words'])
    assert cli.posts[-1][1] == {'message':'quoted words'}


@pytest.mark.parametrize('command', [
    'projects', 'status', 'templates', 'harnesses', 'start', 'import', 'queue', 'results',
    'show', 'wait', 'label', 'followup', 'cancel', 'retry', 'fork', 'open', 'help',
    'serve', 'health', 'setup-harnesses', 'service',
])
def test_command_help_forms_and_errors_share_canonical_usage(command, monkeypatch, capsys):
    from hihive import cli as cli_module
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    expected = cli_module.command_usage(command)
    assert cli_module.COMMAND_USAGE[command] in cli_module.USAGE
    for argv in ([command, '--help'], ['help', command]):
        cli_module.main(argv)
        captured = capsys.readouterr()
        assert expected in captured.out
        assert not captured.err
    with pytest.raises(SystemExit) as failure:
        cli_module.main([command, '--not-a-real-option'])
    assert failure.value.code != 0
    captured = capsys.readouterr()
    error = str(failure.value.code) if isinstance(failure.value.code, str) else captured.err
    assert expected in error
    assert error.splitlines()[0] != expected


def test_service_action_help_and_invalid_arguments_use_action_usage(capsys):
    from hihive import cli as cli_module
    cli_module.main(['service', 'install', '--help'])
    assert cli_module.command_usage('service install') in capsys.readouterr().out
    cli_module.main(['help', 'service', 'install'])
    assert cli_module.command_usage('service install') in capsys.readouterr().out
    with pytest.raises(SystemExit) as failure:
        cli_module.main(['service', 'status', '--bad'])
    assert cli_module.command_usage('service status') in str(failure.value.code)


def test_parse_errors_explain_separator_and_equals_forms(capsys, monkeypatch):
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    with pytest.raises(Exit):
        HiHiveCLI().run(['followup', 'id', '--stdin'])
    error = capsys.readouterr().err
    assert 'Unknown option: --stdin.' in error
    assert 'To send text that starts with -, put -- before it.' in error
    assert 'Usage: hihive' in error
    with pytest.raises(Exit):
        HiHiveCLI().run(['start', '-p', '--something'])
    assert 'use -p=VALUE' in capsys.readouterr().err
    with pytest.raises(Exit):
        HiHiveCLI().run(['start'])
    error = capsys.readouterr().err
    assert 'Provide a template or use -p with a prompt.' in error
    assert '--label requires' not in error


@pytest.mark.parametrize(('argv', 'reason'), [
    (['show'], 'Missing task ID.'), (['wait'], 'Missing task ID.'),
    (['label'], 'Missing task ID.'), (['label', 'id'], 'Missing label.'),
    (['followup'], 'Missing task ID.'), (['followup', 'id'], 'Missing message.'),
    (['fork'], 'Missing task ID.'), (['fork', 'id'], 'Missing prompt.'),
    (['import'], 'Missing session ID.'), (['service'], 'Missing service action.'),
    (['service', 'bogus'], 'Unknown service action: bogus.'),
])
def test_parse_error_names_missing_item_and_has_final_punctuation(argv, reason, capsys, monkeypatch):
    from hihive import cli as cli_module
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    with pytest.raises(SystemExit) as failure:
        cli_module.main(argv)
    captured = capsys.readouterr()
    error = str(failure.value.code) if isinstance(failure.value.code, str) else captured.err
    assert error.splitlines()[0] == reason
    assert error.splitlines()[1].startswith('Usage: ')


def test_separator_hint_only_for_free_text_commands(monkeypatch, capsys):
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    for argv in (['show', '--bad'], ['wait', '--bad'], ['retry', '--bad'], ['import', '--bad']):
        with pytest.raises(Exit):
            HiHiveCLI().run(argv)
        assert 'To send text' not in capsys.readouterr().err
    for argv in (['followup', 'id', '--bad'], ['fork', 'id', '--bad'], ['label', 'id', '--bad'], ['start', '--bad']):
        with pytest.raises(Exit):
            HiHiveCLI().run(argv)
        assert 'To send text that starts with -, put -- before it.' in capsys.readouterr().err


def test_followup_help_describes_wait(capsys):
    from hihive import cli as cli_module
    cli_module.main(['followup', '--help'])
    assert '--wait waits until the reply finishes and prints it.' in capsys.readouterr().out


def test_parser_accepts_mixed_order_quoted_values_and_separator():
    from hihive.cli import parse_arguments
    args, options = parse_arguments('fork', ['--label=-draft', 'task-id', '--confirm-session-ownership', '--', '--review this'])
    assert args == ['task-id', '--review this']
    assert options == {'--label': '-draft', '--confirm-session-ownership': True}
    args, options = parse_arguments('start', ['--harness', 'Pi', '-p=--literal prompt', '--label', 'multi word'])
    assert args == []
    assert options == {'--harness':'Pi', '-p':'--literal prompt', '--label':'multi word'}


def test_import_uses_selected_project_and_exact_session_id(monkeypatch, capsys):
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    cli = HiHiveCLI()
    cli.project = lambda: {'id':'project', 'harnesses':[{'id':'pi', 'name':'Pi'}]}
    calls = []
    cli.post = lambda path, body: calls.append((path, body)) or ({'preview_token':'token'} if path.endswith('/preview') else {'id':'task-id'})
    cli.run(['import', 'session-id', '--harness', 'Pi', '--label', 'Label'])
    assert calls == [('/api/session-import/preview', {'project_id':'project', 'harness_id':'pi', 'session_id':'session-id'}),
                     ('/api/session-import', {'project_id':'project', 'harness_id':'pi', 'session_id':'session-id', 'preview_token':'token', 'label':'Label'})]
    output = capsys.readouterr()
    assert output.out.strip() == 'task-id'
    assert 'Close this session in other terminals' in output.err


def test_import_refuses_agent_tokens_before_network(monkeypatch, capsys):
    monkeypatch.setenv('HIVE_TOKEN', 'agent-token')
    cli = HiHiveCLI()
    cli.get = lambda path: pytest.fail('agent import must not make a request')
    with pytest.raises(Exit):
        cli.run(['import', 'session-id', '--harness', 'Pi'])
    assert 'only to the user' in capsys.readouterr().err


def test_imported_followup_requires_explicit_user_confirmation(monkeypatch, capsys):
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    task = {'id':'task-id', 'imported_session':True, 'imported_session_confirmed':False, 'messages':[]}
    cli = FakeCLI([task])
    with pytest.raises(Exit):
        cli.run(['followup', 'task-id', 'hello'])
    assert cli.posts == []
    assert '--confirm-session-ownership' in capsys.readouterr().err
    cli.snapshots = [task]
    cli.run(['followup', 'task-id', 'hello', '--confirm-session-ownership'])
    assert cli.posts[-1][1] == {'message':'hello', 'imported_session_confirmed':True}


def test_imported_fork_requires_explicit_user_confirmation(monkeypatch, capsys):
    monkeypatch.delenv('HIVE_TOKEN', raising=False)
    cli = HiHiveCLI()
    cli.resolve_task_id = lambda prefix: 'task-id'
    cli.lookup_task = lambda task_id: {'imported_session':True, 'imported_session_confirmed':False}
    calls = []
    cli.post = lambda path, body: calls.append((path, body)) or {'id':'fork-id'}
    with pytest.raises(Exit):
        cli.run(['fork', 'task-id', 'do work'])
    assert calls == []
    assert '--confirm-session-ownership' in capsys.readouterr().err
    cli.run(['fork', 'task-id', 'do work', '--confirm-session-ownership'])
    assert calls[0][1]['imported_session_confirmed'] is True


@pytest.mark.parametrize("kind", ["initial", "follow_up"])
@pytest.mark.parametrize("delivery", ["pending", "accepted", "delivered", "included"])
def test_send_during_initial_or_follow_up_work_including_legacy_pending_messages(capsys, kind, delivery):
    cli = FakeCLI([{"status": "running", "messages": [
        {"role": "user", "kind": kind, "delivery": delivery, "settled": False}]}])
    cli.cmd_followup(["task-id", "more context"])
    assert cli.posts == [("/api/tasks/task-id/chat", {"message": "more context"})]
    assert "Message accepted" in capsys.readouterr().out


def test_cancel_requests_stop_of_the_whole_run_without_sending_a_message(capsys):
    cli = FakeCLI([])
    cli.cmd_followup(["task-id", "--cancel"])
    assert cli.posts == [("/api/tasks/task-id/chat/cancel", {"msg_id": None})]
    assert "Requested stop of the active conversation run" in capsys.readouterr().out


def test_label_resolves_the_task_and_prints_the_cleaned_label(capsys):
    class LabelCLI(FakeCLI):
        def post(self, path, body=None):
            self.posts.append((path, body))
            return {"ok": True, "label": "New label"}

    cli = LabelCLI([])
    cli.run(["label", "task", "New label"])

    assert cli.posts == [("/api/tasks/task-id/label", {"label": "New label"})]
    assert capsys.readouterr().out == "Changed label for task-id: New label\n"


def test_label_requires_an_id_and_nonempty_label(capsys):
    with pytest.raises(Exit):
        FakeCLI([]).run(["label", "task-id"])
    assert 'Usage: hihive [--project NAME] label <id> "new label"' in capsys.readouterr().err


@pytest.mark.parametrize("status", ["failed", "cancelled"])
def test_wait_stops_on_failure_or_cancellation_even_before_delivery_settles(capsys, status):
    cli = FakeCLI([{"messages": []}, {"status": status, "messages": [
        {"role": "user", "id": "input-id", "delivery": "accepted", "settled": False}]}])
    with pytest.raises(Exit) as failure:
        cli.cmd_followup(["task-id", "hello", "--wait"])
    assert failure.value.code == 1
    assert f"Task {status}" in capsys.readouterr().err


def test_wait_keeps_waiting_when_its_input_settles_but_other_work_continues(capsys):
    cli = FakeCLI([
        {"messages": []},
        {"status": "running", "messages": [
            {"role": "user", "id": "input-id", "delivery": "included", "settled": True},
            {"role": "assistant", "id": "early", "content": "early answer"}]},
        {"status": "completed", "messages": [
            {"role": "user", "id": "input-id", "delivery": "included", "settled": True},
            {"role": "assistant", "id": "final", "content": "final shared answer"}]},
    ])
    cli.cmd_followup(["task-id", "hello", "--wait"])
    assert capsys.readouterr().out == "final shared answer\n"


def test_wait_ignores_other_inputs_and_prints_shared_final_answer(capsys):
    cli = FakeCLI([
        {"messages": []},
        {"status": "running", "messages": [
            {"role": "user", "id": "input-id", "delivery": "accepted", "settled": False},
            {"role": "user", "id": "another-input", "content": "not an answer"}]},
        {"status": "completed", "messages": [
            {"role": "user", "id": "input-id", "delivery": "included", "settled": True},
            {"role": "assistant", "id": "answer", "content": "shared final answer"}]},
    ])
    cli.cmd_followup(["task-id", "hello", "--wait"])
    assert capsys.readouterr().out == "shared final answer\n"


def test_wait_reports_unknown_delivery_instead_of_hanging(capsys):
    cli = FakeCLI([{"messages": []}, {"status": "failed", "messages": [
        {"role": "user", "id": "input-id", "delivery": "unknown", "error": "Transport lost"}]}])
    with pytest.raises(Exit):
        cli.cmd_followup(["task-id", "hello", "--wait"])
    assert "Message unknown: Transport lost" in capsys.readouterr().err


MESSAGES = [
    {"role": "user", "kind": "initial", "content": "PROMPT"},
    {"role": "user", "kind": "steering", "content": "STEER"},
    {"role": "assistant", "kind": "initial", "content": "FIRST_ANSWER"},
    {"role": "user", "kind": "review", "content": "CHECK", "review_id": "r1"},
    {"role": "assistant", "kind": "review", "content": "REVIEW_ANSWER", "review_id": "r1"},
    {"role": "user", "kind": "follow_up", "content": "FOLLOW_UP"},
    {"role": "assistant", "kind": "follow_up", "content": "FOLLOW_ANSWER"},
]


def show(capsys, *flags, messages=MESSAGES):
    FakeCLI([{"status": "completed", "messages": messages}]).cmd_show(["task-id", *flags, "--no-header"])
    return capsys.readouterr().out


def test_show_modes_select_explicit_kinds_and_full_prints_each_message_once(capsys):
    assert show(capsys) == "FIRST_ANSWER\n"
    review = show(capsys, "--review")
    assert "[review question] CHECK" in review
    assert "[review answer] REVIEW_ANSWER" in review
    assert "FIRST_ANSWER" not in review
    follow = show(capsys, "--followup")
    assert follow.index("STEER") < follow.index("FIRST_ANSWER")
    full = show(capsys, "--full")
    for message in MESSAGES:
        assert full.count(message["content"]) == 1
    assert "[review question] CHECK" in full
    assert "[review answer] REVIEW_ANSWER" in full


def test_open_prints_ssh_tunnel_and_login_url_in_headless_linux(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HIVE_HOME", str(tmp_path))
    monkeypatch.setenv("SSH_CONNECTION", "client server")
    monkeypatch.delenv("HIVE_TOKEN", raising=False)
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr(cli_module.sys, "platform", "linux")
    monkeypatch.setattr(webbrowser, "open", lambda _url: pytest.fail("headless Linux must not try a browser"))
    paths.ensure_token()
    paths.server_lock_file().write_text("4789\n")
    monkeypatch.setattr(HiHiveCLI, "probe_health", lambda self: True)

    HiHiveCLI().cmd_open()

    output = capsys.readouterr().out
    assert "ssh -N -L 4789:127.0.0.1:4789 <user>@<hi-hive-host>" in output
    assert "http://localhost:4789/login#token=" in output
    assert "grants full hi-hive access" in output
    assert "do not paste it into logs or issues" in output


def test_service_installed_machine_query_uses_exit_status_only(monkeypatch, capsys):
    monkeypatch.setattr(service, "installed", lambda: True)
    cli_module.main(["service", "installed"])
    assert capsys.readouterr().out == ""

    monkeypatch.setattr(service, "installed", lambda: False)
    with pytest.raises(SystemExit) as missing:
        cli_module.main(["service", "installed"])
    assert missing.value.code == 3
    assert capsys.readouterr().out == ""


def test_open_not_running_prints_start_choices(monkeypatch, capsys):
    monkeypatch.delenv("HIVE_TOKEN", raising=False)
    monkeypatch.setattr(HiHiveCLI, "probe_health", lambda self: False)
    client = HiHiveCLI()
    client.token = "token"

    with pytest.raises(Exit):
        client.cmd_open()

    error = capsys.readouterr().err
    assert "hi-hive is not running" in error
    assert "hihive serve" in error
    assert "hihive service install" in error


def test_open_desktop_reports_success_without_printing_token(monkeypatch, capsys):
    monkeypatch.delenv("HIVE_TOKEN", raising=False)
    client = HiHiveCLI()
    client.token = "SECRET_TOKEN"
    monkeypatch.setattr(client, "probe_health", lambda: True)
    monkeypatch.setattr(webbrowser, "open", lambda _url: True)
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")

    client.cmd_open()

    output = capsys.readouterr().out
    assert "Opened http://localhost:" in output
    assert "SECRET_TOKEN" not in output


def test_start_with_no_coding_agent_gives_onboarding_guidance(capsys):
    client = FakeCLI([])
    client._project = {"id": "project", "name": "My project", "harnesses": [], "templates": []}

    with pytest.raises(Exit):
        client.cmd_start(["-p", "hello"])

    error = capsys.readouterr().err
    assert "No harness is set up yet" in error
    assert "Claude Code 2.1.283+" in error
    assert "Pi 0.87.1+" in error


def test_first_serve_detects_agents_before_start_and_prints_terminal_guidance(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HIVE_HOME", str(tmp_path))
    monkeypatch.delenv("HIVE_TOKEN", raising=False)
    calls = []

    def setup(args):
        calls.append(args)
        paths.ensure_config(paths.config_file())

    monkeypatch.setattr(cli_module, "setup_coding_agents", setup)
    monkeypatch.setattr("hihive.server.HiveUvicornServer.run", lambda _self: None)

    cli_module.serve(["--port", "4789"])

    assert calls == [["--fresh", "--plain"]]
    output = capsys.readouterr().out
    assert "hi-hive is running on http://localhost:4789" in output
    assert "Closing it or pressing Ctrl-C stops hi-hive" in output
    assert "hihive open" in output
    assert "hihive service install" in output


def test_version_includes_recorded_main_commit(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HIVE_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    paths.installer_state_dir().mkdir(parents=True)
    paths.installer_record_file().write_text(json.dumps({"commit": "a" * 40}))

    HiHiveCLI().run(["--version"])

    output = capsys.readouterr().out
    assert "hi-hive 0.2.0" in output
    assert f"main@{'a' * 40}" in output


def test_version_omits_untrusted_record(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("HIVE_HOME", raising=False)
    canonical = tmp_path / ".hihive"
    canonical.mkdir(mode=0o700)
    record = canonical / "install.json"
    record.write_text(json.dumps({"commit": "a" * 40}))
    record.chmod(0o666)
    HiHiveCLI().run(["--version"])
    assert "main@" not in capsys.readouterr().out


def test_show_prints_only_roles_and_content_not_delivery_or_kind(capsys):
    messages = [
        {"role": "user", "kind": "initial", "content": "Hello", "delivery": "unknown", "error": "Internal delivery detail"},
        {"role": "assistant", "kind": "initial", "content": "Hi"},
        {"role": "user", "kind": "follow_up", "content": "Thanks", "delivery": "accepted"},
    ]
    assert show(capsys, "--full", messages=messages) == "[user] Hello\n\n[assistant] Hi\n\n[user] Thanks\n\n"
