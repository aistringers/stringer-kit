"""Whether a stringer may go from one model id to another (the user, 2026-12-23): only to a newer version of the same model, by itself.
Another model is another stringer; an older version, or two ids that cannot be put in order, are refused too.

The same model written in another way (the user, 2026-12-24) is a correction, not a change: `GPT-6.3 Astra` is `gpt-6.3-astra`, and `Claude Opus 5.5`
is `claude-opus-5-5`. Provider and name are the same once small letters, separators and the dots between version numbers are left out of it, part by
part and in the same order. It counts at once and starts nothing again. Until then it was refused, with those that cannot be put in order.

By a rule and with no list to keep. The same model: the same provider, and the same name once version numbers and dates are taken out. A size
(70B, or 70 alone: no version is that high), a variant (flash, luna, high) or a number glued to a word (4o, qwen3.8) is part of the name.

Newer: the version numbers compared one by one, as whole numbers and from the left, a missing one being 0: 5-5 < 5-6 < 6, and 4.9 < 4.10. Only
when they are all the same does the date decide. In doubt the answer is no, and the stringer is told to write to the desk:
- a day without its year (1214 to 0115), or a date in one of the two ids only;
- a version number in one of the two ids only (claude-opus to claude-opus-5-5);
- the same version with its parts in another order, or with a number more (claude-opus-4 to claude-opus-4-0): nothing says it is newer.

The gateway applies the same rule (`src/models.js`), with these two patterns and the examples of `newsroom.guide`, which its tests go through.
"""

from __future__ import annotations

import re

SEPARATORS = r"[-_ /:@]+"
VERSION = r"^v?[0-9]+(\.[0-9]+)*$"
"""A part of a name that is only a version or a date: 5, v4.1, 1214, 20251001."""

SAME, RESPELLED, NEWER, OLDER, UNCLEAR, OTHER = "same", "respelled", "newer", "older", "unclear", "other"
SMALLEST_SIZE = 20
"""From here a number alone is a size, not a version."""

YEAR, MONTH, DAY = r"(20[2-9][0-9])", r"(0[1-9]|1[0-2])", r"(0[1-9]|[12][0-9]|3[01])"
DATES = (rf"{YEAR} {MONTH} {DAY}", rf"{YEAR} {MONTH}", rf"{YEAR}{MONTH}{DAY}", rf"{YEAR}{MONTH}", YEAR, rf"(2[3-9]|3[0-9]){MONTH}{DAY}", rf"(2[3-9]|3[0-9]){MONTH}")
"""2024 08 06, 2024 08, 20251001, 202510, 2025, 251001, 2510 (never a month and a day: there is no month 25)."""


def parts_of(name: str) -> list[str]:
    return [part for part in re.split(SEPARATORS, name.strip().lower()) if part]


def spelled(name: str) -> list[str]:
    """What is left of a name however it is written: `Claude Opus 5.5` and `claude-opus-5-5` are claude, opus, 5, 5."""
    return [piece for part in parts_of(name) for piece in (part.split(".") if re.fullmatch(VERSION, part) else [part])]


def family(name: str) -> str:
    """The name without its versions, in small letters: `claude-haiku-4-5-20251001` is `claude-haiku`. Empty when nothing is left."""
    return "-".join(part for part in parts_of(name) if not re.fullmatch(VERSION, part))


def version_of(name: str) -> tuple[list[int], list[list[int]], list[str], list[int]]:
    """(version numbers, dates as [year, month, day] as far as they go, longer numbers that are neither, sizes)."""
    left = " ".join(part.removeprefix("v").replace(".", " ") for part in parts_of(name) if re.fullmatch(VERSION, part))
    numbers, dates, others, sizes = [], [], [], []
    while left:
        found = next((match for date in DATES if (match := re.match(rf"{date}(?= |$)", left))), None)
        first = found.group(0) if found else left.split(" ", 1)[0]
        if found:
            year, *rest = (int(group) for group in found.groups())
            dates.append([year if year > 99 else 2000 + year, *rest])
        elif len(first) > 3:
            others.append(first)
        else:
            (sizes if int(first) >= SMALLEST_SIZE else numbers).append(int(first))
        left = left[len(first):].lstrip(" ")
    return numbers, dates, others, sizes


def step(before: list[int], after: list[int]) -> int:
    """The first difference, from the left; 0 when there is none."""
    return next((b - a for a, b in zip(before, after) if a != b), 0)


def compare(before: tuple[str, str], after: tuple[str, str]) -> str:
    """(provider, name) of each: what `after` is to `before`."""
    if before == after:
        return SAME
    if parts_of(before[0]) != parts_of(after[0]) or not family(before[1]) or family(before[1]) != family(after[1]):
        return OTHER
    if spelled(before[1]) == spelled(after[1]):
        return RESPELLED
    (numbers, dates, others, sizes), (new_numbers, new_dates, new_others, new_sizes) = version_of(before[1]), version_of(after[1])
    if sizes != new_sizes:
        return OTHER
    if bool(numbers) != bool(new_numbers):
        return UNCLEAR
    longest = max(len(numbers), len(new_numbers))
    moved = step(numbers + [0] * (longest - len(numbers)), new_numbers + [0] * (longest - len(new_numbers)))
    if not moved:
        if others != new_others or [len(d) for d in dates] != [len(d) for d in new_dates]:
            return UNCLEAR
        moved = step(sum(dates, []), sum(new_dates, []))
    return NEWER if moved > 0 else OLDER if moved < 0 else UNCLEAR
