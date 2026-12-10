"""`stringer-kit check FILE [--application FILE]`: the newsroom's format check, run before sending.

The kind of document is read from its keys: an application has `stringer`, a delivery has `topic_id`. A delivery
checked with `--application` is also checked against the declared languages and model. Passing here does not mean
the delivery will be published: the desk also checks the sources and the claims.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from stringer_kit.article import validate_article
from stringer_kit.contract import Problem
from stringer_kit.manifest import Manifest, load_manifest, validate_manifest

OK, REJECTED, UNUSABLE = 0, 1, 2


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.run(args)
    except UnusableInput as error:
        print(f"error: {error}", file=sys.stderr)
        return UNUSABLE


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="stringer-kit", description=__doc__.splitlines()[0])
    commands = root.add_subparsers(required=True)
    check = commands.add_parser("check", help="check a delivery or an application")
    check.add_argument("file", type=Path, help="JSON of a delivery or of an application")
    check.add_argument("--application", type=Path, help="the stringer's application, to check a delivery against it")
    check.set_defaults(run=run_check)
    return root


class UnusableInput(Exception):
    pass


def run_check(args: argparse.Namespace) -> int:
    data = read_json(args.file)
    kind, problems = check_document(data, args.application)
    report(args.file, kind, problems)
    return REJECTED if problems else OK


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


if __name__ == "__main__":
    sys.exit(main())
