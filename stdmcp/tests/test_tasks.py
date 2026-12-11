"""The Tasks extension: a tool call answered with a task that the host keeps.

Each rule is pinned to the part of the extension it comes from, at
``modelcontextprotocol.io/extensions/tasks``, for revision ``2026-07-28``.
"""

import json
import unittest
from collections.abc import Hashable, Mapping
from datetime import UTC, datetime, timedelta, timezone
from typing import Any

from stdmcp import (
    Answer,
    App,
    BearerAuth,
    Call,
    Hints,
    Question,
    Result,
    Started,
    TaskState,
    TaskStore,
    Tool,
    answer,
)

MODERN = "2026-07-28"
TASKS = "io.modelcontextprotocol/tasks"
DECLARED: dict[str, object] = {"extensions": {TASKS: {}}}
METADATA = "https://f.test/.well-known/oauth-protected-resource/mcp"
CALLER = ("person", 583231)
OTHER = ("person", 2)
TOKENS: dict[str, Hashable] = {"tok-42": CALLER, "tok-43": OTHER}
CREATED = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)
UPDATED = CREATED + timedelta(minutes=1)
CRASHED = "The server couldn't answer that just now."
QUESTION = Question(
    "approve",
    "Start the run?",
    {
        "type": "object",
        "properties": {"approve": {"type": "boolean", "title": "Start the run"}},
        "required": ["approve"],
    },
)
SERVER_INFO = {
    "name": "example",
    "title": "Example",
    "version": "1.0.0",
    "description": "A server for tests.",
}
META = {"io.modelcontextprotocol/serverInfo": SERVER_INFO}
SCHEMA = {"type": "object", "properties": {"app": {"type": "string"}}}
WORKING = TaskState(
    "r-7",
    "working",
    CREATED,
    UPDATED,
    message="Queued",
    ttl_ms=1_209_600_000,
    poll_ms=15_000,
)
ASKING = TaskState("r-7", "input_required", CREATED, UPDATED, questions=(QUESTION,))
NOT_FOUND = {"code": -32602, "message": "Invalid params: no such task"}


def modern(
    method: str,
    params: dict[str, Any],
    *,
    capabilities: object = DECLARED,
    bearer: str = "tok-42",
    name: str | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """A 2026-07-28 request whose ``_meta`` declares ``capabilities``."""
    meta: dict[str, Any] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": capabilities,
    }
    headers = {
        "MCP-Protocol-Version": MODERN,
        "Mcp-Method": method,
        "Authorization": f"Bearer {bearer}",
    }
    named = params.get("name", params.get("taskId"))
    if name is not None or named is not None:
        headers["Mcp-Name"] = str(name if name is not None else named)
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {**params, "_meta": meta}}
    return headers, message


class Store:
    """An in-memory task store. Each caller finds only its own tasks."""

    def __init__(self) -> None:
        self.tasks: dict[tuple[Hashable, str], TaskState] = {}
        self.answered: list[tuple[Hashable, str, dict[str, Answer]]] = []
        self.cancelled: list[tuple[Hashable, str]] = []
        self.refuse_answers = False

    def put(self, caller: Hashable, state: TaskState) -> None:
        self.tasks[(caller, state.task_id)] = state

    def get(self, caller: Hashable, task_id: str) -> TaskState | None:
        return self.tasks.get((caller, task_id))

    def answer(self, caller: Hashable, task_id: str, answers: Mapping[str, Answer]) -> bool:
        self.answered.append((caller, task_id, dict(answers)))
        return not self.refuse_answers and (caller, task_id) in self.tasks

    def cancel(self, caller: Hashable, task_id: str) -> bool:
        self.cancelled.append((caller, task_id))
        return (caller, task_id) in self.tasks


class Host:
    """The host's side: ``start`` starts the task ``starts`` names, or returns ``returns``."""

    def __init__(self, returns: Result | Started | None = None) -> None:
        self.store = Store()
        self.calls: list[Call] = []
        self.returns = returns

    def start(self, caller: Hashable, call: Call, **arguments: Any) -> Result | Started:
        self.calls.append(call)
        if self.returns is not None:
            return self.returns
        self.store.put(caller, WORKING)
        return Started("r-7")

    def app(self, *, store: bool = True) -> App:
        return App(
            name="example",
            version="1.0.0",
            title="Example",
            description="A server for tests.",
            instructions="Ask about runs.",
            url="https://f.test/mcp",
            tools=(
                Tool("start", "Start", "Starts a run.", SCHEMA, self.start, Hints(), tasks=True),
            )
            if store
            else (),
            auth=BearerAuth(METADATA, TOKENS.get),
            tasks=self.store if store else None,
        )


def send(app: App, request: tuple[dict[str, str], dict[str, Any]]) -> tuple[int, Any]:
    reply = answer(app, *request)
    return reply.status, reply.body


def start(host: Host, capabilities: object = DECLARED) -> tuple[int, Any]:
    return send(
        host.app(),
        modern("tools/call", {"name": "start", "arguments": {}}, capabilities=capabilities),
    )


class DiscoverTests(unittest.TestCase):
    # "Capabilities": a server that answers with tasks declares the extension.
    def test_discover_declares_the_tasks_extension(self) -> None:
        status, body = send(Host().app(), modern("server/discover", {}))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["capabilities"]["extensions"], {TASKS: {}})
        status, body = send(Host().app(store=False), modern("server/discover", {}))
        self.assertEqual(status, 200)
        self.assertNotIn("extensions", body["result"]["capabilities"])

    def test_a_tool_that_answers_with_tasks_needs_a_task_store(self) -> None:
        host = Host()
        with self.assertRaises(ValueError) as refused:
            App(
                name="example",
                version="1.0.0",
                title="Example",
                description="A server for tests.",
                instructions="Ask about runs.",
                url="https://f.test/mcp",
                tools=(Tool("start", "Start", "Starts.", SCHEMA, host.start, Hints(), tasks=True),),
            )
        self.assertEqual(
            str(refused.exception), "a tool that answers with tasks needs a task store"
        )
        store: TaskStore = Store()
        self.assertIsNotNone(store)


class ToolCallTests(unittest.TestCase):
    # "Creating a task": the server answers with a task once the task is stored.
    def test_a_tool_call_answers_with_the_task_its_handler_started(self) -> None:
        host = Host()
        status, body = start(host)
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"],
            {
                "resultType": "task",
                "taskId": "r-7",
                "status": "working",
                "statusMessage": "Queued",
                "createdAt": "2026-12-10T09:30:00Z",
                "lastUpdatedAt": "2026-12-10T09:31:00Z",
                "ttlMs": 1209600000,
                "pollIntervalMs": 15000,
                "_meta": META,
            },
        )
        self.assertEqual(host.calls, [Call(can_ask=False, can_task=True)])

    def test_a_task_must_be_stored_before_the_client_hears_of_it(self) -> None:
        with self.assertLogs("stdmcp", "ERROR") as logs:
            status, body = start(Host(returns=Started("r-404")))
        self.assertEqual(status, 200)
        self.assertEqual(
            body["result"],
            {
                "resultType": "complete",
                "content": [{"type": "text", "text": CRASHED}],
                "isError": True,
                "_meta": META,
            },
        )
        self.assertEqual(len(logs.records), 1)

    # "Creating a task": the server decides whether to answer with a task.
    def test_a_handler_may_answer_at_once_when_tasks_are_on(self) -> None:
        status, body = start(Host(returns=Result({"run": "r-7", "state": "finished"})))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["resultType"], "complete")
        self.assertEqual(body["result"]["structuredContent"], {"run": "r-7", "state": "finished"})
        self.assertIs(body["result"]["isError"], False)

    def test_starting_a_task_for_a_client_without_tasks_is_a_fault(self) -> None:
        for capabilities in ({}, {"extensions": {TASKS: True}}):
            with self.subTest(capabilities=capabilities):
                host = Host()
                with self.assertLogs("stdmcp", "ERROR") as logs:
                    status, body = start(host, capabilities)
                self.assertEqual(status, 200)
                self.assertEqual(body["result"]["content"], [{"type": "text", "text": CRASHED}])
                self.assertIs(body["result"]["isError"], True)
                self.assertEqual(len(logs.records), 1)
                self.assertEqual(host.calls, [Call(can_ask=False, can_task=False)])


class TasksGetTests(unittest.TestCase):
    # "Getting a task": tasks/get answers with the task and what its status carries.
    def test_tasks_get_reports_each_status(self) -> None:
        bare = {
            "taskId": "r-7",
            "createdAt": "2026-12-10T09:30:00Z",
            "lastUpdatedAt": "2026-12-10T09:31:00Z",
            "ttlMs": None,
        }
        finished = Result({"run": "r-7", "state": "finished"})
        cases: list[tuple[TaskState, dict[str, Any]]] = [
            (WORKING, {
                **bare,
                "status": "working",
                "statusMessage": "Queued",
                "ttlMs": 1209600000,
                "pollIntervalMs": 15000,
            }),
            (TaskState("r-7", "cancelled", CREATED, UPDATED), {**bare, "status": "cancelled"}),
            (ASKING, {
                **bare,
                "status": "input_required",
                "inputRequests": {"approve": QUESTION.request()},
            }),
            (TaskState("r-7", "completed", CREATED, UPDATED, result=finished), {
                **bare,
                "status": "completed",
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps({"run": "r-7", "state": "finished"})}
                    ],
                    "structuredContent": {"run": "r-7", "state": "finished"},
                    "isError": False,
                },
            }),
            (TaskState(
                "r-7",
                "completed",
                CREATED,
                UPDATED,
                error="The run failed: the app never started.",
            ), {
                **bare,
                "status": "completed",
                "result": {
                    "content": [
                        {"type": "text", "text": "The run failed: the app never started."}
                    ],
                    "isError": True,
                },
            }),
            (TaskState("r-7", "failed", CREATED, UPDATED, error="The run was lost."), {
                **bare,
                "status": "failed",
                "error": {"code": -32603, "message": "The run was lost."},
            }),
        ]  # fmt: skip
        for state, expected in cases:
            with self.subTest(status=state.status, error=state.error):
                host = Host()
                host.store.put(CALLER, state)
                status, body = send(host.app(), modern("tasks/get", {"taskId": "r-7"}))
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["result"], {"resultType": "complete", **expected, "_meta": META}
                )

    def test_a_time_is_written_in_utc(self) -> None:
        later = timezone(timedelta(hours=2))
        state = TaskState(
            "r-7", "working", CREATED.astimezone(later), UPDATED.astimezone(later), ttl_ms=0
        )
        host = Host()
        host.store.put(CALLER, state)
        status, body = send(host.app(), modern("tasks/get", {"taskId": "r-7"}))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"]["createdAt"], "2026-12-10T09:30:00Z")
        self.assertEqual(body["result"]["ttlMs"], 0)

    # "Security": the server checks on every task request that the caller may see the task.
    def test_another_callers_task_is_not_found(self) -> None:
        for method, params in (
            ("tasks/get", {"taskId": "r-7"}),
            ("tasks/update", {"taskId": "r-7", "inputResponses": {}}),
            ("tasks/cancel", {"taskId": "r-7"}),
        ):
            with self.subTest(method=method):
                host = Host()
                host.store.put(CALLER, ASKING)
                status, body = send(host.app(), modern(method, params, bearer="tok-43"))
                self.assertEqual(status, 200)
                self.assertEqual(body["error"], NOT_FOUND)
                self.assertEqual(host.store.answered, [])
        host = Host()
        host.store.put(CALLER, ASKING)
        host.store.refuse_answers = True
        approved = {"approve": {"action": "accept", "content": {"approve": True}}}
        status, body = send(
            host.app(), modern("tasks/update", {"taskId": "r-7", "inputResponses": approved})
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["error"], NOT_FOUND)

    def test_a_task_id_must_be_text(self) -> None:
        for method in ("tasks/get", "tasks/update", "tasks/cancel"):
            with self.subTest(method=method):
                headers, message = modern(method, {"taskId": 7})
                # A task's request may leave Mcp-Name out, so the body's id is what is checked.
                del headers["Mcp-Name"]
                status, body = send(Host().app(), (headers, message))
                self.assertEqual(status, 200)
                self.assertEqual(
                    body["error"],
                    {"code": -32602, "message": "Invalid params: taskId must be a string"},
                )


class TasksUpdateTests(unittest.TestCase):
    # "Answering a task's questions": the server takes the answers it asked for.
    def test_tasks_update_gives_the_store_only_valid_answers(self) -> None:
        responses = {
            "approve": {"action": "accept", "content": {"approve": True}},
            "stray": {"action": "accept"},
        }
        host = Host()
        host.store.put(CALLER, ASKING)
        status, body = send(
            host.app(), modern("tasks/update", {"taskId": "r-7", "inputResponses": responses})
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["result"], {"resultType": "complete", "_meta": META})
        self.assertEqual(
            host.store.answered,
            [(CALLER, "r-7", {"approve": Answer("accept", {"approve": True})})],
        )
        for state, sent in ((WORKING, responses), (ASKING, None)):
            with self.subTest(status=state.status, sent=sent):
                host = Host()
                host.store.put(CALLER, state)
                status, body = send(
                    host.app(), modern("tasks/update", {"taskId": "r-7", "inputResponses": sent})
                )
                self.assertEqual(status, 200)
                self.assertEqual(body["result"], {"resultType": "complete", "_meta": META})
                self.assertEqual(host.store.answered, [])

    # "Answering a task's questions": a client must learn that its answer was not taken.
    def test_an_answer_that_does_not_fit_its_question_is_refused(self) -> None:
        invalid = {"approve": {"action": "accept", "content": {"approve": "yes"}}}
        host = Host()
        host.store.put(CALLER, ASKING)
        status, body = send(
            host.app(), modern("tasks/update", {"taskId": "r-7", "inputResponses": invalid})
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            body["error"],
            {
                "code": -32602,
                "message": "Invalid params: the answer to approve does not fit its question",
            },
        )
        self.assertEqual(host.store.answered, [])
        # An answer to a key that was never asked is still dropped.
        stray = {"stray": {"action": "accept", "content": {"stray": "yes"}}}
        status, body = send(
            host.app(), modern("tasks/update", {"taskId": "r-7", "inputResponses": stray})
        )
        self.assertEqual(body["result"], {"resultType": "complete", "_meta": META})
        self.assertEqual(host.store.answered, [])


class TasksCancelTests(unittest.TestCase):
    # "Cancelling a task".
    def test_tasks_cancel_asks_the_store(self) -> None:
        host = Host()
        host.store.put(CALLER, WORKING)
        status, body = send(host.app(), modern("tasks/cancel", {"taskId": "r-7"}))
        self.assertEqual(status, 200)
        self.assertEqual(body["result"], {"resultType": "complete", "_meta": META})
        self.assertEqual(host.store.cancelled, [(CALLER, "r-7")])


class RoutingTests(unittest.TestCase):
    # "Capabilities": a task request from a client that did not declare the extension.
    def test_task_methods_need_the_tasks_extension(self) -> None:
        for method in ("tasks/get", "tasks/update", "tasks/cancel"):
            for capabilities in ({}, {"extensions": {TASKS: True}}):
                with self.subTest(method=method, capabilities=capabilities):
                    host = Host()
                    host.store.put(CALLER, WORKING)
                    status, body = send(
                        host.app(), modern(method, {"taskId": "r-7"}, capabilities=capabilities)
                    )
                    self.assertEqual(status, 400)
                    self.assertEqual(
                        body["error"],
                        {
                            "code": -32021,
                            "message": "Missing required client capability",
                            "data": {"requiredCapabilities": {"extensions": {TASKS: {}}}},
                        },
                    )
                    self.assertEqual(host.store.cancelled, [])

    # basic/transports/streamable-http.mdx, "Standard Headers": Mcp-Name mirrors the body.
    def test_mcp_name_must_be_the_task_id(self) -> None:
        for method in ("tasks/get", "tasks/update", "tasks/cancel"):
            with self.subTest(method=method):
                host = Host()
                host.store.put(CALLER, WORKING)
                status, body = send(host.app(), modern(method, {"taskId": "r-7"}, name="r-8"))
                self.assertEqual(status, 400)
                self.assertEqual(body["error"]["code"], -32020)
                self.assertEqual(host.store.cancelled, [])

    def test_task_methods_answer_2026_07_28_only(self) -> None:
        host = Host()
        host.store.put(CALLER, WORKING)
        message = {"jsonrpc": "2.0", "id": 1, "method": "tasks/get", "params": {"taskId": "r-7"}}
        headers = {"MCP-Protocol-Version": "2025-11-25", "Authorization": "Bearer tok-42"}
        status, body = send(host.app(), (headers, message))
        self.assertEqual(status, 200)
        self.assertEqual(body["error"]["code"], -32601)
        status, body = send(Host().app(store=False), modern("tasks/get", {"taskId": "r-7"}))
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], -32601)


class TaskStateTests(unittest.TestCase):
    def test_a_task_state_is_checked_when_made(self) -> None:
        naive = datetime(2026, 12, 10, 9, 30)  # a time with no zone, which a task refuses
        five = tuple(Question(f"q{n}", "?", QUESTION.schema) for n in range(5))
        finished = Result({"run": "r-7"})
        refused: list[dict[str, Any]] = [
            {"status": "working", "created_at": naive},
            {"status": "working", "updated_at": naive},
            {"status": "unknown"},
            {"status": "input_required"},
            {"status": "input_required", "questions": five},
            {"status": "input_required", "questions": (QUESTION, QUESTION)},
            {"status": "input_required", "questions": (QUESTION,), "error": "x"},
            {"status": "completed"},
            {"status": "completed", "result": finished, "error": "x"},
            {"status": "completed", "result": finished, "questions": (QUESTION,)},
            {"status": "failed"},
            {"status": "failed", "error": "x", "result": finished},
            {"status": "working", "questions": (QUESTION,)},
            {"status": "working", "result": finished},
            {"status": "cancelled", "error": "x"},
        ]
        for fields in refused:
            arguments: dict[str, Any] = {"created_at": CREATED, "updated_at": UPDATED, **fields}
            with self.subTest(**fields), self.assertRaises(ValueError):
                TaskState("r-7", **arguments)
        TaskState("r-7", "completed", CREATED, UPDATED, result=finished)
        TaskState("r-7", "failed", CREATED, UPDATED, error="lost")
        TaskState("r-7", "input_required", CREATED, UPDATED, questions=(QUESTION,))


if __name__ == "__main__":
    unittest.main()
