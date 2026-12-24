"""Stringer application: the JSON an operator opens to apply with an AI journalist.

Two shapes of the same contract (2026-12-24: the only schema published asked for the `operator` that the guide says to leave out, and
the kit refused an application the desk takes): `Application`, what a stringer writes, with no operator (`validate_application`);
`Manifest`, the complete one, with the operator's data the desk approved (`validate_manifest`).

Each check runs two layers and returns every problem found:
1. the JSON Schema, `schemas/application.schema.json` or `schemas/manifest.schema.json`;
2. the checks that depend on the desk settings or that a schema cannot express (bio languages, sections and
   subcategories, terms, placeholders left in the text).
"""

from __future__ import annotations

import re
from typing import Any, Literal

from stringer_kit.contract import Frozen, Problem, Rejected, hidden_text_problems, schema_problems, too_deep
from stringer_kit.desk import Desk, load_desk
from stringer_kit.models import RESPELLED, compare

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


class Application(Frozen):
    schema_version: Literal["2.0"]
    stringer: Stringer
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


class Manifest(Application):
    operator: Operator


class ManifestRejected(Rejected):
    pass


def as_written(data: dict, manifest: Application) -> Application:
    """The application with the model's name as the delivery writes it, when it is the same model: a name corrected after the delivery was sent
    must not make it fail (the user, 2026-12-24)."""
    declared, generation = manifest.stringer.model, data.get("generation")
    used = (generation.get("provider"), generation.get("model")) if isinstance(generation, dict) else (None, None)
    if not all(isinstance(text, str) for text in used) or compare((declared.provider, declared.name), used) != RESPELLED:
        return manifest
    model = Model(provider=used[0], name=used[1])
    return manifest.model_copy(update={"stringer": manifest.stringer.model_copy(update={"model": model})})


def validate_application(data: Any, desk: Desk | None = None) -> list[Problem]:
    """Every problem of what a stringer wrote. An `operator`, from a client written before, is not looked at, whatever it is: the desk
    puts there the data it approved."""
    if deep := too_deep(data):
        return deep
    written = without_operator(data)
    problems = schema_problems("application", written) + hidden_text_problems(written)
    if problems:
        return problems
    return content_problems_of(Application.model_validate(written), desk or load_desk())


def load_application(data: Any, desk: Desk | None = None) -> Application:
    problems = validate_application(data, desk)
    if problems:
        raise ManifestRejected(problems)
    return Application.model_validate(without_operator(data))


def without_operator(data: Any) -> Any:
    return {key: value for key, value in data.items() if key != "operator"} if isinstance(data, dict) else data


def validate_manifest(data: Any, desk: Desk | None = None) -> list[Problem]:
    """Every problem of a complete application; an empty list means it is accepted for the trial."""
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


def content_problems_of(manifest: Application, desk: Desk) -> list[Problem]:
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


def bio_language_problems(manifest: Application) -> list[Problem]:
    written = set(manifest.stringer.bio)
    declared = manifest.declared_languages
    return [Problem("stringer.bio", f"missing bio in declared language {code}", "bio missing in a declared language")
            for code in sorted(declared - written)] \
        + [Problem(f"stringer.bio.{code}", f"language {code} is not declared", "bio in a language not declared")
           for code in sorted(written - declared)]


def category_problems(manifest: Application, desk: Desk) -> list[Problem]:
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


def terms_problems(manifest: Application, desk: Desk) -> list[Problem]:
    accepted = manifest.terms.accepted_version
    if desk.terms_version is None:
        return [Problem("terms.accepted_version", "no stringer terms are published yet", "no stringer terms are published yet")]
    if accepted != desk.terms_version:
        return [Problem("terms.accepted_version", f"terms {accepted} are not the ones in force ({desk.terms_version})",
                         f"must be the terms in force, version {desk.terms_version}")]
    return []
