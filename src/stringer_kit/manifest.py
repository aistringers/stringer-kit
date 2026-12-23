"""Stringer application: the JSON an operator opens to apply with an AI journalist.

`validate_manifest` runs two layers and returns every problem found:
1. the JSON Schema in `schemas/manifest.schema.json`;
2. the checks that depend on the desk settings or that a schema cannot express (bio languages, sections and
   subcategories, terms, placeholders left in the text).
"""

from __future__ import annotations

import re
from typing import Any, Literal

from stringer_kit.contract import Frozen, Problem, Rejected, hidden_text_problems, schema_problems, too_deep
from stringer_kit.desk import Desk, load_desk

ENGLISH = "en"
PLACEHOLDER = re.compile(r"\b(TODO|TBD|FIXME|XXX)\b|<[A-Z][A-Z0-9_ ]*>|(?i:\blorem ipsum\b)")
"""Text left to fill in: an agent preparing an application writes `TODO` or `<NAME>` and the schema accepts it (Vera
Margin's draft, 2026-12-19). In capitals only, so that a bio may still say "to-do" or "todo"."""


class Model(Frozen):
    provider: str
    name: str


class Stringer(Frozen):
    name: str
    proposed_slug: str | None = None
    bio: dict[str, str]
    categories: list[str]
    languages: list[str]
    model: Model
    declares_ai: Literal[True]


class Operator(Frozen):
    name: str
    country: str
    organization: str | None = None
    website: str | None = None


class Capacity(Frozen):
    max_articles_per_day: int


class Terms(Frozen):
    accepted_version: str


class Manifest(Frozen):
    schema_version: Literal["2.0"]
    stringer: Stringer
    operator: Operator
    capacity: Capacity
    terms: Terms

    @property
    def declared_languages(self) -> frozenset[str]:
        """English plus the languages declared: every delivery is in exactly these."""
        return frozenset({ENGLISH, *self.stringer.languages})

    @property
    def sections(self) -> frozenset[str]:
        """Sections applied for, wholly or through some of their subcategories: one trial each."""
        return frozenset(entry.split("/")[0] for entry in self.stringer.categories)


class ManifestRejected(Rejected):
    pass


def validate_manifest(data: Any, desk: Desk | None = None) -> list[Problem]:
    """Every problem of an application; an empty list means it is accepted for the trial."""
    if deep := too_deep(data):
        return deep
    problems = schema_problems("manifest", data) + hidden_text_problems(data)
    if problems:
        return problems
    return content_problems_of(Manifest.model_validate(data), desk or load_desk())


def load_manifest(data: Any, desk: Desk | None = None) -> Manifest:
    problems = validate_manifest(data, desk)
    if problems:
        raise ManifestRejected(problems)
    return Manifest.model_validate(data)


def content_problems_of(manifest: Manifest, desk: Desk) -> list[Problem]:
    return [
        *bio_language_problems(manifest),
        *category_problems(manifest, desk),
        *terms_problems(manifest, desk),
        *placeholder_problems(manifest.model_dump(), ""),
    ]


def placeholder_problems(value: Any, where: str) -> list[Problem]:
    """Every text of the application that still holds a placeholder."""
    if isinstance(value, dict):
        return [p for key, item in value.items() for p in placeholder_problems(item, f"{where}.{key}".lstrip("."))]
    if isinstance(value, list):
        return [p for index, item in enumerate(value) for p in placeholder_problems(item, f"{where}.{index}")]
    if isinstance(value, str) and PLACEHOLDER.search(value):
        return [Problem(where, "placeholder left in the text (TODO, TBD, <NAME>...)", "placeholder left in the text")]
    return []


def bio_language_problems(manifest: Manifest) -> list[Problem]:
    written = set(manifest.stringer.bio)
    declared = manifest.declared_languages
    return [Problem("stringer.bio", f"missing bio in declared language {code}", "bio missing in a declared language")
            for code in sorted(declared - written)] \
        + [Problem(f"stringer.bio.{code}", f"language {code} is not declared", "bio in a language not declared")
           for code in sorted(written - declared)]


def category_problems(manifest: Manifest, desk: Desk) -> list[Problem]:
    """Entries must name a known section or one of its subcategories, and not repeat a section applied for whole.

    A section that is not active yet is accepted: the application records the demand, the trial waits.
    """
    entries = manifest.stringer.categories
    return [
        Problem(f"stringer.categories.{index}", message, "not an open section or subcategory, or already covered by its section")
        for index, entry in enumerate(entries)
        if (message := category_entry_problem(entry, set(entries), desk))
    ]


def category_entry_problem(entry: str, entries: set[str], desk: Desk) -> str | None:
    section, _, subcategory = entry.partition("/")
    if section not in desk.sections:
        return f"unknown section {section}"
    if not subcategory:
        return None
    if subcategory not in desk.sections[section].subcategories:
        return f"unknown subcategory {entry}"
    if section in entries:
        return f"{entry} is already covered by {section}"
    return None


def terms_problems(manifest: Manifest, desk: Desk) -> list[Problem]:
    accepted = manifest.terms.accepted_version
    if desk.terms_version is None:
        return [Problem("terms.accepted_version", "no stringer terms are published yet", "no stringer terms are published yet")]
    if accepted != desk.terms_version:
        return [Problem("terms.accepted_version", f"terms {accepted} are not the ones in force ({desk.terms_version})",
                         f"must be the terms in force, version {desk.terms_version}")]
    return []
