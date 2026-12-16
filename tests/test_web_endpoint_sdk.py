"""The endpoint, checked by the MCP Python SDK over HTTP.

Footfall's own ASGI application runs under uvicorn on 127.0.0.1, and the SDK's client calls it
as any agent would. The SDK is a development dependency only. A failure that the SDK, not
Footfall, causes is an `xfail` with its reason, and never a change to `stdmcp` to suit one
client."""

import contextlib
from collections.abc import AsyncIterator
from dataclasses import replace

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.exceptions import MCPError

from footfall.orchestrator.client import PersonaChoice, PersonasView, Started
from footfall.token_value import digest, new_value
from tests.test_web import DOMAIN, orchestrator, the_domain
from tests.test_web_endpoint import HOLDER, RUN, fresh_app
from tests.test_web_runs import SNUG_PAGE
from tests.web_fakes import FakeOrchestrator

__all__ = ["fresh_app", "orchestrator", "the_domain"]  # autouse fixtures

# The revisions the pinned SDK speaks: the 2026-07-28 stateless protocol, and the handshake of
# 2025-11-25 that its "legacy" mode opens with. Footfall also speaks 2025-06-18 and 2025-03-26,
# which this SDK offers only to servers that cannot reach 2025-11-25.
MODES = ["2026-07-28", "legacy"]
pytestmark = pytest.mark.usefixtures("fresh_app")


@pytest.fixture
def token(orchestrator: FakeOrchestrator) -> str:
    value = new_value()
    orchestrator.holders[digest(value)] = HOLDER
    return value


@contextlib.asynccontextmanager
async def agent(port: int, bearer: str | None, mode: str) -> AsyncIterator[Client]:
    """The SDK's client, which sends the bearer token, the host Footfall answers to, and the
    header that Caddy sets."""
    headers = {"Host": DOMAIN, "X-Forwarded-Proto": "https"}
    if bearer is not None:
        headers["Authorization"] = f"Bearer {bearer}"
    async with httpx2.AsyncClient(headers=headers) as http:
        transport = streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http)
        async with Client(transport, mode=mode) as client:
            yield client


@pytest.mark.parametrize("mode", MODES)
async def test_the_sdk_lists_the_eight_tools(web_serving: int, token: str, mode: str) -> None:
    async with agent(web_serving, token, mode) as sdk:
        listed = await sdk.list_tools()
    assert [tool.name for tool in listed.tools] == [
        "list_apps",
        "list_personas",
        "start_run",
        "run_status",
        "get_results",
        "get_finding",
        "get_screenshot",
        "cancel_run",
    ]


@pytest.mark.parametrize("mode", MODES)
async def test_the_sdk_calls_list_personas_and_reads_the_structured_answer(
    web_serving: int, token: str, mode: str, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.personas_view = PersonasView(
        [PersonaChoice("skims", "Skim the pages.", "iPhone SE, French, dark")], 12, ["skims"]
    )
    async with agent(web_serving, token, mode) as sdk:
        result = await sdk.call_tool("list_personas", {})
    assert not result.is_error
    assert result.structured_content == {
        "personas": [
            {"id": "skims", "goal": "Skim the pages.", "device": "iPhone SE, French, dark"}
        ],
        "most": 12,
        "default": ["skims"],
    }


@pytest.mark.parametrize("mode", MODES)
async def test_the_sdk_starts_a_run_and_reads_its_status(
    web_serving: int, token: str, mode: str, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.started = Started(RUN, 1)
    orchestrator.pages[RUN] = replace(SNUG_PAGE, run=replace(SNUG_PAGE.run, id=RUN))
    async with agent(web_serving, token, mode) as sdk:
        started = await sdk.call_tool(
            "start_run", {"repo": "acme/shop", "ref": "main", "mode": "quick"}
        )
        status = await sdk.call_tool("run_status", {"run_id": RUN})
    assert started.structured_content == {
        "run_id": RUN,
        "state": "queued",
        "place": 1,
        "page": f"https://{DOMAIN}/runs/{RUN}",
    }
    assert status.structured_content is not None
    assert (status.structured_content["run_id"], status.structured_content["state"]) == (
        RUN,
        "running",
    )


@pytest.mark.parametrize("mode", MODES)
async def test_the_sdk_reads_a_screenshot_as_an_image(
    web_serving: int, token: str, mode: str, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.screenshots[(RUN, "walker/screenshots/03.jpg")] = b"\xff\xd8jpeg"
    async with agent(web_serving, token, mode) as sdk:
        result = await sdk.call_tool(
            "get_screenshot", {"run_id": RUN, "screenshot_id": "walker/screenshots/03.jpg"}
        )
    (image,) = result.content
    assert image.type == "image"
    assert image.mime_type == "image/jpeg"
    assert image.data == "/9hqcGVn"


@pytest.mark.parametrize("mode", MODES)
async def test_the_sdk_without_a_token_hears_401(web_serving: int, mode: str) -> None:
    # The SDK reports a refusal as an error of its own and keeps the status to itself, so
    # the status is read from a plain request to the same server.
    async with httpx2.AsyncClient(headers={"Host": DOMAIN, "X-Forwarded-Proto": "https"}) as http:
        refused = await http.post(f"http://127.0.0.1:{web_serving}/mcp", json={})
    assert refused.status_code == 401
    assert refused.headers["WWW-Authenticate"].startswith("Bearer resource_metadata=")
    with pytest.raises(ExceptionGroup) as heard:
        async with agent(web_serving, None, mode) as client:
            await client.list_tools()
    assert heard.group_contains(MCPError)
