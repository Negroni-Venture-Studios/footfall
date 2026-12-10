"""Bearer authorisation: an App with auth answers only callers its host accepts."""

import dataclasses
import logging
import unittest
from collections.abc import Hashable
from typing import Any

import stdmcp
from stdmcp import App, BearerAuth, Reply, Tool, answer

METADATA = "https://f.test/.well-known/oauth-protected-resource/mcp"
CHALLENGE = f'Bearer resource_metadata="{METADATA}"'
REFUSED = CHALLENGE + ', error="invalid_token"'
CALLER = ("person", 583231)
SCHEMA = {"type": "object", "properties": {"station": {"type": "string"}}}


class Host:
    """The host's side: accepts only tok-42 and remembers every token it is asked about."""

    def __init__(self, fail: bool = False) -> None:
        self.asked: list[str] = []
        self.calls: list[tuple[Hashable, dict[str, Any]]] = []
        self.fail = fail

    def authorise(self, token: str) -> Hashable | None:
        self.asked.append(token)
        if self.fail:
            raise RuntimeError("the database is locked")
        return CALLER if token == "tok-42" else None

    def record(self, caller: Hashable, **arguments: Any) -> dict[str, object]:
        self.calls.append((caller, arguments))
        return {"ok": True}

    def crash(self, caller: Hashable, **arguments: Any) -> dict[str, object]:
        raise RuntimeError("the queue is full")

    def app(self) -> App:
        return App(
            name="example",
            version="1.0.0",
            title="Example",
            description="A server for tests.",
            instructions="Ask about runs.",
            url="https://f.test/mcp",
            tools=(
                Tool("record", "Record", "Records its call.", SCHEMA, self.record),
                Tool("crash", "Crash", "Fails.", SCHEMA, self.crash),
            ),
            auth=BearerAuth(METADATA, self.authorise),
        )


def message(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}


def call(tool: str, **arguments: Any) -> dict[str, Any]:
    return message("tools/call", {"name": tool, "arguments": arguments})


VERSION = {"MCP-Protocol-Version": "2025-11-25"}


class BearerTests(unittest.TestCase):
    # RFC 9728, section 5.1: the challenge says where the resource's metadata is.
    def test_a_request_without_a_token_gets_401_naming_the_resource_metadata(self) -> None:
        host = Host()
        reply = answer(host.app(), VERSION, message("tools/list"))
        self.assertEqual(reply, Reply(401, None, {"WWW-Authenticate": CHALLENGE}))
        self.assertEqual(host.asked, [])

    # RFC 6750, section 3.1.
    def test_a_refused_token_gets_401_with_invalid_token(self) -> None:
        host = Host()
        headers = {**VERSION, "Authorization": "Bearer tok-41"}
        reply = answer(host.app(), headers, message("tools/list"))
        self.assertEqual(reply, Reply(401, None, {"WWW-Authenticate": REFUSED}))
        self.assertEqual(host.asked, ["tok-41"])

    def test_every_message_needs_a_caller(self) -> None:
        notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        for sent in (
            message("initialize"),
            message("server/discover"),
            message("tools/list"),
            message("ping"),
            notification,
        ):
            with self.subTest(method=sent["method"]):
                self.assertEqual(answer(Host().app(), {}, sent).status, 401)

    def test_a_cookie_is_never_a_credential(self) -> None:
        headers = {**VERSION, "Cookie": "__Host-footfall-session=abc"}
        reply = answer(Host().app(), headers, message("tools/list"))
        self.assertEqual(reply, Reply(401, None, {"WWW-Authenticate": CHALLENGE}))

    def test_another_scheme_counts_as_no_token(self) -> None:
        host = Host()
        headers = {**VERSION, "Authorization": "Basic dXNlcjpwYXNz"}
        reply = answer(host.app(), headers, message("tools/list"))
        self.assertEqual(reply, Reply(401, None, {"WWW-Authenticate": CHALLENGE}))
        self.assertEqual(host.asked, [])

    def test_a_token_outside_the_bearer_syntax_is_refused_unasked(self) -> None:
        for value in ("Bearer a b", "Bearer tök", "Bearer"):
            with self.subTest(value=value):
                host = Host()
                headers = {**VERSION, "Authorization": value}
                reply = answer(host.app(), headers, message("tools/list"))
                self.assertEqual(reply, Reply(401, None, {"WWW-Authenticate": REFUSED}))
                self.assertEqual(host.asked, [])

    # RFC 9110, section 11.1: the scheme's name is matched without regard to case.
    def test_the_scheme_is_matched_without_case(self) -> None:
        for value in ("bearer tok-42", "BEARER tok-42"):
            with self.subTest(value=value):
                headers = {**VERSION, "authorization": value}
                self.assertEqual(answer(Host().app(), headers, message("tools/list")).status, 200)

    def test_the_handler_gets_the_caller_first(self) -> None:
        host = Host()
        headers = {**VERSION, "Authorization": "Bearer tok-42"}
        reply = answer(host.app(), headers, call("record", station="taf"))
        self.assertEqual(reply.status, 200)
        self.assertEqual(reply.headers, {})
        self.assertEqual(host.calls, [(CALLER, {"station": "taf"})])

    def test_a_failure_in_authorise_reaches_the_host(self) -> None:
        """A 401 would send the client to sign in again when the fault is the server's."""
        host = Host(fail=True)
        headers = {**VERSION, "Authorization": "Bearer tok-42"}
        with self.assertRaisesRegex(RuntimeError, "the database is locked"):
            answer(host.app(), headers, message("tools/list"))

    def test_dispatch_refuses_an_app_with_authorisation(self) -> None:
        with self.assertRaises(ValueError):
            stdmcp.dispatch(Host().app(), {"Authorization": "Bearer tok-42"}, message("ping"))

    def test_the_resource_metadata_address_is_checked(self) -> None:
        for address in ('https://f.test/"x', "ftp://f.test/m", "http://localhost.f.test/m"):
            with self.subTest(address=address), self.assertRaises(ValueError):
                BearerAuth(address, Host().authorise)
        for address in (METADATA, "http://localhost:8000/m", "http://127.0.0.1/m"):
            BearerAuth(address, Host().authorise)

    def test_a_token_is_never_logged(self) -> None:
        headers = {**VERSION, "Authorization": "Bearer tok-42"}
        with self.assertLogs("stdmcp", "ERROR") as logs:
            reply = answer(Host().app(), headers, call("crash"))
        self.assertEqual(reply.status, 200)
        formatter = logging.Formatter()
        written = "\n".join(formatter.format(record) for record in logs.records)
        self.assertIn("the queue is full", written)
        self.assertNotIn("tok-42", written)

    def test_an_app_without_auth_calls_handlers_with_arguments_alone(self) -> None:
        calls: list[dict[str, Any]] = []

        def record(**arguments: Any) -> dict[str, object]:
            calls.append(arguments)
            return {"ok": True}

        app = dataclasses.replace(
            Host().app(), auth=None, tools=(Tool("record", "Record", "R.", SCHEMA, record),)
        )
        reply = answer(app, VERSION, call("record", station="taf"))
        self.assertEqual(reply.status, 200)
        self.assertEqual(calls, [{"station": "taf"}])


if __name__ == "__main__":
    unittest.main()
