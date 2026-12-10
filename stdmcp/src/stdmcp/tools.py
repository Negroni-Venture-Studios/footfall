"""Tool registry entries and a small JSON Schema subset validator."""

import copy
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    # Only for the handler's type: asking and tasks import this module.
    from stdmcp.asking import Questions
    from stdmcp.tasks import Started

# JSON Schema, as a tool declares it. Its values are compared as JSON, so they stay Any.
Schema = Mapping[str, Any]

TYPES = ("string", "integer", "boolean", "array")  # the property types validate() checks

# The keywords validate() checks, by type. A tool whose schema uses any other fails at
# start, because validate() would let its arguments through unchecked.
_EVERY = frozenset({"type", "description", "title", "default", "enum"})
_KEYWORDS = {
    "string": _EVERY | {"pattern", "minLength", "maxLength"},
    "integer": _EVERY | {"minimum", "maximum"},
    "boolean": _EVERY,
    "array": _EVERY | {"items", "minItems", "maxItems", "uniqueItems"},
}
# An array's items are strings, each checked on its own, so they take no default.
_ITEM_KEYWORDS = _KEYWORDS["string"] - {"default"}
_SCHEMA_KEYWORDS = frozenset(
    {"type", "properties", "required", "additionalProperties", "description", "title"}
)
_COUNTS = ("minLength", "maxLength", "minItems", "maxItems")


class ToolError(Exception):
    """A message for the agent; becomes an ``isError`` tool result."""


# The image types an MCP client is sure to draw (server/tools.mdx, "Image Content").
IMAGE_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp")


@dataclass(frozen=True)
class Image:
    """A picture in a tool result. stdmcp sends it as base64."""

    data: bytes
    mime_type: str

    def __post_init__(self) -> None:
        # Only bytes: len() then counts bytes for max_image_bytes, and base64 takes it.
        if type(self.data) is not bytes:
            raise TypeError(f"an image's data must be bytes, not {type(self.data).__name__}")
        if self.mime_type not in IMAGE_TYPES:
            raise ValueError(
                f"an image must be one of {', '.join(IMAGE_TYPES)}, not {self.mime_type}"
            )


@dataclass(frozen=True)
class Result:
    """What a handler may return in place of a mapping, when it has images to send."""

    structured: Mapping[str, object] | None = None
    images: tuple[Image, ...] = ()

    def __post_init__(self) -> None:
        if self.structured is None and not self.images:
            raise ValueError("a result needs structured content, an image, or both")


@dataclass(frozen=True)
class Hints:
    """What a tool does to the world, as ``tools/list`` tells the client."""

    read_only: bool = True
    destructive: bool = False
    idempotent: bool = True
    open_world: bool = False

    def __post_init__(self) -> None:
        if self.read_only and self.destructive:
            raise ValueError("a read-only tool cannot be destructive")


@dataclass(frozen=True)
class Tool:
    name: str
    title: str
    description: str
    input_schema: Schema
    handler: Callable[..., "Mapping[str, object] | Result | Questions | Started"]
    # No default: a tool that changes things must never be listed as read-only by omission.
    hints: Hints
    # A tool that asks questions or answers with tasks takes a Call after the caller.
    asks: bool = False
    tasks: bool = False

    def __post_init__(self) -> None:
        # validate() checks only what it knows, so a schema outside its subset
        # would let arguments through unchecked; refuse it at start instead.
        schema = self.input_schema
        # Plain dicts only: the host sends the schema in tools/list through json.dumps.
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError(f"{self.name}: the input schema must be an object schema")
        for keyword in schema:
            if keyword not in _SCHEMA_KEYWORDS:
                raise ValueError(
                    f"{self.name}: the input schema uses {keyword}, which stdmcp does not check"
                )
        if schema.get("additionalProperties", False) is not False:
            raise ValueError(
                f"{self.name}: additionalProperties must be false, because stdmcp refuses "
                "every argument the schema does not name"
            )
        properties = schema.get("properties", {})
        if not isinstance(properties, dict):
            raise ValueError(f"{self.name}: properties must be an object")
        for name, sub in properties.items():
            _check_property(self.name, name, sub)
        required = schema.get("required", [])
        if not isinstance(required, list):
            raise ValueError(f"{self.name}: required must be a list of argument names")
        for name in required:
            if name not in properties:
                raise ValueError(f"{self.name}: required names {name}, which properties lacks")

    def annotations(self) -> dict[str, object]:
        return {
            "title": self.title,
            "readOnlyHint": self.hints.read_only,
            "destructiveHint": self.hints.destructive,
            "idempotentHint": self.hints.idempotent,
            "openWorldHint": self.hints.open_world,
        }

    def listing(self) -> dict[str, object]:
        """The entry for this tool in a ``tools/list`` result."""
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.input_schema,
            "annotations": self.annotations(),
        }


_ARTICLES = {
    "string": "a string",
    "integer": "an integer",
    "boolean": "a boolean",
    "array": "an array",
}


def _is_whole(value: object) -> bool:
    # bool subclasses int, so it has to be excluded explicitly.
    return isinstance(value, int) and not isinstance(value, bool)


def _is_of(kind: str, value: object) -> bool:
    """Whether ``value`` has the JSON type ``kind``, as _check_value checks it."""
    if kind == "string":
        return isinstance(value, str)
    if kind == "integer":
        return _is_whole(value)
    if kind == "boolean":
        return isinstance(value, bool)
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _check_property(tool: str, name: str, schema: object, *, item: bool = False) -> None:
    """Raise unless ``schema`` uses only keywords that ``_check_value`` checks."""
    types = ("string",) if item else TYPES
    if not isinstance(schema, dict) or schema.get("type") not in types:
        raise ValueError(f"{tool}: argument {name} needs a type, one of {', '.join(types)}")
    kind = schema["type"]
    allowed = _ITEM_KEYWORDS if item else _KEYWORDS[kind]
    for keyword in schema:
        if keyword not in allowed:
            raise ValueError(
                f"{tool}: argument {name} uses {keyword}, which stdmcp does not check "
                f"for {_ARTICLES[kind]}"
            )
    for keyword in _COUNTS:
        if keyword in schema and not (_is_whole(schema[keyword]) and schema[keyword] >= 0):
            raise ValueError(
                f"{tool}: argument {name}: {keyword} must be a whole number, 0 or more"
            )
    for keyword in ("minimum", "maximum"):
        if keyword in schema and not _is_whole(schema[keyword]):
            raise ValueError(f"{tool}: argument {name}: {keyword} must be a whole number")
    if "pattern" in schema:
        try:
            re.compile(schema["pattern"], re.ASCII)
        except (TypeError, re.error):
            raise ValueError(
                f"{tool}: argument {name}: pattern is not a regular expression"
            ) from None
    if "enum" in schema and not (isinstance(schema["enum"], list) and schema["enum"]):
        raise ValueError(f"{tool}: argument {name}: enum must be a list of values")
    if "enum" in schema and not all(_is_of(kind, value) for value in schema["enum"]):
        raise ValueError(f"{tool}: argument {name}: each value in enum must be {_ARTICLES[kind]}")
    if "uniqueItems" in schema and not isinstance(schema["uniqueItems"], bool):
        raise ValueError(f"{tool}: argument {name}: uniqueItems must be true or false")
    if kind == "array":
        items = schema.get("items")
        if not isinstance(items, dict) or items.get("type") != "string":
            raise ValueError(f"{tool}: argument {name} needs items, a string schema")
        _check_property(tool, f"{name}[]", items, item=True)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _check_value(name: str, schema: Schema, value: object) -> None:
    kind = schema.get("type")
    if kind == "string":
        if not isinstance(value, str):
            raise ValueError(f"{name} must be a string")
        # len() counts code points, as JSON Schema's lengths do.
        if "minLength" in schema and len(value) < schema["minLength"]:
            raise ValueError(f"{name} must be at least {_count(schema['minLength'], 'character')}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            raise ValueError(f"{name} must be at most {_count(schema['maxLength'], 'character')}")
        pattern = schema.get("pattern")
        # ASCII classes, as JSON Schema clients read \d and \w, matched against the whole value.
        if pattern is not None and re.fullmatch(pattern, value, re.ASCII) is None:
            raise ValueError(f"{name} does not match the required pattern {pattern}")
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{name} must be an integer")
        if "minimum" in schema and value < schema["minimum"]:
            raise ValueError(f"{name} must be at least {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            raise ValueError(f"{name} must be at most {schema['maximum']}")
    elif kind == "boolean" and not isinstance(value, bool):
        raise ValueError(f"{name} must be a boolean")
    elif kind == "array":
        if not isinstance(value, list):
            raise ValueError(f"{name} must be an array")
        if "minItems" in schema and len(value) < schema["minItems"]:
            raise ValueError(f"{name} must have at least {_count(schema['minItems'], 'item')}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            raise ValueError(f"{name} must have at most {_count(schema['maxItems'], 'item')}")
        for index, item in enumerate(value):
            _check_value(f"{name}[{index}]", schema["items"], item)
        # Every item is a string by now, so each can go in a set.
        if schema.get("uniqueItems") and len(set(value)) < len(value):
            raise ValueError(f"{name} must not repeat an item")
    if "enum" in schema and value not in schema["enum"]:
        allowed = ", ".join(repr(v) for v in schema["enum"])
        raise ValueError(f"{name} must be one of: {allowed}")


def validate(schema: Schema, args: object) -> dict[str, object]:
    """Return ``args`` with defaults filled in, or raise ``ValueError``."""
    if not isinstance(args, dict):
        raise ValueError("arguments must be an object")
    properties = schema.get("properties", {})
    unknown = sorted(set(args) - set(properties))
    if unknown:
        raise ValueError(f"unknown argument: {', '.join(unknown)}")
    for name in schema.get("required", []):
        if name not in args:
            raise ValueError(f"missing required argument: {name}")
    out = dict(args)
    for name, sub in properties.items():
        if name in out:
            _check_value(name, sub, out[name])
        elif "default" in sub:
            # A copy, so a handler that changes a default list changes it for one call.
            out[name] = copy.deepcopy(sub["default"])
    return out
