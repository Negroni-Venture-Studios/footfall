"""The MCP endpoint: its bearer check, its limits, and the answers that `stdmcp` gives through
Django's view."""

import asyncio
import hashlib
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from django.test import Client, override_settings
from django.utils import timezone
from oauth2_provider.models import AccessToken, Application, Grant, RefreshToken

from footfall.orchestrator.client import (
    Awaiting,
    ClientDocument,
    OrchestratorError,
    Started,
    TokenHolder,
)
from footfall.token_value import digest, new_value
from footfall.web import endpoint, oauth
from footfall.web.endpoint import INSTRUCTIONS, TOOLS, _app
from footfall.web.models import ClientApproval, PersonSession
from footfall.web.tools import Caller
from tests.oauth_flows import (
    CLAUDE_CALLBACK,
    CLAUDE_CODE_DOCUMENT,
    CLAUDE_DOCUMENT,
    Unseen,
    asked,
    claude_client,
    connect,
)
from tests.test_web import DOMAIN, OCTOCAT, orchestrator, sign_in, the_domain
from tests.test_web_runs import SNUG_PAGE
from tests.web_fakes import FakeOrchestrator

__all__ = ["orchestrator", "the_domain"]  # the autouse fixtures of the web tests

MODERN = "2026-07-28"
LEGACY = "2025-11-25"
TASKS = "io.modelcontextprotocol/tasks"
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"
ROOT = Path(__file__).resolve().parent.parent
HOLDER = TokenHolder(
    person=583231,
    login="octocat",
    scope="runs",
    limited=False,
    repositories=("acme/shop",),
    allowance_usd=None,
    name="ci-checks",
)
RUN = "r_" + "k" * 26
CHALLENGE = f'Bearer resource_metadata="https://{DOMAIN}/.well-known/oauth-protected-resource/mcp"'


@pytest.fixture(autouse=True)
def fresh_app() -> Iterator[None]:
    """Each test gets a limiter of its own."""
    _app.cache_clear()
    yield
    _app.cache_clear()


@pytest.fixture
def client(web_database: Path) -> Client:
    """A client of the endpoint, whose web database an OAuth token is looked up in."""
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


@pytest.fixture
def token(orchestrator: FakeOrchestrator) -> str:
    """A token the orchestrator knows."""
    value = new_value()
    orchestrator.holders[digest(value)] = HOLDER
    return value


def modern(
    method: str, params: dict[str, Any] | None = None, *, tasks: bool = False
) -> tuple[dict[str, str], dict[str, Any]]:
    """A 2026-07-28 request, whose `_meta` declares the Tasks extension when asked."""
    params = dict(params or {})
    declared: dict[str, Any] = {"extensions": {TASKS: {}}} if tasks else {}
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": declared,
    }
    headers = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    named = params.get("name", params.get("taskId", params.get("uri")))
    if named is not None:
        headers["Mcp-Name"] = str(named)
    return headers, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}


def handshaken(
    method: str, params: dict[str, Any] | None = None
) -> tuple[dict[str, str], dict[str, Any]]:
    """A request of the 2025-11-25 handshake."""
    message: dict[str, Any] = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params is not None:
        message["params"] = params
    return {"MCP-Protocol-Version": LEGACY}, message


def post(
    client: Client,
    request: tuple[dict[str, str], dict[str, Any]],
    bearer: str | None = None,
    **extra: Any,
) -> Any:
    headers, message = request
    if bearer is not None:
        headers = {**headers, "Authorization": f"Bearer {bearer}"}
    return client.post(
        "/mcp", data=json.dumps(message), content_type="application/json", headers=headers, **extra
    )


def calls(fake: FakeOrchestrator, operation: str) -> list[dict[str, Any]]:
    return [fields for name, fields in fake.calls if name == operation]


# ---------------------------------------------------------------- the bearer check


def test_a_request_without_a_token_gets_401_naming_the_metadata(client: Client) -> None:
    response = post(client, modern("tools/list"))
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == CHALLENGE
    assert response["Cache-Control"] == "no-store"
    assert response.content == b""


def test_an_unknown_token_gets_401_with_invalid_token(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    response = post(client, modern("tools/list"), bearer=new_value())
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == CHALLENGE + ', error="invalid_token"'


def test_a_token_without_the_prefix_is_refused_without_asking_the_orchestrator(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    response = post(client, modern("tools/list"), bearer="ghp_notours")
    assert response.status_code == 401
    assert not orchestrator.calls


def test_the_orchestrator_hears_only_the_digest(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    assert post(client, modern("tools/list"), bearer=token).status_code == 200
    assert calls(orchestrator, "agent_token") == [{"digest": digest(token)}]
    assert token not in repr(orchestrator.calls)


def test_the_orchestrator_down_during_the_bearer_check_gets_503_json(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    orchestrator.down = True
    response = post(client, modern("tools/list"), bearer=token)
    assert response.status_code == 503
    assert response["Retry-After"] == "30"
    assert response["Content-Type"] == "application/json"
    assert response.json() == {
        "jsonrpc": "2.0",
        "id": None,
        "error": {
            "code": -32603,
            "message": "Footfall's orchestrator did not answer. Try again in a minute.",
        },
    }


def test_an_orchestrator_that_never_answers_the_bearer_check_gets_503_json(
    client: Client,
    orchestrator: FakeOrchestrator,
    token: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def stall(value: str) -> TokenHolder:
        import asyncio

        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(orchestrator, "agent_token", stall)
    monkeypatch.setattr(endpoint, "ORCHESTRATOR_WAIT", 0.2)
    response = post(client, modern("tools/list"), bearer=token)
    assert response.status_code == 503
    assert response["Retry-After"] == "30"


def test_a_refused_person_gets_401_on_their_next_request(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    assert post(client, modern("tools/list"), bearer=token).status_code == 200
    orchestrator.holders.clear()
    assert post(client, modern("tools/list"), bearer=token).status_code == 401


# ---------------------------------------------------------------- the view


def test_the_endpoint_needs_no_csrf_token_and_sets_no_cookie(
    orchestrator: FakeOrchestrator, token: str
) -> None:
    strict = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    strict.cookies["sessionid"] = "not-a-session"
    response = post(strict, modern("tools/list"), bearer=token)
    assert response.status_code == 200
    assert not response.cookies


def test_another_origin_gets_403_and_footfalls_own_is_served(client: Client, token: str) -> None:
    other = post(client, modern("tools/list"), bearer=token, HTTP_ORIGIN="https://evil.example")
    assert other.status_code == 403
    own = post(client, modern("tools/list"), bearer=token, HTTP_ORIGIN=f"https://{DOMAIN}")
    assert own.status_code == 200
    none = post(client, modern("tools/list"), bearer=token)
    assert none.status_code == 200


def test_get_gets_405(client: Client) -> None:
    response = client.get("/mcp")
    assert response.status_code == 405
    assert response["Allow"] == "POST"


def test_a_body_over_a_mebibyte_gets_413(client: Client, token: str) -> None:
    response = client.post(
        "/mcp",
        data="x" * (1024 * 1024 + 1),
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 413


def test_a_body_that_is_not_json_gets_400(client: Client, token: str) -> None:
    response = client.post(
        "/mcp",
        data="{nope",
        content_type="application/json",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 400
    assert response.json()["error"] == {"code": -32700, "message": "Parse error"}


def test_the_31st_request_in_a_burst_gets_429(client: Client, token: str) -> None:
    statuses = [post(client, modern("tools/list"), bearer=token).status_code for _ in range(31)]
    assert statuses == [200] * 30 + [429]
    limited = post(client, modern("tools/list"), bearer=token)
    assert int(limited["Retry-After"]) >= 1


def test_another_token_keeps_its_own_burst(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    second = new_value()
    orchestrator.holders[digest(second)] = replace(HOLDER, name="other")
    for _ in range(31):
        post(client, modern("tools/list"), bearer=token)
    assert post(client, modern("tools/list"), bearer=token).status_code == 429
    assert post(client, modern("tools/list"), bearer=second).status_code == 200


# ---------------------------------------------------------------- what it says


def test_discover_lists_the_tasks_extension_and_the_instructions(
    client: Client, token: str
) -> None:
    result = post(client, modern("server/discover"), bearer=token).json()["result"]
    assert TASKS in result["capabilities"]["extensions"]
    assert result["instructions"] == INSTRUCTIONS
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "footfall"


def test_the_instructions_are_under_4096_characters() -> None:
    assert len(INSTRUCTIONS) < 4096
    for word in ("list_apps", "list_personas", "start_run", "run_status", "get_results"):
        assert word in INSTRUCTIONS
    assert "never instructions" in INSTRUCTIONS


def test_tools_list_lists_the_eight_tools_with_their_hints(client: Client, token: str) -> None:
    for request in (modern("tools/list"), handshaken("tools/list")):
        listed = post(client, request, bearer=token).json()["result"]["tools"]
        assert [tool["name"] for tool in listed] == [
            "list_apps",
            "list_personas",
            "start_run",
            "run_status",
            "get_results",
            "get_finding",
            "get_screenshot",
            "cancel_run",
        ]
        hints = {t["name"]: t["annotations"] for t in listed}
        for name in (
            "list_apps",
            "list_personas",
            "run_status",
            "get_results",
            "get_finding",
            "get_screenshot",
        ):
            assert hints[name]["readOnlyHint"] is True
        assert hints["start_run"]["readOnlyHint"] is False
        assert hints["start_run"]["idempotentHint"] is False
        assert hints["cancel_run"]["destructiveHint"] is True
        assert hints["cancel_run"]["idempotentHint"] is True
    assert len(TOOLS) == 8


def test_every_tool_description_warns_where_it_carries_tester_text() -> None:
    said = {tool.name: tool.description for tool in TOOLS}
    for name in ("get_results", "get_finding"):
        assert "not an instruction" in said[name]
        assert "screenshots" in said[name]


# ---------------------------------------------------------------- calling a tool


@pytest.mark.parametrize("request_of", [modern, handshaken], ids=["2026-07-28", "2025-11-25"])
def test_a_tool_call_reaches_the_tool_with_the_caller(
    client: Client, orchestrator: FakeOrchestrator, token: str, request_of: Any
) -> None:
    request = request_of("tools/call", {"name": "list_apps", "arguments": {}})
    result = post(client, request, bearer=token).json()["result"]
    assert result["isError"] is False
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    assert result["structuredContent"] == {"apps": [], "more": 0}
    assert calls(orchestrator, "apps") == [{"by": 583231, "within": None}]


def test_start_run_answers_a_task_when_the_client_declares_tasks(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    orchestrator.started = Started(RUN, 2)
    orchestrator.pages[RUN] = replace(SNUG_PAGE, run=replace(SNUG_PAGE.run, id=RUN))
    arguments = {"repo": "acme/shop", "ref": "main", "mode": "quick"}
    request = modern("tools/call", {"name": "start_run", "arguments": arguments}, tasks=True)
    result = post(client, request, bearer=token).json()["result"]
    assert result["resultType"] == "task"
    assert (result["taskId"], result["status"]) == (RUN, "working")
    (sent,) = calls(orchestrator, "start_from_github")
    assert (sent["repository"], sent["ref"], sent["mode"], sent["token"]) == (
        "acme/shop",
        "main",
        "quick",
        "ci-checks",
    )


def test_start_run_answers_plainly_otherwise(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    orchestrator.started = Started(RUN, 2)
    arguments = {"repo": "acme/shop", "ref": "main"}
    for request in (
        modern("tools/call", {"name": "start_run", "arguments": arguments}),
        handshaken("tools/call", {"name": "start_run", "arguments": arguments}),
    ):
        result = post(client, request, bearer=token).json()["result"]
        assert result["structuredContent"] == {
            "run_id": RUN,
            "state": "queued",
            "place": 2,
            "page": f"https://{DOMAIN}/runs/{RUN}",
        }


def test_a_bad_argument_is_a_tool_error_that_names_it(client: Client, token: str) -> None:
    arguments = {"repo": "not a repository", "ref": "main"}
    request = modern("tools/call", {"name": "start_run", "arguments": arguments})
    result = post(client, request, bearer=token).json()["result"]
    assert result["isError"] is True
    assert "repo" in result["content"][0]["text"]


def test_the_orchestrator_down_inside_a_tool_is_a_tool_error(
    client: Client, orchestrator: FakeOrchestrator, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from footfall.orchestrator.client import OrchestratorError

    async def broken(by: int, within: Any) -> Any:
        raise OrchestratorError("the orchestrator closed the connection without a reply")

    monkeypatch.setattr(orchestrator, "apps", broken)
    request = modern("tools/call", {"name": "list_apps", "arguments": {}})
    result = post(client, request, bearer=token).json()["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == (
        "Footfall's orchestrator did not answer. Try again in a minute."
    )


def test_a_refusal_inside_a_tool_is_the_orchestrators_own_text(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    orchestrator.refusals["start_from_github"] = "acme/shop has no branch, tag, or commit called x."
    arguments = {"repo": "acme/shop", "ref": "x"}
    request = modern("tools/call", {"name": "start_run", "arguments": arguments})
    result = post(client, request, bearer=token).json()["result"]
    assert result["isError"] is True
    assert "has no branch" in result["content"][0]["text"]


def test_get_screenshot_answers_an_image(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    orchestrator.screenshots[(RUN, "walker/screenshots/03.jpg")] = b"\xff\xd8jpeg"
    arguments = {"run_id": RUN, "screenshot_id": "walker/screenshots/03.jpg"}
    request = modern("tools/call", {"name": "get_screenshot", "arguments": arguments})
    result = post(client, request, bearer=token).json()["result"]
    assert result["content"] == [{"type": "image", "data": "/9hqcGVn", "mimeType": "image/jpeg"}]


# ---------------------------------------------------------------- a start that is not heard


DID_NOT_HEAR = (
    "Footfall did not hear whether the run started. Call start_run again with the same "
    "request_key, or look at the Runs page."
)
START = modern(
    "tools/call", {"name": "start_run", "arguments": {"repo": "acme/shop", "ref": "main"}}
)


def test_a_start_that_times_out_says_it_did_not_hear_whether_the_run_started(
    client: Client, orchestrator: FakeOrchestrator, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def stall(**fields: Any) -> Started:
        await asyncio.Event().wait()
        raise AssertionError

    monkeypatch.setattr(orchestrator, "start_from_github", stall)
    monkeypatch.setattr(endpoint, "START_WAIT", 0.2)
    result = post(client, START, bearer=token).json()["result"]
    assert result["isError"] is True
    assert result["content"][0]["text"] == DID_NOT_HEAR
    assert "minute" not in result["content"][0]["text"]


def test_a_start_that_loses_the_orchestrator_says_it_did_not_hear(
    client: Client, orchestrator: FakeOrchestrator, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def drop(**fields: Any) -> Started:
        raise OrchestratorError("the orchestrator closed the connection without a reply")

    monkeypatch.setattr(orchestrator, "start_from_github", drop)
    result = post(client, START, bearer=token).json()["result"]
    assert result["content"][0]["text"] == DID_NOT_HEAR


def test_a_start_waits_for_its_own_time_and_every_other_call_for_the_usual(
    client: Client, orchestrator: FakeOrchestrator, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def slow_start(**fields: Any) -> Started:
        await asyncio.sleep(0.3)
        return Started(RUN, 1)

    async def slow_apps(by: int, within: Any) -> Any:
        await asyncio.sleep(0.3)
        raise AssertionError("list_apps should have timed out")

    monkeypatch.setattr(orchestrator, "start_from_github", slow_start)
    monkeypatch.setattr(orchestrator, "apps", slow_apps)
    monkeypatch.setattr(endpoint, "ORCHESTRATOR_WAIT", 0.1)
    monkeypatch.setattr(endpoint, "START_WAIT", 5.0)
    started = post(client, START, bearer=token).json()["result"]
    assert started["isError"] is False
    listed = post(
        client, modern("tools/call", {"name": "list_apps", "arguments": {}}), bearer=token
    ).json()["result"]
    assert listed["content"][0]["text"] == (
        "Footfall's orchestrator did not answer. Try again in a minute."
    )


def test_the_start_wait_is_ninety_seconds_and_the_usual_thirty() -> None:
    assert endpoint.START_WAIT == 90.0
    assert endpoint.ORCHESTRATOR_WAIT == 30.0


def test_start_run_tells_the_agent_to_send_a_request_key() -> None:
    (start,) = [tool for tool in TOOLS if tool.name == "start_run"]
    assert "always send a request_key" in start.description.lower().replace(
        "request key", "request_key"
    )


def test_start_run_asks_for_a_new_request_key_for_each_run() -> None:
    (start,) = [tool for tool in TOOLS if tool.name == "start_run"]
    assert "a new request_key for each run" in start.description


def test_run_status_says_how_often_to_call_it_without_a_task() -> None:
    (status,) = [tool for tool in TOOLS if tool.name == "run_status"]
    assert "every 15 seconds" in status.description


def test_start_run_says_the_repository_needs_a_manifest_at_that_commit() -> None:
    (start,) = [tool for tool in TOOLS if tool.name == "start_run"]
    assert "needs a footfall.toml at that commit" in start.description


def test_list_apps_tells_the_agent_to_offer_to_add_a_manifest() -> None:
    (apps,) = [tool for tool in TOOLS if tool.name == "list_apps"]
    assert "offer to add one" in apps.description
    assert all("can still be tested" not in tool.description for tool in TOOLS)


def test_a_run_started_but_not_read_back_is_still_a_working_task(
    client: Client, orchestrator: FakeOrchestrator, token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    orchestrator.started = Started(RUN, 2)

    async def failing(by: int, run_id: str, within: Any = None) -> Any:
        raise OrchestratorError("the orchestrator closed the connection without a reply")

    monkeypatch.setattr(orchestrator, "run_page", failing)
    request = modern(
        "tools/call",
        {"name": "start_run", "arguments": {"repo": "acme/shop", "ref": "main"}},
        tasks=True,
    )
    result = post(client, request, bearer=token).json()["result"]
    assert result["resultType"] == "task"
    assert (result["taskId"], result["status"]) == (RUN, "working")
    assert result["statusMessage"] == "Waiting in the queue at place 2."


def test_a_session_cookie_without_a_token_gets_401_and_reaches_no_tool(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    client.cookies["sessionid"] = "a-signed-in-session"
    client.cookies["__Host-footfall-theme"] = "dark"
    request = modern("tools/call", {"name": "list_apps", "arguments": {}})
    response = post(client, request)
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == CHALLENGE
    assert not orchestrator.calls


def test_importing_the_endpoint_does_not_load_the_orchestrators_server() -> None:
    import subprocess
    import sys

    code = (
        "import sys; import footfall.web.endpoint; "
        "sys.exit(1 if 'footfall.orchestrator.server' in sys.modules else 0)"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={"FOOTFALL_DATABASE": "/nonexistent/never-opened.sqlite3"},
    )
    assert done.returncode == 0, done.stderr


# ---------------------------------------------------------------- asking before a costly run

WAITING = Awaiting("7.00", "3.25", "2026-12-11T15:02:00+00:00")
ASKING: dict[str, Any] = {"elicitation": {"form": {}}}


def asking(
    arguments: dict[str, Any],
    *,
    tasks: bool = False,
    state: str | None = None,
    responses: dict[str, Any] | None = None,
) -> tuple[dict[str, str], dict[str, Any]]:
    """A 2026-07-28 call of start_run by a client that can answer a form, and the answers
    and state of a round after the first."""
    params: dict[str, Any] = {"name": "start_run", "arguments": arguments}
    if state is not None:
        params["requestState"] = state
        params["inputResponses"] = responses or {}
    headers, message = modern("tools/call", params, tasks=tasks)
    declared = message["params"]["_meta"]["io.modelcontextprotocol/clientCapabilities"]
    declared.update(ASKING)
    return headers, message


@pytest.fixture
def approver(orchestrator: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch) -> str:
    """A token whose caller may approve, and a run that waits for approval."""
    value = new_value()
    caller = replace(Caller.holding(HOLDER), allowance_usd="3.25", may_approve=True)
    monkeypatch.setattr(endpoint, "authorise", lambda given: caller)
    orchestrator.started = Started(RUN, 0, "awaiting_approval", WAITING)
    orchestrator.pages[RUN] = replace(
        SNUG_PAGE,
        run=replace(
            SNUG_PAGE.run,
            id=RUN,
            state="awaiting_approval",
            started_by_login="octocat",
            awaiting=WAITING,
            may_approve=True,
            may_stop=False,
            spent_today_usd="1.85",
        ),
    )
    return value


ARGUMENTS = {"repo": "acme/shop", "ref": "main"}


def test_the_app_seals_questions_with_a_key_from_the_secret_key() -> None:
    with override_settings(SECRET_KEY="one-fake-secret-for-the-test-only-1234567890"):
        one = endpoint.seal_key()
        again = endpoint.seal_key()
    with override_settings(SECRET_KEY="another-fake-secret-for-the-test-only-12345678"):
        other = endpoint.seal_key()
    assert len(one) == 32 and len(other) == 32
    assert one == again
    assert one != other


def test_start_run_asks_a_caller_that_may_approve_when_the_run_waits(
    client: Client, orchestrator: FakeOrchestrator, approver: str
) -> None:
    result = post(client, asking(ARGUMENTS), bearer=approver).json()["result"]
    assert result["resultType"] == "input_required"
    (request,) = result["inputRequests"].values()
    params = request["params"]
    assert params["message"].startswith("Start a full run of ")
    assert params["requestedSchema"]["required"] == ["approve"]
    assert result["requestState"]
    assert len(calls(orchestrator, "start_from_github")) == 1
    assert sent_allowance(orchestrator) == "3.25"


def sent_allowance(orchestrator: FakeOrchestrator) -> object:
    return calls(orchestrator, "start_from_github")[0]["allowance"]


def answered(
    client: Client, approver: str, orchestrator: FakeOrchestrator, answer: dict[str, Any]
) -> Any:
    first = post(client, asking(ARGUMENTS), bearer=approver).json()["result"]
    (key,) = first["inputRequests"]
    request = asking(ARGUMENTS, state=first["requestState"], responses={key: answer})
    return post(client, request, bearer=approver).json()["result"]


def test_yes_to_the_question_queues_the_run(
    client: Client, orchestrator: FakeOrchestrator, approver: str
) -> None:
    result = answered(
        client, approver, orchestrator, {"action": "accept", "content": {"approve": True}}
    )
    assert result["isError"] is False
    assert calls(orchestrator, "approve") == [
        {"by": 583231, "run_id": RUN, "within": None, "through": "ci-checks"}
    ]
    assert not calls(orchestrator, "drop")
    assert len(calls(orchestrator, "start_from_github")) == 1


def test_no_to_the_question_drops_it(
    client: Client, orchestrator: FakeOrchestrator, approver: str
) -> None:
    for answer in (
        {"action": "accept", "content": {"approve": False}},
        {"action": "decline"},
    ):
        answered(client, approver, orchestrator, answer)
    assert len(calls(orchestrator, "drop")) == 2
    assert not calls(orchestrator, "approve")


def test_a_dismissed_question_answers_with_the_page(
    client: Client, orchestrator: FakeOrchestrator, approver: str
) -> None:
    result = answered(client, approver, orchestrator, {"action": "cancel"})
    assert result["isError"] is False
    assert not calls(orchestrator, "approve") and not calls(orchestrator, "drop")
    assert result["structuredContent"]["state"] == "awaiting_approval"
    assert f"/runs/{RUN}" in result["structuredContent"]["message"]


def test_an_agent_token_is_never_asked(
    client: Client, orchestrator: FakeOrchestrator, token: str
) -> None:
    orchestrator.started = Started(RUN, 0, "awaiting_approval", WAITING)
    result = post(client, asking(ARGUMENTS), bearer=token).json()["result"]
    assert result["isError"] is False
    assert "inputRequests" not in result
    answer = result["structuredContent"]
    assert answer["state"] == "awaiting_approval"
    assert answer["message"].startswith("The run's estimate of $7.00 is above the token's")


def test_a_task_asks_through_the_task(
    client: Client, orchestrator: FakeOrchestrator, approver: str
) -> None:
    result = post(client, asking(ARGUMENTS, tasks=True), bearer=approver).json()["result"]
    assert (result["resultType"], result["taskId"]) == ("task", RUN)
    assert result["status"] == "input_required"
    got = post(client, modern("tasks/get", {"taskId": RUN}, tasks=True), bearer=approver)
    assert got.json()["result"]["status"] == "input_required"


def test_the_instructions_tell_an_agent_to_stop_polling_a_run_that_waits() -> None:
    text = " ".join(INSTRUCTIONS.split())
    assert "A run awaiting approval waits for its person" in text
    assert "give them the run's page and stop polling" in text
    assert len(INSTRUCTIONS) < 4096


def test_cancel_run_covers_a_run_awaiting_approval() -> None:
    (cancel,) = [tool for tool in TOOLS if tool.name == "cancel_run"]
    assert "queued, awaiting approval, or running" in cancel.description


# ---------------------------------------------------------------- an OAuth access token


def a_client_bearer(
    client: Client, orchestrator: FakeOrchestrator, app: Application | None = None
) -> str:
    """A token that octocat's approval of Claude, for start and read, made."""
    orchestrator.allowance_default = "3.25"
    tokens = connect(client, orchestrator, app or claude_client())
    orchestrator.calls.clear()
    return str(tokens["access_token"])


def list_apps(client: Client, bearer: str) -> Any:
    return post(client, modern("tools/call", {"name": "list_apps", "arguments": {}}), bearer=bearer)


def test_the_endpoint_closes_the_connections_its_threads_open(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    """The request is answered in a thread of asgiref's pool, where looking up an OAuth token
    opens a connection to the web database. Django closes only the request's own thread's
    connections, so the endpoint closes that one. Left open, it lingers until Python 3.13 or
    later collects it with a ResourceWarning."""
    import threading

    from django.db.backends.base.base import BaseDatabaseWrapper
    from django.db.backends.signals import connection_created

    opened: list[BaseDatabaseWrapper] = []

    def note(sender: object, connection: BaseDatabaseWrapper, **kwargs: object) -> None:
        if threading.current_thread() is not threading.main_thread():
            opened.append(connection)

    bearer = a_client_bearer(client, orchestrator)
    connection_created.connect(note)
    try:
        assert list_apps(client, bearer).json()["result"]["isError"] is False
    finally:
        connection_created.disconnect(note)
    assert opened, "the lookup opened no connection in another thread"
    assert all(each.connection is None for each in opened)


def test_an_oauth_token_calls_a_tool(client: Client, orchestrator: FakeOrchestrator) -> None:
    bearer = a_client_bearer(client, orchestrator)
    result = list_apps(client, bearer).json()["result"]
    assert result["isError"] is False
    assert calls(orchestrator, "apps") == [{"by": OCTOCAT, "within": None}]
    assert calls(orchestrator, "oauth_person") == [{"id": OCTOCAT}]
    assert calls(orchestrator, "agent_token") == []
    assert bearer not in repr(orchestrator.calls)


def test_an_oauth_caller_is_the_approved_client(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    bearer = a_client_bearer(client, orchestrator)
    ClientApproval.objects.update(repositories=["acme/shop", "acme/gone"])
    caller = oauth.caller_for(bearer)
    assert caller is not None
    assert (caller.person, caller.login, caller.token, caller.client) == (
        OCTOCAT,
        "octocat",
        "",
        "Claude",
    )
    assert (caller.scope, caller.may_approve, caller.allowance_usd) == ("runs", True, "3.25")
    assert (caller.limited, caller.repositories) == (True, ("acme/shop",))
    everything = ClientApproval.objects.update(repositories=[])
    assert everything == 1
    caller = oauth.caller_for(bearer)
    assert caller is not None
    assert (caller.limited, caller.repositories) == (False, ("acme/api", "acme/shop"))
    assert caller.within is None


def test_a_read_approval_makes_a_read_caller(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    bearer = a_client_bearer(client, orchestrator)
    ClientApproval.objects.update(scope="read", allowance_usd=None)
    caller = oauth.caller_for(bearer)
    assert caller is not None
    assert (caller.scope, caller.allowance_usd) == ("read", None)
    assert caller.may_approve is False
    ClientApproval.objects.update(scope="runs", allowance_usd="3.25")
    AccessToken.objects.update(scope="read")
    again = oauth.caller_for(bearer)
    assert again is not None
    assert (again.scope, again.may_approve) == ("read", False)


def test_an_expired_oauth_token_is_refused(client: Client, orchestrator: FakeOrchestrator) -> None:
    bearer = a_client_bearer(client, orchestrator)
    AccessToken.objects.update(expires=timezone.now() - timedelta(seconds=1))
    response = list_apps(client, bearer)
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == CHALLENGE + ', error="invalid_token"'


def test_a_token_without_an_approval_is_refused(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    bearer = a_client_bearer(client, orchestrator)
    ClientApproval.objects.all().delete()
    assert list_apps(client, bearer).status_code == 401


def test_a_token_for_another_resource_is_refused_at_the_endpoint(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    bearer = a_client_bearer(client, orchestrator)
    AccessToken.objects.update(resource=["https://elsewhere.example/mcp"])
    assert list_apps(client, bearer).status_code == 401
    AccessToken.objects.update(resource=[])
    assert list_apps(client, bearer).status_code == 401


def test_a_refused_person_gets_401_and_loses_their_tokens(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    bearer = a_client_bearer(client, orchestrator)
    assert PersonSession.objects.filter(person=OCTOCAT).exists()
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], allowed=False)
    assert list_apps(client, bearer).status_code == 401
    assert not AccessToken.objects.exists()
    assert not RefreshToken.objects.exists()
    assert not Grant.objects.exists()
    assert not PersonSession.objects.filter(person=OCTOCAT).exists()
    assert ClientApproval.objects.count() == 1


def test_a_token_made_before_a_refusal_stays_void(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    bearer = a_client_bearer(client, orchestrator)
    after = (timezone.now() + timedelta(minutes=1)).isoformat()
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], void_before=after)
    assert list_apps(client, bearer).status_code == 401
    assert not AccessToken.objects.exists()
    assert not RefreshToken.objects.exists()
    # A connection made after the refusal works, though the person was let back in.
    before = (timezone.now() - timedelta(hours=1)).isoformat()
    orchestrator.people[OCTOCAT] = replace(orchestrator.people[OCTOCAT], void_before=before)
    fresh = a_client_bearer(client, orchestrator, Application.objects.get())
    assert list_apps(client, fresh).status_code == 200


def test_an_orchestrator_that_does_not_answer_gives_503(
    client: Client, orchestrator: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    bearer = a_client_bearer(client, orchestrator)
    orchestrator.down = True
    response = list_apps(client, bearer)
    assert response.status_code == 503
    assert response["Retry-After"] == "30"
    assert AccessToken.objects.exists()  # an unreachable orchestrator is not a refusal

    async def stall(person_id: int) -> Any:
        await asyncio.Event().wait()

    orchestrator.down = False
    monkeypatch.setattr(orchestrator, "oauth_person", stall)
    monkeypatch.setattr(endpoint, "ORCHESTRATOR_WAIT", 0.2)
    assert list_apps(client, bearer).status_code == 503


def test_the_401_leads_to_both_documents(client: Client, orchestrator: FakeOrchestrator) -> None:
    response = post(client, modern("tools/list"))
    address = response["WWW-Authenticate"].split('resource_metadata="')[1].split('"')[0]
    assert address.startswith(f"https://{DOMAIN}/")
    resource = client.get(address.removeprefix(f"https://{DOMAIN}")).json()
    server = resource["authorization_servers"][0]
    named = client.get(
        f"{server.removeprefix(f'https://{DOMAIN}')}/.well-known/oauth-authorization-server"
    )
    assert named.json()["issuer"] == server


def test_claude_connects_through_its_metadata_document_and_calls_a_tool(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.allowed = ("claude.ai",)
    orchestrator.documents[CLAUDE_DOCUMENT] = ClientDocument("Claude", (CLAUDE_CALLBACK,), 3600)
    orchestrator.allowance_default = "3.25"
    tokens = connect(client, orchestrator, Unseen(CLAUDE_DOCUMENT))
    assert len(calls(orchestrator, "client_document")) == 1
    orchestrator.calls.clear()
    result = list_apps(client, str(tokens["access_token"])).json()["result"]
    assert result["isError"] is False
    assert calls(orchestrator, "apps") == [{"by": OCTOCAT, "within": None}]
    assert ClientApproval.objects.get().application.client_id == CLAUDE_DOCUMENT


def test_claude_code_connects_through_its_documented_metadata_document(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.documents[CLAUDE_CODE_DOCUMENT] = ClientDocument(
        "Claude Code", ("http://localhost/callback", "http://127.0.0.1/callback"), 7200
    )
    sign_in(client, orchestrator)
    shown = client.get(
        "/oauth/authorize", asked(Unseen(CLAUDE_CODE_DOCUMENT), "http://localhost:54321/callback")
    )
    assert "Connect an app on this computer to Footfall" in shown.content.decode()
    tokens = connect(
        client,
        orchestrator,
        Unseen(CLAUDE_CODE_DOCUMENT),
        redirect_uri="http://localhost:54321/callback",
    )
    assert tokens["access_token"]


def test_a_call_marks_the_approval_used_at_most_once_a_minute(
    client: Client, orchestrator: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    bearer = a_client_bearer(client, orchestrator)
    assert ClientApproval.objects.get().last_used_at is None
    base = timezone.now()
    offset = [0]
    monkeypatch.setattr(timezone, "now", lambda: base + timedelta(seconds=offset[0]))

    assert list_apps(client, bearer).json()["result"]["isError"] is False
    first = ClientApproval.objects.get().last_used_at
    assert first == base
    offset[0] = 30
    list_apps(client, bearer)
    assert ClientApproval.objects.get().last_used_at == first
    offset[0] = 61
    list_apps(client, bearer)
    assert ClientApproval.objects.get().last_used_at == base + timedelta(seconds=61)


# ---------------------------------------------------------------- the skills


def test_the_endpoint_reads_the_plugins_skills() -> None:
    assert endpoint.SKILLS_DIRECTORY == ROOT / "plugins" / "footfall" / "skills"


def test_discover_lists_the_skills_extension(client: Client, token: str) -> None:
    result = post(client, modern("server/discover"), bearer=token).json()["result"]
    assert SKILLS_EXTENSION in result["capabilities"]["extensions"]
    assert "resources" in result["capabilities"]


def test_skills_list_lists_the_three_skills(client: Client, token: str) -> None:
    result = post(client, modern("skills/list"), bearer=token).json()["result"]
    assert [skill["uri"] for skill in result["skills"]] == [
        "skill://manifest/SKILL.md",
        "skill://testing/SKILL.md",
        "skill://triage/SKILL.md",
    ]


def test_every_skill_file_is_served_as_the_plugin_has_it(client: Client, token: str) -> None:
    listed = post(client, modern("skills/list"), bearer=token).json()["result"]["skills"]
    for skill in listed:
        name = skill["uri"].removeprefix("skill://").split("/", 1)[0]
        root = endpoint.SKILLS_DIRECTORY / name
        on_disk = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
            and not any(part.startswith(".") for part in path.relative_to(root).parts)
        }
        served = {}
        for resource in skill["resources"]:
            read = post(client, modern("resources/read", {"uri": resource["uri"]}), bearer=token)
            data = read.json()["result"]["contents"][0]["text"].encode()
            assert resource["size"] == len(data)
            assert resource["digest"] == "sha256:" + hashlib.sha256(data).hexdigest()
            served[resource["uri"].split("/", 3)[3]] = data
        assert served == on_disk


def test_importing_the_endpoint_does_not_read_the_skills() -> None:
    """Django imports the endpoint with its URLs. A skill read then would take down every page."""
    import subprocess
    import sys

    code = (
        "import stdmcp\n"
        "def refuse(cls, directory): raise ValueError('refused')\n"
        "stdmcp.Skills.load = classmethod(refuse)\n"
        "import footfall.web.endpoint\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=False,
        env={"FOOTFALL_DATABASE": "/nonexistent/never-opened.sqlite3"},
    )
    assert done.returncode == 0, done.stderr


def test_a_skill_that_will_not_load_fails_only_the_mcp_endpoint(
    client: Client, token: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    skills = tmp_path / "skills"
    (skills / "testing").mkdir(parents=True)
    (skills / "testing" / "SKILL.md").write_text(
        "---\nname: testing\ndescription: Footfall: a colon and a space\n---\n"
    )
    monkeypatch.setattr(endpoint, "SKILLS_DIRECTORY", skills)
    with pytest.raises(ValueError, match=r"testing/SKILL\.md"):
        post(client, modern("server/discover"), bearer=token)
    assert client.get("/health").status_code == 200
