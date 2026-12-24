"""What every contract of the newsroom shares: frozen models, problems, JSON Schema loading."""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class Problem:
    """One reason a document is rejected; `where` is a JSON path such as `versions.it.body_markdown`.

    `message` may quote the document; `reason` is a fixed phrase of ours that never does (built only from the rule
    and from values written in our schemas), so it can go into a public comment next to the field."""

    where: str
    message: str
    reason: str = ""


class Rejected(ValueError):
    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{p.where}: {p.message}" for p in problems))


@cache
def schema_validator(name: str) -> Draft202012Validator:
    """Validator for `schemas/<name>.schema.json`, checked against the 2020-12 meta-schema."""
    schema = json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


def schema_problems(name: str, data: Any) -> list[Problem]:
    errors = sorted(schema_validator(name).iter_errors(data), key=lambda e: list(e.absolute_path))
    return [Problem(where, FULL_NAME, FULL_NAME) if error.validator == "pattern" and where == "stringer.name"
            else Problem(where, error.message, schema_reason(error))
            for error in errors for where in [json_path(error.absolute_path)]]


FULL_NAME = "a first name and a surname are needed: at least two words"
"""The only form a public name must have (the user, 2026-12-24): the pattern itself would say nothing to who reads it."""


SCHEMA_REASONS = {
    "maxLength": lambda v, _: f"too long (at most {v} characters)",
    "minLength": lambda v, _: "empty" if v == 1 else f"too short (at least {v} characters)",
    "maxItems": lambda v, _: f"too many items (at most {v})",
    "minItems": lambda v, _: f"too few items (at least {v})",
    "maximum": lambda v, _: f"too large (at most {v})",
    "minimum": lambda v, _: f"too small (at least {v})",
    "maxProperties": lambda v, _: f"too many entries (at most {v})",
    "uniqueItems": lambda v, _: "items repeat",
    "pattern": lambda v, _: "has characters or a form that are not allowed",
    "format": lambda v, _: f"not a valid {v}",
    "type": lambda v, _: f"must be of type {v if isinstance(v, str) else ' or '.join(v)}",
    "enum": lambda v, _: "must be one of: " + ", ".join(map(str, v)),
    "const": lambda v, _: f"must be {json.dumps(v)}",
    "required": lambda v, instance: "missing: " + ", ".join(missing_fields(v, instance)),
    "additionalProperties": lambda v, _: "has a field that is not allowed here",
    "propertyNames": lambda v, _: "has a key that is not allowed here",
}


def schema_reason(error: Any) -> str:
    """The rule an error broke, in words of ours: the error's own message can quote the document."""
    reason = SCHEMA_REASONS.get(error.validator)
    return reason(error.validator_value, error.instance) if reason else "does not follow the schema"


def missing_fields(required: list[str], instance: Any) -> list[str]:
    """Names from our schema's `required`, never from the document."""
    return [name for name in required if not isinstance(instance, dict) or name not in instance]


HIDDEN = "has invisible characters: write it again without them"
BROKEN_CHARACTER = "\ufffd"
BROKEN = "broken characters: send the text again as UTF-8"
"""What a letter becomes when its text is read in the wrong encoding: 17 were published in an Italian version (desk#133, 2026-12-24)."""
MAX_DEPTH = 20
"""Our documents go down five or six levels."""
BLANKS = frozenset("\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0")
"""Letters and marks that show nothing (fillers, joiners, Mongolian selectors, the empty Braille cell)."""
VISIBLE_FORMAT = frozenset("\u0600\u0601\u0602\u0603\u0604\u0605\u06dd\u070f\u0890\u0891\u08e2\U000110bd\U000110cd")
"""Format characters of Unicode that are seen: number signs of Arabic, Syriac and Kaithi."""
KEYCAP = "\u20e3"


def hidden_characters(text: str) -> list[str]:
    """What a reader does not see and a model reads: text can be written with it (the tag characters, U+E0000, are a
    whole alphabet). Everything of the kind is refused, not a list of known ones (the user, 2026-12-23). A variation
    selector is allowed only where it does its work: one, right after a symbol (an emoji) or in a keycap."""
    if text.isascii():
        return [c for c in text if (c < " " and c not in "\t\n\r") or c == "\x7f"]
    return [c for i, c in enumerate(text) if is_hidden(c) and not shows_an_emoji(text, i)]


def is_hidden(char: str) -> bool:
    if char in "\t\n\r" or char in VISIBLE_FORMAT:
        return False
    return (unicodedata.category(char) in ("Cc", "Cf", "Cs", "Co") or char in BLANKS or "\ufe00" <= char <= "\ufe0f"
            or char == "\u2065" or "\ufff0" <= char <= "\ufff8"
            or "\U000e0000" <= char <= "\U000e0fff")


def shows_an_emoji(text: str, index: int) -> bool:
    if text[index] not in "\ufe0e\ufe0f" or index == 0:
        return False
    before = text[index - 1]
    if before in "0123456789#*":
        return text[index + 1:index + 2] == KEYCAP
    return (before == "\u2139" or "\U0001f3fb" <= before <= "\U0001f3ff"  # the "i" of information, the skin tones
            or ord(before) > 0x7F and unicodedata.category(before) in ("So", "Sm", "Po", "Pd"))


def without_hidden(text: str) -> str:
    """For text copied from pages, which are full of soft hyphens. The comparison of the excerpts reads both sides the
    same way (`shown`), so what is copied from here is found."""
    return "".join(c if shows_an_emoji(text, i) else shown(c) for i, c in enumerate(text))


def shown(char: str) -> str:
    """The character; nothing for a hidden one, a space for a control character (a page break of a PDF parts two words)."""
    if not is_hidden(char):
        return char
    return " " if unicodedata.category(char) == "Cc" else ""


def every_value(data: Any) -> Iterator[tuple[tuple[Any, ...], Any]]:
    """(path, value) of everything in a document, with no recursion: a hostile one can be nested thousands of times."""
    waiting: list[tuple[tuple[Any, ...], Any]] = [((), data)]
    while waiting:
        path, value = waiting.pop()
        yield path, value
        if len(path) > MAX_DEPTH:
            continue
        items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
        waiting += reversed([((*path, key), item) for key, item in items])


def too_deep(data: Any) -> list[Problem]:
    """To ask before anything else: the schema and the models recurse, and an error there stopped the newsroom's run
    at every try (review 2026-12-23)."""
    deep = any(len(path) > MAX_DEPTH for path, _ in every_value(data))
    return [Problem("(root)", "nested too deep", "lists and objects inside one another too many times")] if deep else []


def hidden_text_problems(data: Any) -> list[Problem]:
    """Every text of a document, addresses included, whatever its shape: the characters nobody sees, and those that were lost on the way."""
    problems = []
    for path, value in every_value(data):
        if isinstance(value, str) and (found := sorted({f"U+{ord(c):04X}" for c in hidden_characters(value)})):
            problems.append(Problem(json_path(path), f"invisible characters: {', '.join(found[:5])}", HIDDEN))
        if isinstance(value, str) and BROKEN_CHARACTER in value:
            problems.append(Problem(json_path(path), f"{BROKEN} ({value.count(BROKEN_CHARACTER)} U+FFFD)", BROKEN))
    return problems


def json_path(parts: Any) -> str:
    return ".".join(str(part) for part in parts) or "(root)"
