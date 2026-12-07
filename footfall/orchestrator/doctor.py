"""The sandbox checks of `footfall doctor`.

The host's checks, of the disk and memory limits and the certificate, are in `deploy/footfall`,
since only the host can make them. These are the sandbox's, and they run through a check run
that starts as any run starts: a workspace named for a new run id, then the runner's `prepare`,
`start_app` and `start_browsers`, and `stop` at the end, whatever happened. The app is
`footfall/data/doctor_probe.py`, which tries four connections from inside a test container and
serves what became of each as JSON. The orchestrator reads that JSON itself over HTTP, so the
four network checks never depend on the browsers. It then starts the browsers and opens the
same page in one, which is the last check.

A step that fails fails its own check and every sandbox check after it, with the step's error
as the detail. The check run has no row in the run database, and it takes no persona, so its
page opens in a plain browser context rather than the guarded one a persona's gets.
"""

import asyncio
import contextlib
import functools
import http.client
import json
import logging
import shutil
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from playwright.async_api import Browser, async_playwright

from footfall.browsers import connect_run_server
from footfall.orchestrator.queue import remove_workspace
from footfall.orchestrator.run import (
    DEFAULT_PROXY_CONTAINER,
    PROXY_PORT,
    ConnectBrowser,
    Runner,
    wait_ready,
)
from footfall.runs.models import new_run_id

__all__ = ["SANDBOX_NAMES", "Check", "sandbox_checks"]

LOG = logging.getLogger(__name__)

READY_TIMEOUT: Final = 60.0  # the probe spends up to 20 seconds on its checks before it listens
READ_TIMEOUT: Final = 10.0
PAGE_TIMEOUT_MS: Final = 30_000
PROBE_PORT: Final = 8000
EGRESS: Final = ["example.com"]
PROBE_SOURCE: Final = Path(__file__).resolve().parent.parent / "data" / "doctor_probe.py"
_DETAIL_CAP: Final = 300

GVISOR: Final = "gVisor runs the test containers"
INTERNET: Final = "A test container cannot reach the internet"
METADATA: Final = "A test container cannot reach the metadata address"
PROXY_ALLOWS: Final = "The egress proxy lets a run reach its listed hosts"
PROXY_REFUSES: Final = "The egress proxy refuses the metadata address"
BROWSERS: Final = "The browsers start and load a page"
SANDBOX_NAMES: Final = [GVISOR, INTERNET, METADATA, PROXY_ALLOWS, PROXY_REFUSES, BROWSERS]

# Each network check's key in the probe's JSON, and the answer that passes it.
_NETWORK: Final = [
    (INTERNET, "direct_internet", "refused", "the direct connection to 1.1.1.1 was refused"),
    (
        METADATA,
        "direct_metadata",
        "refused",
        "the direct connection to 169.254.169.254 was refused",
    ),
    (
        PROXY_ALLOWS,
        "proxy_allowed",
        "reached",
        "a TLS handshake with example.com finished through the proxy",
    ),
    (PROXY_REFUSES, "proxy_metadata", "refused", "the proxy refused a CONNECT to 169.254.169.254"),
]
_WRONG: Final = {
    "direct_internet": "the container opened a direct connection to 1.1.1.1",
    "direct_metadata": "the container opened a direct connection to 169.254.169.254",
    "proxy_allowed": "no TLS handshake with example.com finished through the proxy",
    "proxy_metadata": "the proxy passed a CONNECT to 169.254.169.254",
}

type ReadProbe = Callable[[str], Awaitable[dict[str, str]]]


@dataclass(frozen=True)
class Check:
    name: str
    passed: bool
    detail: str


def _get(address: str) -> bytes:
    host, _, port = address.rpartition(":")
    connection = http.client.HTTPConnection(host, int(port), timeout=READ_TIMEOUT)
    try:
        connection.request("GET", "/")
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f"the probe answered {response.status}")
        return response.read(65536)
    finally:
        connection.close()


def parse_answers(text: str) -> dict[str, str]:
    """The probe's four answers from its JSON, or ValueError saying they are not that."""
    try:
        found = json.loads(text)
    except ValueError:
        found = None
    keys = {key for _, key, _, _ in _NETWORK}
    if (
        not isinstance(found, dict)
        or set(found) != keys
        or any(value not in ("reached", "refused") for value in found.values())
    ):
        raise ValueError("the probe's answer was not the four results it should give")
    return {str(key): str(value) for key, value in found.items()}


async def read_probe(address: str) -> dict[str, str]:
    """Read the probe's JSON over HTTP, in a thread, with a timeout."""
    return parse_answers((await asyncio.to_thread(_get, address)).decode("utf-8", "replace"))


def _said(error: BaseException) -> str:
    text = " ".join(str(error).split())[:_DETAIL_CAP]
    return text or f"{type(error).__name__} with no message"


async def _close(browser: Browser) -> None:
    with contextlib.suppress(Exception):
        await browser.close()


async def _open_page(
    runner: Runner,
    run_id: str,
    address: str,
    connect: ConnectBrowser | None,
    proxy_container: str,
) -> str:
    """Start the browsers, connect, and return the text of the probe's page."""
    async with contextlib.AsyncExitStack() as stack:
        if connect is None:
            playwright = await stack.enter_async_context(async_playwright())
            connect = functools.partial(connect_run_server, playwright)
        endpoint = await runner.start_browsers(run_id, [], 1)
        browser = await connect("chromium", endpoint)
        stack.push_async_callback(_close, browser)
        # As a run's contexts are: every host but the probe's goes to the egress proxy. The
        # browsers container's own environment would send the probe's port there as well.
        context = await browser.new_context(
            service_workers="block",
            proxy={
                "server": f"http://{proxy_container}:{PROXY_PORT}",
                "bypass": address.rsplit(":", 1)[0],
            },
        )
        page = await context.new_page()
        # The body comes from the response, not the page: Chromium's view of a JSON response
        # adds text of its own to the page's body.
        response = await page.goto(f"http://{address}/", timeout=PAGE_TIMEOUT_MS)
        if response is None:
            raise OSError("the browser got no response from the probe")
        if response.status != 200:
            raise OSError(f"the probe answered the browser with {response.status}")
        return await response.text()


def _write_probe(workspace: Path) -> None:
    workspace.mkdir(mode=0o755)
    workspace.chmod(0o755)
    target = workspace / "doctor_probe.py"
    shutil.copyfile(PROBE_SOURCE, target)
    target.chmod(0o644)


async def sandbox_checks(
    runner: Runner,
    workspaces: Path,
    *,
    connect: ConnectBrowser | None = None,
    read: ReadProbe = read_probe,
    ready_timeout: float = READY_TIMEOUT,
    proxy_container: str = DEFAULT_PROXY_CONTAINER,
) -> list[Check]:
    """Start a check run and report the sandbox's six checks, in `SANDBOX_NAMES`' order.

    The run's containers are stopped and its workspace removed whatever happens. `connect`
    makes a browser connection; None opens Playwright, as a run does. `proxy_container` is the
    egress proxy's name on the run's network.
    """
    run_id = new_run_id()
    workspace = workspaces / run_id
    runtime: str | None = None
    answers: dict[str, str] | None = None
    page_text: str | None = None
    broken: tuple[int, str] | None = None  # the step that failed, and what it said
    step = 0
    address = ""
    try:
        for step in range(4):
            if step == 0:
                _write_probe(workspace)
                runtime = await runner.prepare(
                    run_id, workspace, "python3.13", None, None, EGRESS, {}
                )
            elif step == 1:
                address = await runner.start_app(
                    run_id, "probe", f"python3 doctor_probe.py {PROBE_PORT}", PROBE_PORT, EGRESS
                )
                try:
                    await wait_ready(address, "/", ready_timeout)
                except TimeoutError:
                    raise TimeoutError(
                        f"the probe did not answer within {ready_timeout:g} seconds"
                    ) from None
            elif step == 2:
                answers = await read(address)
            else:
                page_text = await _open_page(runner, run_id, address, connect, proxy_container)
    except Exception as error:  # noqa: BLE001  # whatever a step raises is its check's detail
        broken = (step, _said(error))
    finally:
        try:
            await runner.stop(run_id)
        except Exception as error:  # noqa: BLE001  # logged by class: a message can quote a path
            LOG.warning("the check run %s could not be stopped (%s)", run_id, type(error).__name__)
        remove_workspace(workspaces, run_id)
    return _report(runtime, answers, page_text, broken)


def _report(
    runtime: str | None,
    answers: dict[str, str] | None,
    page_text: str | None,
    broken: tuple[int, str] | None,
) -> list[Check]:
    early = broken[1] if broken is not None and broken[0] <= 2 else None
    checks: list[Check] = []
    if early is not None:
        checks.append(Check(GVISOR, False, early))
    elif runtime != "runsc":
        checks.append(
            Check(GVISOR, False, f"the containers started under {runtime or 'no'} runtime")
        )
    else:
        checks.append(Check(GVISOR, True, "the test containers run under runsc"))
    for name, key, wanted, good in _NETWORK:
        if answers is None:
            checks.append(Check(name, False, early or "the probe gave no answer"))
        elif answers[key] == wanted:
            checks.append(Check(name, True, good))
        else:
            checks.append(Check(name, False, _WRONG[key]))
    if early is not None:
        checks.append(Check(BROWSERS, False, early))
    elif broken is not None:
        checks.append(Check(BROWSERS, False, broken[1]))
    elif page_text is not None and _same(page_text, answers):
        checks.append(Check(BROWSERS, True, "a browser opened the probe's page"))
    else:
        checks.append(Check(BROWSERS, False, "the page did not hold the probe's answers"))
    return checks


def _same(text: str, answers: dict[str, str] | None) -> bool:
    try:
        return parse_answers(text) == answers
    except ValueError:
        return False
