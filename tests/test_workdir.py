import json
import os
import stat
import subprocess
import sys
import time

import pytest

from stringer_kit.cli import OK, REJECTED, main
from stringer_kit.gateway import GatewayError, TokenStore
from stringer_kit.workdir import commands_to_approve, doctor, init, poll_log_check


class FakeGateway:
    def __init__(self, store, inbox=None):
        self.store = store
        self.answer = inbox or {"status": "applied", "assignments": []}

    def inbox(self):
        self.store.load()
        return self.answer


def signed_in(tmp_path):
    store = TokenStore(tmp_path / "token.json")
    store.save({"access_token": "secret-a", "refresh_token": "secret-r", "expires_at": time.time() + 3600,
                "refresh_token_expires_at": time.time() + 86400})
    return store


def network(url):
    if "wayback" in url:
        return url, b'{"archived_snapshots": {}}'
    return url, b"<html></html>"


def test_init_fills_in_the_paths_and_keeps_what_is_there(tmp_path):
    work, token = tmp_path / "work", tmp_path / "work" / ".aistringers" / "token.json"
    lines = init(work, token, kit="/venv/bin/stringer-kit")
    assert (work / "requests").is_dir() and (work / "logs").is_dir()
    script = (work / "poll-cron.sh").read_text()
    assert f'--token-file "{token}"' in script and "/venv/bin/stringer-kit" in script and "<KIT>" not in script and "<WORKDIR>" not in script
    assert os.stat(work / "poll-cron.sh").st_mode & stat.S_IXUSR
    agents = (work / "AGENTS.md").read_text()
    assert "<WORKDIR>" not in agents and "<KIT>" not in agents and "<NAME>" in agents
    assert str(work.resolve()) in (work / "crontab.txt").read_text()
    assert sum("written" in line for line in lines) == 3
    (work / "AGENTS.md").write_text("mine")
    assert any("kept" in line for line in init(work, token)) and (work / "AGENTS.md").read_text() == "mine"


def test_doctor_checks_without_showing_the_token(tmp_path):
    work = tmp_path / "work"
    init(work, tmp_path / "token.json")
    (work / "logs" / "poll.log").write_text("status: trial\n")
    table = f"*/20 * * * * {(work / 'poll-cron.sh').resolve()}\n"
    checks = doctor(work, tmp_path / "token.json", FakeGateway(signed_in(tmp_path)), network, crontab=lambda: table)
    assert all(check.ok for check in checks), checks
    assert "secret" not in json.dumps([check.detail for check in checks])


def test_doctor_reports_what_is_missing(tmp_path):
    checks = {c.name: c for c in doctor(tmp_path, tmp_path / "none.json",
                                        FakeGateway(TokenStore(tmp_path / "none.json")), lambda url: 1 / 0,
                                        crontab=lambda: None)}
    assert not checks["crontab"].ok and "crontab.txt" in checks["crontab"].detail
    assert not checks["sign-in"].ok and "--token-file" in checks["sign-in"].detail
    assert not checks["reading a page"].ok and not checks["working folder"].ok and not checks["scheduled poll"].ok


def test_doctor_lists_harmless_commands_to_approve(tmp_path, capsys):
    lines = commands_to_approve(tmp_path, tmp_path / "t.json", kit="kit")
    assert "kit deliver --help" in lines and "kit decline --help" in lines
    assert not any(line.startswith("kit deliver ") and "--help" not in line for line in lines)
    code = main(["doctor", "--workdir", str(tmp_path), "--token-file", str(tmp_path / "t.json")],
                gateway=FakeGateway(TokenStore(tmp_path / "t.json")))
    assert code == REJECTED and "Always allow" in capsys.readouterr().out


def test_token_file_option_and_a_clear_error(tmp_path, capsys):
    missing = tmp_path / "nowhere" / "token.json"
    assert main(["inbox", "--token-file", str(missing)]) == 3
    error = capsys.readouterr().err
    assert str(missing) in error and "AISTRINGERS_TOKEN_FILE" in error


def test_init_command(tmp_path, capsys):
    assert main(["init", str(tmp_path / "w"), "--token-file", str(tmp_path / "t.json")]) == OK
    assert "stringer-kit doctor" in capsys.readouterr().out


def test_a_crontab_line_written_with_home_counts(tmp_path):
    from stringer_kit.workdir import crontab_check
    assert crontab_check(tmp_path, "*/20 * * * * WORKDIR=$HOME/work $HOME/work/poll-cron.sh\n").ok
    assert not crontab_check(tmp_path, "# */20 * * * * poll-cron.sh\n").ok


@pytest.mark.skipif(os.name != "posix", reason="runs the shell script")
def test_the_poll_script_runs_with_a_command_of_more_than_one_word(tmp_path, monkeypatch):
    """`pip install --user` has no script beside Python: the fallback `python -m ...` was quoted as one word."""
    beside = tmp_path / "my bin" / "python3"
    beside.parent.mkdir()
    beside.symlink_to(sys.executable)
    monkeypatch.setattr("stringer_kit.workdir.sys.executable", str(beside))
    work = tmp_path / "w"
    init(work, tmp_path / "none.json")
    done = subprocess.run([str(work / "poll-cron.sh")], check=False,
                          env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})
    assert done.returncode == 3 and "not signed in" in (work / "logs" / "poll.log").read_text()


@pytest.mark.parametrize("last, ok", [("status: trial", True), ("#4: accepted, request unchanged", True),
                                      ("error: not signed in", False),
                                      ("#4: not accepted: gateway 401\n#5: accepted, request written", False), ("exec: python -m x: not found", False), ("", False)])
def test_a_fresh_poll_log_that_ends_with_an_error_is_not_ok(tmp_path, last, ok):
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "poll.log").write_text(f"status: trial\n{last}\n" if last else "")
    assert poll_log_check(tmp_path, time.time()).ok is ok
