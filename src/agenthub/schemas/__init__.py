"""Embedded JSON Schema registry and pure-stdlib subset validator."""
from __future__ import annotations

import json
import math
import re
from importlib import resources
from typing import Any

from .. import config, contracts
from ..errors import HubError
from ..i18n import tr

SCHEMA_FILES: dict[str, str] = {
    "task-contract": "task-contract.v2.schema.json",
    "project-config": "project-config.v1.schema.json",
    "checkpoint": "checkpoint.v1.schema.json",
    "submission": "submission.v1.schema.json",
    "cli-envelope": "cli-envelope.v1.schema.json",
}

SCHEMA_ALIASES: dict[str, str] = {
    "contract": "task-contract",
    "task_contract": "task-contract",
    "config": "project-config",
    "project_config": "project-config",
    "envelope": "cli-envelope",
    "cli_envelope": "cli-envelope",
}


def resolve_schema_name(name: str) -> str:
    canonical = SCHEMA_ALIASES.get(name, name)
    if canonical not in SCHEMA_FILES:
        raise HubError(
            "input.invalid",
            tr("err.schema.unknown", name=name, available=", ".join(sorted(SCHEMA_FILES))),
        )
    return canonical


def load_schema(name: str) -> dict[str, Any]:
    canonical = resolve_schema_name(name)
    filename = SCHEMA_FILES[canonical]
    raw = resources.files("agenthub.schemas").joinpath(filename).read_text(encoding="utf-8")
    loaded = json.loads(raw)
    assert isinstance(loaded, dict)
    return loaded


def list_schemas() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for name, filename in SCHEMA_FILES.items():
        schema = load_schema(name)
        items.append({
            "name": name,
            "file": filename,
            "id": schema.get("$id", ""),
            "title": schema.get("title", ""),
        })
    return items


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return type(value) is int or (type(value) is float and value.is_integer())
    if expected == "number":
        return (type(value) is int) or (type(value) is float and math.isfinite(value))
    if expected == "null":
        return value is None
    return False


def _resolve_ref(ref: str, root: dict[str, Any]) -> dict[str, Any]:
    if not ref.startswith("#/$defs/"):
        raise ValueError(f"unsupported $ref: {ref}")
    key = ref.removeprefix("#/$defs/")
    defs = root.get("$defs", {})
    if not isinstance(defs, dict) or key not in defs:
        raise ValueError(f"missing $ref target: {ref}")
    target = defs[key]
    assert isinstance(target, dict)
    return target


def validate_value(
    value: Any,
    schema: dict[str, Any] | bool,
    *,
    root: dict[str, Any] | None = None,
    path: str = "$",
) -> list[str]:
    if isinstance(schema, bool):
        return [] if schema else [f"{path}: property is not accepted"]
    root_schema = root or schema
    if "$ref" in schema:
        target = _resolve_ref(str(schema["$ref"]), root_schema)
        return validate_value(value, target, root=root_schema, path=path)

    errors: list[str] = []
    if "oneOf" in schema:
        branches = schema["oneOf"]
        branch_matches = 0
        branch_errors: list[list[str]] = []
        for branch in branches:
            sub_errors = validate_value(value, branch, root=root_schema, path=path)
            if not sub_errors:
                branch_matches += 1
            else:
                branch_errors.append(sub_errors)
        if branch_matches != 1:
            detail = branch_errors[0][0] if branch_errors else f"matched {branch_matches} branches"
            errors.append(f"{path}: value must match exactly one schema branch ({detail})")
        return errors

    expected_type = schema.get("type")
    if isinstance(expected_type, str):
        if not _matches_type(value, expected_type):
            errors.append(f"{path}: expected type {expected_type}")
            return errors
    elif isinstance(expected_type, list):
        if not any(_matches_type(value, item) for item in expected_type):
            errors.append(f"{path}: expected type in {expected_type}")
            return errors

    if "const" in schema:
        expected_const = schema["const"]
        if type(value) is bool and type(expected_const) is not bool:
            errors.append(f"{path}: expected constant {expected_const!r}")
        elif type(value) is not bool and type(expected_const) is bool:
            errors.append(f"{path}: expected constant {expected_const!r}")
        elif value != expected_const:
            errors.append(f"{path}: expected constant {expected_const!r}")

    if "enum" in schema:
        allowed = schema["enum"]
        if not any(
            (type(value) is type(item) if isinstance(value, bool) or isinstance(item, bool) else True)
            and value == item
            for item in allowed
        ):
            errors.append(f"{path}: value {value!r} not in enum {allowed!r}")

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            errors.append(f"{path}: length {len(value)} < minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            errors.append(f"{path}: length {len(value)} > maxLength {schema['maxLength']}")
        if "pattern" in schema and not re.search(str(schema["pattern"]), value):
            errors.append(f"{path}: does not match pattern {schema['pattern']!r}")

    if (type(value) is int or isinstance(value, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")

    if isinstance(value, list):
        if "minItems" in schema and len(value) < int(schema["minItems"]):
            errors.append(f"{path}: item count {len(value)} < minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > int(schema["maxItems"]):
            errors.append(f"{path}: item count {len(value)} > maxItems {schema['maxItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(value):
                errors.extend(validate_value(item, item_schema, root=root_schema, path=f"{path}[{idx}]"))

    if isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value:
                errors.append(f"{path}: missing required field {req!r}")
        properties = schema.get("properties", {})
        additional = schema.get("additionalProperties", True)
        for key, item in value.items():
            if isinstance(properties, dict) and key in properties:
                errors.extend(
                    validate_value(item, properties[key], root=root_schema, path=f"{path}.{key}")
                )
            elif additional is False:
                errors.append(f"{path}: unexpected additional property {key!r}")
            elif isinstance(additional, dict):
                errors.extend(validate_value(item, additional, root=root_schema, path=f"{path}.{key}"))

    return errors


def validate_document(name: str, data: Any) -> dict[str, Any]:
    canonical = resolve_schema_name(name)
    schema = load_schema(canonical)
    try:
        if canonical == "project-config":
            config.validate_config(data, offline=True)
        elif canonical in {"task-contract", "checkpoint", "submission"} and isinstance(data, dict):
            if canonical == "task-contract":
                contracts.validate_contract_fields(data)
            elif canonical == "checkpoint":
                contracts.validate_checkpoint_fields(data)
            else:
                contracts.validate_submission_fields(data)
        else:
            errors = validate_value(data, schema)
            if errors:
                raise HubError("contract.invalid", "; ".join(errors[:5]), details={"errors": errors})
    except HubError as exc:
        errors = (exc.details or {}).get("errors", [exc.message])
    else:
        errors = []
    if errors:
        raise HubError(
            "contract.invalid",
            tr("err.schema.validation_failed", name=canonical, detail="; ".join(errors[:5])),
            details={"schema": canonical, "errors": errors},
        )
    return {"valid": True, "schema": canonical}
