"""Questions in the middle of a tool call, each rule pinned to where it comes from.

Sections are named by their path under ``docs/specification/`` in
modelcontextprotocol/modelcontextprotocol, revision ``2026-07-28``:
``basic/patterns/mrtr.mdx`` for multi-round-trip requests and
``client/elicitation.mdx`` for forms.
"""

import base64
import hashlib
import hmac
import json
import unittest
from typing import Any

from stdmcp import Answer, Question, Questions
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


if __name__ == "__main__":
    unittest.main()
