"""Build and validate the JSON parameter schemas used by action arguments."""

import math
import re


_KEYWORDS = {
    "object": {"properties", "required", "minProperties", "additionalProperties"},
    "number": {"minimum", "maximum"},
    "integer": {"minimum", "maximum"},
    "string": {"enum", "pattern"},
    "boolean": set(),
}


def fields(properties, *, required=(), minimum=0):
    return {"type": "object", "properties": properties, "required": list(required),
            "additionalProperties": False, "minProperties": minimum}


def number(low, high):
    return {"type": "number", "minimum": low, "maximum": high}


def name_selector(names):
    return fields({"name": {"type": "string", "enum": list(names)}}, required=["name"])


def _finite_number(value):
    return type(value) is int or (type(value) is float and math.isfinite(value))


def check_schema(schema, path="arguments"):
    """Check a binding's schema once, before publishing its parameters."""
    kind = schema.get("type") if isinstance(schema, dict) else None
    if not isinstance(kind, str) or kind not in _KEYWORDS:
        raise ValueError(f"{path}: unsupported schema type {kind!r}")
    unknown = schema.keys() - _KEYWORDS[kind] - {"type", "title", "description", "anyOf", "examples"}
    if unknown:
        raise ValueError(f"{path}: unsupported {kind} keywords {sorted(unknown)}")
    if "anyOf" in schema:
        variants = schema["anyOf"]
        if not isinstance(variants, list) or not variants:
            raise ValueError(f"{path}: anyOf needs at least one schema")
        for index, variant in enumerate(variants):
            check_schema(variant, f"{path}.anyOf[{index}]")
    if kind == "object":
        properties = schema.get("properties", {})
        required = schema.get("required", [])
        minimum = schema.get("minProperties", 0)
        if not isinstance(properties, dict) or not all(isinstance(k, str) for k in properties):
            raise ValueError(f"{path}: properties must map field names to schemas")
        if not isinstance(required, list) or not all(isinstance(k, str) for k in required):
            raise ValueError(f"{path}: required must list field names")
        if type(minimum) is not int or minimum < 0:
            raise ValueError(f"{path}: minProperties must be a nonnegative integer")
        if type(schema.get("additionalProperties", True)) is not bool:
            raise ValueError(f"{path}: additionalProperties must be a boolean")
        for key, child in properties.items():
            check_schema(child, f"{path}.{key}")
    elif kind in ("number", "integer"):
        for key in ("minimum", "maximum"):
            if key in schema and not _finite_number(schema[key]):
                raise ValueError(f"{path}: {key} must be a finite number")
    elif kind == "string":
        if "enum" in schema and (not isinstance(schema["enum"], list)
                                 or not all(isinstance(item, str) for item in schema["enum"])):
            raise ValueError(f"{path}: enum must list strings")
        if "pattern" in schema:
            if not isinstance(schema["pattern"], str):
                raise ValueError(f"{path}: pattern must be a string")
            try:
                re.compile(schema["pattern"])
            except re.error as exc:
                raise ValueError(f"{path}: invalid pattern: {exc}") from exc

    if "examples" in schema:
        if not isinstance(schema["examples"], list):
            raise ValueError(f"{path}: examples must be a list")
        for index, value in enumerate(schema["examples"]):
            validate(value, schema, f"{path}.examples[{index}]")


def validate(value, schema, path="arguments"):
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            raise ValueError(f"{path} must be an object")
        properties = schema.get("properties", {})
        unknown = value.keys() - properties.keys() if not schema.get("additionalProperties", True) else set()
        missing = set(schema.get("required", ())) - value.keys()
        if unknown or missing:
            raise ValueError(f"{path}: unexpected {sorted(unknown)}, missing {sorted(missing)}")
        minimum = schema.get("minProperties", 0)
        if len(value) < minimum:
            raise ValueError(f"{path} needs at least {minimum} field(s)")
        for key, item in value.items():
            if key in properties:
                validate(item, properties[key], f"{path}.{key}")
    elif kind in ("number", "integer"):
        if kind == "integer" and type(value) is not int:
            raise ValueError(f"{path} must be an integer")
        if not _finite_number(value):
            raise ValueError(f"{path} must be a finite number")
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"{path} must be at least {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"{path} must be at most {schema['maximum']}")
    elif kind == "string":
        if not isinstance(value, str):
            raise ValueError(f"{path} must be a string")
        if "enum" in schema and value not in schema["enum"]:
            raise ValueError(f"{path} must be one of {schema['enum']}")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            raise ValueError(f"{path} must match {schema['pattern']}")
    elif kind == "boolean":
        if type(value) is not bool:
            raise ValueError(f"{path} must be a boolean")
    else:
        raise ValueError(f"{path}: unsupported schema type {kind!r}")
    if "anyOf" in schema:
        errors = []
        for variant in schema["anyOf"]:
            try:
                validate(value, variant, path)
                break
            except ValueError as exc:
                errors.append(str(exc))
        else:
            raise ValueError(f"{path} matches no allowed argument shape: " + " / ".join(errors))
