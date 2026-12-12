import unittest

from contracts.action_schema import check_schema, fields, validate


class ActionSchemaTest(unittest.TestCase):
    def test_rejects_unknown_type_even_for_string_values(self):
        with self.assertRaisesRegex(ValueError, "unsupported schema type"):
            validate("anything", {"type": "array"})

    def test_catalog_rejects_unsupported_keywords_and_malformed_constraints(self):
        for child in (
            {"type": "string", "minLength": 2},
            {"type": "string", "enum": "red"},
            {"type": "string", "pattern": "["},
            {"type": "number", "minimum": True},
            {"type": "object", "properties": []},
            {"type": "object", "required": "name"},
            {"type": "object", "minProperties": -1},
            {"type": "object", "additionalProperties": {}},
        ):
            with self.subTest(child=child), self.assertRaisesRegex(ValueError, r"arguments\.option"):
                check_schema(fields({"option": child}))

    def test_optional_numeric_bounds_and_finite_values(self):
        schema = {"type": "number", "minimum": 0}
        check_schema(schema)
        validate(0, schema)
        validate(10**400, schema)
        for value in (-1, True, float("inf"), float("nan")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate(value, schema)

    def test_examples_are_validated_and_never_supply_missing_arguments(self):
        schema = fields({"x": {"type": "number", "minimum": 0, "maximum": 1, "examples": [0.5]}}, required=["x"])
        check_schema(schema)
        with self.assertRaisesRegex(ValueError, "missing"):
            validate({}, schema)
        for invalid in ("0.5", ["center"], [2]):
            schema["properties"]["x"]["examples"] = invalid
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "examples"):
                check_schema(schema)

    def test_open_and_closed_objects(self):
        properties = {"value": {"type": "number"}}
        schema = {"type": "object", "properties": properties}
        check_schema(schema)
        validate({"value": 1, "extra": False}, schema)
        with self.assertRaisesRegex(ValueError, "unexpected"):
            validate({"value": 1, "extra": False}, fields(properties))

    def test_string_enum_and_pattern_both_apply(self):
        schema = {"type": "string", "enum": ["a", "ab"], "pattern": "[a-z]"}
        check_schema(schema)
        validate("a", schema)
        for value in ("ab", "b"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate(value, schema)

    def test_integer_cycles_and_nested_alternative_shapes(self):
        schema = {"type": "object", "anyOf": [
            fields({"cycles": {"type": "integer", "minimum": 1, "maximum": 1000}}, required=["cycles"]),
            fields({"text": {"type": "string"}}, required=["text"]),
        ]}
        check_schema(schema)
        for valid in ({"cycles": 1}, {"cycles": 1000}, {"text": "Hello"}):
            validate(valid, schema)
        for invalid in ({}, {"cycles": 0}, {"cycles": True}, {"cycles": 1.5}, {"cycles": 1001}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                validate(invalid, schema)
        for invalid in ([], {}, [{"type": "unsupported"}]):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(ValueError, "anyOf"):
                check_schema({"type": "object", "anyOf": invalid})
