"""JSON-RPC dispatch for MCP, both the stateless and the handshake versions.

``dispatch`` is a pure function of the server description, the request headers
and one parsed JSON-RPC message. It returns the HTTP status and the response
body. Reading the request, Origin checks, CORS and limits belong to the HTTP
layer.

A request whose ``MCP-Protocol-Version`` header is the modern version, or whose
``_meta`` names a protocol version, follows the stateless rules of revision
2026-07-28. Anything else follows the handshake revisions (2025-03-26 to
2025-11-25), without ever issuing a session.
"""

import base64
import json
import logging
import math
import time
from collections.abc import Callable, Hashable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from stdmcp.asking import (
    _OTHER_CALL,
    Answer,
    Call,
    Questions,
    StateRefused,
    answers_from,
    issue,
    reopen,
)
from stdmcp.auth import BearerAuth
from stdmcp.ratelimit import Limiter
from stdmcp.skills import SCHEME, Skill, SkillFile, Skills
from stdmcp.tasks import Started, TaskState, TaskStore
from stdmcp.tools import Image, Result, Tool, ToolError, validate

MODERN = "2026-07-28"
SUPPORTED_VERSIONS = ("2026-07-28", "2025-11-25", "2025-06-18", "2025-03-26")
_HANDSHAKE_VERSIONS = SUPPORTED_VERSIONS[1:]
_NEGOTIATED_FALLBACK = "2025-11-25"
# The spec lets a server treat a request without the header as this version.
_HEADERLESS_VERSION = "2025-03-26"

_VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
_SERVER_INFO_KEY = "io.modelcontextprotocol/serverInfo"
_CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
TASKS_EXTENSION = "io.modelcontextprotocol/tasks"
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"
_CACHE = {"ttlMs": 3_600_000, "cacheScope": "public"}

INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
HEADER_MISMATCH = -32020
MISSING_CAPABILITY = -32021
UNSUPPORTED_PROTOCOL_VERSION = -32022

_CRASHED = "The server couldn't answer that just now."
_TOO_LARGE = "The answer was too large; ask for less."
# Claude's documentation asks for at most nine rounds of questions in a tool call.
MAX_ROUNDS = 9
_NO_ANSWERS = "No answers came back after nine rounds of questions."
_MIN_SEAL_KEY = 32
_TASK_METHODS = ("tasks/get", "tasks/update", "tasks/cancel")
_SKILL_METHODS = (
    "skills/list",
    "skills/get",
    "resources/list",
    "resources/templates/list",
    "resources/read",
)
_LISTS = ("skills/list", "resources/list", "resources/templates/list")
# The parameter that Mcp-Name mirrors, by method. A task's request may leave the header out.
_NAMED = {"tools/call": "name", "resources/read": "uri", **dict.fromkeys(_TASK_METHODS, "taskId")}
_NAME_REQUIRED = ("tools/call", "resources/read")

log = logging.getLogger("stdmcp")


@dataclass(frozen=True)
class App:
    name: str
    version: str
    title: str
    description: str
    instructions: str
    url: str
    tools: tuple[Tool, ...]
    website_url: str | None = None
    repository_url: str | None = None
    max_result_chars: int = 100_000
    # Each image's bytes. In base64 the largest is 5,000,000 characters.
    max_image_bytes: int = 3_750_000
    # With auth, every request needs a caller and each handler takes it first.
    auth: BearerAuth | None = None
    # Counts each caller, and every caller together, before the message is read.
    limiter: Limiter | None = None
    # Seals the state of a tool's questions with HMAC-SHA256. Never in the App's repr.
    seal_key: bytes | None = field(default=None, repr=False)
    # How long a person has to answer a round of questions.
    question_seconds: int = 600
    clock: Callable[[], float] = time.time
    # Reads, answers, and cancels the tasks that handlers start.
    tasks: TaskStore | None = None
    # Served through the skills extension, each file also a resource.
    skills: Skills | None = None

    def __post_init__(self) -> None:
        if any(tool.asks for tool in self.tools) and (
            self.seal_key is None or len(self.seal_key) < _MIN_SEAL_KEY
        ):
            raise ValueError(f"a tool that asks needs a seal_key of at least {_MIN_SEAL_KEY} bytes")
        if any(tool.tasks for tool in self.tools) and self.tasks is None:
            raise ValueError("a tool that answers with tasks needs a task store")

    def server_info(self) -> dict[str, object]:
        """The ``Implementation`` object of the 2026-07-28 schema."""
        info: dict[str, object] = {
            "name": self.name,
            "title": self.title,
            "version": self.version,
            "description": self.description,
        }
        if self.website_url:
            info["websiteUrl"] = self.website_url
        return info


class _Reject(Exception):
    """A JSON-RPC error, with the HTTP status to send it under."""

    def __init__(self, status: int, code: int, message: str, data: object = None) -> None:
        super().__init__(message)
        self.status, self.code, self.message, self.data = status, code, message, data


def _error(request_id: object, code: int, message: str, data: object = None) -> dict[str, object]:
    error: dict[str, object] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _unsupported(requested: object) -> _Reject:
    data = {"supported": list(SUPPORTED_VERSIONS), "requested": requested}
    return _Reject(400, UNSUPPORTED_PROTOCOL_VERSION, "Unsupported protocol version", data)


def _mismatch(message: str) -> _Reject:
    return _Reject(400, HEADER_MISMATCH, f"Header mismatch: {message}")


def _decode_header(value: str) -> str:
    """Undo the Base64 sentinel encoding of ``Mcp-Name``, if it is used."""
    if value.startswith("=?base64?") and value.endswith("?=") and len(value) >= len("=?base64??="):
        try:
            return base64.b64decode(value[len("=?base64?") : -len("?=")], validate=True).decode(
                "utf-8"
            )
        # ValueError covers binascii.Error, UnicodeDecodeError and non-ASCII input.
        except ValueError:
            raise _mismatch("Mcp-Name is not valid Base64 UTF-8") from None
    return value


def _check_modern_headers(
    headers: Mapping[str, str], method: str, params: Mapping[str, object], meta_version: object
) -> None:
    """Raise unless the headers mirror the body and name a supported version."""
    header_version = headers.get("mcp-protocol-version")
    if header_version is None:
        raise _mismatch("MCP-Protocol-Version header is missing")
    if header_version != meta_version:
        raise _mismatch(
            f"MCP-Protocol-Version header value {header_version!r} "
            f"does not match body value {meta_version!r}"
        )
    if header_version not in SUPPORTED_VERSIONS:
        raise _unsupported(header_version)
    if headers.get("mcp-method") != method:
        raise _mismatch(
            f"Mcp-Method header value {headers.get('mcp-method')!r} "
            f"does not match body value {method!r}"
        )
    named = _NAMED.get(method)
    if named is not None:
        name = headers.get("mcp-name")
        if name is None:
            if method in _NAME_REQUIRED:
                raise _mismatch("Mcp-Name header is missing")
        elif _decode_header(name) != params.get(named):
            raise _mismatch(
                f"Mcp-Name header value {name!r} does not match body value {params.get(named)!r}"
            )


def _capabilities(meta: object) -> tuple[bool, bool]:
    """Whether a 2026-07-28 client can answer a form, and whether it declared Tasks."""
    declared = meta.get(_CAPABILITIES_KEY) if isinstance(meta, dict) else None
    if not isinstance(declared, dict):
        return False, False
    elicitation = declared.get("elicitation")
    # An empty elicitation object means form mode (client/elicitation.mdx, "Capabilities").
    can_ask = isinstance(elicitation, dict) and (
        not elicitation or isinstance(elicitation.get("form"), dict)
    )
    extensions = declared.get("extensions")
    can_task = isinstance(extensions, dict) and isinstance(extensions.get(TASKS_EXTENSION), dict)
    return can_ask, can_task


def _text_result(text: str, is_error: bool) -> dict[str, object]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _call_tool(
    app: App,
    params: Mapping[str, object],
    caller: Hashable,
    *,
    can_ask: bool = False,
    can_task: bool = False,
) -> dict[str, object]:
    name = params.get("name")
    if not isinstance(name, str):
        raise _Reject(200, INVALID_PARAMS, "Invalid params: name must be a string")
    tool = next((t for t in app.tools if t.name == name), None)
    if tool is None:
        raise _Reject(200, INVALID_PARAMS, f"Unknown tool: {name}")
    arguments = params.get("arguments")
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise _Reject(200, INVALID_PARAMS, "Invalid params: arguments must be an object")
    # Input validation errors are tool execution errors, so the model can
    # correct itself (server/tools.mdx, "Error Handling").
    try:
        arguments = validate(tool.input_schema, arguments)
    except ValueError as e:
        return _text_result(str(e), True)
    # Only a tool that asks has a key: App refuses one that asks without it.
    key = app.seal_key if tool.asks else None
    call = Call(can_ask, can_task)
    state = params.get("requestState")
    if state is not None:
        if key is None:
            raise _Reject(200, INVALID_PARAMS, f"Invalid params: {_OTHER_CALL}")
        try:
            reopened = reopen(
                key, state, tool=name, arguments=arguments, caller=caller, now=app.clock()
            )
        except StateRefused as e:
            raise _Reject(200, INVALID_PARAMS, f"Invalid params: {e}") from None
        answers: Mapping[str, Answer] = answers_from(
            params.get("inputResponses"), reopened.questions
        )
        call = Call(can_ask, can_task, reopened.round, MappingProxyType(answers), reopened.kept)
    elif params.get("inputResponses") is not None:
        raise _Reject(
            200, INVALID_PARAMS, "Invalid params: inputResponses need the requestState they answer"
        )
    first: tuple[object, ...] = () if app.auth is None else (caller,)
    if tool.asks or tool.tasks:
        first += (call,)
    store = app.tasks if tool.tasks else None
    try:
        returned = tool.handler(*first, **arguments)
        if isinstance(returned, Started):
            if store is None or not can_task:
                raise TypeError("started a task, which this call cannot answer with")
            started = store.get(caller, returned.task_id)
            if started is None:
                # log.exception writes this fault to the log with the task id in it. A host never
                # uses a secret as a task id because the client holds every one. Footfall's task
                # ids are run ids.
                raise LookupError(f"started task {returned.task_id!r}, which its store lacks")
            return {"resultType": "task", **started.task()}
        if isinstance(returned, Questions):
            if key is None or not can_ask:
                raise TypeError("returned questions, which this call cannot ask")
            if call.round >= MAX_ROUNDS:
                return _text_result(_NO_ANSWERS, True)
            expires = int(app.clock()) + app.question_seconds
            sealed = issue(
                key,
                tool=name,
                arguments=arguments,
                caller=caller,
                expires=expires,
                round=call.round + 1,
                questions=returned,
            )
            return {
                "resultType": "input_required",
                "inputRequests": {q.key: q.request() for q in returned.questions},
                "requestState": sealed,
            }
        result = returned if isinstance(returned, Result) else Result(returned)
    except ToolError as e:
        return _text_result(str(e), True)
    except Exception:
        log.exception("tool %s failed", name)
        return _text_result(_CRASHED, True)
    return _result_of(app, f"tool {name}", result)


def _result_of(app: App, where: str, result: Result) -> dict[str, object]:
    """``result`` as a tool's result, or the message for a crash when it cannot be sent.

    ``where`` names the tool or the task in the log.
    """
    try:
        structured = result.structured
        if structured is not None and not isinstance(structured, dict):
            raise TypeError(
                f"returned {type(structured).__name__}; structuredContent must be an object"
            )
        for image in result.images:
            if not isinstance(image, Image):
                raise TypeError(f"returned {type(image).__name__} among its images")
        # JSON has no NaN or infinity. allow_nan=False refuses them instead of writing bad JSON.
        text = (
            None
            if structured is None
            else json.dumps(structured, ensure_ascii=False, allow_nan=False)
        )
    except Exception:
        log.exception("%s failed", where)
        return _text_result(_CRASHED, True)
    # Images go as base64, so only the text counts towards max_result_chars.
    if text is not None and len(text) > app.max_result_chars:
        return _text_result(_TOO_LARGE, True)
    if any(len(image.data) > app.max_image_bytes for image in result.images):
        return _text_result(_TOO_LARGE, True)
    content: list[dict[str, object]] = [] if text is None else [{"type": "text", "text": text}]
    content += [
        {
            "type": "image",
            "data": base64.b64encode(image.data).decode("ascii"),
            "mimeType": image.mime_type,
        }
        for image in result.images
    ]
    answer: dict[str, object] = {"content": content}
    if structured is not None:
        answer["structuredContent"] = structured
    answer["isError"] = False
    return answer


def _no_such_task() -> _Reject:
    return _Reject(200, INVALID_PARAMS, "Invalid params: no such task")


def _task_result(app: App, state: TaskState) -> dict[str, object]:
    """The task and what its status carries, as ``tasks/get`` answers."""
    result = state.task()
    if state.status == "input_required":
        result["inputRequests"] = {q.key: q.request() for q in state.questions}
    elif state.status == "completed":
        # A tool's own failure is a completed task with an error result, as a tool call's is.
        result["result"] = (
            _text_result(str(state.error), True)
            if state.result is None
            else _result_of(app, f"task {state.task_id}", state.result)
        )
    elif state.status == "failed":
        result["error"] = {"code": INTERNAL_ERROR, "message": str(state.error)}
    return result


def _task_method(
    app: App, store: TaskStore, method: str, params: Mapping[str, object], caller: Hashable
) -> dict[str, object]:
    """``tasks/get``, ``tasks/update``, or ``tasks/cancel``, answered from the store.

    A task the store does not find for this caller is no such task, whoever it belongs to.
    """
    if not _capabilities(params.get("_meta"))[1]:
        data: dict[str, object] = {"requiredCapabilities": {"extensions": {TASKS_EXTENSION: {}}}}
        raise _Reject(400, MISSING_CAPABILITY, "Missing required client capability", data)
    task_id = params.get("taskId")
    if not isinstance(task_id, str):
        raise _Reject(200, INVALID_PARAMS, "Invalid params: taskId must be a string")
    if method == "tasks/cancel":
        if not store.cancel(caller, task_id):
            raise _no_such_task()
        return {}
    state = store.get(caller, task_id)
    if state is None:
        raise _no_such_task()
    if method == "tasks/get":
        return _task_result(app, state)
    # A task that asks nothing has no questions, so no answer to it is valid. An answer to a
    # question it asks must fit, or the client would never learn that it was not taken.
    try:
        answers = answers_from(params.get("inputResponses"), state.questions, strict=True)
    except ValueError as e:
        raise _Reject(200, INVALID_PARAMS, f"Invalid params: {e}") from None
    if answers and not store.answer(caller, task_id, answers):
        raise _no_such_task()
    return {}


def _resource(skill: Skill, file: SkillFile) -> dict[str, object]:
    """A file as ``resources/list`` gives it. A ``SKILL.md`` carries its skill's frontmatter."""
    if file.uri == skill.uri:
        name = skill.frontmatter["name"]
        described = {"description": skill.frontmatter["description"]}
    else:
        name, described = file.uri.removeprefix(SCHEME), {}
    return {
        "uri": file.uri,
        "name": name,
        **described,
        "mimeType": file.mime_type,
        "size": len(file.data),
    }


def _skill_method(skills: Skills, method: str, params: Mapping[str, object]) -> dict[str, object]:
    """``skills/list``, ``skills/get``, ``resources/list``, ``resources/templates/list``, or
    ``resources/read``.

    An address is matched exactly against the addresses the skills were loaded under.
    """
    if method in _LISTS and params.get("cursor") is not None:
        # Every list fits in one page, so stdmcp never issues a cursor.
        raise _Reject(200, INVALID_PARAMS, "Invalid params: unknown cursor")
    uri = params.get("uri")
    if method == "skills/list":
        return {"skills": [skill.entry() for skill in skills.skills], **_CACHE}
    if method == "resources/list":
        return {"resources": [_resource(s, f) for s in skills.skills for f in s.files], **_CACHE}
    if method == "resources/templates/list":
        # Every file has an address of its own, so there is no template to fill in.
        return {"resourceTemplates": [], **_CACHE}
    if method == "skills/get":
        skill = skills.skill(uri) if isinstance(uri, str) else None
        if skill is None:
            raise _Reject(200, INVALID_PARAMS, "Invalid params: no such skill")
        return {"skill": skill.entry(), **_CACHE}
    file = skills.file(uri) if isinstance(uri, str) else None
    if file is None:
        raise _Reject(200, INVALID_PARAMS, "Invalid params: no such resource")
    return {"contents": [file.contents()], **_CACHE}


def _capability_list(app: App) -> dict[str, object]:
    """The server's capabilities, as ``server/discover`` declares them."""
    capabilities: dict[str, object] = {"tools": {}}
    extensions: dict[str, object] = {}
    if app.tasks is not None:
        extensions[TASKS_EXTENSION] = {}
    if app.skills is not None:
        # The skills extension serves each file through resources/read.
        capabilities["resources"] = {}
        extensions[SKILLS_EXTENSION] = {}
    if extensions:
        capabilities["extensions"] = extensions
    return capabilities


def _modern(
    app: App, method: str, params: Mapping[str, object], caller: Hashable
) -> dict[str, object]:
    result: dict[str, object]
    if method == "server/discover":
        result = {
            "supportedVersions": list(SUPPORTED_VERSIONS),
            "capabilities": _capability_list(app),
            "instructions": app.instructions,
            **_CACHE,
        }
    elif method == "tools/list":
        result = {"tools": [t.listing() for t in app.tools], **_CACHE}
    elif method == "tools/call":
        can_ask, can_task = _capabilities(params.get("_meta"))
        result = _call_tool(app, params, caller, can_ask=can_ask, can_task=can_task)
    elif method in _TASK_METHODS and app.tasks is not None:
        result = _task_method(app, app.tasks, method, params, caller)
    elif method in _SKILL_METHODS and app.skills is not None:
        result = _skill_method(app.skills, method, params)
    else:
        raise _Reject(404, METHOD_NOT_FOUND, f"Method not found: {method}")
    # Every result carries resultType, and SHOULD name the server (schema.ts, Result).
    return {"resultType": "complete", **result, "_meta": {_SERVER_INFO_KEY: app.server_info()}}


def _legacy(
    app: App,
    headers: Mapping[str, str],
    method: str,
    params: Mapping[str, object],
    caller: Hashable,
) -> dict[str, object]:
    if method == "initialize":
        requested = params.get("protocolVersion")
        return {
            "protocolVersion": requested
            if requested in _HANDSHAKE_VERSIONS
            else _NEGOTIATED_FALLBACK,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": app.name, "title": app.title, "version": app.version},
            "instructions": app.instructions,
        }
    version = headers.get("mcp-protocol-version", _HEADERLESS_VERSION)
    if version not in SUPPORTED_VERSIONS:
        raise _unsupported(version)
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [t.listing() for t in app.tools]}
    if method == "tools/call":
        return _call_tool(app, params, caller)
    raise _Reject(200, METHOD_NOT_FOUND, f"Method not found: {method}")


@dataclass(frozen=True)
class _Address:
    """The bucket of requests with no caller. No caller the host returns is equal to it."""

    address: str


def _limited(delay: float) -> "Reply":
    # A fresh body each time, so a host that changes one cannot change the next.
    body: dict[str, object] = {
        "jsonrpc": "2.0",
        "id": None,
        "error": {"code": -32000, "message": "Rate limited"},
    }
    return Reply(429, body, {"Retry-After": str(max(1, math.ceil(delay)))})


@dataclass(frozen=True)
class Reply:
    """An HTTP answer: status, JSON-RPC body or None, and headers such as a challenge."""

    status: int
    body: dict[str, object] | None
    headers: Mapping[str, str]


def answer(app: App, headers: Mapping[str, str], message: object, *, address: str = "") -> Reply:
    """Answer one parsed JSON-RPC message from a client at ``address``.

    With ``app.auth``, the token is checked before the message is read. An exception from
    the host's ``authorise`` reaches the host.
    """
    # email.message.Message (from http.server) and dicts both yield items().
    if app.limiter is not None and not address:
        raise ValueError("an App with a limiter needs the client's address")
    lowered = {key.lower(): value for key, value in headers.items()}
    caller: Hashable = None
    if app.auth is not None:
        caller, refused = app.auth.caller(lowered)
        if caller is None:
            # Requests with no caller count by address and stay out of the overall limit,
            # so a flood of bad tokens cannot use up what real callers share. authorise has
            # already run: a real caller is never refused for its neighbours' traffic, and
            # the address's bucket turns 401 into 429 but saves the host no lookups.
            if app.limiter is not None:
                delay = app.limiter.check(_Address(address), overall=False)
                if delay > 0:
                    return _limited(delay)
            return Reply(401, None, {"WWW-Authenticate": app.auth.challenge(refused)})
    if app.limiter is not None:
        delay = app.limiter.check(_Address(address) if app.auth is None else caller)
        if delay > 0:
            return _limited(delay)
    status, body = _respond(app, lowered, message, caller)
    return Reply(status, body, {})


def dispatch(
    app: App, headers: Mapping[str, str], message: object
) -> tuple[int, dict[str, object] | None]:
    """Answer one parsed JSON-RPC message: ``(HTTP status, response body or None)``.

    An App with ``auth`` needs ``answer``, whose Reply carries the 401's challenge.
    """
    if app.auth is not None or app.limiter is not None:
        raise ValueError(
            "an App with auth or a limiter answers through answer(), which returns its headers"
        )
    reply = answer(app, headers, message)
    return reply.status, reply.body


def _respond(
    app: App, lowered: Mapping[str, str], message: object, caller: Hashable
) -> tuple[int, dict[str, object] | None]:
    if not isinstance(message, dict):
        return 400, _error(
            None, INVALID_REQUEST, "Invalid request: expected a single JSON-RPC object"
        )
    request_id = message.get("id")
    # MCP request IDs are strings or integers, never null (bool is an int subclass).
    valid_id = isinstance(request_id, (str, int)) and not isinstance(request_id, bool)
    method = message.get("method")
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return 400, _error(
            request_id if valid_id else None,
            INVALID_REQUEST,
            "Invalid request: not a JSON-RPC 2.0 request",
        )
    if "id" not in message:
        return 202, None
    if not valid_id:
        return 400, _error(
            None, INVALID_REQUEST, "Invalid request: id must be a string or an integer"
        )
    params = message.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return 400, _error(request_id, INVALID_REQUEST, "Invalid request: params must be an object")

    meta = params.get("_meta")
    meta_version = meta.get(_VERSION_KEY) if isinstance(meta, dict) else None
    try:
        if lowered.get("mcp-protocol-version") == MODERN or meta_version is not None:
            _check_modern_headers(lowered, method, params, meta_version)
            result = _modern(app, method, params, caller)
        else:
            result = _legacy(app, lowered, method, params, caller)
    except _Reject as e:
        return e.status, _error(request_id, e.code, e.message, e.data)
    return 200, {"jsonrpc": "2.0", "id": request_id, "result": result}
