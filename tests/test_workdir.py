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


@pytest.mark.skipif(os.name != "posix", reason="runs the shell script")
def test_paths_with_special_characters_are_not_run_by_the_shell(tmp_path):
    work = tmp_path / 'a "b" $(touch pwned) `touch pwned` 100%'
    init(work, work / "none.json", kit="echo")
    subprocess.run([str(work / "poll-cron.sh")], check=True, cwd=tmp_path)
    assert (work / "logs" / "poll.log").read_text().split(" --token-file ")[1].startswith(str(work / "none.json"))
    line = (work / "crontab.txt").read_text().splitlines()[-1].removeprefix("*/20 * * * * ")
    assert "%" not in line.replace("\\%", "")
    (work / "logs" / "poll.log").unlink()
    subprocess.run(["sh", "-c", line.replace("\\%", "%")], check=True, cwd=tmp_path)  # as cron passes it on
    assert (work / "logs" / "poll.log").exists() and not (tmp_path / "pwned").exists()


@pytest.mark.skipif(os.name != "posix", reason="links need no privilege on POSIX only")
def test_init_does_not_write_through_a_broken_link(tmp_path):
    work = tmp_path / "w"
    work.mkdir()
    (work / "AGENTS.md").symlink_to(tmp_path / "elsewhere")
    assert any("AGENTS.md: already there, kept" in line for line in init(work, tmp_path / "t.json"))
    assert not (tmp_path / "elsewhere").exists()


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX only")
def test_doctor_reports_a_token_other_users_can_read(tmp_path):
    store = signed_in(tmp_path)

    def token_checks():
        checks = doctor(tmp_path, store.path, FakeGateway(store), network, crontab=lambda: None)
        return [check.ok for check in checks if check.name == "token file"]

    assert token_checks() == []
    store.path.chmod(0o644)
    assert token_checks() == [False]


def test_crontab_checks_the_invocation_not_mentions(tmp_path):
    from stringer_kit.workdir import crontab_check, in_crontab
    schedule = "0 * * * * "
    script = in_crontab(tmp_path / "with spaces") + "/poll-cron.sh"
    for command in ("echo poll-cron.sh", "echo " + script, "echo stringer-kit poll",
                    "true # poll-cron.sh", "stringer-kit help poll", "'unclosed"):
        assert not crontab_check(tmp_path, schedule + command).ok
    for command in (script, "sh " + script, "stringer-kit poll", "MODE=auto poll-cron.sh"):
        assert crontab_check(tmp_path, schedule + command).ok


@pytest.mark.parametrize("command", [
    "cd /work && ./poll-cron.sh",
    "cd /work && .venv/bin/stringer-kit poll --auto-accept",
    "/usr/bin/flock -n /tmp/l /work/poll-cron.sh",
    "/usr/bin/env bash /work/poll-cron.sh",
    "bash -l /work/poll-cron.sh",
    "nice /work/poll-cron.sh",
    "timeout 600 /work/poll-cron.sh",
    "env MODE=auto /work/poll-cron.sh>>/work/log",
    "prepare||poll-cron.sh",
    "prepare;stringer-kit poll",
    "poll-cron.sh|logger",
    "nice -n 10 timeout 600 bash -l poll-cron.sh",
    "custom-wrapper poll-cron.sh",
    "bash -lc '/work/poll-cron.sh >> /work/log 2>&1'",
    "bash -lc 'stringer-kit poll --auto-accept'",
    "sh -c '/work/poll-cron.sh; true'",
    "flock -n /tmp/l -c '/work/poll-cron.sh --x'",
    "(cd /work && ./poll-cron.sh)",
    "(cd /work && ./poll-cron.sh) >> /work/log 2>&1",
    "'/work/a b (c)/poll-cron.sh' >> /work/log",
])
def test_scheduled_poll_with_shell_commands_and_wrappers(tmp_path, command):
    from stringer_kit.workdir import crontab_check
    assert crontab_check(tmp_path, "*/20 * * * * " + command).ok


def test_doctor_preserves_existing_crontab(tmp_path):
    from stringer_kit.workdir import crontab_check
    for command in ("cd work && echo poll-cron.sh", "env echo stringer-kit poll",
                    "echo 'prepare && poll-cron.sh'", "echo ok # ; poll-cron.sh", "true > poll-cron.sh",
                    "bash -c 'echo poll-cron.sh'", "(echo poll-cron.sh)"):
        check = crontab_check(tmp_path, "*/20 * * * * " + command)
        assert not check.ok
        assert "crontab -e" in check.detail
        assert "crontab " + str(tmp_path) not in check.detail
