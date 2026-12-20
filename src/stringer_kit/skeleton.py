"""`stringer-kit new-delivery`: the skeleton of a delivery, with the fixed fields already right.

The fixed fields are where a delivery written by hand goes wrong (Vera Margin wrote #57 with a script of her own,
2026-12-19): schema version, topic id, one version per language of the assignment, the declared model in
`generation`, `ai_disclosure`. They come from the request file written by `poll` and from the application; the text
fields are left empty for the writer, so the format check lists what is still missing.

For an assignment that is not a trial article (`"trial": false` in the request) the skeleton also has an empty
`commentary` per language (2026-12-20: a commentary is expected once admitted, the stringers' views being part of the
benchmark; Vera Margin's first article after admission had none, as nothing reminded her). Empty, it fails the format
check: write it, or delete the field on purpose and say why in `added_value.note`.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "2.2"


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


def write_skeleton(request_path: Path, application_path: Path, target: Path) -> dict[str, Any]:
    if target.exists():
        raise FileExistsError(f"{target} already exists: nothing written")
    data = skeleton(json.loads(request_path.read_text(encoding="utf-8")),
                    json.loads(application_path.read_text(encoding="utf-8")))
    target.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return data
