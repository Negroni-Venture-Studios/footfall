import re
import types
import unittest
from typing import Any

from stdmcp import Hints, Tool, ToolError
from stdmcp.tools import validate

SCHEMA = {
    "type": "object",
    "properties": {
        "station": {"type": "string", "pattern": "[A-Za-z0-9_-]{1,24}"},
        "days": {"type": "integer", "minimum": 1, "maximum": 30, "default": 7},
        "format": {"type": "string", "enum": ["brief", "full"], "default": "brief"},
        "verbose": {"type": "boolean"},
    },
    "required": ["station"],
    "additionalProperties": False,
}


class ValidateTests(unittest.TestCase):
    def test_defaults_are_filled(self) -> None:
        out = validate(SCHEMA, {"station": "50140"})
        self.assertEqual(out, {"station": "50140", "days": 7, "format": "brief"})

    def test_unknown_arguments_are_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "bogus"):
            validate(SCHEMA, {"station": "50140", "bogus": 1})

    def test_required(self) -> None:
        with self.assertRaisesRegex(ValueError, "station"):
            validate(SCHEMA, {})

    def test_integer_bounds(self) -> None:
        for bad in (0, 31, True, 1.5, "3"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                validate(SCHEMA, {"station": "x", "days": bad})
        self.assertEqual(validate(SCHEMA, {"station": "x", "days": 30})["days"], 30)

    def test_pattern_is_a_full_match(self) -> None:
        validate(SCHEMA, {"station": "50140"})
        for bad in ("50140 x", "a" * 25):
            with self.assertRaises(ValueError, msg=bad):
                validate(SCHEMA, {"station": bad})

    def test_enum(self) -> None:
        with self.assertRaises(ValueError):
            validate(SCHEMA, {"station": "x", "format": "xml"})
        self.assertEqual(validate(SCHEMA, {"station": "x", "format": "full"})["format"], "full")

    def test_boolean_type(self) -> None:
        with self.assertRaises(ValueError):
            validate(SCHEMA, {"station": "x", "verbose": "yes"})

    def test_non_object_arguments_are_rejected(self) -> None:
        bad: object
        for bad in ([], "x", 3, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                validate(SCHEMA, bad)


PERSONAS = {
    "type": "array",
    "items": {"type": "string", "pattern": "^[a-z0-9-]{1,40}$"},
    "minItems": 1,
    "maxItems": 3,
    "uniqueItems": True,
}


def _object(properties: dict[str, Any], **schema: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties, **schema}


class SchemaTests(unittest.TestCase):
    """The JSON Schema keywords stdmcp checks. A tool that uses any other fails at start,
    so no argument ever passes a check that nothing made."""

    def test_an_array_of_strings_is_checked_item_by_item(self) -> None:
        schema = _object({"personas": PERSONAS})
        self.assertEqual(
            validate(schema, {"personas": ["low-vision", "keyboard-only"]}),
            {"personas": ["low-vision", "keyboard-only"]},
        )
        refused = [
            (["Low Vision"], "personas[0] does not match"),
            ([], "at least 1 item"),
            (["a", "b", "c", "d"], "at most 3 items"),
            (["a", "a"], "must not repeat an item"),
            ("low-vision", "personas must be an array"),
            ([1], "personas[0] must be a string"),
        ]
        for value, message in refused:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, re.escape(message)):
                validate(schema, {"personas": value})

    def test_string_lengths_count_code_points(self) -> None:
        short = _object({"name": {"type": "string", "maxLength": 5}})
        self.assertEqual(len("ééééé".encode()), 10)
        self.assertEqual(validate(short, {"name": "ééééé"}), {"name": "ééééé"})
        with self.assertRaisesRegex(ValueError, "at most 5 characters"):
            validate(short, {"name": "123456"})
        long = _object({"name": {"type": "string", "minLength": 2}})
        with self.assertRaisesRegex(ValueError, "at least 2 characters"):
            validate(long, {"name": "a"})

    def test_an_optional_array_may_be_left_out(self) -> None:
        absent = Tool("t", "T", "T.", _object({"personas": PERSONAS}), lambda **kw: {}, Hints())
        self.assertEqual(validate(absent.input_schema, {}), {})
        given = _object({"personas": {**PERSONAS, "default": []}})
        Tool("t", "T", "T.", given, lambda **kw: {}, Hints())
        self.assertEqual(validate(given, {}), {"personas": []})

    def test_each_call_gets_its_own_copy_of_a_default_list(self) -> None:
        schema = _object({"personas": {**PERSONAS, "default": []}})
        first = validate(schema, {})
        first["personas"].append("low-vision")  # type: ignore[attr-defined]
        self.assertEqual(validate(schema, {}), {"personas": []})

    def test_an_argument_the_schema_does_not_name_is_refused(self) -> None:
        schema = _object({"personas": PERSONAS})
        self.assertNotIn("additionalProperties", schema)
        with self.assertRaisesRegex(ValueError, "unknown argument: pesonas"):
            validate(schema, {"pesonas": []})

    def test_a_keyword_stdmcp_does_not_check_is_refused_when_the_tool_is_made(self) -> None:
        refused: list[tuple[dict[str, Any], str, str]] = [
            (_object({"site": {"type": "string", "format": "uri"}}), "site", "format"),
            (_object({"site": {"type": "string", "minimum": 1}}), "site", "minimum"),
            (_object({"names": {"type": "array"}}), "names", "items"),
            (_object({"names": {"type": "array", "items": {"type": "integer"}}}), "names", "items"),
            (
                _object({"names": {"type": "array", "items": {"type": "array"}}}),
                "names",
                "items",
            ),
            (_object({"site": {"type": "string"}}, required=["sight"]), "sight", "required"),
            (
                _object({"site": {"type": "string"}}, additionalProperties=True),
                "",
                "additionalProperties",
            ),
            (_object({"site": {"type": "string", "maxLength": -1}}), "site", "maxLength"),
            (_object({"site": {"type": "string"}}, anyOf=[{"required": ["site"]}]), "", "anyOf"),
            (_object({"site": {"type": "string"}}, oneOf=[{"required": ["site"]}]), "", "oneOf"),
            ({**_object({"site": {"type": "string"}}), "$ref": "#/x"}, "", "$ref"),
            (_object({"site": {"type": "string", "pattern": "("}}), "site", "pattern"),
            (_object({"site": {"type": "string", "enum": []}}), "site", "enum"),
            (_object({"site": {"type": "string", "enum": "ab"}}), "site", "enum"),
            (_object({"site": {"type": "string", "enum": [1, 2]}}), "site", "enum"),
            (_object({"site": {"type": "string", "enum": ["a", 1]}}), "site", "enum"),
            (_object({"days": {"type": "integer", "enum": [True]}}), "days", "enum"),
            (_object({"days": {"type": "integer", "minimum": 1.5}}), "days", "minimum"),
            (
                _object({"names": {"type": "array", "items": PERSONAS["items"], "uniqueItems": 1}}),
                "names",
                "uniqueItems",
            ),
            (_object({"site": {"type": "string"}}, required={"site": True}), "", "required"),
        ]
        for schema, argument, keyword in refused:
            with self.subTest(keyword=keyword, argument=argument):
                with self.assertRaises(ValueError) as caught:
                    Tool(
                        "start_run",
                        "Start a run",
                        "Starts a run.",
                        schema,
                        lambda **kw: {},
                        Hints(),
                    )
                message = str(caught.exception)
                self.assertIn("start_run", message)
                self.assertIn(argument, message)
                self.assertIn(keyword, message)

    def test_a_keyword_on_the_wrong_type_is_named_with_its_type(self) -> None:
        for kind, article in (("integer", "an integer"), ("array", "an array")):
            schema = _object({"x": {"type": kind, "pattern": "a"}})
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, f"for {article}$"):
                Tool("t", "T", "T.", schema, lambda **kw: {}, Hints())

    def test_a_schema_must_be_plain_json_objects(self) -> None:
        """The host sends the schema in tools/list, and json.dumps takes only a dict."""
        for schema in (
            types.MappingProxyType(_object({"site": {"type": "string"}})),
            _object({"site": types.MappingProxyType({"type": "string"})}),
            _object(
                {"names": {"type": "array", "items": types.MappingProxyType({"type": "string"})}}
            ),
        ):
            with self.subTest(schema=schema), self.assertRaises(ValueError):
                Tool("t", "T", "T.", schema, lambda **kw: {}, Hints())

    def test_a_pattern_matches_ascii_classes_and_the_whole_value(self) -> None:
        """JSON Schema clients read \\d as 0 to 9, so stdmcp must too."""
        schema = _object({"code": {"type": "string", "pattern": "\\d+"}})
        self.assertEqual(validate(schema, {"code": "123"}), {"code": "123"})
        for value in ("\u0661\u0662\u0663", "\uff11\uff12\uff13", "123a"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "does not match"):
                validate(schema, {"code": value})


class HintsTests(unittest.TestCase):
    """tools/list hints (server/tools.mdx, "ToolAnnotations"): a tool that changes
    things says so, so a client can ask its person first."""

    def test_a_tool_must_say_its_hints(self) -> None:
        """Left out, a tool that starts runs would tell clients it is read-only."""
        make: Any = Tool
        with self.assertRaises(TypeError):
            make("start_run", "Start a run", "Starts a run.", SCHEMA, lambda **kw: {})

    def test_hints_default_to_read_only_idempotent_and_closed_world(self) -> None:
        tool = Tool("get_x", "Get X", "Gets X.", SCHEMA, lambda **kw: {}, Hints())
        annotations = tool.annotations()
        self.assertIs(annotations["readOnlyHint"], True)
        self.assertIs(annotations["destructiveHint"], False)
        self.assertIs(annotations["idempotentHint"], True)
        self.assertIs(annotations["openWorldHint"], False)

    def test_a_tool_that_changes_things_lists_its_own_hints(self) -> None:
        hints = Hints(read_only=False, destructive=True, idempotent=False, open_world=True)
        tool = Tool("stop_run", "Stop a run", "Stops a run.", SCHEMA, lambda **kw: {}, hints)
        self.assertEqual(
            tool.annotations(),
            {
                "title": "Stop a run",
                "readOnlyHint": False,
                "destructiveHint": True,
                "idempotentHint": False,
                "openWorldHint": True,
            },
        )

    def test_a_read_only_tool_cannot_be_destructive(self) -> None:
        with self.assertRaises(ValueError):
            Hints(read_only=True, destructive=True)


class ToolTests(unittest.TestCase):
    def test_listing_shape(self) -> None:
        tool = Tool("get_x", "Get X", "Gets X.", SCHEMA, lambda **kw: {}, Hints())
        self.assertEqual(
            tool.listing(),
            {
                "name": "get_x",
                "title": "Get X",
                "description": "Gets X.",
                "inputSchema": SCHEMA,
                "annotations": {
                    "title": "Get X",
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
            },
        )

    def test_schemas_outside_the_subset_fail_at_construction(self) -> None:
        def tool(schema: Any) -> Tool:
            return Tool("get_x", "Get X", "Gets X.", schema, lambda **kw: {}, Hints())

        for schema in [
            {"type": "array"},
            {"properties": {}},
            {"type": "object", "properties": []},
            {"type": "object", "properties": {"a": {}}},
            {"type": "object", "properties": {"a": {"type": "number"}}},
            {"type": "object", "properties": {"a": {"type": "array"}}},
            {"type": "object", "properties": {"a": {"type": ["string", "null"]}}},
            {"type": "object", "properties": {"a": "string"}},
        ]:
            with self.assertRaises(ValueError, msg=repr(schema)):
                tool(schema)
        tool(SCHEMA)
        tool({"type": "object"})

    def test_tool_error_is_an_exception(self) -> None:
        self.assertTrue(issubclass(ToolError, Exception))


if __name__ == "__main__":
    unittest.main()
