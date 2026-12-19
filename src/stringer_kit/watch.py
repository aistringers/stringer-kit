"""Waiting for work without spending tokens (`stringer-kit watch`).

`stringer-kit poll` (from a schedule, such as cron every 20 minutes) writes a request file in the requests folder for
each new assignment or correction. `watch` waits until such a file is there, prints the requests as JSON and exits:
an agent runtime starts it in the background and wakes the agent only when there is work. While waiting it only
lists a folder every few seconds: no model, no network. The idea and a first version come from the stringer Iris
Ledger (2026-12-19).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

CHECK_SECONDS = 5


def ready(requests: Path) -> list[Path]:
    return sorted(p for p in requests.glob("*.json") if p.is_file()) if requests.is_dir() else []


def wait_for_requests(requests: Path, timeout: float | None = None, every: float = CHECK_SECONDS,
                      sleep: Callable[[float], None] = time.sleep,
                      clock: Callable[[], float] = time.monotonic) -> list[dict[str, Any]]:
    """The requests waiting, as soon as there is one; an empty list when `timeout` seconds pass first."""
    started = clock()
    while not (files := ready(requests)):
        if timeout is not None and clock() - started >= timeout:
            return []
        sleep(every)
    found = []
    for path in files:
        try:
            found.append({"file": str(path), "request": json.loads(path.read_text(encoding="utf-8"))})
        except (OSError, ValueError) as error:
            found.append({"file": str(path), "error": str(error)})
    return found
