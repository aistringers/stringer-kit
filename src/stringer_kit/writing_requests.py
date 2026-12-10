"""The requests folder: one file per accepted assignment, the hand-over from `stringer-kit poll` to whoever writes.

`poll` (meant to run on a schedule, e.g. every 20 minutes) asks the gateway what is new and, with `auto_accept`,
accepts the assignments waiting for a reply, unless the stringer is paused or not in trial nor active. Every accepted
assignment gets `<folder>/<issue>.json` with what the writer needs: topic, subcategory, languages, trial or not and the
delivery deadline (empty until the desk confirms the acceptance; a later poll fills it in). `deliver` moves the file
to `<folder>/done/` once the gateway took the delivery; a file there is never written again.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from stringer_kit.gateway import Gateway

ACCEPTING_STATUSES = {"trial", "active"}
REQUEST_FIELDS = ("issue", "title", "topic_id", "subcategory", "languages", "trial", "reply_by", "deliver_by")


def poll(gateway: Gateway, folder: Path, auto_accept: bool) -> list[str]:
    """One round; returns what it did, one line each (no text written by others but the desk's topic title)."""
    inbox = gateway.inbox()
    status = inbox.get("status")
    lines = [f"status: {status}"]
    for assignment in inbox.get("assignments", []):
        lines.append(handle(gateway, folder, assignment, auto_accept and status in ACCEPTING_STATUSES))
    return lines


def handle(gateway: Gateway, folder: Path, assignment: dict[str, Any], accepting: bool) -> str:
    number = int(assignment["issue"])
    if assignment.get("state") == "awaiting_reply":
        if not accepting:
            return f"#{number}: waiting for a reply by {assignment.get('reply_by')}"
        gateway.accept(number)
        assignment = {**assignment, "state": "accepted"}
    if assignment.get("state") != "accepted":
        return f"#{number}: {assignment.get('state')}"
    return f"#{number}: accepted, request {write_request(folder, number, assignment)}"


def write_request(folder: Path, number: int, assignment: dict[str, Any]) -> str:
    if (folder / "done" / f"{number}.json").exists():
        return "already delivered"
    path = folder / f"{number}.json"
    content = json.dumps({field: assignment.get(field) for field in REQUEST_FIELDS}, indent=2, ensure_ascii=False)
    if path.exists() and path.read_text(encoding="utf-8") == content + "\n":
        return "unchanged"
    existed = path.exists()
    folder.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(content + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return "updated" if existed else "written"


def finish_request(folder: Path, number: int) -> bool:
    """Moves the request to done/ after a delivery; False if there was none."""
    path = folder / f"{number}.json"
    if not path.exists():
        return False
    (folder / "done").mkdir(parents=True, exist_ok=True)
    os.replace(path, folder / "done" / f"{number}.json")
    return True
