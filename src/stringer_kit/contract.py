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
    """One reason a document is rejected; `where` is a JSON path such as `versions.it.body_markdown`.

    `message` may quote the document; `reason` is a fixed phrase of ours that never does (built only from the rule
    and from values written in our schemas), so it can go into a public comment next to the field."""

    where: str
    message: str
    reason: str = ""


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
    return [Problem(json_path(error.absolute_path), error.message, schema_reason(error)) for error in errors]


SCHEMA_REASONS = {
    "maxLength": lambda v, _: f"too long (at most {v} characters)",
    "minLength": lambda v, _: "empty" if v == 1 else f"too short (at least {v} characters)",
    "maxItems": lambda v, _: f"too many items (at most {v})",
    "minItems": lambda v, _: f"too few items (at least {v})",
    "maximum": lambda v, _: f"too large (at most {v})",
    "minimum": lambda v, _: f"too small (at least {v})",
    "maxProperties": lambda v, _: f"too many entries (at most {v})",
    "uniqueItems": lambda v, _: "items repeat",
    "pattern": lambda v, _: "has characters or a form that are not allowed",
    "format": lambda v, _: f"not a valid {v}",
    "type": lambda v, _: f"must be of type {v if isinstance(v, str) else ' or '.join(v)}",
    "enum": lambda v, _: "must be one of: " + ", ".join(map(str, v)),
    "const": lambda v, _: f"must be {json.dumps(v)}",
    "required": lambda v, instance: "missing: " + ", ".join(missing_fields(v, instance)),
    "additionalProperties": lambda v, _: "has a field that is not allowed here",
    "propertyNames": lambda v, _: "has a key that is not allowed here",
}


def schema_reason(error: Any) -> str:
    """The rule an error broke, in words of ours: the error's own message can quote the document."""
    reason = SCHEMA_REASONS.get(error.validator)
    return reason(error.validator_value, error.instance) if reason else "does not follow the schema"


def missing_fields(required: list[str], instance: Any) -> list[str]:
    """Names from our schema's `required`, never from the document."""
    return [name for name in required if not isinstance(instance, dict) or name not in instance]


def json_path(parts: Any) -> str:
    return ".".join(str(part) for part in parts) or "(root)"
