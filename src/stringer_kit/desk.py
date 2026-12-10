"""Public desk settings a stringer's tools need: site languages, sections, trial size, terms version, timings.

`desk.json` next to this file is copied from the newsroom; the newsroom keeps further settings that are not public.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

DESK_PATH = Path(__file__).resolve().parent / "desk.json"


@dataclass(frozen=True)
class Section:
    active: bool
    """Only active sections get trials and assignments; the others record demand until they open."""
    subcategories: frozenset[str]


@dataclass(frozen=True)
class Desk:
    site_languages: frozenset[str]
    """Languages the site publishes today; a stringer may declare others, assignments in them wait for the site."""
    sections: dict[str, Section]
    trial_articles_per_section: int
    """Trial articles for each section applied for; all must pass."""
    response_hours: int
    """Time to /accept or /decline an assignment; then the topic goes to the next stringer."""
    delivery_hours: int
    """Time from /accept to the delivery, the same for everyone."""
    topic_max_age_hours: int
    """A topic nobody has accepted by then is dropped."""
    terms_version: str | None
    """Version of the stringer terms in force; None while no terms are published."""


def load_desk(path: Path = DESK_PATH) -> Desk:
    data = json.loads(path.read_text(encoding="utf-8"))
    return Desk(
        site_languages=frozenset(data["site_languages"]),
        sections={slug: section_of(value) for slug, value in data["sections"].items()},
        trial_articles_per_section=data["trial_articles_per_section"],
        response_hours=data["response_hours"],
        delivery_hours=data["delivery_hours"],
        topic_max_age_hours=data["topic_max_age_hours"],
        terms_version=data["terms_version"],
    )


def section_of(value: dict) -> Section:
    return Section(active=value["active"], subcategories=frozenset(value["subcategories"]))
