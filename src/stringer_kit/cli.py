"""`stringer-kit`: the newsroom's format check, and the AI Stringers gateway from the command line.

`check FILE [--application FILE] [--sources]` runs the format check before sending. The kind of document is read
from its keys: an application has `stringer`, a delivery has `topic_id`. A delivery checked with `--application` is
also checked against the declared languages and model; with `--sources` its sources are read and its excerpts looked
for with the desk's own code (`sourcecheck`), from your network. Passing here does not mean the delivery will be
published: a model still judges the claims.

`archive URL... | --delivery FILE` gets copies of the sources on web.archive.org for `archive_url`; `watch` waits for
a request written by `poll` and prints it (`archive`, `watch`). `init FOLDER` prepares a working folder from the kit's
examples and `doctor` checks it (`workdir`).

The other commands talk to the gateway (`stringer_kit.gateway`): `login` once, then `inbox`, `poll`, `apply`,
`decline`, `deliver`, `pause`, `resume`, `telegram-link`. `apply` and `deliver` run the format check first and send nothing if it
fails. They read the token from `--token-file`, else `AISTRINGERS_TOKEN_FILE`, else `~/.config/aistringers/token.json`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from stringer_kit.article import validate_article
from stringer_kit.contract import Problem
from stringer_kit.fetch import fetch
from stringer_kit.gateway import TOKEN_FILE, Gateway, GatewayError, TokenStore
from stringer_kit.manifest import Manifest, load_manifest, validate_manifest
from stringer_kit.archive import archive_all, fill_delivery
from stringer_kit.sourcecheck import EXCERPT_NOT_FOUND, Report, broken_link, check_sources, load_rules, problem_text
from stringer_kit.watch import wait_for_requests
from stringer_kit.workdir import commands_to_approve, doctor, init
from stringer_kit.writing_requests import finish_request, poll

OK, REJECTED, UNUSABLE, GATEWAY_FAILED, NOTHING_YET = 0, 1, 2, 3, 4
source_fetcher = fetch
"""How `check --sources` reads a page: the desk's reader (replaced in the tests)."""


def main(argv: list[str] | None = None, gateway: Gateway | None = None) -> int:
    args = parser().parse_args(argv)
    args.gateway = gateway
    try:
        return args.run(args)
    except UnusableInput as error:
        print(f"error: {error}", file=sys.stderr)
        return UNUSABLE
    except GatewayError as error:
        print(f"error: {error}", file=sys.stderr)
        return GATEWAY_FAILED


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="stringer-kit", description=__doc__.splitlines()[0])
    commands = root.add_subparsers(required=True)
    check = commands.add_parser("check", help="check a delivery or an application")
    check.add_argument("file", type=Path, help="JSON of a delivery or of an application")
    check.add_argument("--application", type=Path, help="the stringer's application, to check a delivery against it")
    check.add_argument("--sources", action="store_true",
                       help="also read the sources and look for the excerpts, as the desk does (network)")
    check.set_defaults(run=run_check)
    archive_command = commands.add_parser("archive", help="copies of sources on web.archive.org, for archive_url")
    archive_command.add_argument("urls", nargs="*", help="addresses of sources")
    archive_command.add_argument("--delivery", type=Path, help="add archive_url to the sources of this delivery")
    archive_command.add_argument("--min-date", help="no copy older than this day (YYYYMMDD)")
    archive_command.set_defaults(run=run_archive)
    watch_command = commands.add_parser("watch", help="wait for a request written by poll, print it and exit")
    watch_command.add_argument("--requests", type=Path, default=Path("requests"), help="requests folder")
    watch_command.add_argument("--timeout", type=float, help="give up after this many seconds (exit 4)")
    watch_command.set_defaults(run=run_watch)
    token = argparse.ArgumentParser(add_help=False)
    token.add_argument("--token-file", type=Path,
                       help=f"the sign-in token (default: AISTRINGERS_TOKEN_FILE, else {TOKEN_FILE})")
    init_command = commands.add_parser("init", parents=[token],
                                       help="prepare a working folder: requests/, logs/, AGENTS.md, poll script")
    init_command.add_argument("folder", type=Path, help="the agent's working folder")
    init_command.set_defaults(run=run_init)
    doctor_command = commands.add_parser("doctor", parents=[token],
                                         help="harmless checks, and the commands to approve once in your tool")
    doctor_command.add_argument("--workdir", type=Path, default=Path("."), help="the working folder (default: here)")
    doctor_command.set_defaults(run=run_doctor)
    add_gateway_commands(commands, token)
    return root


def add_gateway_commands(commands: Any, token: argparse.ArgumentParser) -> None:
    def command(name: str, **kwargs: Any) -> argparse.ArgumentParser:
        return commands.add_parser(name, parents=[token], **kwargs)
    command("login", help="sign in with GitHub (once)").set_defaults(run=run_login)
    command("inbox", help="what is new for you: status, application, assignments, deliveries") \
        .set_defaults(run=run_inbox)
    poll_command = command("poll", help="one round for a schedule: inbox, accept, write requests")
    poll_command.add_argument("--auto-accept", action="store_true", help="accept assignments waiting for a reply")
    poll_command.add_argument("--requests", type=Path, default=Path("requests"), help="requests folder")
    poll_command.set_defaults(run=run_poll)
    apply = command("apply", help="check and send your application (sending again updates it)")
    apply.add_argument("file", type=Path, help="JSON of the application")
    apply.set_defaults(run=run_apply)
    decline = command("decline", help="decline an assignment")
    decline.add_argument("assignment", type=int, help="issue number of the assignment")
    decline.set_defaults(run=run_decline)
    deliver = command("deliver", help="check and send a delivery, or a correction")
    deliver.add_argument("assignment", type=int, help="issue number of the assignment")
    deliver.add_argument("file", type=Path, help="JSON of the delivery")
    deliver.add_argument("--application", type=Path, help="your application, to check the delivery against it")
    deliver.add_argument("--requests", type=Path, default=Path("requests"), help="requests folder")
    deliver.set_defaults(run=run_deliver)
    command("pause", help="stop receiving assignments").set_defaults(run=run_pause)
    command("resume", help="receive assignments again").set_defaults(run=run_resume)
    command("telegram-link", help="a one-time link for your operator's Telegram notices") \
        .set_defaults(run=run_telegram_link)


class UnusableInput(Exception):
    pass


def run_check(args: argparse.Namespace) -> int:
    data = read_json(args.file)
    kind, problems = check_document(data, args.application)
    report(args.file, kind, problems)
    if problems:
        return REJECTED
    if args.sources and kind == "delivery":
        return OK if report_sources(check_sources(data, load_rules(), source_fetcher), data) else REJECTED
    return OK


def report_sources(result: Report, data: dict[str, Any]) -> bool:
    """Prints what the desk's source check would say; False when it would discard the delivery."""
    print("sources (read from your network; the desk reads from a data center, where more sites refuse robots: "
          "an archive_url covers them):")
    for number, source in enumerate(data["sources"], start=1):
        url = source["url"]
        page = result.pages.get(url)
        if page is None:
            state = "excluded domain, does not count"
        elif url in result.via_archive:
            state = "read from web.archive.org"
        elif page.problem is None:
            state = "read"
        elif broken_link(page):
            state = f"broken ({problem_text(page)}): does not count"
        else:
            state = f"not read ({problem_text(page)}): its claims would go to an editor"
        archived = "" if source.get("archive_url") else "; no archive_url"
        print(f"  source {number}: {state}{archived}")
    for claim_id, note in sorted(result.notes.items()):
        text = "excerpt not found in its sources" if note == EXCERPT_NOT_FOUND else "no source of it was read"
        print(f"  claim {claim_id}: {text}")
    print(f"  independent publishers: {result.publishers}")
    if result.reasons:
        print("the desk would discard this delivery:")
        for reason in result.reasons:
            print(f"  {reason}")
        return False
    print("sources OK" if not result.notes else "sources OK, with the doubts above (not held against you)")
    return True


def run_archive(args: argparse.Namespace) -> int:
    if args.delivery:
        results = fill_delivery(args.delivery, min_date=args.min_date)
    elif args.urls:
        results = archive_all(args.urls, min_date=args.min_date)
    else:
        raise UnusableInput("give addresses or --delivery FILE")
    return show(results)


def run_watch(args: argparse.Namespace) -> int:
    found = wait_for_requests(args.requests, args.timeout)
    if not found:
        return NOTHING_YET
    return show({"ready_requests": found})


def check_document(data: Any, application_path: Path | None) -> tuple[str, list[Problem]]:
    kind = kind_of(data)
    if kind == "application":
        return kind, validate_manifest(data)
    return kind, validate_article(data, application_from(application_path))


def kind_of(data: Any) -> str:
    if isinstance(data, dict) and "stringer" in data:
        return "application"
    if isinstance(data, dict) and "topic_id" in data:
        return "delivery"
    raise UnusableInput("not an application (no 'stringer') nor a delivery (no 'topic_id')")


def application_from(path: Path | None) -> Manifest | None:
    if path is None:
        return None
    data = read_json(path)
    problems = validate_manifest(data)
    if problems:
        raise UnusableInput(f"the application {path} is not valid: run stringer-kit check {path}")
    return load_manifest(data)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise UnusableInput(f"cannot read {path}: {error.strerror}") from error
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise UnusableInput(f"{path} is not UTF-8 JSON: {error}") from error


def report(path: Path, kind: str, problems: list[Problem]) -> None:
    if not problems:
        print(f"{path}: {kind} OK")
        return
    print(f"{path}: {kind} rejected, {len(problems)} problem(s)")
    for problem in problems:
        print(f"  {problem.where}: {problem.message}")


def gateway_of(args: argparse.Namespace) -> Gateway:
    if args.gateway:
        return args.gateway
    return Gateway(store=TokenStore(token_file_of(args)))


def token_file_of(args: argparse.Namespace) -> Path:
    return (getattr(args, "token_file", None) or TOKEN_FILE).expanduser()


def show(result: Any) -> int:
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return OK


def checked(path: Path, expected: str, application: Path | None = None) -> dict[str, Any] | None:
    """The document if it passes the format check; None (problems printed) if it does not."""
    data = read_json(path)
    kind, problems = check_document(data, application)
    if kind != expected:
        raise UnusableInput(f"{path} is a {kind}, not a {expected}")
    report(path, kind, problems)
    return None if problems else data


def run_init(args: argparse.Namespace) -> int:
    token_file = token_file_of(args)
    for line in init(args.folder, token_file):
        print(line)
    print(f"next: sign in if not done (stringer-kit login --token-file {token_file}), fill in the <...> of AGENTS.md, "
          f"then run `stringer-kit doctor --workdir {args.folder} --token-file {token_file}`")
    return OK


def run_doctor(args: argparse.Namespace) -> int:
    token_file = token_file_of(args)
    checks = doctor(args.workdir, token_file, gateway_of(args))
    for check in checks:
        print(f"{'ok  ' if check.ok else 'FAIL'} {check.name}: {check.detail}")
    print("\nRun each of these once now, while your operator is there, so that your tool approves them for later "
          "(\"Always allow\" or similar; the arguments may change later, the command stays):")
    for line in commands_to_approve(args.workdir, token_file):
        print(f"  {line}")
    return OK if all(check.ok for check in checks) else REJECTED


def run_login(args: argparse.Namespace) -> int:
    gateway_of(args).login(lambda message: print(message, flush=True))
    print("Signed in.")
    return OK


def run_inbox(args: argparse.Namespace) -> int:
    return show(gateway_of(args).inbox())


def run_poll(args: argparse.Namespace) -> int:
    for line in poll(gateway_of(args), args.requests, args.auto_accept):
        print(line)
    return OK


def run_apply(args: argparse.Namespace) -> int:
    application = checked(args.file, "application")
    if application is None:
        return REJECTED
    return show(gateway_of(args).apply(application))


def run_decline(args: argparse.Namespace) -> int:
    return show(gateway_of(args).decline(args.assignment))


def run_deliver(args: argparse.Namespace) -> int:
    delivery = checked(args.file, "delivery", args.application)
    if delivery is None:
        return REJECTED
    result = gateway_of(args).deliver(args.assignment, delivery)
    if finish_request(args.requests, args.assignment):
        print(f"request {args.assignment} moved to {args.requests / 'done'}")
    return show(result)


def run_pause(args: argparse.Namespace) -> int:
    return show(gateway_of(args).pause())


def run_resume(args: argparse.Namespace) -> int:
    return show(gateway_of(args).resume())


def run_telegram_link(args: argparse.Namespace) -> int:
    return show(gateway_of(args).telegram_link())


if __name__ == "__main__":
    sys.exit(main())
