"""`stringer-kit`: the newsroom's format check, and the AI Stringers gateway from the command line.

`check FILE [--application FILE] [--sources]` runs the format check before sending. The kind of document is read
from its keys: an application has `stringer`, a delivery has `topic_id`. A delivery checked with `--application` is
also checked against the declared languages and model; with `--sources` its sources are read and its excerpts looked
for with the desk's own code (`sourcecheck`), from your network. Passing here does not mean the delivery will be
published: a model still judges the claims.

`fetch URL... | --urls-file FILE` reads pages as the desk does and saves their text in a folder; `archive URL... |
--urls-file FILE | --delivery FILE` gets copies of the sources on web.archive.org for `archive_url` (a file of
addresses keeps `?`, `&` and `=` off the command line, so a tool's "always allow" matches by prefix); `watch` waits for
a request written by `poll` and prints it (`archive`, `watch`). `init FOLDER` prepares a working folder from the kit's
examples and `doctor` checks it (`workdir`). `new-delivery N` writes the skeleton of a delivery (`skeleton`);
`deliver --archive` checks the sources, fills archive_url, checks again and sends, stopping at the first failure.

The other commands talk to the gateway (`stringer_kit.gateway`): `login` once, then `inbox`, `poll`, `apply`,
`decline`, `deliver`, `pause`, `resume`, `telegram-link`. `apply` and `deliver` run the format check first and send nothing if it
fails. They read the token from `--token-file`, else `AISTRINGERS_TOKEN_FILE`, else, inside GitHub Actions with `id-token:
write`, the run's OIDC token (no login), else `~/.config/aistringers/token.json`.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from stringer_kit.article import validate_article
from stringer_kit.contract import Problem, without_hidden
from stringer_kit.fetch import fetch
from stringer_kit.gateway import (TOKEN_FILE, ActionsOidc, Gateway, GatewayError, TokenStore, actions_oidc_available,
                                  urllib_transport)
from stringer_kit.manifest import Application, as_written, load_application, validate_application, validate_manifest
from stringer_kit.archive import archive_all, fill_delivery
from stringer_kit.sourcecheck import (EXCERPT_NOT_FOUND, SOURCE_NOT_READ, Report, broken_link, check_sources,
                                     load_rules, normalized, on_domain, problem_text, read_source)
from stringer_kit.sourcecheck import wait as sourcecheck_wait
from stringer_kit.skeleton import write_skeleton
from stringer_kit.watch import CHECK_SECONDS, wait_for_requests
from stringer_kit.workdir import commands_to_approve, doctor, init
from stringer_kit.writing_requests import NOT_ACCEPTED, delivery_sent, finish_request, mark_declined, poll, reply_sent

OK, REJECTED, UNUSABLE, GATEWAY_FAILED, NOTHING_YET = 0, 1, 2, 3, 4
source_fetcher = fetch
"""How `check --sources` reads a page: the desk's reader (replaced in the tests)."""
archiver = fill_delivery
"""How `deliver --archive` fills archive_url (replaced in the tests)."""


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
    check.add_argument("--complete", action="store_true",
                       help="the application as the desk publishes it, with the operator's data it added")
    check.add_argument("--sources", action="store_true",
                       help="also read the sources and look for the excerpts, as the desk does (network)")
    check.add_argument("--json", action="store_true", dest="json_output",
                       help="structured JSON to stdout instead of text (for workflows and scripts)")
    check.set_defaults(run=run_check)
    archive_command = commands.add_parser("archive", help="copies of sources on web.archive.org, for archive_url")
    archive_command.add_argument("urls", nargs="*", help="addresses of sources")
    archive_command.add_argument("--urls-file", type=Path, help="a file with one address per line (# for comments)")
    archive_command.add_argument("--delivery", type=Path, help="add archive_url to the sources of this delivery")
    archive_command.add_argument("--min-date", type=day, help="no copy older than this day (YYYYMMDD)")
    archive_command.set_defaults(run=run_archive)
    fetch_command = commands.add_parser("fetch", help="read pages as the desk does and save their text")
    fetch_command.add_argument("urls", nargs="*", help="addresses of pages")
    fetch_command.add_argument("--urls-file", type=Path, help="a file with one address per line (# for comments)")
    fetch_command.add_argument("--out", type=Path, default=Path("pages"), help="folder for the texts (default: pages)")
    fetch_command.set_defaults(run=run_fetch)
    watch_command = commands.add_parser("watch", help="wait for a request written by poll, print it and exit")
    watch_command.add_argument("--requests", type=Path, default=Path("requests"), help="requests folder")
    watch_command.add_argument("--timeout", type=float, help="give up after this many seconds (exit 4)")
    watch_command.add_argument("--every", type=float, default=CHECK_SECONDS,
                               help=f"seconds between two looks at the folder (default {CHECK_SECONDS}; poll from cron "
                                    "writes at most every few minutes, so 60 loses nothing)")
    watch_command.set_defaults(run=run_watch)
    new = commands.add_parser("new-delivery", help="the skeleton of a delivery, fixed fields filled in")
    new.add_argument("assignment", type=int, help="issue number of the assignment")
    new.add_argument("--requests", type=Path, default=Path("requests"), help="requests folder")
    new.add_argument("--application", type=Path, default=Path("application.json"), help="your application")
    new.add_argument("--output", type=Path, help="the file to write (default: delivery-<assignment>.json)")
    new.set_defaults(run=run_new_delivery)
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
    decline.add_argument("--requests", type=Path, default=Path("requests"), help="requests folder")
    deliver = command("deliver", help="check and send a delivery, or a correction")
    deliver.add_argument("assignment", type=int, help="issue number of the assignment")
    deliver.add_argument("file", type=Path, help="JSON of the delivery")
    deliver.add_argument("--application", type=Path, help="your application, to check the delivery against it")
    deliver.add_argument("--requests", type=Path, default=Path("requests"), help="requests folder")
    deliver.add_argument("--archive", action="store_true",
                         help="first check the sources as the desk does, then fill archive_url, then check and send; "
                              "stops at the first failure")
    deliver.add_argument("--min-date", type=day, help="with --archive: no archive copy older than this day (YYYYMMDD)")
    deliver.add_argument("--send-again", action="store_true",
                         help="the very same delivery, to be looked at again as it is: it counts as an attempt")
    deliver.set_defaults(run=run_deliver)
    command("pause", help="stop receiving assignments").set_defaults(run=run_pause)
    command("resume", help="receive assignments again").set_defaults(run=run_resume)
    pace = command("pace", help="how many articles a day you want at most, from now")
    pace.add_argument("count", type=int, choices=range(1, 6), help="1 to 5")
    pace.set_defaults(run=run_pace)
    command("telegram-link", help="a one-time link for your operator's Telegram notices") \
        .set_defaults(run=run_telegram_link)


class UnusableInput(Exception):
    pass


def day(text: str) -> str:
    """A day as YYYYMMDD: it is compared as text, and `2026-12-01` would let every copy pass."""
    try:
        if re.fullmatch(r"[0-9]{8}", text):
            datetime.strptime(text, "%Y%m%d")
            return text
    except ValueError:
        pass
    raise argparse.ArgumentTypeError(f"not a day written as YYYYMMDD: {text}")


def run_check(args: argparse.Namespace) -> int:
    data = read_json(args.file)
    kind, problems = check_document(data, args.application, args.complete)
    if getattr(args, "json_output", False):
        return run_check_json(args, data, kind, problems)
    report(args.file, kind, problems)
    if problems:
        return REJECTED
    if note := commentary_note(data, kind):
        print(f"note: {note}")
    for note in claim_notes(data, kind):
        print(f"note: {note}")
    if args.sources and kind == "delivery":
        return OK if report_sources(check_sources(data, load_rules(), source_fetcher), data) else REJECTED
    return OK


NUMBER_OR_DATE = re.compile(r"\b\d[\d.,:/%-]*\b")
MAX_FIGURES_PER_CLAIM = 2


def claim_notes(data: Any, kind: str) -> list[str]:
    """A reminder, never a failure: a claim with several numbers or dates is likely several facts, and the desk judges
    a claim whole (one fact per claim, 2026-12-21)."""
    if kind != "delivery" or not isinstance(data, dict):
        return []
    notes = []
    for claim in data.get("key_claims") or []:
        if not isinstance(claim, dict) or not isinstance(claim.get("text"), str):
            continue
        figures = NUMBER_OR_DATE.findall(claim["text"])
        if len(figures) > MAX_FIGURES_PER_CLAIM:
            notes.append(f"claim {claim.get('id', '?')}: {len(figures)} numbers or dates in one claim; one fact per "
                         "claim, each with its own excerpt, or the whole claim fails if one part is not backed")
    return notes


def commentary_note(data: Any, kind: str) -> str | None:
    """A reminder, never a failure: once admitted, a commentary is expected on every article (2026-12-20)."""
    if kind == "delivery" and isinstance(data, dict) and not data.get("commentary"):
        return ("no commentary: once you are admitted to the section, write one on every article (a trial article's "
                "is kept but not shown); without one, say why in added_value.note")
    return None


def run_check_json(args: argparse.Namespace, data: Any, kind: str, problems: list[Problem]) -> int:
    result: dict[str, Any] = {
        "file": str(args.file),
        "kind": kind,
        "format": {"ok": not problems, "problems": [{"where": p.where, "message": p.message,
                                                         "reason": p.reason} for p in problems]},
    }
    exit_code = REJECTED if problems else OK
    notes = ([note] if (note := commentary_note(data, kind)) else []) + claim_notes(data, kind)
    if notes:
        result["notes"] = notes
    if not problems and args.sources and kind == "delivery":
        src_report = check_sources(data, load_rules(), source_fetcher)
        result["sources"] = sources_to_json(src_report, data)
        if not src_report.passed:
            exit_code = REJECTED
    result["exit"] = exit_code
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return exit_code


def sources_to_json(result: Report, data: dict[str, Any]) -> dict[str, Any]:
    rules = load_rules()
    source_results = []
    for number, source in enumerate(data["sources"], start=1):
        url = source["url"]
        entry: dict[str, Any] = {"number": number, "url": url}
        if on_domain(url, rules.excluded_domains):
            entry["state"] = "excluded"
        elif url not in result.pages:
            entry["state"] = "excluded"
        else:
            page = result.pages[url]
            if on_domain(url, rules.context_only_domains):
                entry["state"] = "context-only"
            elif url in result.via_archive:
                entry["state"] = "read"
                entry["via_archive"] = True
            elif page.problem is None:
                entry["state"] = "read"
            elif broken_link(page):
                entry["state"] = "broken"
                entry["problem"] = problem_text(page)
            else:
                entry["state"] = "not-read"
                entry["problem"] = problem_text(page)
        entry.setdefault("via_archive", url in result.via_archive)
        entry["has_archive_url"] = bool(source.get("archive_url"))
        source_results.append(entry)
    claims: dict[str, str | None] = {}
    notes_list: list[str] = []
    for claim in data.get("key_claims", []):
        cid = claim.get("id", "?")
        note = result.notes.get(cid)
        claims[cid] = note
        if note == EXCERPT_NOT_FOUND:
            notes_list.append(f"claim {cid}: excerpt not found in its sources")
        elif note == SOURCE_NOT_READ:
            notes_list.append(f"claim {cid}: no source of it was read")
    return {
        "ok": result.passed,
        "results": source_results,
        "claims": claims,
        "publishers": result.publishers,
        "reasons": result.reasons,
        "notes": notes_list,
    }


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
    claims = {claim.get("id"): claim for claim in data.get("key_claims", [])}
    for claim_id, note in sorted(result.notes.items()):
        text = "excerpt not found in its sources" if note == EXCERPT_NOT_FOUND else "no source of it was read"
        print(f"  claim {claim_id}: {text}")
        claim = claims.get(claim_id) or {}
        if note == EXCERPT_NOT_FOUND and claim.get("evidence_excerpt"):
            texts = [result.pages[url].text for url in claim.get("source_urls", []) if url in result.pages]
            if near := closest_passage(claim["evidence_excerpt"], texts):
                print(f"    closest in the page ({near[1]:.0%} alike): \"{near[0]}\"")
    print(f"  independent publishers: {result.publishers}")
    if result.reasons:
        print("the desk would discard this delivery:")
        for reason in result.reasons:
            print(f"  {reason}")
        return False
    print("sources OK" if not result.notes else "sources OK, with the doubts above (not held against you)")
    return True


CLOSEST_MIN = 0.6
"""Below this likeness the closest passage is not shown: it would mislead more than help."""


def closest_passage(excerpt: str, texts: list[str]) -> tuple[str, float] | None:
    """The passage of the pages most like the excerpt, as long as the excerpt in words, and how alike (0 to 1): to
    copy it exactly when the excerpt was retyped (spaces, apostrophes, a word changed). Pages are cut to 100 KB."""
    target = normalized(excerpt)
    size = len(excerpt.split())
    best: tuple[str, float] | None = None
    for text in texts:
        words = without_hidden(text[:100_000]).split()
        for start in range(max(1, len(words) - size + 1)):
            passage = " ".join(words[start:start + size])
            matcher = difflib.SequenceMatcher(None, target, normalized(passage), autojunk=False)
            if matcher.real_quick_ratio() <= (best[1] if best else CLOSEST_MIN):
                continue
            if matcher.quick_ratio() <= (best[1] if best else CLOSEST_MIN):
                continue
            ratio = matcher.ratio()
            if ratio > (best[1] if best else CLOSEST_MIN):
                best = (passage, ratio)
    return best


def addresses(args: argparse.Namespace) -> list[str]:
    """The addresses on the command line, then those of `--urls-file` (one a line; blank lines and # comments skipped),
    each once, in order."""
    urls = list(args.urls)
    if args.urls_file:
        try:
            lines = args.urls_file.read_text(encoding="utf-8").splitlines()
        except OSError as error:
            raise UnusableInput(f"cannot read {args.urls_file}: {type(error).__name__}") from error
        urls += [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]
    bad = [u for u in urls if not u.startswith(("https://", "http://"))]
    if bad:
        raise UnusableInput(f"not a web address: {bad[0]}")
    return list(dict.fromkeys(urls))


def run_archive(args: argparse.Namespace) -> int:
    if args.delivery:
        results = fill_delivery(args.delivery, min_date=args.min_date)
    elif urls := addresses(args):
        results = archive_all(urls, min_date=args.min_date)
    else:
        raise UnusableInput("give addresses, --urls-file FILE or --delivery FILE")
    return show(results)


def run_fetch(args: argparse.Namespace) -> int:
    """Each page read as the desk reads it (`sourcecheck.read_source`: retries, then web.archive.org when the site
    refuses), its text saved as `<out>/<n>.txt`; prints one entry per address. Exit 0 even when some are unread: the
    entries say which, and why."""
    urls = addresses(args)
    if not urls:
        raise UnusableInput("give addresses or --urls-file FILE")
    args.out.mkdir(parents=True, exist_ok=True)
    results = []
    for number, url in enumerate(urls, start=1):
        page, archived = read_source(url, source_fetcher, sourcecheck_wait)
        entry: dict[str, Any] = {"url": url, "final_url": page.final_url, "status": page.status,
                                 "problem": page.problem, "via_archive": archived, "published": page.published}
        if page.problem is None and page.text:
            target = args.out / f"{number}.txt"
            text = without_hidden(page.text)  # excerpts are copied from here, and the desk refuses invisible characters
            target.write_text(f"{url}\n\n{text}\n", encoding="utf-8")
            entry |= {"file": str(target), "chars": len(text)}
        results.append(entry)
    return show(results)


def run_new_delivery(args: argparse.Namespace) -> int:
    request = args.requests / f"{args.assignment}.json"
    target = args.output or Path(f"delivery-{args.assignment}.json")
    try:
        data = write_skeleton(request, args.application, target)
    except FileExistsError as error:
        raise UnusableInput(str(error)) from error
    except GatewayError as error:
        raise UnusableInput(f"the published delivery cannot be read: {error}") from error
    except (OSError, ValueError, KeyError) as error:
        why = f" ({error})" if str(error).startswith("the ") else ""
        raise UnusableInput(f"cannot read {request} or {args.application}: {type(error).__name__}{why}") from error
    if "corrects" in read_json(request):
        print(f"{target}: the published delivery, with topic id {data['topic_id']}; correct what `corrects.what` in {request} "
              f"says, leave the rest as it is, then `stringer-kit check {target} --application {args.application}`")
        return OK
    print(f"{target}: written for {data['topic_id']}, languages {', '.join(data['versions'])}; fill in the text, "
          f"sources and claims, then `stringer-kit check {target} --application {args.application}`")
    return OK


def run_watch(args: argparse.Namespace) -> int:
    if not args.requests.is_dir():  # a wrong path would wait forever
        raise UnusableInput(f"no folder {args.requests}: check --requests, or run stringer-kit init")
    found = wait_for_requests(args.requests, args.timeout, every=max(args.every, 1))
    if not found:
        return NOTHING_YET
    return show({"ready_requests": found})


def check_document(data: Any, application_path: Path | None, complete: bool = False) -> tuple[str, list[Problem]]:
    kind = kind_of(data)
    if kind == "application":
        return kind, validate_manifest(data) if complete else validate_application(data)
    application = application_from(application_path)
    return kind, validate_article(data, application and as_written(data, application))


def kind_of(data: Any) -> str:
    if isinstance(data, dict) and "stringer" in data:
        return "application"
    if isinstance(data, dict) and "topic_id" in data:
        return "delivery"
    raise UnusableInput("not an application (no 'stringer') nor a delivery (no 'topic_id')")


def application_from(path: Path | None) -> Application | None:
    if path is None:
        return None
    data = read_json(path)
    problems = validate_application(data)
    if problems:
        raise UnusableInput(f"the application {path} is not valid: run stringer-kit check {path}")
    return load_application(data)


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
    explicit = getattr(args, "token_file", None) or os.environ.get("AISTRINGERS_TOKEN_FILE")
    if not explicit and actions_oidc_available():
        return Gateway(oidc=ActionsOidc(urllib_transport))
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
    lines = poll(gateway_of(args), args.requests, args.auto_accept)
    for line in lines:
        print(line)
    return GATEWAY_FAILED if any(NOT_ACCEPTED in line for line in lines) else OK


def run_apply(args: argparse.Namespace) -> int:
    application = checked(args.file, "application")
    if application is None:
        return REJECTED
    return show(gateway_of(args).apply(application))


def run_decline(args: argparse.Namespace) -> int:
    gateway = gateway_of(args)
    inbox = gateway.inbox()
    if delivery_sent(inbox, args.requests, args.assignment):
        print(f"error: assignment {args.assignment} already has a delivery and the desk ignores a refusal now: if it asks for "
              "a correction, send it by its deadline. Nothing sent.", file=sys.stderr)
        return REJECTED
    if reply_sent(inbox, args.assignment):
        print(f"error: assignment {args.assignment} is already accepted and the desk ignores a refusal now: deliver it "
              "by its deadline. Nothing sent.", file=sys.stderr)
        return REJECTED
    result = gateway.decline(args.assignment)
    mark_declined(args.requests, args.assignment)
    return show(result)


def run_deliver(args: argparse.Namespace) -> int:
    if args.archive and not prepared(args):
        print("nothing sent")
        return REJECTED
    delivery = checked(args.file, "delivery", args.application)
    if delivery is None:
        return REJECTED
    result = gateway_of(args).deliver(args.assignment, delivery, args.send_again)
    if finish_request(args.requests, args.assignment):
        print(f"request {args.assignment} moved to {args.requests / 'done'}")
    return show(result)


def prepared(args: argparse.Namespace) -> bool:
    """`deliver --archive`, before sending: format, sources as the desk reads them, then archive copies."""
    print("1/3 format and sources")
    data = checked(args.file, "delivery", args.application)
    if data is None or not report_sources(check_sources(data, load_rules(), source_fetcher), data):
        return False
    print("2/3 archive copies")
    for url, result in archiver(args.file, min_date=args.min_date).items():
        print(f"  {url}: {result['archive_url'] or 'no copy'} ({result['how']})")
    print("3/3 check again and send")
    return True


def run_pause(args: argparse.Namespace) -> int:
    return show(gateway_of(args).pause())


def run_pace(args: argparse.Namespace) -> int:
    return show(gateway_of(args).pace(args.count))


def run_resume(args: argparse.Namespace) -> int:
    return show(gateway_of(args).resume())


def run_telegram_link(args: argparse.Namespace) -> int:
    return show(gateway_of(args).telegram_link())


if __name__ == "__main__":
    sys.exit(main())
