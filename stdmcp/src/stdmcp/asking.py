"""Questions in the middle of a tool call, their answers, and the state that carries them.

A tool that asks answers ``input_required`` with its questions and a ``requestState``. The
client calls again with the answers and the same state. The state is signed with
HMAC-SHA256 under the host's key, and it is not encrypted: the client can read it. It holds
the tool's name, digests of the arguments and the caller, an expiry, the round, the round's
questions, and what the handler asked to keep.
"""

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, cast

from stdmcp.tools import Schema, _check_property, _check_value, validate

# Claude's documentation asks for at most four questions in a round.
MAX_QUESTIONS = 4

_KEY = re.compile(r"[A-Za-z0-9_-]{1,64}")
# A form is a flat object of primitive properties (client/elicitation.mdx).
_FORM_KEYWORDS = frozenset({"type", "properties", "required"})
_FORM_TYPES = ("boolean", "string", "integer")
_MAX_STATE = 16_384
_VERSION = 1

_NOT_OURS = "requestState is not one this server issued"
_EXPIRED = "requestState has expired; call the tool again"
_OTHER_CALLER = "requestState belongs to another caller"
_OTHER_CALL = "requestState belongs to another tool call"


class StateRefused(Exception):
    """A ``requestState`` that cannot be taken back. Its text says why."""


def _check_form(key: str, schema: object) -> None:
    """Raise unless ``schema`` is a form whose answers ``validate`` checks in full."""
    where = f"question {key}"
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise ValueError(f"{where}: the schema must be an object schema")
    for keyword in schema:
        if keyword not in _FORM_KEYWORDS:
            raise ValueError(f"{where}: the schema uses {keyword}, which a form does not take")
    properties = schema.get("properties")
    if not isinstance(properties, dict) or not properties:
        raise ValueError(f"{where}: the schema needs at least one property")
    for name, sub in properties.items():
        if not isinstance(sub, dict) or sub.get("type") not in _FORM_TYPES:
            raise ValueError(
                f"{where}: property {name} needs a type, one of {', '.join(_FORM_TYPES)}"
            )
        if "pattern" in sub:
            raise ValueError(f"{where}: property {name} uses pattern, which a form does not take")
        _check_property(where, name, sub)
        if "default" in sub:
            # The form shows the default first, so it must be an answer the schema takes.
            try:
                _check_value(name, sub, sub["default"])
            except ValueError:
                raise ValueError(
                    f"{where}: property {name} has a default it would refuse"
                ) from None
    required = schema.get("required", [])
    if not isinstance(required, list) or not all(
        isinstance(name, str) and name in properties for name in required
    ):
        raise ValueError(f"{where}: required must list names among the properties")


@dataclass(frozen=True)
class Question:
    """One question in a form. Its key names its answer."""

    key: str
    message: str
    schema: Schema

    def __post_init__(self) -> None:
        if not isinstance(self.key, str) or not _KEY.fullmatch(self.key):
            raise ValueError(
                f"a question's key is 1 to 64 letters, digits, hyphens, and underscores, "
                f"not {self.key!r}"
            )
        if not isinstance(self.message, str) or not self.message:
            raise ValueError(f"question {self.key}: the message must be text")
        _check_form(self.key, self.schema)

    def request(self) -> dict[str, object]:
        """The question as an ``elicitation/create`` request in form mode."""
        return {
            "method": "elicitation/create",
            "params": {"mode": "form", "message": self.message, "requestedSchema": self.schema},
        }


@dataclass(frozen=True)
class Questions:
    """What a handler returns to ask a round of questions.

    ``keep`` comes back to the handler with the answers. The client can read it, so it
    must hold nothing secret.
    """

    questions: tuple[Question, ...]
    keep: Mapping[str, object] = MappingProxyType({})

    def __post_init__(self) -> None:
        if not isinstance(self.questions, tuple) or not all(
            isinstance(question, Question) for question in self.questions
        ):
            raise TypeError("questions must be a tuple of Question")
        if not 1 <= len(self.questions) <= MAX_QUESTIONS:
            raise ValueError(f"a round holds 1 to {MAX_QUESTIONS} questions")
        keys = [question.key for question in self.questions]
        if len(set(keys)) < len(keys):
            raise ValueError("each question in a round needs a key of its own")
        try:
            if not all(isinstance(name, str) for name in self.keep):
                raise TypeError("keep's keys must be strings")
            json.dumps(dict(self.keep), allow_nan=False)
        except (TypeError, ValueError):
            raise ValueError("keep must hold only what JSON can carry") from None


@dataclass(frozen=True)
class Answer:
    """One answer to a question: the person's action and, when they accepted, the form."""

    action: Literal["accept", "decline", "cancel"]
    content: Mapping[str, str | int | bool] = MappingProxyType({})


@dataclass(frozen=True)
class Call:
    """What a handler that asks or answers with tasks learns about its call.

    ``round`` is the round of questions these answers come from, 0 on a first call.
    """

    can_ask: bool
    can_task: bool
    round: int = 0
    answers: Mapping[str, Answer] = MappingProxyType({})
    kept: Mapping[str, object] = MappingProxyType({})


@dataclass(frozen=True)
class Reopened:
    """What a state that passed every check carries."""

    round: int
    questions: tuple[Question, ...]
    kept: Mapping[str, object]


def answers_from(
    wire: object, questions: Sequence[Question], *, strict: bool = False
) -> dict[str, Answer]:
    """The valid answers in an ``inputResponses`` object, keyed by question.

    An accepted answer holds only what the client sent: a default is never an answer. With
    ``strict``, an accepted answer whose content fails its question's schema raises
    ``ValueError``. Without it, such an answer is dropped, as are answers
    to keys that were not asked and answers with an unknown action.
    """
    if not isinstance(wire, dict):
        return {}
    answers: dict[str, Answer] = {}
    for question in questions:
        sent = wire.get(question.key)
        if not isinstance(sent, dict):
            continue
        action = sent.get("action")
        if action == "accept":
            content = sent.get("content")
            try:
                validate(question.schema, content)
            except ValueError:
                if strict:
                    raise ValueError(
                        f"the answer to {question.key} does not fit its question"
                    ) from None
                continue
            # validate checked each property the client sent: a boolean, a string, or an integer.
            answers[question.key] = Answer(
                "accept", dict(cast(dict[str, str | int | bool], content))
            )
        elif action == "decline":
            answers[question.key] = Answer("decline")
        elif action == "cancel":
            answers[question.key] = Answer("cancel")
    return answers


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _digest(text: str) -> str:
    # surrogatepass: a client's JSON can carry a lone surrogate, which strict UTF-8 refuses.
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _of_arguments(arguments: Mapping[str, object]) -> str:
    return _digest(json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False))


def _of_caller(caller: Hashable) -> str:
    return _digest(repr(caller))


def _signature(key: bytes, body: str) -> bytes:
    mac = hmac.new(key, body.encode("utf-8", "surrogatepass"), hashlib.sha256)
    return _b64(mac.digest()).encode("ascii")


def issue(
    key: bytes,
    *,
    tool: str,
    arguments: Mapping[str, object],
    caller: Hashable,
    expires: int,
    round: int,
    questions: Questions,
) -> str:
    """A sealed state for this round of questions: ``<payload>.<signature>`` in base64url."""
    payload = {
        "v": _VERSION,
        "tool": tool,
        "arguments": _of_arguments(arguments),
        "caller": _of_caller(caller),
        "expires": expires,
        "round": round,
        "questions": [
            {"key": question.key, "message": question.message, "schema": question.schema}
            for question in questions.questions
        ],
        "kept": dict(questions.keep),
    }
    # ASCII JSON, so the payload's bytes are the same however the text is encoded.
    body = _b64(json.dumps(payload, separators=(",", ":")).encode("ascii"))
    state = body + "." + _signature(key, body).decode("ascii")
    if len(state) > _MAX_STATE:
        # reopen would refuse it, so the client could never answer.
        raise ValueError(f"the state is over {_MAX_STATE} characters; ask or keep less")
    return state


def reopen(
    key: bytes,
    state: object,
    *,
    tool: str,
    arguments: Mapping[str, object],
    caller: Hashable,
    now: float,
) -> Reopened:
    """What ``state`` carries, once it is sealed by ``key`` and belongs to this call.

    Raises ``StateRefused`` with the first reason it fails: the seal, the expiry, the
    caller, then the tool and its arguments.
    """
    if not isinstance(state, str) or len(state) > _MAX_STATE:
        raise StateRefused(_NOT_OURS)
    body, dot, signature = state.partition(".")
    # Nothing is decoded until the signature holds.
    if not dot or not hmac.compare_digest(
        _signature(key, body), signature.encode("utf-8", "surrogatepass")
    ):
        raise StateRefused(_NOT_OURS)
    try:
        payload = json.loads(_unb64(body))
        if not isinstance(payload, dict) or payload.get("v") != _VERSION:
            raise ValueError("an unknown version")
        expires, sealed_round = payload["expires"], payload["round"]
        if not isinstance(expires, int) or not isinstance(sealed_round, int):
            raise ValueError("an expiry or a round that is not a whole number")
        questions = tuple(
            Question(question["key"], question["message"], question["schema"])
            for question in payload["questions"]
        )
        kept = MappingProxyType(dict(payload["kept"]))
    except (ValueError, TypeError, KeyError):
        raise StateRefused(_NOT_OURS) from None
    if now >= expires:
        raise StateRefused(_EXPIRED)
    if payload.get("caller") != _of_caller(caller):
        raise StateRefused(_OTHER_CALLER)
    if payload.get("tool") != tool or payload.get("arguments") != _of_arguments(arguments):
        raise StateRefused(_OTHER_CALL)
    return Reopened(sealed_round, questions, kept)
