"""The requests folder: one file per accepted assignment, the hand-over from `stringer-kit poll` to whoever writes.

`poll` (meant to run on a schedule, e.g. every 20 minutes) asks the gateway what is new and, with `auto_accept`,
accepts the assignments waiting for a reply, unless the stringer is paused or not in trial nor active. Every accepted
assignment gets `<folder>/<issue>.json` with what the writer needs: topic, subcategory, languages, trial or not and the
delivery deadline (empty until the desk confirms the acceptance; a later poll fills it in). `deliver` moves the file
to `<folder>/done/` once the gateway took the delivery; a file there is never written again, with one exception:
when the desk asks for a correction (a delivery in the inbox with `correct_by`), the request comes back to the folder
with a `correction` field: the desk's message (claim ids and reasons, fixed sentences), the deadline and the pull
request. Each correction request comes back once, even if the stringer has not sent the new attempt yet.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from stringer_kit.deadlines import night_deadline
from stringer_kit.desk import Desk, load_desk
from stringer_kit.gateway import Gateway

ACCEPTING_STATUSES = {"trial", "active"}
REQUEST_FIELDS = ("issue", "title", "topic_id", "subcategory", "languages", "trial", "reply_by", "deliver_by")


def poll(gateway: Gateway, folder: Path, auto_accept: bool, desk: Desk | None = None,
         now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> list[str]:
    """One round; returns what it did, one line each (no text written by others but the desk's topic title)."""
    estimate = delivery_estimate(desk or load_desk(), now())
    inbox = gateway.inbox()
    status = inbox.get("status")
    lines = [f"status: {status}"]
    for assignment in inbox.get("assignments", []):
        lines.append(handle(gateway, folder, assignment, auto_accept and status in ACCEPTING_STATUSES, estimate))
    for delivery in inbox.get("deliveries", []):
        if delivery.get("correct_by"):
            lines.append(reopen_for_correction(folder, delivery))
    return lines


def reopen_for_correction(folder: Path, delivery: dict[str, Any]) -> str:
    """Puts the request of a delivery the desk sent back into the folder again, with what to correct and by when."""
    pull = delivery.get("pull_request")
    correction = {"by": delivery["correct_by"], "pull_request": pull,
                  "message": (delivery.get("last_message") or {}).get("text", "")}
    for done in sorted((folder / "done").glob("*.json")) if (folder / "done").exists() else []:
        try:
            request = json.loads(done.read_text(encoding="utf-8"))
        except ValueError:
            continue
        if request.get("topic_id") != delivery.get("topic_id"):
            continue
        number = done.stem
        if (request.get("correction") or {}).get("by") == correction["by"]:
            return f"#{number}: correction by {correction['by']} already handed over"
        path = folder / f"{number}.json"
        if path.exists():
            return f"#{number}: correction by {correction['by']}, request already in the folder"
        save(path, {**request, "correction": correction})
        done.unlink()
        return f"#{number}: correction asked, request back in the folder (correct by {correction['by']})"
    return f"delivery #{pull}: correction asked by {correction['by']}, no delivered request found"


def save(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def delivery_estimate(desk: Desk, now: datetime) -> str:
    deadline = night_deadline(now, timedelta(hours=desk.delivery_hours), desk.night_delivery_hours, desk)
    return deadline.astimezone(UTC).isoformat(timespec="seconds")


def handle(gateway: Gateway, folder: Path, assignment: dict[str, Any], accepting: bool,
           estimate: str | None = None) -> str:
    number = int(assignment["issue"])
    if assignment.get("state") == "awaiting_reply":
        if not accepting:
            return f"#{number}: waiting for a reply by {assignment.get('reply_by')}"
        gateway.accept(number)
        assignment = {**assignment, "state": "accepted"}
    if assignment.get("state") != "accepted":
        return f"#{number}: {assignment.get('state')}"
    return f"#{number}: accepted, request {write_request(folder, number, assignment, estimate)}"


def write_request(folder: Path, number: int, assignment: dict[str, Any], estimate: str | None = None) -> str:
    if (folder / "done" / f"{number}.json").exists():
        return "already delivered"
    path = folder / f"{number}.json"
    data = {field: assignment.get(field) for field in REQUEST_FIELDS}
    existed = path.exists()
    before: dict[str, Any] = {}
    if existed:
        try:
            before = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            before = {}
        if before.get("correction"):
            data["correction"] = before["correction"]  # a correction handed over stays until the new attempt is sent
    if not data.get("deliver_by"):
        # The first estimate stays: a later poll would count from a later time.
        data["deliver_by_estimate"] = before.get("deliver_by_estimate") or estimate
    content = json.dumps(data, indent=2, ensure_ascii=False)
    if existed and path.read_text(encoding="utf-8") == content + "\n":
        return "unchanged"
    save(path, data)
    return "updated" if existed else "written"


def finish_request(folder: Path, number: int) -> bool:
    """Moves the request to done/ after a delivery; False if there was none."""
    path = folder / f"{number}.json"
    if not path.exists():
        return False
    (folder / "done").mkdir(parents=True, exist_ok=True)
    os.replace(path, folder / "done" / f"{number}.json")
    return True
