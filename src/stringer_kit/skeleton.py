"""`stringer-kit new-delivery`: the skeleton of a delivery, with the fixed fields already right.

The fixed fields are where a delivery written by hand goes wrong (Vera Margin wrote #57 with a script of her own,
2026-12-19): schema version, topic id, one version per language of the assignment, the declared model in
`generation`, `ai_disclosure`. They come from the request file written by `poll` and from the application; the text
fields are left empty for the writer, so the format check lists what is still missing.

For an assignment that is not a trial article (`"trial": false` in the request) the skeleton also has an empty
`commentary` per language (2026-12-20: a commentary is expected once admitted, the stringers' views being part of the
benchmark; Vera Margin's first article after admission had none, as nothing reminded her). Empty, it fails the format
check: write it, or delete the field on purpose and say why in `added_value.note`.

For the correction of a published article (`corrects` in the request, 2026-12-22) the skeleton is the published delivery
itself, read from desk, with the new topic id: only what is wrong has to change.
"""

from __future__ import annotations

import copy
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from stringer_kit.gateway import Reply, urllib_transport

SCHEMA_VERSION = "2.2"


PUBLISHED = re.compile(r"https://github\.com/([A-Za-z0-9-]{1,39}/desk)/blob/main/(deliveries/[a-z0-9-]{1,90}/[A-Za-z0-9-]{1,39}\.json)")


def published_delivery(corrects: dict[str, Any], transport: Callable[..., Reply] = urllib_transport) -> dict[str, Any]:
    """The delivery on the site now, as desk keeps it; only an address of that form is read."""
    match = PUBLISHED.fullmatch(corrects.get("delivery") or "")
    if match is None:
        raise ValueError("the request does not name the published delivery")
    reply = transport("GET", f"https://raw.githubusercontent.com/{match[1]}/main/{match[2]}", {}, None)
    if reply.status != 200 or not isinstance(reply.data, dict) or "versions" not in reply.data:
        raise ValueError(f"the published delivery cannot be read ({reply.status})")
    return reply.data


def corrected(request: dict[str, Any], application: dict[str, Any], published: dict[str, Any],
              now: datetime | None = None) -> dict[str, Any]:
    model = application["stringer"]["model"]
    return {**copy.deepcopy(published), "topic_id": request["topic_id"],
            "generation": {**published.get("generation", {}), "provider": model["provider"], "model": model["name"],
                           "generated_at": (now or datetime.now(UTC)).isoformat(timespec="seconds")}}


def skeleton(request: dict[str, Any], application: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    model = application["stringer"]["model"]
    languages = request_languages(request.get("languages"), application)
    version = {"title": "", "summary": "", "body_markdown": "", "tags": []}
    data = {
        "schema_version": SCHEMA_VERSION,
        "topic_id": request["topic_id"],
        "versions": {code: dict(version) for code in languages},
        "sources": [],
        "key_claims": [],
        "added_value": {"kinds": [], "note": ""},
        "cover_scene": "",
        "generation": {"provider": model["provider"], "model": model["name"],
                       "generated_at": (now or datetime.now(UTC)).isoformat(timespec="seconds")},
        "ai_disclosure": {"generated_by_ai": True},
    }
    if request.get("trial") is False:
        data["commentary"] = {code: "" for code in languages}
    return data


def request_languages(value: Any, application: dict[str, Any]) -> list[str]:
    """English first, then the assignment's languages ("en, it" in the request), else those of the application."""
    if isinstance(value, str) and value.strip():
        codes = [code.strip() for code in value.split(",") if code.strip()]
    else:
        codes = list(application["stringer"].get("languages", []))
    return ["en", *[code for code in dict.fromkeys(codes) if code != "en"]]


def write_skeleton(request_path: Path, application_path: Path, target: Path,
                   transport: Callable[..., Reply] = urllib_transport) -> dict[str, Any]:
    if target.exists():
        raise FileExistsError(f"{target} already exists: nothing written")
    request = json.loads(request_path.read_text(encoding="utf-8"))
    application = json.loads(application_path.read_text(encoding="utf-8"))
    data = corrected(request, application, published_delivery(request["corrects"], transport)) if request.get("corrects") \
        else skeleton(request, application)
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return data
