"""What every contract of the newsroom shares: frozen models, problems, JSON Schema loading."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict

SCHEMAS_DIR = Path(__file__).resolve().parent / "schemas"


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


@dataclass(frozen=True)
class Problem:
    """One reason a document is rejected; `where` is a JSON path such as `versions.it.body_markdown`."""

    where: str
    message: str


class Rejected(ValueError):
    def __init__(self, problems: list[Problem]) -> None:
        self.problems = problems
        super().__init__("; ".join(f"{p.where}: {p.message}" for p in problems))


@cache
def schema_validator(name: str) -> Draft202012Validator:
    """Validator for `schemas/<name>.schema.json`, checked against the 2020-12 meta-schema."""
    schema = json.loads((SCHEMAS_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


def schema_problems(name: str, data: Any) -> list[Problem]:
    errors = sorted(schema_validator(name).iter_errors(data), key=lambda e: list(e.absolute_path))
    return [Problem(json_path(error.absolute_path), error.message) for error in errors]


def json_path(parts: Any) -> str:
    return ".".join(str(part) for part in parts) or "(root)"
