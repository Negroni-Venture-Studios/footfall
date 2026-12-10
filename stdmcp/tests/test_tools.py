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


class HintsTests(unittest.TestCase):
    """tools/list hints (server/tools.mdx, "ToolAnnotations"): a tool that changes
    things says so, so a client can ask its person first."""

    def test_tool_annotations_default_to_read_only_idempotent_and_closed_world(self) -> None:
        tool = Tool("get_x", "Get X", "Gets X.", SCHEMA, lambda **kw: {})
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
        tool = Tool("get_x", "Get X", "Gets X.", SCHEMA, lambda **kw: {})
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
            return Tool("get_x", "Get X", "Gets X.", schema, lambda **kw: {})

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
