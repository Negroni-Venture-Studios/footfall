"""What a tool's handler learns about its call: whether the client can answer a form, and
whether it declared the Tasks extension.

Sections are named by their path under ``docs/specification/`` in
modelcontextprotocol/modelcontextprotocol, revision ``2026-07-28``.
"""

import unittest
from collections.abc import Hashable, Mapping
from typing import Any

from stdmcp import Answer, App, BearerAuth, Call, Hints, TaskState, Tool, answer

MODERN = "2026-07-28"
CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
METADATA = "https://f.test/.well-known/oauth-protected-resource/mcp"
CALLER = ("person", 583231)
SCHEMA = {"type": "object", "properties": {"app": {"type": "string"}}}
TASKS = "io.modelcontextprotocol/tasks"


def modern(
    method: str, params: dict[str, Any], capabilities: object = None
) -> tuple[dict[str, str], dict[str, Any]]:
    """A 2026-07-28 request whose ``_meta`` declares ``capabilities``, unless it is None."""
    meta: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
    }
    if capabilities is not None:
        meta[CAPABILITIES_KEY] = capabilities
    headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if method == "tools/call":
        headers["Mcp-Name"] = params["name"]
    return headers, {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": {**params, "_meta": meta},
    }


class NoTasks:
    """A task store that holds no tasks. No handler here starts one."""

    def get(self, caller: Hashable, task_id: str) -> TaskState | None:
        return None

    def answer(self, caller: Hashable, task_id: str, answers: Mapping[str, Answer]) -> bool:
        return False

    def cancel(self, caller: Hashable, task_id: str) -> bool:
        return False


class Recorder:
    """The host's side: each handler records how it was called."""

    def __init__(self) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def handler(self, *positional: Any, **arguments: Any) -> dict[str, object]:
        self.calls.append((positional, arguments))
        return {"ok": True}

    def authorise(self, token: str) -> Hashable | None:
        return CALLER if token == "tok-42" else None

    def app(self, *, authorised: bool = False) -> App:
        return App(
            name="example",
            version="1.0.0",
            title="Example",
            description="A server for tests.",
            instructions="Ask about runs.",
            url="https://f.test/mcp",
            tools=(
                Tool("start", "Start", "Starts.", SCHEMA, self.handler, Hints(), asks=True),
                Tool("follow", "Follow", "Follows.", SCHEMA, self.handler, Hints(), tasks=True),
                Tool("plain", "Plain", "Neither asks nor tasks.", SCHEMA, self.handler, Hints()),
            ),
            auth=BearerAuth(METADATA, self.authorise) if authorised else None,
            seal_key=b"k" * 32,
            tasks=NoTasks(),
        )

    def call_for(self, tool: str, capabilities: object) -> Call:
        """The Call that ``tool``'s handler got under a 2026-07-28 request."""
        headers, message = modern(
            "tools/call", {"name": tool, "arguments": {"app": "floodwatch"}}, capabilities
        )
        reply = answer(self.app(), headers, message)
        assert reply.body is not None
        result = reply.body["result"]
        assert isinstance(result, dict) and result["isError"] is False, reply.body
        positional, arguments = self.calls[-1]
        assert arguments == {"app": "floodwatch"}, arguments
        (call,) = positional
        assert isinstance(call, Call), call
        return call


class CapabilitiesTests(unittest.TestCase):
    # client/elicitation.mdx, "Capabilities": an empty elicitation object means form mode.
    def test_a_client_answers_forms_when_its_capabilities_say_elicitation(self) -> None:
        answering: tuple[object, ...] = (
            {"elicitation": {}},
            {"elicitation": {"form": {}, "url": {}}},
        )
        for capabilities in answering:
            with self.subTest(capabilities=capabilities):
                call = Recorder().call_for("start", capabilities)
                self.assertEqual(call, Call(can_ask=True, can_task=False))
        not_answering: tuple[object, ...] = (
            {"elicitation": {"url": {}}},
            {"elicitation": "yes"},
            {"elicitation": {"form": True}},
            {},
            None,
            "everything",
        )
        for capabilities in not_answering:
            with self.subTest(capabilities=capabilities):
                call = Recorder().call_for("start", capabilities)
                self.assertEqual(call, Call(can_ask=False, can_task=False))

    # The Tasks extension, "Capabilities": the client declares it among its extensions.
    def test_a_client_declares_tasks_among_its_extensions(self) -> None:
        call = Recorder().call_for("follow", {"extensions": {TASKS: {}}})
        self.assertEqual(call, Call(can_ask=False, can_task=True))
        both: dict[str, object] = {"elicitation": {}, "extensions": {TASKS: {}}}
        self.assertEqual(Recorder().call_for("follow", both), Call(can_ask=True, can_task=True))
        undeclared: tuple[object, ...] = (
            {"extensions": {TASKS: True}},
            {"extensions": []},
            {"extensions": {"io.modelcontextprotocol/skills": {}}},
        )
        for capabilities in undeclared:
            with self.subTest(capabilities=capabilities):
                call = Recorder().call_for("follow", capabilities)
                self.assertEqual(call, Call(can_ask=False, can_task=False))

    def test_a_handshake_request_can_neither_ask_nor_task(self) -> None:
        recorder = Recorder()
        capabilities: dict[str, object] = {"elicitation": {}, "extensions": {TASKS: {}}}
        params = {
            "name": "start",
            "arguments": {"app": "floodwatch"},
            "_meta": {CAPABILITIES_KEY: capabilities},
        }
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        reply = answer(recorder.app(), {"MCP-Protocol-Version": "2025-11-25"}, message)
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            recorder.calls, [((Call(can_ask=False, can_task=False),), {"app": "floodwatch"})]
        )


class HandlerTests(unittest.TestCase):
    def test_the_call_comes_after_the_caller(self) -> None:
        recorder = Recorder()
        headers, message = modern(
            "tools/call", {"name": "start", "arguments": {"app": "floodwatch"}}, {"elicitation": {}}
        )
        headers["Authorization"] = "Bearer tok-42"
        reply = answer(recorder.app(authorised=True), headers, message)
        self.assertEqual(reply.status, 200)
        self.assertEqual(
            recorder.calls, [((CALLER, Call(can_ask=True, can_task=False)), {"app": "floodwatch"})]
        )

    def test_a_tool_that_neither_asks_nor_tasks_gets_no_call(self) -> None:
        for authorised, positional in ((False, ()), (True, (CALLER,))):
            with self.subTest(authorised=authorised):
                recorder = Recorder()
                headers, message = modern(
                    "tools/call",
                    {"name": "plain", "arguments": {"app": "floodwatch"}},
                    {"elicitation": {}, "extensions": {TASKS: {}}},
                )
                headers["Authorization"] = "Bearer tok-42"
                reply = answer(recorder.app(authorised=authorised), headers, message)
                self.assertEqual(reply.status, 200)
                self.assertEqual(recorder.calls, [(positional, {"app": "floodwatch"})])


if __name__ == "__main__":
    unittest.main()
