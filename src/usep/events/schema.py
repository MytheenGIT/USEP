"""Validator for the JSON Schema subset the event contracts use. Standard library only.

Why a subset: contracts must be checkable for compatibility by `compat.py`, and that check is only
sound for keywords whose meaning it understands. The same list is enforced when schemas are loaded,
so a schema author cannot use a keyword the checker would silently ignore.

Supported: type (one name or a list), properties, required, additionalProperties (true or false),
items, enum, const, pattern, minLength, maxLength, minimum, maximum, minItems, maxItems, plus the
annotations $schema, $id, title and description. Not supported: $ref, oneOf, anyOf, allOf, not,
if/then/else, format, patternProperties, dependentRequired, uniqueItems.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

ANNOTATIONS = frozenset({"$schema", "$id", "title", "description"})
CONSTRAINTS = frozenset({
    "type", "properties", "required", "additionalProperties", "items", "enum", "const",
    "pattern", "minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems",
})
SUPPORTED = ANNOTATIONS | CONSTRAINTS


def unsupported_keywords(schema: Any, path: str = "$") -> list[str]:
    """Every keyword in the schema (any depth) that is outside the supported subset."""
    problems: list[str] = []
    if not isinstance(schema, Mapping):
        return [f"{path}: a schema must be an object"]
    for key in schema:
        if key not in SUPPORTED:
            problems.append(f"{path}: keyword {key!r} is not supported")
    for name, sub in (schema.get("properties") or {}).items():
        problems += unsupported_keywords(sub, f"{path}.properties.{name}")
    if isinstance(schema.get("items"), Mapping):
        problems += unsupported_keywords(schema["items"], f"{path}.items")
    return problems


def _type_ok(value: Any, name: str) -> bool:
    if name == "string":
        return isinstance(value, str)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "object":
        return isinstance(value, Mapping)
    if name == "array":
        return isinstance(value, list)
    if name == "null":
        return value is None
    return False


def validate(instance: Any, schema: Mapping[str, Any], path: str = "$") -> list[str]:
    """Return every violation as 'path: message'. Empty list means valid."""
    errors: list[str] = []
    wanted = schema.get("type")
    if wanted is not None:
        names = [wanted] if isinstance(wanted, str) else list(wanted)
        if not any(_type_ok(instance, n) for n in names):
            return [f"{path}: expected {'/'.join(names)}, got {type(instance).__name__}"]
    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: must equal {schema['const']!r}")
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: {instance!r} is not one of {schema['enum']}")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: shorter than {schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: longer than {schema['maxLength']}")
        if "pattern" in schema and not re.search(schema["pattern"], instance):
            errors.append(f"{path}: does not match {schema['pattern']}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            errors.append(f"{path}: below {schema['minimum']}")
        if "maximum" in schema and instance > schema["maximum"]:
            errors.append(f"{path}: above {schema['maximum']}")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: fewer than {schema['minItems']} items")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: more than {schema['maxItems']} items")
        if isinstance(schema.get("items"), Mapping):
            for index, item in enumerate(instance):
                errors += validate(item, schema["items"], f"{path}[{index}]")

    if isinstance(instance, Mapping):
        props = schema.get("properties") or {}
        for name in schema.get("required") or []:
            if name not in instance:
                errors.append(f"{path}: missing required field {name!r}")
        for name, value in instance.items():
            if name in props:
                errors += validate(value, props[name], f"{path}.{name}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}: unexpected field {name!r}")
    return errors
