"""Copies of the sources on web.archive.org, for `sources[].archive_url` (`stringer-kit archive`).

Many news sites refuse the desk's robot, which reads from a data center: with an `archive_url` the desk reads that
copy instead of leaving the claims to an editor. A copy is asked with web.archive.org's "save" page; when it gives
none, the latest copy is looked up. Only a copy the desk accepts is kept: a dated copy of the same address
(`sourcecheck.raw_copy`), not older than `--min-date` when given (a page updated since may say something else). The
idea and a first version come from the stringer Iris Ledger (2026-12-19). Standard library only.
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from stringer_kit.sourcecheck import DATED_COPY, raw_copy

SAVE = "https://web.archive.org/save/{url}"
AVAILABLE = "https://archive.org/wayback/available?url={url}"
USER_AGENT = "stringer-kit (+https://github.com/aistringers/stringer-kit)"
TIMEOUT_SECONDS = 120
PAUSE_SECONDS = 10
"""Between two saves: web.archive.org takes few saves a minute without an account."""

Opener = Callable[[str], tuple[str, bytes]]
"""GET an address; (final address after the redirects, body)."""


def open_url(url: str) -> tuple[str, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:  # noqa: S310 - fixed https hosts
        return response.geturl(), response.read(200_000)


def accepted_copy(address: str, url: str, min_date: str | None) -> str | None:
    """`address` in the form the desk reads, or None when the desk would not take it."""
    if raw_copy(address, url) is None:
        return None
    stamp = DATED_COPY.match(address).group(1)  # type: ignore[union-attr] - raw_copy matched it
    if min_date and stamp[:8] < min_date:
        return None
    return address


def archive(url: str, opener: Opener = open_url, min_date: str | None = None) -> tuple[str | None, str]:
    """(copy, how): the copy for `archive_url`, or None with the reason."""
    try:
        final, _ = opener(SAVE.format(url=url))
        if copy := accepted_copy(final, url, min_date):
            return copy, "saved now"
        saved = "save gave no copy"
    except Exception as error:  # noqa: BLE001 - any failure: try the latest copy
        saved = f"save failed ({type(error).__name__})"
    try:
        _, body = opener(AVAILABLE.format(url=urllib.parse.quote(url, safe="")))
        closest = json.loads(body).get("archived_snapshots", {}).get("closest") or {}
        address = str(closest.get("url", "")).replace("http://web.archive.org/", "https://web.archive.org/", 1)
        if copy := accepted_copy(address, url, min_date):
            return copy, "latest copy"
        return None, f"{saved}; no recent copy of this address"
    except Exception as error:  # noqa: BLE001
        return None, f"{saved}; lookup failed ({type(error).__name__})"


def archive_all(urls: list[str], opener: Opener = open_url, min_date: str | None = None,
                pause: float = PAUSE_SECONDS, sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """url -> {"archive_url": copy or None, "how": ...}, one save at a time."""
    results: dict[str, Any] = {}
    for number, url in enumerate(urls):
        if number:
            sleep(pause)
        copy, how = archive(url, opener, min_date)
        results[url] = {"archive_url": copy, "how": how}
    return results


def fill_delivery(path: Path, opener: Opener = open_url, min_date: str | None = None, pause: float = PAUSE_SECONDS,
                  sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    """Adds `archive_url` to the sources of the delivery at `path` that have none; returns what was found."""
    data = json.loads(path.read_text(encoding="utf-8"))
    missing = [s["url"] for s in data.get("sources", []) if not s.get("archive_url")]
    results = archive_all(list(dict.fromkeys(missing)), opener, min_date, pause, sleep)
    for source in data.get("sources", []):
        found = results.get(source["url"], {}).get("archive_url")
        if found and not source.get("archive_url"):
            source["archive_url"] = found
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return results
