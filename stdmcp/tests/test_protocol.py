"""Protocol dispatch, each rule pinned to the MCP specification section it comes from.

Sections are named by their path under ``docs/specification/`` in
modelcontextprotocol/modelcontextprotocol: revision ``2026-07-28`` unless
another revision is given.
"""

import base64
import dataclasses
import email.message
import json
import unittest
from collections.abc import Callable, Mapping
from typing import Any

import stdmcp
from stdmcp import SUPPORTED_VERSIONS, App, Hints, Image, Result, Tool, ToolError
from stdmcp.protocol import MODERN

SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"
VERSION_KEY = "io.modelcontextprotocol/protocolVersion"


def dispatch(
    app: App, headers: Mapping[str, str] | email.message.Message, message: object
) -> tuple[int, Any]:
    """stdmcp's dispatch, with its answer typed as JSON for the assertions."""
    return stdmcp.dispatch(app, headers, message)  # type: ignore[arg-type]


def _echo(station: str, days: int) -> dict[str, object]:
    return {"station": station, "days": days, "river": "Afon Taf"}


def _refuse(station: str, days: int) -> dict[str, object]:
    raise ToolError(f"No gauge called {station}.")


def _crash(station: str, days: int) -> dict[str, object]:
    raise RuntimeError("database at /secret/path is locked")


def _unserialisable(station: str, days: int) -> dict[str, object]:
    return {"stations": {station}}


def _not_a_number(station: str, days: int) -> dict[str, object]:
    return {"level": float("nan")}


def _a_list(station: str, days: int) -> Any:
    return [station]


def _huge(station: str, days: int) -> dict[str, object]:
    return {"data": "x" * 500}


SCHEMA = {
    "type": "object",
    "properties": {
        "station": {"type": "string"},
        "days": {"type": "integer", "minimum": 1, "maximum": 30, "default": 7},
    },
    "required": ["station"],
    "additionalProperties": False,
}


def _tool(name: str, handler: Callable[..., Any]) -> Tool:
    return Tool(
        name=name,
        title=name.title(),
        description=f"The {name} tool.",
        input_schema=SCHEMA,
        handler=handler,
        hints=Hints(),
    )


APP = App(
    name="example",
    version="1.2.3",
    title="Example Server",
    description="A server for tests.",
    instructions="Ask about rivers.",
    url="https://example.org/mcp",
    tools=(
        _tool("echo", _echo),
        _tool("refuse", _refuse),
        _tool("crash", _crash),
        _tool("huge", _huge),
        _tool("Afon Tâf", _echo),
        _tool("odd", _unserialisable),
        _tool("nan", _not_a_number),
        _tool("listy", _a_list),
    ),
    max_result_chars=200,
)


HELLO = {
    "protocolVersion": "2025-11-25",
    "capabilities": {},
    "clientInfo": {"name": "c", "version": "1"},
}


def legacy(
    method: str,
    params: dict[str, Any] | None = None,
    id: object = 1,
    version: str | None = "2025-11-25",
) -> tuple[dict[str, str], dict[str, Any]]:
    """A handshake-era request: no ``_meta`` version, the header if given."""
    headers = {} if version is None else {"MCP-Protocol-Version": version}
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": id, "method": method}
    if params is not None:
        message["params"] = params
    return headers, message


def modern(
    method: str,
    params: dict[str, Any] | None = None,
    id: object = 1,
    name: str | None = None,
    version: str = MODERN,
    meta_version: object = MODERN,
    extra_headers: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A stateless request with consistent headers, unless told otherwise."""
    params = dict(params or {})
    params["_meta"] = {
        VERSION_KEY: meta_version,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers: dict[str, Any] = {"MCP-Protocol-Version": version, "Mcp-Method": method}
    if method == "tools/call":
        headers["Mcp-Name"] = params.get("name") if name is None else name
    headers.update(extra_headers or {})
    return headers, {"jsonrpc": "2.0", "id": id, "method": method, "params": params}


class MessageShapeTests(unittest.TestCase):
    # basic/transports/streamable-http.mdx, "Sending Messages": the body MUST be a
    # single JSON-RPC request or notification. Batches are not part of this revision.
    def test_not_an_object_or_a_batch_is_an_invalid_request(self) -> None:
        invalid = (
            [{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
            "ping",
            3,
            None,
            {"id": 1},
            {"jsonrpc": "1.0", "id": 1, "method": "ping"},
            {"jsonrpc": "2.0", "id": None, "method": "ping"},
        )
        for message in invalid:
            with self.subTest(message=message):
                status, body = dispatch(APP, {}, message)
                self.assertEqual(status, 400)
                self.assertEqual(body["error"]["code"], -32600)
                self.assertEqual(body["jsonrpc"], "2.0")

    # basic/transports/streamable-http.mdx, "Sending Messages", item 5: an accepted
    # notification gets 202 with no body.
    def test_notification_is_accepted_without_a_body(self) -> None:
        for headers in (
            {},
            {"MCP-Protocol-Version": "2025-11-25"},
            {"MCP-Protocol-Version": MODERN},
        ):
            with self.subTest(headers=headers):
                self.assertEqual(
                    dispatch(
                        APP, headers, {"jsonrpc": "2.0", "method": "notifications/initialized"}
                    ),
                    (202, None),
                )


class LegacyTests(unittest.TestCase):
    # 2025-11-25/basic/lifecycle.mdx, "Initialization" and "Version Negotiation".
    def test_initialize_negotiates_a_version(self) -> None:
        for requested, answered in (
            ("2025-06-18", "2025-06-18"),
            ("2025-03-26", "2025-03-26"),
            ("2024-11-05", "2025-11-25"),
        ):
            with self.subTest(requested=requested):
                headers, message = legacy(
                    "initialize", {**HELLO, "protocolVersion": requested}, version=None
                )
                status, body = dispatch(APP, headers, message)
                self.assertEqual(status, 200)
                self.assertEqual(body["id"], 1)
                self.assertEqual(
                    body["result"],
                    {
                        "protocolVersion": answered,
                        "capabilities": {"tools": {}},
                        "serverInfo": {
                            "name": "example",
                            "title": "Example Server",
                            "version": "1.2.3",
                        },
                        "instructions": "Ask about rivers.",
                    },
                )

    # 2025-11-25/basic/utilities/ping.mdx: the receiver responds with an empty result.
    def test_ping(self) -> None:
        self.assertEqual(
            dispatch(APP, *legacy("ping", id="p")),
            (200, {"jsonrpc": "2.0", "id": "p", "result": {}}),
        )

    # 2025-11-25/basic/transports.mdx, "Protocol Version Header": an unsupported
    # version gets 400; the body uses the -32022 shape of basic/versioning.mdx so
    # dual-era clients recognise it.
    def test_unknown_legacy_header_version_is_rejected(self) -> None:
        status, body = dispatch(APP, *legacy("tools/list", version="2024-01-01"))
        self.assertEqual(status, 400)
        self.assertEqual(body["error"]["code"], -32022)
        self.assertEqual(
            body["error"]["data"],
            {"supported": list(SUPPORTED_VERSIONS), "requested": "2024-01-01"},
        )

    # basic/transports/streamable-http.mdx, "Protocol Version Header": a request
    # without the header MAY be treated as 2025-03-26.
    def test_missing_header_is_treated_as_2025_03_26(self) -> None:
        status, body = dispatch(APP, *legacy("tools/list", version=None))
        self.assertEqual(status, 200)
        self.assertNotIn("resultType", body["result"])

    # basic/transports/streamable-http.mdx, "Earlier Streamable HTTP Revisions": an
    # Mcp-Session-Id is ignored, and none is minted.
    def test_session_id_is_ignored(self) -> None:
        headers, message = legacy("tools/list")
        headers["Mcp-Session-Id"] = "abc"
        status, body = dispatch(APP, headers, message)
        self.assertEqual(status, 200)
        self.assertNotIn("Mcp-Session-Id", json.dumps(body))


class ModernSelectionTests(unittest.TestCase):
    # basic/transports/streamable-http.mdx, "Protocol Version Header": the header
    # MUST match _meta, else 400 HeaderMismatch.
    def test_header_and_meta_version_disagree(self) -> None:
        for headers, message in (
            modern("tools/list", version="2025-11-25"),
            modern("tools/list", meta_version="2025-11-25"),
            legacy("tools/list", version=MODERN),
        ):
            with self.subTest(headers=headers):
                status, body = dispatch(APP, headers, message)
                self.assertEqual(status, 400)
                self.assertEqual(body["error"]["code"], -32020)

    # basic/transports/streamable-http.mdx, "Standard Request Headers" and
    # "Server Validation": Mcp-Method and Mcp-Name must be present and match.
    def test_mcp_method_and_name_must_match_the_body(self) -> None:
        mismatched_method = modern("tools/list", extra_headers={"Mcp-Method": "tools/call"})
        missing_method = modern("tools/list")
        del missing_method[0]["Mcp-Method"]
        mismatched_name = modern(
            "tools/call", {"name": "echo", "arguments": {"station": "1"}}, name="refuse"
        )
        missing_name = modern("tools/call", {"name": "echo", "arguments": {"station": "1"}})
        del missing_name[0]["Mcp-Name"]
        for headers, message in (mismatched_method, missing_method, mismatched_name, missing_name):
            with self.subTest(headers=headers):
                status, body = dispatch(APP, headers, message)
                self.assertEqual(status, 400)
                self.assertEqual(body["error"]["code"], -32020)

    # basic/versioning.mdx, "Protocol Version Negotiation": UnsupportedProtocolVersionError.
    def test_unsupported_modern_version(self) -> None:
        status, body = dispatch(
            APP, *modern("tools/list", version="1900-01-01", meta_version="1900-01-01")
        )
        self.assertEqual(status, 400)
        self.assertEqual(
            body,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {
                    "code": -32022,
                    "message": "Unsupported protocol version",
                    "data": {"supported": list(SUPPORTED_VERSIONS), "requested": "1900-01-01"},
                },
            },
        )

    # basic/transports/streamable-http.mdx, "Case Sensitivity": header names are
    # case-insensitive; http.server hands over an email.message.Message.
    def test_headers_from_http_server_are_case_insensitive(self) -> None:
        headers, message = modern("tools/list")
        parsed = email.message.Message()
        for key, value in headers.items():
            parsed[key.upper()] = value
        status, _body = dispatch(APP, parsed, message)
        self.assertEqual(status, 200)
        lowered = {key.lower(): value for key, value in headers.items()}
        self.assertEqual(dispatch(APP, lowered, message)[0], 200)


class DiscoverTests(unittest.TestCase):
    # server/discover.mdx, "Response".
    def test_server_discover(self) -> None:
        status, body = dispatch(APP, *modern("server/discover"))
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["supportedVersions"], list(SUPPORTED_VERSIONS))
        self.assertEqual(result["capabilities"], {"tools": {}})
        self.assertEqual(result["_meta"][SERVER_INFO_KEY]["name"], "example")
        self.assertEqual(result["_meta"][SERVER_INFO_KEY]["version"], "1.2.3")
        self.assertEqual(result["instructions"], "Ask about rivers.")
        self.assertEqual(result["ttlMs"], 3600000)
        self.assertEqual(result["cacheScope"], "public")


class ToolsListTests(unittest.TestCase):
    # server/tools.mdx, "Listing Tools"; schema.ts CacheableResult for the modern extras.
    def test_tools_list(self) -> None:
        names = ["echo", "refuse", "crash", "huge", "Afon Tâf", "odd", "nan", "listy"]
        status, body = dispatch(APP, *legacy("tools/list"))
        self.assertEqual(status, 200)
        self.assertEqual([t["name"] for t in body["result"]["tools"]], names)
        self.assertEqual(body["result"]["tools"][0], APP.tools[0].listing())
        self.assertEqual(set(body["result"]), {"tools"})

        status, body = dispatch(APP, *modern("tools/list"))
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual([t["name"] for t in result["tools"]], names)
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["ttlMs"], 3600000)
        self.assertEqual(result["cacheScope"], "public")


class ToolsCallTests(unittest.TestCase):
    # server/tools.mdx, "Error Handling": an unknown tool is a protocol error.
    def test_unknown_tool(self) -> None:
        params = {"name": "x", "arguments": {}}
        for headers, message in (legacy("tools/call", params), modern("tools/call", params)):
            with self.subTest(headers=headers):
                status, body = dispatch(APP, headers, message)
                self.assertEqual(status, 200)
                self.assertEqual(body["error"], {"code": -32602, "message": "Unknown tool: x"})

    # server/tools.mdx, "Error Handling" (and 2025-11-25/changelog.mdx, SEP-1303):
    # input validation errors are tool execution errors, so the model can correct
    # itself. Arguments that are not an object fail the CallToolRequest schema and
    # stay a protocol error.
    def test_invalid_arguments(self) -> None:
        status, body = dispatch(
            APP, *legacy("tools/call", {"name": "echo", "arguments": {"station": "1", "days": 99}})
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"],
            {"content": [{"type": "text", "text": "days must be at most 30"}], "isError": True},
        )

        status, body = dispatch(APP, *legacy("tools/call", {"name": "echo", "arguments": ["1"]}))
        self.assertEqual(status, 200)
        self.assertEqual(body["error"]["code"], -32602)

    # server/tools.mdx, "Calling Tools", "Text Content" and "Structured Content".
    def test_handler_result(self) -> None:
        expected = {"station": "1", "days": 7, "river": "Afon Taf"}
        status, body = dispatch(
            APP, *legacy("tools/call", {"name": "echo", "arguments": {"station": "1"}})
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"],
            {
                "content": [{"type": "text", "text": json.dumps(expected, ensure_ascii=False)}],
                "structuredContent": expected,
                "isError": False,
            },
        )

        status, body = dispatch(
            APP, *modern("tools/call", {"name": "echo", "arguments": {"station": "1"}})
        )
        result = body["result"]
        self.assertEqual(result["structuredContent"], expected)
        self.assertIs(result["isError"], False)
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["_meta"][SERVER_INFO_KEY]["name"], "example")

    # server/tools.mdx, "Error Handling": tool execution errors are results with isError.
    def test_handler_raises_tool_error(self) -> None:
        status, body = dispatch(
            APP, *legacy("tools/call", {"name": "refuse", "arguments": {"station": "Z"}})
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"],
            {"content": [{"type": "text", "text": "No gauge called Z."}], "isError": True},
        )

    # server/tools.mdx, "Security Considerations": servers must not leak internals.
    def test_handler_crash_is_logged_not_returned(self) -> None:
        with self.assertLogs("stdmcp", "ERROR") as logs:
            status, body = dispatch(
                APP, *modern("tools/call", {"name": "crash", "arguments": {"station": "1"}})
            )
        self.assertEqual(status, 200)
        self.assertIs(body["result"]["isError"], True)
        self.assertEqual(
            body["result"]["content"],
            [{"type": "text", "text": "The server couldn't answer that just now."}],
        )
        self.assertNotIn("secret", json.dumps(body))
        self.assertIn("database at /secret/path is locked", "\n".join(logs.output))

    # server/tools.mdx, "Error Handling": a result that cannot be sent is a server
    # error, reported like any other crash rather than escaping dispatch.
    def test_unserialisable_result_is_logged_not_raised(self) -> None:
        with self.assertLogs("stdmcp", "ERROR"):
            status, body = dispatch(
                APP, *legacy("tools/call", {"name": "odd", "arguments": {"station": "1"}})
            )
        self.assertEqual(status, 200)
        crashed = "The server couldn't answer that just now."
        self.assertEqual(
            body["result"], {"content": [{"type": "text", "text": crashed}], "isError": True}
        )

    # JSON has no NaN or infinity, and structuredContent must be an object (server/tools.mdx).
    def test_results_that_are_not_a_json_object_are_handler_failures(self) -> None:
        crashed = "The server couldn't answer that just now."
        for name in ("nan", "listy"):
            with self.subTest(tool=name), self.assertLogs("stdmcp", "ERROR"):
                status, body = dispatch(
                    APP, *legacy("tools/call", {"name": name, "arguments": {"station": "1"}})
                )
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["result"],
                    {"content": [{"type": "text", "text": crashed}], "isError": True},
                )

    # server/tools.mdx, "Security Considerations": servers should limit what they return.
    def test_result_over_the_limit(self) -> None:
        status, body = dispatch(
            APP, *legacy("tools/call", {"name": "huge", "arguments": {"station": "1"}})
        )
        self.assertEqual(status, 200)
        too_large = "The answer was too large; ask for less."
        self.assertEqual(
            body["result"], {"content": [{"type": "text", "text": too_large}], "isError": True}
        )


PNG = b"\x89PNG\r\n\x1a\n"
PNG_CONTENT = {"type": "image", "data": "iVBORw0KGgo=", "mimeType": "image/png"}
NO_ARGUMENTS = {"type": "object"}


def _imaging(
    handler: Callable[[], Any],
    max_image_bytes: int = APP.max_image_bytes,
    max_result_chars: int = APP.max_result_chars,
) -> App:
    """APP with one tool, "shot", that takes no arguments."""
    tool = Tool("shot", "Shot", "Takes a screenshot.", NO_ARGUMENTS, handler, Hints())
    return dataclasses.replace(
        APP, tools=(tool,), max_image_bytes=max_image_bytes, max_result_chars=max_result_chars
    )


def _shot(app: App, version: str = MODERN) -> Any:
    params = {"name": "shot", "arguments": {}}
    request = (
        modern("tools/call", params)
        if version == MODERN
        else legacy("tools/call", params, version=version)
    )
    status, body = dispatch(app, *request)
    assert status == 200, body
    return body["result"]


class ImageTests(unittest.TestCase):
    # server/tools.mdx, "Image Content": a tool result may hold base64 images.
    def test_a_tool_result_can_hold_an_image(self) -> None:
        app = _imaging(lambda: Result({"screenshot": "s_7"}, (Image(PNG, "image/png"),)))
        result = _shot(app)
        self.assertEqual(
            result["content"],
            [{"type": "text", "text": '{"screenshot": "s_7"}'}, PNG_CONTENT],
        )
        self.assertEqual(result["structuredContent"], {"screenshot": "s_7"})
        self.assertIs(result["isError"], False)

    def test_an_image_reaches_a_handshake_client_too(self) -> None:
        app = _imaging(lambda: Result({"screenshot": "s_7"}, (Image(PNG, "image/png"),)))
        self.assertEqual(_shot(app, "2025-03-26")["content"], _shot(app)["content"])

    def test_a_result_with_only_an_image_has_no_structured_content(self) -> None:
        app = _imaging(lambda: Result(images=(Image(PNG, "image/png"),)))
        result = _shot(app)
        self.assertEqual(result["content"], [PNG_CONTENT])
        self.assertNotIn("structuredContent", result)
        self.assertIs(result["isError"], False)

    def test_an_image_of_another_type_is_a_tool_failure(self) -> None:
        app = _imaging(lambda: Result(images=(Image(b"<svg/>", "image/svg+xml"),)))
        with self.assertLogs("stdmcp", "ERROR") as logs:
            result = _shot(app)
        self.assertEqual(
            result["content"],
            [{"type": "text", "text": "The server couldn't answer that just now."}],
        )
        self.assertIs(result["isError"], True)
        self.assertIn("tool shot failed", "\n".join(logs.output))

    def test_an_image_over_the_limit_is_too_large(self) -> None:
        app = _imaging(lambda: Result(images=(Image(PNG, "image/png"),)), max_image_bytes=7)
        result = _shot(app)
        self.assertEqual(
            result["content"], [{"type": "text", "text": "The answer was too large; ask for less."}]
        )
        self.assertIs(result["isError"], True)

    def test_images_do_not_count_towards_the_text_limit(self) -> None:
        image = Image(PNG * 10, "image/png")
        app = _imaging(lambda: Result({"s": "1"}, (image,)), max_result_chars=40)
        result = _shot(app)
        self.assertIs(result["isError"], False)
        self.assertGreater(len(result["content"][1]["data"]), 40)

    def test_something_else_among_the_images_is_a_tool_failure(self) -> None:
        stray: Any = ("not an image",)
        app = _imaging(lambda: Result(images=stray))
        with self.assertLogs("stdmcp", "ERROR") as logs:
            result = _shot(app)
        self.assertEqual(
            result["content"],
            [{"type": "text", "text": "The server couldn't answer that just now."}],
        )
        self.assertIn("among its images", "\n".join(logs.output))

    def test_an_images_data_must_be_bytes(self) -> None:
        """A str would fail outside the handler, and a memoryview's len counts items."""
        for data in ("iVBORw0KGgo=", memoryview(PNG).cast("Q"), bytearray(PNG)):
            data_: Any = data
            with self.subTest(data=type(data).__name__), self.assertRaises(TypeError):
                Image(data_, "image/png")

    def test_an_empty_result_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            Result()


class UnknownMethodTests(unittest.TestCase):
    # basic/transports/streamable-http.mdx, "Protocol Version Header": 404 with
    # -32601 under the modern rules; legacy keeps plain JSON-RPC over 200.
    def test_unknown_method(self) -> None:
        status, body = dispatch(APP, *modern("resources/list"))
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], -32601)

        status, body = dispatch(APP, *legacy("resources/list"))
        self.assertEqual(status, 200)
        self.assertEqual(body["error"]["code"], -32601)

        # initialize belongs to the handshake versions only.
        status, body = dispatch(APP, *modern("initialize"))
        self.assertEqual(status, 404)


class ReviewFocusTests(unittest.TestCase):
    # basic/transports/streamable-http.mdx, "Value Encoding": servers MUST decode an
    # encoded Mcp-Name before comparing it with the body.
    def test_mcp_name_base64_sentinel_is_decoded(self) -> None:
        params = {"name": "Afon Tâf", "arguments": {"station": "1"}}
        encoded = "=?base64?" + base64.b64encode("Afon Tâf".encode()).decode("ascii") + "?="
        status, body = dispatch(APP, *modern("tools/call", params, name=encoded))
        self.assertEqual(status, 200)
        self.assertIs(body["result"]["isError"], False)

        wrong = "=?base64?" + base64.b64encode(b"echo").decode("ascii") + "?="
        status, body = dispatch(APP, *modern("tools/call", params, name=wrong))
        self.assertEqual((status, body["error"]["code"]), (400, -32020))

        status, body = dispatch(APP, *modern("tools/call", params, name="=?base64?not base64!?="))
        self.assertEqual((status, body["error"]["code"]), (400, -32020))

        # http.server decodes header bytes as Latin-1, so a sentinel can hold non-ASCII.
        status, body = dispatch(APP, *modern("tools/call", params, name="=?base64?é?="))
        self.assertEqual((status, body["error"]["code"]), (400, -32020))

    # basic/versioning.mdx, "Backward Compatibility": a dual-era server may serve both
    # eras on one endpoint; no session is kept between requests.
    def test_each_request_is_judged_on_its_own(self) -> None:
        headers, message = legacy("initialize", HELLO, version=None)
        first = dispatch(APP, headers, message)
        second = dispatch(APP, *modern("tools/list", extra_headers={"Mcp-Session-Id": "abc"}))
        self.assertEqual(first[0], 200)
        self.assertEqual(second[0], 200)
        self.assertIn("protocolVersion", first[1]["result"])
        self.assertEqual(second[1]["result"]["resultType"], "complete")
        for _, body in (first, second):
            self.assertNotIn("session", json.dumps(body).lower())


if __name__ == "__main__":
    unittest.main()
