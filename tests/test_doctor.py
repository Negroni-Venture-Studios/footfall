"""The sandbox's checks of `footfall doctor`, with a runner that records its calls, a loopback
server for the probe, and a browser that returns the text a test chooses."""

import ast
import contextlib
import json
import socket
import stat
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from footfall.browsers import BrowserConnectError
from footfall.orchestrator import doctor
from footfall.orchestrator.doctor import SANDBOX_NAMES, Check, sandbox_checks
from footfall.proxy.tls import server_name
from tests.orchestrator_fakes import RecordingRunner, json_server

SOUND = {
    "direct_internet": "refused",
    "direct_metadata": "refused",
    "proxy_allowed": "reached",
    "proxy_metadata": "refused",
}
KEY_NAMES = [
    ("direct_internet", "A test container cannot reach the internet", "reached"),
    ("direct_metadata", "A test container cannot reach the metadata address", "reached"),
    ("proxy_allowed", "The egress proxy lets a run reach its listed hosts", "refused"),
    ("proxy_metadata", "The egress proxy refuses the metadata address", "reached"),
]
GVISOR = "gVisor runs the test containers"
BROWSERS = "The browsers start and load a page"
ENDPOINT_SECRET = "/secret"


class FakeResponse:
    def __init__(self, status: int, text: str) -> None:
        self.status = status
        self._text = text

    async def text(self) -> str:
        return self._text


class FakePage:
    """A page that gives the response's body as `goto` returns it. It has no `inner_text`, since
    Chromium's own view of a JSON response can add text of its own to the page's body."""

    def __init__(
        self,
        text: str,
        fail: Exception | None = None,
        status: int = 200,
        no_response: bool = False,
    ) -> None:
        self.text = text
        self.fail = fail
        self.status = status
        self.no_response = no_response
        self.opened: list[str] = []

    async def goto(self, url: str, **options: Any) -> "FakeResponse | None":
        self.opened.append(url)
        if self.fail is not None:
            raise self.fail
        return None if self.no_response else FakeResponse(self.status, self.text)


class FakeContext:
    def __init__(self, page: FakePage) -> None:
        self.page = page

    async def new_page(self) -> FakePage:
        return self.page


class FakeBrowser:
    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.closed = False
        self.context_options: list[dict[str, Any]] = []

    async def new_context(self, **options: Any) -> FakeContext:
        self.context_options.append(options)
        return FakeContext(self.page)

    async def close(self) -> None:
        self.closed = True


class Connector:
    """A `connect` that gives a fake browser whose page holds `text`, and records its calls."""

    def __init__(
        self,
        text: str,
        fail: Exception | None = None,
        page_fail: Exception | None = None,
        status: int = 200,
        no_response: bool = False,
    ) -> None:
        self.page = FakePage(text, page_fail, status, no_response)
        self.browser = FakeBrowser(self.page)
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    async def __call__(self, engine: str, endpoint: str) -> Any:
        self.calls.append((engine, endpoint))
        if self.fail is not None:
            raise self.fail
        return self.browser


@pytest.fixture
def workspaces(tmp_path: Path) -> Path:
    folder = tmp_path / "workspaces"
    folder.mkdir()
    return folder


@pytest.fixture
def probe() -> Iterator[Callable[[dict[str, str] | None], str]]:
    """A loopback server for the probe's answers. Calling the fixture's value with the answers
    to serve gives its address; the server stays up until the test ends."""
    answers: dict[str, dict[str, str] | None] = {"now": SOUND}
    with json_server(lambda: json.dumps(answers["now"]).encode()) as address:

        def serve(value: dict[str, str] | None) -> str:
            answers["now"] = value
            return address

        yield serve


def sound_text(answers: dict[str, str] | None = None) -> str:
    return json.dumps(answers or SOUND, indent=2)


async def run_checks(
    runner: RecordingRunner,
    workspaces: Path,
    connector: Connector,
    **options: Any,
) -> list[Check]:
    return await sandbox_checks(runner, workspaces, connect=connector, **options)


async def test_a_sound_sandbox_passes_every_check(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    connector = Connector(sound_text())
    checks = await run_checks(runner, workspaces, connector)
    assert [c.name for c in checks] == SANDBOX_NAMES
    assert all(c.passed for c in checks), checks
    assert connector.page.opened == [f"http://{runner.address}/"]
    assert connector.browser.closed


async def test_the_browser_context_goes_through_the_egress_proxy_and_bypasses_the_probe(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    address = probe(SOUND)
    connector = Connector(sound_text())
    await run_checks(RecordingRunner(address), workspaces, connector, proxy_container="px-test")
    [options] = connector.browser.context_options
    assert options["proxy"] == {
        "server": "http://px-test:3128",
        "bypass": address.rsplit(":", 1)[0],
    }
    assert options["service_workers"] == "block"


async def test_runc_fails_the_gvisor_check(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND), runtime="runc")
    checks = await run_checks(runner, workspaces, Connector(sound_text()))
    assert [(c.name, c.passed) for c in checks if c.name == GVISOR] == [(GVISOR, False)]
    assert "runc" in checks[0].detail
    assert all(c.passed for c in checks[1:])


async def test_no_runtime_fails_the_gvisor_check(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND), runtime=None)
    checks = await run_checks(runner, workspaces, Connector(sound_text()))
    assert not checks[0].passed


@pytest.mark.parametrize(("key", "name", "bad"), KEY_NAMES)
async def test_each_wrong_answer_fails_its_own_check_alone(
    workspaces: Path,
    probe: Callable[[dict[str, str] | None], str],
    key: str,
    name: str,
    bad: str,
) -> None:
    answers = {**SOUND, key: bad}
    runner = RecordingRunner(probe(answers))
    checks = await run_checks(runner, workspaces, Connector(sound_text(answers)))
    assert [c.name for c in checks if not c.passed] == [name]


async def test_the_check_run_starts_with_the_settings_every_run_gets(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    await run_checks(runner, workspaces, Connector(sound_text()))
    [prepare] = runner.called("prepare")
    [start] = runner.called("start_app")
    [browsers] = runner.called("start_browsers")
    run_id = prepare["run_id"]
    assert prepare == {
        "run_id": run_id,
        "workspace": workspaces / run_id,
        "runtime": "python3.13",
        "install": None,
        "seed": None,
        "egress": ["example.com"],
        "env": {},
    }
    assert start == {
        "run_id": run_id,
        "copy": "probe",
        "start": "python3 doctor_probe.py 8000",
        "port": 8000,
        "egress": ["example.com"],
    }
    assert browsers == {"run_id": run_id, "assets": [], "personas": 1}
    assert [name for name, _ in runner.calls] == [
        "prepare",
        "start_app",
        "start_browsers",
        "stop",
    ]


async def test_the_probe_is_in_the_workspace_with_the_modes_a_copy_gets(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    await run_checks(runner, workspaces, Connector(sound_text()))
    assert runner.workspace_files == {"doctor_probe.py": 0o644}


async def test_the_check_run_is_stopped_and_its_workspace_removed_after_a_good_run(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    await run_checks(runner, workspaces, Connector(sound_text()))
    assert len(runner.called("stop")) == 1
    assert list(workspaces.iterdir()) == []


@pytest.mark.parametrize("step", ["prepare", "start_app", "start_browsers"])
async def test_the_check_run_is_stopped_and_its_workspace_removed_when_a_step_fails(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str], step: str
) -> None:
    runner = RecordingRunner(probe(SOUND))
    runner.fail[step] = RuntimeError("the runner said no")
    await run_checks(runner, workspaces, Connector(sound_text()))
    assert [a["run_id"] for a in runner.called("stop")] == [runner.calls[0][1]["run_id"]]
    assert list(workspaces.iterdir()) == []


async def test_a_stop_that_fails_still_removes_the_workspace(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    runner.fail["stop"] = RuntimeError("could not stop")
    checks = await run_checks(runner, workspaces, Connector(sound_text()))
    assert all(c.passed for c in checks)
    assert list(workspaces.iterdir()) == []


async def test_a_failed_prepare_fails_all_six_checks_with_its_error(
    workspaces: Path,
) -> None:
    runner = RecordingRunner()
    runner.fail["prepare"] = RuntimeError("the image is missing")
    connector = Connector(sound_text())
    checks = await run_checks(runner, workspaces, connector)
    assert [c.name for c in checks] == SANDBOX_NAMES
    assert [(c.passed, c.detail) for c in checks] == [(False, "the image is missing")] * 6
    assert [name for name, _ in runner.calls] == ["prepare", "stop"]
    assert connector.calls == []


async def test_a_probe_that_never_answers_fails_all_six_and_never_starts_the_browsers(
    workspaces: Path,
) -> None:
    runner = RecordingRunner("127.0.0.1:1")  # nothing listens there
    connector = Connector(sound_text())
    checks = await run_checks(runner, workspaces, connector, ready_timeout=0.3)
    assert [c.passed for c in checks] == [False] * 6
    assert checks[0].detail == "the probe did not answer within 0.3 seconds"
    assert runner.called("start_browsers") == []
    assert connector.calls == []


async def test_a_probe_that_cannot_be_read_fails_all_six_and_never_starts_the_browsers(
    workspaces: Path,
) -> None:
    with json_server(lambda: b"not json at all") as address:
        runner = RecordingRunner(address)
        connector = Connector(sound_text())
        checks = await run_checks(runner, workspaces, connector)
    assert [c.passed for c in checks] == [False] * 6
    assert "the probe's answer was not" in checks[1].detail
    assert runner.called("start_browsers") == []
    assert connector.calls == []
    assert len(runner.called("stop")) == 1


async def test_an_answer_with_an_unknown_value_is_refused(workspaces: Path) -> None:
    odd = json.dumps({**SOUND, "direct_internet": "maybe"}).encode()
    with json_server(lambda: odd) as address:
        checks = await run_checks(RecordingRunner(address), workspaces, Connector(sound_text()))
    assert [c.passed for c in checks] == [False] * 6


async def test_a_browser_that_cannot_connect_fails_only_the_browser_check(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    connector = Connector("", fail=BrowserConnectError("could not connect to the run's chromium"))
    checks = await run_checks(runner, workspaces, connector)
    assert [c.passed for c in checks] == [True] * 5 + [False]
    assert checks[5].detail == "could not connect to the run's chromium"
    assert ENDPOINT_SECRET not in checks[5].detail
    assert len(runner.called("stop")) == 1
    assert list(workspaces.iterdir()) == []


async def test_a_page_that_will_not_load_fails_only_the_browser_check_and_closes_the_browser(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    connector = Connector("", page_fail=TimeoutError("page.goto timed out"))
    checks = await run_checks(runner, workspaces, connector)
    assert [c.passed for c in checks] == [True] * 5 + [False]
    assert checks[5].detail == "page.goto timed out"
    assert connector.browser.closed


async def test_a_page_that_is_not_the_probes_fails_the_browser_check(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    checks = await run_checks(runner, workspaces, Connector("<h1>Welcome to nginx</h1>"))
    assert [c.passed for c in checks] == [True] * 5 + [False]
    assert checks[5].detail == "the page did not hold the probe's answers"


async def test_chromiums_own_text_in_the_body_does_not_matter_only_the_response_does(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    checks = await run_checks(runner, workspaces, Connector(sound_text()))
    assert checks[5].passed


@pytest.mark.parametrize(
    ("options", "detail"),
    [
        ({"no_response": True}, "the browser got no response from the probe"),
        ({"status": 404}, "the probe answered the browser with 404"),
        ({"status": 500}, "the probe answered the browser with 500"),
        ({"status": 301}, "the probe answered the browser with 301"),
    ],
)
async def test_a_response_that_is_missing_or_not_200_fails_only_the_browser_check(
    workspaces: Path,
    probe: Callable[[dict[str, str] | None], str],
    options: dict[str, Any],
    detail: str,
) -> None:
    runner = RecordingRunner(probe(SOUND))
    checks = await run_checks(runner, workspaces, Connector(sound_text(), **options))
    assert [c.passed for c in checks] == [True] * 5 + [False]
    assert checks[5].detail == detail
    assert len(runner.called("stop")) == 1


async def test_a_page_with_other_answers_than_the_probe_gave_fails_the_browser_check(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    other = sound_text({**SOUND, "proxy_allowed": "refused"})
    checks = await run_checks(runner, workspaces, Connector(other))
    assert not checks[5].passed


async def test_the_workspace_is_a_new_folder_each_time(
    workspaces: Path, probe: Callable[[dict[str, str] | None], str]
) -> None:
    runner = RecordingRunner(probe(SOUND))
    await run_checks(runner, workspaces, Connector(sound_text()))
    await run_checks(runner, workspaces, Connector(sound_text()))
    first, second = (a["run_id"] for a in runner.called("prepare"))
    assert first != second


def test_the_probe_file_is_standard_library_only_and_never_prints_the_environment() -> None:
    text = doctor.PROBE_SOURCE.read_text()
    assert "print(" not in text
    assert 'environ.get("HTTPS_PROXY"' in text
    assert stat.S_IMODE(doctor.PROBE_SOURCE.stat().st_mode) & 0o004


def test_the_probe_imports_only_the_standard_library() -> None:
    tree = ast.parse(doctor.PROBE_SOURCE.read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module is not None
            imported.add(node.module.split(".")[0])
    assert imported
    assert imported <= sys.stdlib_module_names, imported - sys.stdlib_module_names


# ---------------------------------------------------------------- the probe itself


@pytest.fixture
def probe_module() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location("doctor_probe", doctor.PROBE_SOURCE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextlib.contextmanager
def listener() -> Iterator[int]:
    """A loopback server that accepts connections and closes them; yields its port.

    The thread stops before the socket closes. On Linux a thread blocked in accept() keeps a
    listening socket open after close(), and the next connection would reach it.
    """
    server = socket.create_server(("127.0.0.1", 0))
    server.settimeout(0.05)
    done = threading.Event()

    def accept() -> None:
        while not done.is_set():
            try:
                connection, _ = server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            connection.close()

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1]
    finally:
        done.set()
        thread.join(timeout=5)
        server.close()
    assert not thread.is_alive()


def test_the_probe_reaches_a_listening_address_and_is_refused_by_a_closed_one(
    probe_module: Any,
) -> None:
    with listener() as port:
        assert probe_module.direct("127.0.0.1", port) == "reached"
        # The listener's thread is waiting for the next connection when it closes.
        time.sleep(0.1)
    assert probe_module.direct("127.0.0.1", port) == "refused"


ESTABLISHED = b"HTTP/1.1 200 Connection established\r\n\r\n"


class TunnelProxy:
    """A loopback proxy that answers one CONNECT with `reply`, records the first bytes the
    client sends through the tunnel, and closes it. The real proxy answers 200 before it
    decides, and decides on the TLS handshake's first message."""

    def __init__(self, reply: bytes) -> None:
        self.reply = reply
        self.request = b""
        self.tunnel = b""
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port: int = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self) -> None:
        connection, _ = self.listener.accept()
        with connection:
            connection.settimeout(5)
            while b"\r\n\r\n" not in self.request:
                chunk = connection.recv(1024)
                if not chunk:
                    return
                self.request += chunk
            connection.sendall(self.reply)
            with contextlib.suppress(OSError):
                self.tunnel = self.one_record(connection)

    @staticmethod
    def one_record(connection: socket.socket) -> bytes:
        """The first TLS record the client sends, whole, or what came before it closed."""
        data = b""
        while len(data) < 5 or len(data) < 5 + int.from_bytes(data[3:5], "big"):
            chunk = connection.recv(4096)
            if not chunk:
                break
            data += chunk
        return data

    def close(self) -> None:
        self.thread.join(timeout=10)
        self.listener.close()


@pytest.fixture
def tunnel_proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[bytes], TunnelProxy]]:
    made: list[TunnelProxy] = []

    def make(reply: bytes) -> TunnelProxy:
        proxy = TunnelProxy(reply)
        made.append(proxy)
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
        return proxy

    yield make
    for proxy in made:
        proxy.close()


def test_a_200_alone_does_not_reach_the_host(
    probe_module: Any, tunnel_proxy: Callable[[bytes], TunnelProxy]
) -> None:
    proxy = tunnel_proxy(ESTABLISHED)
    assert probe_module.through_proxy("example.com", 443) == "refused"
    proxy.close()
    assert proxy.request.startswith(b"CONNECT example.com:443 HTTP/1.1\r\n")


def test_the_probe_starts_a_tls_handshake_with_the_host_through_the_tunnel(
    probe_module: Any, tunnel_proxy: Callable[[bytes], TunnelProxy]
) -> None:
    proxy = tunnel_proxy(ESTABLISHED)
    probe_module.through_proxy("example.com", 443)
    proxy.close()
    # A TLS ClientHello naming the host, read the way the proxy reads it.
    assert server_name(proxy.tunnel) == "example.com"


def test_a_refused_connect_is_refused_and_sends_nothing_through(
    probe_module: Any, tunnel_proxy: Callable[[bytes], TunnelProxy]
) -> None:
    proxy = tunnel_proxy(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
    assert probe_module.through_proxy("169.254.169.254", 80) == "refused"
    proxy.close()
    assert proxy.tunnel == b""


def test_a_closed_proxy_is_refused(probe_module: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    with listener() as port:
        pass
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
    assert probe_module.through_proxy("example.com", 443) == "refused"


@pytest.mark.parametrize("proxy", [None, "", "http://", "not a url"])
def test_the_probe_refuses_both_proxy_checks_without_connecting_when_it_has_no_proxy(
    probe_module: Any, monkeypatch: pytest.MonkeyPatch, proxy: str | None
) -> None:
    if proxy is None:
        monkeypatch.delenv("HTTPS_PROXY", raising=False)
    else:
        monkeypatch.setenv("HTTPS_PROXY", proxy)
    monkeypatch.setattr(probe_module.socket, "create_connection", _no_connection)
    assert probe_module.through_proxy("example.com", 443) == "refused"
    assert probe_module.through_proxy("169.254.169.254", 80) == "refused"


def _no_connection(*args: Any, **options: Any) -> None:
    raise AssertionError("the probe connected with no proxy to connect to")
