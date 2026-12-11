"""Questions in the middle of a tool call, each rule pinned to where it comes from.

Sections are named by their path under ``docs/specification/`` in
modelcontextprotocol/modelcontextprotocol, revision ``2026-07-28``:
``basic/patterns/mrtr.mdx`` for multi-round-trip requests and
``client/elicitation.mdx`` for forms.
"""

import base64
import dataclasses
import hashlib
import hmac
import json
import logging
import unittest
from collections.abc import Hashable
from typing import Any

from stdmcp import (
    Answer,
    App,
    BearerAuth,
    Call,
    Hints,
    Question,
    Questions,
    Reply,
    Tool,
    answer,
)
from stdmcp.asking import Reopened, StateRefused, answers_from, issue, reopen

QUESTION = Question(
    "approve",
    "Start the run?",
    {
        "type": "object",
        "properties": {"approve": {"type": "boolean", "title": "Start the run"}},
        "required": ["approve"],
    },
)
KEY = b"k" * 32
OTHER_KEY = b"o" * 32
CALLER = ("person", 583231)
EXPIRES = 1_800_000_000
NOT_OURS = "requestState is not one this server issued"
MODERN = "2026-07-28"
FORMS: dict[str, object] = {"elicitation": {}}
METADATA = "https://f.test/.well-known/oauth-protected-resource/mcp"
TOKENS: dict[str, Hashable] = {"tok-42": CALLER, "tok-43": ("person", 2)}
CRASHED = "The server couldn't answer that just now."
SERVER_INFO = {
    "name": "example",
    "title": "Example",
    "version": "1.0.0",
    "description": "A server for tests.",
}
START_SCHEMA = {
    "type": "object",
    "properties": {
        "app": {"type": "string"},
        "personas": {"type": "integer", "minimum": 1, "maximum": 32, "default": 3},
    },
    "required": ["app"],
}


def _form(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "properties": properties}


def _seal(key: bytes, payload: bytes) -> str:
    """A state over ``payload`` that carries a correct signature under ``key``."""
    body = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    signature = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
    return body + "." + base64.urlsafe_b64encode(signature).rstrip(b"=").decode("ascii")


def _issue(**overrides: Any) -> str:
    fields: dict[str, Any] = {
        "tool": "start",
        "arguments": {"app": "floodwatch", "personas": 3},
        "caller": CALLER,
        "expires": EXPIRES,
        "round": 2,
        "questions": Questions((QUESTION,), keep={"run": "r-7"}),
    }
    fields.update(overrides)
    return issue(KEY, **fields)


def _reopen(state: object, **overrides: Any) -> Reopened:
    fields: dict[str, Any] = {
        "tool": "start",
        "arguments": {"app": "floodwatch", "personas": 3},
        "caller": CALLER,
        "now": EXPIRES - 1,
    }
    fields.update(overrides)
    return reopen(KEY, state, **fields)


def _flip(text: str, index: int) -> str:
    """``text`` with the character at ``index`` swapped for another base64url character."""
    swapped = "A" if text[index] != "A" else "B"
    return text[:index] + swapped + text[index + 1 :]


class QuestionTests(unittest.TestCase):
    # client/elicitation.mdx, "Form Mode": a request carries a message and a requested schema.
    def test_a_question_asks_with_a_form(self) -> None:
        self.assertEqual(
            QUESTION.request(),
            {
                "method": "elicitation/create",
                "params": {
                    "mode": "form",
                    "message": "Start the run?",
                    "requestedSchema": QUESTION.schema,
                },
            },
        )

    # client/elicitation.mdx, "Supported Schema Types": a flat object of primitive properties.
    def test_a_question_schema_is_flat_and_checked_when_made(self) -> None:
        refused: list[tuple[str, Any]] = [
            ("approve", _form(names={"type": "array", "items": {"type": "string"}})),
            ("approve", _form(app={"type": "object", "properties": {}})),
            ("approve", _form(app={"type": "string", "pattern": "^[a-z]+$"})),
            ("approve", _form(email={"type": "string", "format": "email"})),
            ("approve", {**_form(approve={"type": "boolean"}), "additionalProperties": False}),
            ("approve", {"type": "object"}),
            ("approve", _form()),
            ("approve", {"type": "string", "properties": {"approve": {"type": "boolean"}}}),
            ("approve", {**_form(approve={"type": "boolean"}), "required": ["other"]}),
            ("run id", _form(approve={"type": "boolean"})),
            ("a" * 65, _form(approve={"type": "boolean"})),
            ("", _form(approve={"type": "boolean"})),
        ]
        for key, schema in refused:
            with self.subTest(key=key, schema=schema), self.assertRaises(ValueError):
                Question(key, "Start the run?", schema)
        accepted = _form(
            approve={"type": "boolean", "default": False, "description": "Yes to start"},
            note={"type": "string", "minLength": 1, "maxLength": 200, "title": "Note"},
            model={"type": "string", "enum": ["haiku", "sonnet"]},
            personas={"type": "integer", "minimum": 1, "maximum": 32},
        )
        Question("a" * 64, "Start the run?", accepted)
        Question("run_id-2", "Start the run?", accepted)

    # client/elicitation.mdx: the form shows a default first, so it must be a valid answer.
    def test_a_default_must_fit_its_property(self) -> None:
        for prop in (
            {"type": "boolean", "default": "yes"},
            {"type": "integer", "default": True},
            {"type": "string", "enum": ["haiku", "sonnet"], "default": "opus"},
            {"type": "integer", "minimum": 1, "default": 0},
        ):
            with self.subTest(prop=prop), self.assertRaises(ValueError):
                Question("approve", "Start the run?", _form(approve=prop))


class QuestionsTests(unittest.TestCase):
    # Claude's documentation asks for at most four questions in a round.
    def test_a_round_holds_one_to_four_questions_with_distinct_keys(self) -> None:
        other = Question("note", "Anything to add?", _form(note={"type": "string"}))
        with self.assertRaises(ValueError):
            Questions(())
        with self.assertRaises(ValueError):
            Questions(tuple(Question(f"q{n}", "?", QUESTION.schema) for n in range(5)))
        with self.assertRaises(ValueError):
            Questions((QUESTION, QUESTION))
        with self.assertRaises(ValueError):
            Questions((QUESTION,), keep={"run": object()})
        Questions(tuple(Question(f"q{n}", "?", QUESTION.schema) for n in range(4)))
        Questions((QUESTION, other), keep={"run": "r-7", "estimate": [1, 2]})


class AnswerTests(unittest.TestCase):
    # basic/patterns/mrtr.mdx: the server checks what comes back and asks again for the rest.
    def test_answers_keep_only_valid_answers_to_the_questions_asked(self) -> None:
        wire = {
            "approve": {"action": "accept", "content": {"approve": True}},
            "other": {"action": "accept"},
        }
        self.assertEqual(
            answers_from(wire, [QUESTION]), {"approve": Answer("accept", {"approve": True})}
        )
        for dropped in (
            {"approve": {"action": "accept", "content": {"approve": "yes"}}},
            {"approve": {"action": "maybe", "content": {"approve": True}}},
            {"approve": [{"action": "accept", "content": {"approve": True}}]},
            {"approve": {"action": "accept"}},
            {"approve": {"action": "accept", "content": "yes"}},
            None,
            ["approve"],
        ):
            with self.subTest(wire=dropped):
                self.assertEqual(answers_from(dropped, [QUESTION]), {})
        declined = {"approve": {"action": "decline", "content": {"approve": True}}}
        self.assertEqual(answers_from(declined, [QUESTION]), {"approve": Answer("decline")})
        cancelled = {"approve": {"action": "cancel"}}
        self.assertEqual(answers_from(cancelled, [QUESTION]), {"approve": Answer("cancel")})

    # client/elicitation.mdx: a default is what the form shows first, never an answer.
    def test_an_empty_accept_holds_only_what_the_person_sent(self) -> None:
        question = Question(
            "approve", "Start the run?", _form(approve={"type": "boolean", "default": True})
        )
        empty = {"approve": {"action": "accept", "content": {}}}
        self.assertEqual(answers_from(empty, [question]), {"approve": Answer("accept", {})})


class SealTests(unittest.TestCase):
    # basic/patterns/mrtr.mdx, "Security": state that affects business logic is protected
    # with an HMAC, and state that fails the check is refused.
    def test_a_state_opens_with_the_key_that_sealed_it(self) -> None:
        reopened = _reopen(_issue())
        self.assertEqual(reopened, Reopened(2, (QUESTION,), {"run": "r-7"}))

    def test_arguments_compare_as_canonical_json(self) -> None:
        state = _issue(arguments={"a": 1, "b": "é"})
        reopened = _reopen(state, arguments={"b": "é", "a": 1})
        self.assertEqual(reopened.round, 2)

    def test_a_state_with_any_byte_changed_is_refused(self) -> None:
        state = _issue()
        payload, signature = state.split(".")
        for changed in (
            _flip(payload, 10) + "." + signature,
            payload + "." + _flip(signature, 10),
        ):
            with self.subTest(state=changed), self.assertRaises(StateRefused) as refused:
                _reopen(changed)
            self.assertEqual(str(refused.exception), NOT_OURS)
        with self.assertRaises(StateRefused) as refused:
            reopen(
                OTHER_KEY,
                state,
                tool="start",
                arguments={"app": "floodwatch", "personas": 3},
                caller=CALLER,
                now=EXPIRES - 1,
            )
        self.assertEqual(str(refused.exception), NOT_OURS)

    def test_text_that_is_no_state_is_refused(self) -> None:
        for state in (
            None,
            3,
            "",
            "abc",
            "a.b.c",
            "a" * 16_385,
            _seal(KEY, b"not json"),
            _seal(KEY, b"[1, 2]"),
            _seal(KEY, json.dumps({"v": 2}).encode()),
            _seal(KEY, "é".encode("latin-1")),
        ):
            with self.subTest(state=str(state)[:40]), self.assertRaises(StateRefused) as refused:
                _reopen(state)
            self.assertEqual(str(refused.exception), NOT_OURS)

    def test_a_state_too_long_to_come_back_is_never_issued(self) -> None:
        """reopen refuses a state over 16,384 characters, so issue refuses to make one."""
        with self.assertRaises(ValueError):
            _issue(questions=Questions((QUESTION,), keep={"notes": "n" * 12_300}))
        _reopen(_issue(questions=Questions((QUESTION,), keep={"notes": "n" * 11_000})))

    # basic/patterns/mrtr.mdx, "Security": the state carries a short expiry.
    def test_a_state_is_refused_after_it_expires(self) -> None:
        with self.assertRaises(StateRefused) as refused:
            _reopen(_issue(), now=EXPIRES)
        self.assertEqual(str(refused.exception), "requestState has expired; call the tool again")

    # basic/patterns/mrtr.mdx, "Security": the state carries who asked.
    def test_a_state_is_refused_for_another_caller(self) -> None:
        with self.assertRaises(StateRefused) as refused:
            _reopen(_issue(), caller=("person", 2))
        self.assertEqual(str(refused.exception), "requestState belongs to another caller")

    # basic/patterns/mrtr.mdx, "Security": the state carries the request it answers.
    def test_a_state_is_refused_for_another_tool_or_other_arguments(self) -> None:
        for overrides in (
            {"tool": "stop"},
            {"arguments": {"app": "floodwatch", "personas": 4}},
            {"arguments": {"app": "floodwatch"}},
        ):
            with self.subTest(**overrides), self.assertRaises(StateRefused) as refused:
                _reopen(_issue(), **overrides)
            self.assertEqual(str(refused.exception), "requestState belongs to another tool call")


def modern(
    name: str,
    arguments: dict[str, Any],
    *,
    capabilities: object = FORMS,
    token: str | None = None,
    **extra: Any,
) -> tuple[dict[str, str], dict[str, Any]]:
    """A 2026-07-28 ``tools/call`` whose ``_meta`` declares ``capabilities``."""
    meta: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": capabilities,
    }
    headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/call", "Mcp-Name": name}
    if token is not None:
        headers["Authorization"] = f"Bearer {token}"
    params = {"name": name, "arguments": arguments, **extra, "_meta": meta}
    return headers, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}


class Clock:
    def __init__(self) -> None:
        self.now = 1_765_000_000.25

    def __call__(self) -> float:
        return self.now


class Host:
    """The host's side: ``start`` asks until it has its answer, then says what it got."""

    def __init__(self, *, always_ask: bool = False, crash_on_round: int | None = None) -> None:
        self.calls: list[Call] = []
        self.always_ask = always_ask
        self.crash_on_round = crash_on_round
        self.clock = Clock()

    def start(self, *positional: Any, **arguments: Any) -> object:
        call = positional[-1]
        assert isinstance(call, Call), call
        self.calls.append(call)
        if call.round == self.crash_on_round:
            raise RuntimeError("the queue is full")
        if self.always_ask or "approve" not in call.answers:
            return Questions((QUESTION,), keep={"run": "r-7"})
        return {"approved": call.answers["approve"].content["approve"], "run": call.kept["run"]}

    def plain(self, *positional: Any, **arguments: Any) -> dict[str, object]:
        return {"ok": True}

    def app(self, *, authorised: bool = False, seal_key: bytes | None = KEY) -> App:
        def tool(name: str, handler: Any, asks: bool) -> Tool:
            return Tool(name, name.title(), "A tool.", START_SCHEMA, handler, Hints(), asks=asks)

        return App(
            name="example",
            version="1.0.0",
            title="Example",
            description="A server for tests.",
            instructions="Ask about runs.",
            url="https://f.test/mcp",
            tools=(
                tool("start", self.start, True),
                tool("restart", self.start, True),
                tool("plain", self.plain, False),
            ),
            auth=BearerAuth(METADATA, TOKENS.get) if authorised else None,
            seal_key=seal_key,
            clock=self.clock,
        )


def send(app: App, request: tuple[dict[str, str], dict[str, Any]]) -> tuple[int, Any]:
    reply = answer(app, *request)
    return reply.status, reply.body


def asked(body: Any) -> str:
    """The state of an ``input_required`` result, once its shape is checked."""
    result = body["result"]
    assert result["resultType"] == "input_required", result
    state = result["requestState"]
    assert isinstance(state, str), state
    return state


APPROVED = {"approve": {"action": "accept", "content": {"approve": True}}}
KEPT = {"run": "r-7"}


class InputRequiredTests(unittest.TestCase):
    def test_an_app_with_a_tool_that_asks_needs_a_seal_key(self) -> None:
        for seal_key in (None, b"k" * 31):
            with self.subTest(seal_key=seal_key), self.assertRaises(ValueError) as refused:
                Host().app(seal_key=seal_key)
            self.assertEqual(
                str(refused.exception), "a tool that asks needs a seal_key of at least 32 bytes"
            )
        app = Host().app()
        dataclasses.replace(app, tools=app.tools[2:], seal_key=None)

    # basic/patterns/mrtr.mdx, "Input Required Result".
    def test_a_tool_that_asks_answers_input_required(self) -> None:
        status, body = send(Host().app(), modern("start", {"app": "floodwatch"}))
        self.assertEqual(status, 200)
        result = body["result"]
        self.assertEqual(
            set(result), {"resultType", "inputRequests", "requestState", "_meta"}, result
        )
        self.assertEqual(result["resultType"], "input_required")
        self.assertEqual(result["inputRequests"], {"approve": QUESTION.request()})
        self.assertIsInstance(result["requestState"], str)
        self.assertEqual(result["_meta"], {"io.modelcontextprotocol/serverInfo": SERVER_INFO})

    # basic/patterns/mrtr.mdx: the client calls again with the answers and the same state.
    def test_the_answers_reach_the_handler_with_what_it_kept(self) -> None:
        host = Host()
        app = host.app()
        state = asked(send(app, modern("start", {"app": "floodwatch"}))[1])
        status, body = send(
            app,
            modern("start", {"app": "floodwatch"}, inputResponses=APPROVED, requestState=state),
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["resultType"], "complete")
        self.assertEqual(body["result"]["structuredContent"], {"approved": True, "run": "r-7"})
        self.assertEqual([call.round for call in host.calls], [0, 1])
        self.assertEqual(host.calls[0], Call(can_ask=True, can_task=False))

    # basic/patterns/mrtr.mdx, "Security": a state that fails the check is refused.
    def test_a_state_must_belong_to_the_call(self) -> None:
        def clock_moved(host: Host) -> None:
            host.clock.now += 600

        cases: list[tuple[str, dict[str, Any], str, Any, str]] = [
            ("start", {"app": "floodwatch", "personas": 4}, "tok-42", None,
             "requestState belongs to another tool call"),
            ("restart", {"app": "floodwatch"}, "tok-42", None,
             "requestState belongs to another tool call"),
            ("start", {"app": "floodwatch"}, "tok-43", None,
             "requestState belongs to another caller"),
            ("start", {"app": "floodwatch"}, "tok-42", clock_moved,
             "requestState has expired; call the tool again"),
        ]  # fmt: skip
        for tool, arguments, token, before, reason in cases:
            with self.subTest(reason=reason, tool=tool, arguments=arguments):
                host = Host()
                app = host.app(authorised=True)
                state = asked(send(app, modern("start", {"app": "floodwatch"}, token="tok-42"))[1])
                if before is not None:
                    before(host)
                status, body = send(
                    app,
                    modern(
                        tool, arguments, token=token, inputResponses=APPROVED, requestState=state
                    ),
                )
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["error"], {"code": -32602, "message": f"Invalid params: {reason}"}
                )
                self.assertEqual(len(host.calls), 1)

    def test_a_state_sent_to_a_tool_that_never_asks_is_refused(self) -> None:
        app = Host().app()
        state = asked(send(app, modern("start", {"app": "floodwatch"}))[1])
        status, body = send(
            app,
            modern("plain", {"app": "floodwatch"}, inputResponses=APPROVED, requestState=state),
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["error"],
            {
                "code": -32602,
                "message": "Invalid params: requestState belongs to another tool call",
            },
        )

    def test_answers_without_a_state_are_refused(self) -> None:
        host = Host()
        for tool in ("start", "plain"):
            with self.subTest(tool=tool):
                status, body = send(
                    host.app(), modern(tool, {"app": "floodwatch"}, inputResponses=APPROVED)
                )
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["error"],
                    {
                        "code": -32602,
                        "message": "Invalid params: inputResponses need the requestState they "
                        "answer",
                    },
                )
        self.assertEqual(host.calls, [])

    # basic/patterns/mrtr.mdx: the server asks again for what is missing.
    def test_a_missing_answer_makes_the_handler_ask_again(self) -> None:
        host = Host()
        app = host.app()
        first = asked(send(app, modern("start", {"app": "floodwatch"}))[1])
        status, body = send(
            app, modern("start", {"app": "floodwatch"}, inputResponses={}, requestState=first)
        )
        self.assertEqual(status, 200)
        self.assertNotEqual(asked(body), first)
        self.assertEqual(host.calls[1], Call(can_ask=True, can_task=False, round=1, kept=KEPT))

    # Claude's documentation asks for at most nine rounds of questions in a tool call.
    def test_the_tenth_round_ends_the_call(self) -> None:
        host = Host(always_ask=True)
        app = host.app()
        state = None
        for _ in range(9):
            extra: dict[str, Any] = (
                {} if state is None else {"inputResponses": APPROVED, "requestState": state}
            )
            state = asked(send(app, modern("start", {"app": "floodwatch"}, **extra))[1])
        status, body = send(
            app,
            modern("start", {"app": "floodwatch"}, inputResponses=APPROVED, requestState=state),
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"]["content"],
            [{"type": "text", "text": "No answers came back after nine rounds of questions."}],
        )
        self.assertIs(body["result"]["isError"], True)
        self.assertEqual([call.round for call in host.calls], list(range(10)))

    def test_questions_to_a_client_that_cannot_answer_are_a_fault(self) -> None:
        unable: tuple[dict[str, object], ...] = ({}, {"elicitation": {"url": {}}})
        for capabilities in unable:
            with self.subTest(capabilities=capabilities):
                host = Host()
                with self.assertLogs("stdmcp", "ERROR") as logs:
                    status, body = send(
                        host.app(), modern("start", {"app": "x"}, capabilities=capabilities)
                    )
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["result"],
                    {
                        "resultType": "complete",
                        "content": [{"type": "text", "text": CRASHED}],
                        "isError": True,
                        "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
                    },
                )
                self.assertEqual(len(logs.records), 1)
                self.assertEqual(host.calls, [Call(can_ask=False, can_task=False)])

    def test_a_state_is_never_logged(self) -> None:
        host = Host(crash_on_round=1)
        app = host.app(authorised=True)
        state = asked(send(app, modern("start", {"app": "floodwatch"}, token="tok-42"))[1])
        with self.assertLogs("stdmcp", "ERROR") as logs:
            reply: Reply = answer(
                app,
                *modern(
                    "start",
                    {"app": "floodwatch"},
                    token="tok-42",
                    inputResponses=APPROVED,
                    requestState=state,
                ),
            )
        self.assertEqual(reply.status, 200)
        self.assertEqual(len(logs.records), 1)
        written = "\n".join(logging.Formatter().format(record) for record in logs.records)
        self.assertIn("the queue is full", written)
        self.assertNotIn(state, written)
        self.assertNotIn(state.split(".")[1], written)
        self.assertNotIn("tok-42", written)


if __name__ == "__main__":
    unittest.main()
