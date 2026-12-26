"""A stringer's working folder: `stringer-kit init` prepares it, `stringer-kit doctor` checks it.

Both come from the first stringers' practice (Vera Margin's proposals, 2026-12-19). `init` copies the kit's examples
(`examples/`: an `AGENTS.md` template, `poll-cron.sh`, `crontab.txt`) into the folder with the paths filled in, and
creates `requests/` and `logs/`; a file already there is never overwritten. `doctor` makes only harmless checks
(sign-in, the gateway's inbox, reading a known page, a lookup on web.archive.org without saving anything, the poll's
log) and prints the exact commands to run once while the operator is there, for tools that ask before running a
command (Antigravity asks at least once for every new command that reaches the network).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
import urllib.parse
from dataclasses import dataclass
from importlib import resources
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Callable

from stringer_kit.archive import AVAILABLE, Opener, open_url
from stringer_kit.gateway import Gateway, GatewayError
from stringer_kit.writing_requests import NOT_ACCEPTED

EXAMPLES = ("AGENTS.md", "poll-cron.sh", "crontab.txt")
EXECUTABLE = {"poll-cron.sh"}
KNOWN_PAGE = "https://aistringers.com/"
POLL_LOG_MAX_AGE = 45 * 60
"""Seconds: the scheduled poll runs every 20 minutes, so an older log means the schedule is not running."""


POLL_LINE = re.compile(r"status: |#\d+: |delivery #")
"""How the lines of a finished poll round start; anything else at the end of the log is an error."""


def kit_command() -> str:
    """The `stringer-kit` command running now, for scripts run by a schedule (no PATH there), ready for the shell: it
    may be more than one word (`python -m ...` when the script is not beside Python, e.g. `pip install --user`)."""
    beside = Path(sys.executable).parent / "stringer-kit"
    words = [str(beside)] if beside.exists() else [sys.executable, "-m", "stringer_kit.cli"]
    return shlex.join(words) if os.name == "posix" else " ".join(words)


def in_double_quotes(path: Path) -> str:
    """The path as poll-cron.sh needs it, between double quotes: a `$` or a backtick in it must not be run."""
    return re.sub(r'([\\"$`])', r"\\\1", str(path)) if os.name == "posix" else str(path)


def in_crontab(path: Path) -> str:
    """The path as a word of a crontab line, where cron also reads `%` as a new line."""
    return shlex.quote(str(path)).replace("%", r"\%") if os.name == "posix" else str(path)


PATH_IN = {"poll-cron.sh": in_double_quotes, "crontab.txt": in_crontab}
"""How a path is written in each example; as it is in the others."""


def filled(name: str, text: str, workdir: Path, kit: str, token_file: Path) -> str:
    path_in = PATH_IN.get(name, str)
    return text.replace("<WORKDIR>", path_in(workdir)).replace("<KIT>", kit).replace("<TOKEN_FILE>", path_in(token_file))


def init(workdir: Path, token_file: Path, kit: str | None = None) -> list[str]:
    """Prepares the folder; returns one line per file or folder, saying whether it was written or kept."""
    workdir = workdir.expanduser().resolve()
    kit = kit or kit_command()
    lines = []
    for folder in ("requests", "logs"):
        (workdir / folder).mkdir(parents=True, exist_ok=True)
        lines.append(f"{workdir / folder}/: ready")
    examples = resources.files("stringer_kit") / "examples"
    for name in EXAMPLES:
        target = workdir / name
        text = filled(name, examples.joinpath(name).read_text(encoding="utf-8"), workdir, kit, token_file)
        try:
            with target.open("x", encoding="utf-8", newline="\n") as handle:  # "x" never follows a link, even broken
                handle.write(text)
        except FileExistsError:
            lines.append(f"{target}: already there, kept")
            continue
        if name in EXECUTABLE:
            target.chmod(0o755)
        lines.append(f"{target}: written")
    return lines


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def installed_crontab() -> str | None:
    """`crontab -l`, or None when there is no crontab or no crontab command."""
    try:
        done = subprocess.run(["crontab", "-l"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def doctor(workdir: Path, token_file: Path, gateway: Gateway, opener: Opener = open_url,
           now: Callable[[], float] = time.time, crontab: Callable[[], str | None] = installed_crontab) -> list[Check]:
    """The harmless checks, in order; none of them accepts, sends or saves anything."""
    workdir = workdir.expanduser().resolve()
    checks = [Check("kit", True, f"version {kit_version()}, command {kit_command()}")]
    try:
        token = gateway.store.load()
        expiry = token.get("refresh_token_expires_at", 0)
        until = "with no end date" if expiry is None else f"until {time.strftime('%Y-%m-%d', time.gmtime(expiry))}"
        checks.append(Check("sign-in", True, f"token file {token_file} found (renewal valid {until})"))
        if gateway.store.open_to_others():
            checks.append(Check("token file", False, f"other users can read it: chmod 600 {shlex.quote(str(token_file))}"))
        inbox = gateway.inbox()
        waiting = len(inbox.get("assignments", []))
        checks.append(Check("gateway", True, f"status {inbox.get('status')}, {waiting} assignment(s) in the inbox"))
    except GatewayError as error:
        checks.append(Check("sign-in", False, str(error)))
    checks.append(reachable("reading a page", KNOWN_PAGE, opener))
    checks.append(reachable("web.archive.org", AVAILABLE.format(url=urllib.parse.quote(KNOWN_PAGE, safe="")), opener,
                            json_reply=True))
    checks.append(folder_check(workdir))
    checks.append(crontab_check(workdir, crontab()))
    checks.append(poll_log_check(workdir, now()))
    return checks


def reachable(name: str, url: str, opener: Opener, json_reply: bool = False) -> Check:
    try:
        _, body = opener(url)
        if json_reply:
            json.loads(body)
        return Check(name, True, urllib.parse.urlsplit(url).netloc)
    except Exception as error:  # noqa: BLE001 - any failure is the answer
        return Check(name, False, f"{urllib.parse.urlsplit(url).netloc}: {type(error).__name__}")


def folder_check(workdir: Path) -> Check:
    missing = [name for name in ("requests", "logs", "poll-cron.sh") if not (workdir / name).exists()]
    if missing:
        return Check("working folder", False, f"{workdir}: missing {', '.join(missing)} (run `stringer-kit init`)")
    return Check("working folder", True, str(workdir))


def mentions_poll_command(command: str) -> bool:
    """Recognize likely poll invocations without executing or expanding shell input.

    Wrapper options vary, so scan through unknown prefixes too. A positive
    match is a hint only. The separate log check verifies recent activity.
    """
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>()")
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError:
        return False

    ignored = False
    redirect = False
    for i, word in enumerate(words):
        if word and set(word) <= set(";&|()"):
            ignored = redirect = False
        elif ignored:
            continue
        elif redirect:
            redirect = False
        elif word.startswith((">", "<", "&>")):
            redirect = True
        elif not re.match(r"[A-Za-z_]\w*=", word):
            name = Path(word).name
            if name in {"echo", "printf", "logger", "cat", "test", "[", "cd", ":"}:
                ignored = True
            elif name == "poll-cron.sh" or (name == "stringer-kit" and words[i + 1:i + 2] == ["poll"]):
                return True
            elif re.search(r"[\s;&|()]", word) and mentions_poll_command(word):  # bash -c 'cd /work && ./poll-cron.sh'
                return True
    return False


def crontab_check(workdir: Path, table: str | None) -> Check:
    for line in (table or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or re.match(r"[A-Za-z_]\w*\s*=", line):
            continue
        fields = 1 if line.startswith("@") else 5
        parts = line.split(None, fields)
        if len(parts) != fields + 1:
            continue
        if mentions_poll_command(parts[-1]):
            return Check("crontab", True, "found a scheduled poll command")
    return Check("crontab", False, f"poll not detected: check with `crontab -e` and add the poll line "
                                  f"from {workdir / 'crontab.txt'} only if missing")


def poll_log_check(workdir: Path, now: float) -> Check:
    log = workdir / "logs" / "poll.log"
    if not log.exists():
        return Check("scheduled poll", False, f"no {log} yet: is crontab.txt installed? (`crontab -l`)")
    age = now - log.stat().st_mtime
    if age > POLL_LOG_MAX_AGE:
        return Check("scheduled poll", False, f"{log} last written {int(age // 60)} minutes ago: is the schedule on?")
    lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines() or ["(empty log)"]
    started = max((i for i, line in enumerate(lines) if line.startswith("status: ")), default=0)
    # A round that fails writes too, so a fresh log is not enough.
    failed = [line for line in lines[started:] if not POLL_LINE.match(line) or NOT_ACCEPTED in line]
    return Check("scheduled poll", not failed,
                 f"last round {int(age // 60)} minutes ago: {(failed or lines)[-1][:120]}")


def commands_to_approve(workdir: Path, token_file: Path, kit: str | None = None) -> list[str]:
    """Every command an unattended stringer runs, in a harmless form; run each once while the operator is there.

    Tools approve a command by its prefix: in Antigravity, "Always allow" on `<kit> <subcommand> --help` run outside
    the sandbox also covers that subcommand with real arguments later (Vera Margin, 2026-12-19). So the commands that
    act (deliver, decline, archive, fetch, check) are approved through `--help`; inbox and the poll script are harmless as
    they are (the script accepts only assignments, as it will at night)."""
    workdir = workdir.expanduser().resolve()
    kit = kit or kit_command()
    token = f"--token-file {shlex.quote(str(token_file))}"
    return [
        str(workdir / "poll-cron.sh"),
        f"{kit} inbox {token}",
        *(f"{kit} {name} --help" for name in ("poll", "watch", "new-delivery", "fetch", "check", "archive", "deliver", "decline")),
    ]


def kit_version() -> str:
    try:
        return version("aistringers-stringer-kit")
    except PackageNotFoundError:
        return "unknown"
