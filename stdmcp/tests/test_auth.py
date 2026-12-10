"""Bearer authorisation: an App with auth answers only callers its host accepts."""

import dataclasses
import logging
import unittest
from collections.abc import Hashable
from typing import Any

import stdmcp
from stdmcp import App, BearerAuth, Hints, Limiter, Reply, Tool, answer

METADATA = "https://f.test/.well-known/oauth-protected-resource/mcp"
CHALLENGE = f'Bearer resource_metadata="{METADATA}"'
REFUSED = CHALLENGE + ', error="invalid_token"'
CALLER = ("person", 583231)
ACCEPTED: dict[str, Hashable] = {
    "tok-42": CALLER,
    "tok-43": ("person", 2),
    "tok-44": ("person", 3),
    "tok-45": ("person", 4),
    # A caller whose value is an address, which must not share the address's bucket.
    "tok-ip": "192.0.2.1",
}
HERE = "192.0.2.9"
LIMITED: dict[str, object] = {
    "jsonrpc": "2.0",
    "id": None,
    "error": {"code": -32000, "message": "Rate limited"},
}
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
        return ACCEPTED.get(token)

    def record(self, caller: Hashable, **arguments: Any) -> dict[str, object]:
        self.calls.append((caller, arguments))
        return {"ok": True}

    def crash(self, caller: Hashable, **arguments: Any) -> dict[str, object]:
        raise RuntimeError("the queue is full")

    def app(self, limiter: Limiter | None = None) -> App:
        return App(
            name="example",
            version="1.0.0",
            title="Example",
            description="A server for tests.",
            instructions="Ask about runs.",
            url="https://f.test/mcp",
            tools=(
                Tool("record", "Record", "Records its call.", SCHEMA, self.record, Hints()),
                Tool("crash", "Crash", "Fails.", SCHEMA, self.crash, Hints()),
            ),
            auth=BearerAuth(METADATA, self.authorise),
            limiter=limiter,
        )


def message(method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}


def call(tool: str, **arguments: Any) -> dict[str, Any]:
    return message("tools/call", {"name": tool, "arguments": arguments})


VERSION = {"MCP-Protocol-Version": "2025-11-25"}


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def bearer(token: str) -> dict[str, str]:
    return {**VERSION, "Authorization": f"Bearer {token}"}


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
            Host().app(),
            auth=None,
            tools=(Tool("record", "Record", "R.", SCHEMA, record, Hints()),),
        )
        reply = answer(app, VERSION, call("record", station="taf"))
        self.assertEqual(reply.status, 200)
        self.assertEqual(calls, [{"station": "taf"}])


class LimitTests(unittest.TestCase):
    def test_each_caller_has_a_bucket_of_its_own(self) -> None:
        app = Host().app(Limiter((60, 2), (1000, 1000), clock=Clock()))
        statuses = [
            answer(app, bearer("tok-42"), message("ping"), address=HERE).status for _ in range(2)
        ]
        self.assertEqual(statuses, [200, 200])
        limited = answer(app, bearer("tok-42"), message("ping"), address=HERE)
        self.assertEqual(limited, Reply(429, LIMITED, {"Retry-After": "1"}))
        self.assertEqual(answer(app, bearer("tok-43"), message("ping"), address=HERE).status, 200)

    def test_all_callers_share_the_overall_limit(self) -> None:
        app = Host().app(Limiter((60, 5), (60, 3), clock=Clock()))
        statuses = [
            answer(app, bearer(token), message("ping"), address=HERE).status
            for token in ("tok-42", "tok-43", "tok-44", "tok-45")
        ]
        self.assertEqual(statuses, [200, 200, 200, 429])

    def test_refused_tokens_are_counted_by_address_and_not_overall(self) -> None:
        """A flood of bad tokens cannot use up what real callers share."""
        app = Host().app(Limiter((60, 2), (60, 3), clock=Clock()))
        statuses = [
            answer(app, bearer("tok-41"), message("ping"), address="192.0.2.1").status
            for _ in range(10)
        ]
        self.assertEqual(statuses, [401, 401] + [429] * 8)
        reply = answer(app, bearer("tok-42"), message("ping"), address="192.0.2.1")
        self.assertEqual(reply.status, 200)

    def test_a_caller_and_an_address_never_share_a_bucket(self) -> None:
        app = Host().app(Limiter((60, 1), (1000, 1000), clock=Clock()))
        self.assertEqual(answer(app, bearer("tok-ip"), message("ping"), address=HERE).status, 200)
        self.assertEqual(answer(app, {}, message("ping"), address="192.0.2.1").status, 401)
        self.assertEqual(answer(app, bearer("tok-ip"), message("ping"), address=HERE).status, 429)
        self.assertEqual(answer(app, {}, message("ping"), address="192.0.2.1").status, 429)

    def test_retry_after_is_whole_seconds_and_at_least_one(self) -> None:
        clock = Clock()
        app = Host().app(Limiter((60, 1), (1000, 1000), clock=clock))
        answer(app, bearer("tok-42"), message("ping"), address=HERE)
        clock.now += 0.8  # 0.2 seconds left
        self.assertEqual(
            answer(app, bearer("tok-42"), message("ping"), address=HERE).headers,
            {"Retry-After": "1"},
        )
        slow = Host().app(Limiter((24, 1), (1000, 1000), clock=Clock()))
        answer(slow, bearer("tok-42"), message("ping"), address=HERE)
        # 24 a minute is one every 2.5 seconds.
        self.assertEqual(
            answer(slow, bearer("tok-42"), message("ping"), address=HERE).headers,
            {"Retry-After": "3"},
        )

    def test_the_limit_comes_before_the_message_is_read(self) -> None:
        app = Host().app(Limiter((60, 1), (1000, 1000), clock=Clock()))
        answer(app, bearer("tok-42"), message("ping"), address=HERE)
        self.assertEqual(answer(app, bearer("tok-42"), "not a message", address=HERE).status, 429)

    def test_without_auth_the_limit_is_by_address_and_overall(self) -> None:
        app = dataclasses.replace(Host().app(Limiter((60, 1), (60, 2), clock=Clock())), auth=None)
        self.assertEqual(answer(app, VERSION, message("ping"), address="192.0.2.1").status, 200)
        self.assertEqual(answer(app, VERSION, message("ping"), address="192.0.2.1").status, 429)
        self.assertEqual(answer(app, VERSION, message("ping"), address="192.0.2.2").status, 200)
        self.assertEqual(answer(app, VERSION, message("ping"), address="192.0.2.3").status, 429)

    def test_a_limited_app_needs_the_clients_address(self) -> None:
        """Without it every request with no caller would share one bucket."""
        app = Host().app(Limiter((60, 1), (1000, 1000), clock=Clock()))
        with self.assertRaises(ValueError):
            answer(app, bearer("tok-42"), message("ping"))

    def test_one_429_cannot_change_the_next(self) -> None:
        app = Host().app(Limiter((60, 1), (1000, 1000), clock=Clock()))
        answer(app, bearer("tok-42"), message("ping"), address=HERE)
        first = answer(app, bearer("tok-42"), message("ping"), address=HERE)
        assert first.body is not None
        error: Any = first.body["error"]
        error["message"] = "changed by a host"
        second = answer(app, bearer("tok-42"), message("ping"), address=HERE)
        self.assertEqual(second.body, LIMITED)

    def test_dispatch_refuses_an_app_with_a_limiter(self) -> None:
        app = dataclasses.replace(Host().app(Limiter((60, 1), (60, 1))), auth=None)
        with self.assertRaises(ValueError):
            stdmcp.dispatch(app, VERSION, message("ping"))


if __name__ == "__main__":
    unittest.main()
