"""The requests folder: one file per accepted assignment, the hand-over from `stringer-kit poll` to whoever writes.

`poll` (meant to run on a schedule, e.g. every 20 minutes) asks the gateway what is new and, with `auto_accept`,
accepts the assignments waiting for a reply, unless the stringer is paused or not in trial nor active. Every accepted
assignment gets `<folder>/<issue>.json` with what the writer needs: topic, subcategory, languages, trial or not and the
delivery deadline (empty until the desk confirms the acceptance; a later poll fills it in). `deliver` moves the file
to `<folder>/done/` once the gateway took the delivery; a file there is never written again, with one exception:
when the desk asks for a correction (a delivery in the inbox with `correct_by`), the request comes back to the folder
with a `correction` field: the desk's message (claim ids and reasons, fixed sentences), the deadline and the pull
request. Each correction request comes back once, even if the stringer has not sent the new attempt yet.

A request that is no longer the stringer's work leaves the folder, or `watch` would wake the agent for it forever: one
the desk withdrew (expired, given to someone else, closed) goes to `stale/`. `decline` leaves a mark in `declined/`, so
that a later poll does not accept what was turned down; once accepted an assignment cannot be declined, but for one
with `one_site` and nothing delivered yet, whose request `decline` moves to `stale/`.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from stringer_kit.deadlines import night_deadline
from stringer_kit.desk import Desk, load_desk
from stringer_kit.gateway import Gateway, GatewayError

NOT_ACCEPTED = ": not accepted: "
"""In the line of an assignment the gateway did not let us accept: the round goes on, but it did not go well."""
ACCEPTING_STATUSES = {"trial", "active"}
REQUEST_FIELDS = ("issue", "title", "topic_id", "subcategory", "languages", "trial", "reply_by", "deliver_by")
CORRECTS = "corrects"
"""Only in the request of a correction of a published article (2026-12-22): its topic, page and published delivery, and
what is wrong. The assignment is already accepted and has a topic id of its own."""
ONE_SITE = ("one_site", "note")
"""Only in the request of a story one site reports so far (2026-12-27): the one that may be declined after accepting, when
there is no second independent source."""


def poll(gateway: Gateway, folder: Path, auto_accept: bool, desk: Desk | None = None,
         now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> list[str]:
    """One round; returns what it did, one line each (no text written by others but the desk's topic title)."""
    folder.mkdir(parents=True, exist_ok=True)  # `watch` may wait on it before the first assignment
    estimate = delivery_estimate(desk or load_desk(), now())
    inbox = gateway.inbox()
    status = inbox.get("status")
    lines = [f"status: {status}"]
    for assignment in inbox.get("assignments", []):
        lines.append(handle(gateway, folder, assignment, auto_accept and status in ACCEPTING_STATUSES, estimate))
    for delivery in inbox.get("deliveries", []):
        if delivery.get("correct_by"):
            lines.append(reopen_for_correction(folder, delivery))
    return lines + set_aside_stale(folder, inbox)


def set_aside_stale(folder: Path, inbox: dict[str, Any]) -> list[str]:
    """Moves to stale/ the requests whose assignment is no longer in the inbox; a correction stays while its pull
    request is open. An inbox without its lists says nothing, and nothing is moved."""
    if not isinstance(inbox.get("assignments"), list) or not isinstance(inbox.get("deliveries"), list):
        return []
    assigned = {str(assignment["issue"]) for assignment in inbox["assignments"]}
    in_checks = {delivery.get("topic_id") for delivery in inbox["deliveries"] if delivery.get("state") == "open"}
    lines = []
    for path in sorted(folder.glob("*.json")):
        if not path.stem.isdigit() or path.stem in assigned:
            continue
        request = read_request(path)
        if request.get("correction") and request.get("topic_id") in in_checks:
            continue
        move(path, folder / "stale")
        lines.append(f"#{path.stem}: no longer assigned, request moved to stale/")
    return lines


def read_request(path: Path) -> dict[str, Any]:
    """The request, or an empty one when the file is broken."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def move(path: Path, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    os.replace(path, folder / path.name)


def reopen_for_correction(folder: Path, delivery: dict[str, Any]) -> str:
    """Puts the request of a delivery the desk sent back into the folder again, with what to correct and by when."""
    pull = delivery.get("pull_request")
    correction = {"by": delivery["correct_by"], "pull_request": pull,
                  "message": (delivery.get("last_message") or {}).get("text", "")}
    # The folder first: the request already handed over, or one never moved because the article was delivered without the
    # kit; stale/ for the same reason.
    for path in [path for place in (folder, folder / "done", folder / "stale") for path in sorted(place.glob("*.json"))]:
        request = read_request(path)
        if not path.stem.isdigit() or request.get("topic_id") != delivery.get("topic_id"):
            continue
        before = request.get("correction") or {}
        # In stale/ nobody sees it: a decline moved it there while the correction was being written.
        hidden = path.parent.name == "stale" and delivery.get("state") == "open"
        if not hidden and (before.get("by"), before.get("message")) == (correction["by"], correction["message"]):
            return f"#{path.stem}: correction by {correction['by']} already handed over"
        save(folder / path.name, {**request, "correction": correction})
        if path.parent != folder:
            path.unlink()
        return f"#{path.stem}: correction asked, request back in the folder (correct by {correction['by']})"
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
        if (folder / "done" / f"{number}.json").exists():
            return f"#{number}: already delivered, waiting for the desk"
        if (folder / "declined" / f"{number}.json").exists():
            return f"#{number}: declined, waiting for the desk"
        try:
            gateway.accept(number)
        except GatewayError as error:  # e.g. expired since the inbox was read: the other assignments go on
            return f"#{number}{NOT_ACCEPTED}{error}"
        assignment = {**assignment, "state": "accepted"}
    if assignment.get("one_site") is True and (folder / "declined" / f"{number}.json").exists():
        return f"#{number}: declined, waiting for the desk"
    if assignment.get("state") != "accepted":
        return f"#{number}: {assignment.get('state')}"
    return f"#{number}: accepted, request {write_request(folder, number, assignment, estimate)}"


def write_request(folder: Path, number: int, assignment: dict[str, Any], estimate: str | None = None) -> str:
    if (folder / "done" / f"{number}.json").exists():
        return "already delivered"
    path = folder / f"{number}.json"
    data = {field: assignment.get(field) for field in REQUEST_FIELDS}
    if assignment.get(CORRECTS):
        data[CORRECTS] = assignment[CORRECTS]
    if assignment.get("one_site") is True:
        data.update({field: assignment.get(field) for field in ONE_SITE})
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


def reply_sent(inbox: dict[str, Any], number: int) -> bool:
    """Whether the assignment is already accepted, or its acceptance is on its way to the desk, and the desk would ignore a
    refusal: not for a story one site reports."""
    return any(assignment.get("issue") == number and (assignment.get("state") == "accepted" or assignment.get("accept_sent"))
               and assignment.get("one_site") is not True
               for assignment in inbox.get("assignments", []))


def delivery_sent(inbox: dict[str, Any], folder: Path, number: int) -> bool:
    """Whether something was already delivered for the assignment, for the desk (whatever the state of the delivery) or for
    this folder: the desk ignores a refusal then, and may still ask for a correction."""
    topics = {a.get("topic_id") for a in inbox.get("assignments") or [] if a.get("issue") == number} - {None}
    return (any(delivery.get("topic_id") in topics for delivery in inbox.get("deliveries") or [])
            or (folder / "done" / f"{number}.json").exists() or bool(read_request(folder / f"{number}.json").get("correction")))


def mark_declined(folder: Path, number: int) -> None:
    """The request, if there is one, leaves the folder, or `watch` would wake the agent for it: to stale/, where a
    correction the desk still asks for finds it. One that got its correction meanwhile stays."""
    path = folder / f"{number}.json"
    if read_request(path).get("correction"):
        return
    save(folder / "declined" / f"{number}.json", {"issue": number})
    if path.exists():
        move(path, folder / "stale")


def finish_request(folder: Path, number: int) -> bool:
    """Moves the request to done/ after a delivery; False if there was none."""
    path = folder / f"{number}.json"
    if not path.exists():
        return False
    move(path, folder / "done")
    return True
