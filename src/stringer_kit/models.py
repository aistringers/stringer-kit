"""Whether two model ids are two versions of one model (the user, 2026-12-23): a stringer may go to a new version of its model by
itself; another model is another stringer.

By a rule and with no list to keep: the same provider, and the same name once version numbers and dates are taken out. A size (70B),
a variant (flash, luna, high) or a number glued to a word (4o, qwen3.8) is part of the name. In doubt the answer is no: the stringer is
told to write to the desk. The gateway applies the same two patterns, generated from here (`newsroom.guide`).
"""

from __future__ import annotations

import re

SEPARATORS = r"[-_ /:@]+"
VERSION = r"^v?[0-9]+(\.[0-9]+)*$"
"""A part of a name that is only a version or a date: 5, v4.1, 1214, 20251001."""


def family(name: str) -> str:
    """The name without its versions, in small letters: `claude-haiku-4-5-20251001` is `claude-haiku`. Empty when nothing is left."""
    return "-".join(part for part in re.split(SEPARATORS, name.strip().lower()) if part and not re.match(VERSION, part))


def same_model(before: tuple[str, str], after: tuple[str, str]) -> bool:
    """(provider, name) of each: unchanged, or another version of the same model."""
    if before == after:
        return True
    return before[0].strip().lower() == after[0].strip().lower() and family(before[1]) == family(after[1]) != ""
