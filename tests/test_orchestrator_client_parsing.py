"""The client reads the orchestrator's replies with functions that need no socket, so that a
saved reply reads exactly as a live one does."""

from dataclasses import replace
from typing import Any

import pytest

from footfall.orchestrator.client import (
    AuditEntry,
    AuditPage,
    Awaiting,
    ClientApproved,
    ClientDocument,
    FindingView,
    GroupView,
    HostsView,
    KeyView,
    OrchestratorError,
    PersonAccess,
    PersonaLine,
    PersonSpend,
    RunListing,
    RunPage,
    RunSummary,
    SettingsView,
    SettingValue,
    Started,
    TokenHolder,
    TokenRow,
    TokensView,
    parse_audit_page,
    parse_client_approved,
    parse_client_document,
    parse_oauth_person,
    parse_person_access,
    parse_run_page,
    parse_runs,
    parse_settings,
    parse_started,
    parse_token_holder,
    parse_tokens,
)

RUN = "r_" + "q" * 26

LISTING_REPLY: list[dict[str, Any]] = [
    {
        "id": RUN,
        "state": "finished",
        "mode": "full",
        "app_name": "Little Lists",
        "repository": "mona/little-lists",
        "ref": "trunk",
        "commit": "0123abc",
        "started_by_login": "mona",
        "created_at": "2026-12-03T08:01:02+00:00",
        "finished_at": None,
        "findings": 17,
        "testers": 5,
        "token_name": "ci-checks",
    }
]
LISTING = [
    RunListing(
        RUN,
        "finished",
        "full",
        "Little Lists",
        "mona/little-lists",
        "trunk",
        "0123abc",
        "mona",
        "2026-12-03T08:01:02+00:00",
        None,
        17,
        5,
        "ci-checks",
    )
]

FINDING_REPLY: dict[str, Any] = {
    "tester": "skims",
    "source": "tester",
    "title": "The list forgets its name",
    "severity": "major",
    "page": "/lists/7",
    "steps": ["Open a list", "Rename it"],
    "expected": "The new name stays",
    "actual": "The old name comes back",
    "screenshots": ["skims/step-3.jpg"],
}
FINDING = FindingView(
    "skims",
    "tester",
    "The list forgets its name",
    "major",
    "/lists/7",
    ["Open a list", "Rename it"],
    "The new name stays",
    "The old name comes back",
    ["skims/step-3.jpg"],
)

RUN_PAGE_REPLY: dict[str, Any] = {
    "run": {
        "id": RUN,
        "state": "finished",
        "reason": "",
        "mode": "full",
        "app_name": "Little Lists",
        "repository": "mona/little-lists",
        "ref": "trunk",
        "commit": "0123abc",
        "started_by_login": "mona",
        "created_at": "2026-12-03T08:01:02+00:00",
        "started_at": "2026-12-03T08:01:09+00:00",
        "finished_at": "2026-12-03T08:04:44+00:00",
        "place": None,
        "cost_usd": 0.37,
        "merge_status": "merged",
        "may_stop": False,
        "stopping": False,
        "max_actions": 23,
        "token_name": "ci-checks",
    },
    "testers": [
        {
            "persona": "skims",
            "description": "Reads quickly",
            "status": "finished",
            "step": 9,
            "findings": 2,
        }
    ],
    "done": 1,
    "groups": [
        {
            "title": "Renaming a list",
            "kind": "bug",
            "severity": "major",
            "pages": ["/lists/7"],
            "findings": [FINDING_REPLY],
        }
    ],
    "ungrouped": [FINDING_REPLY],
    "note": "These are the testers' observations.",
    "hosts": {"reached": ["cdn.example.org"], "refused": ["ads.example.net"], "more_refused": 3},
}
RUN_PAGE = RunPage(
    run=RunSummary(
        id=RUN,
        state="finished",
        reason="",
        mode="full",
        app_name="Little Lists",
        repository="mona/little-lists",
        ref="trunk",
        commit="0123abc",
        started_by_login="mona",
        created_at="2026-12-03T08:01:02+00:00",
        started_at="2026-12-03T08:01:09+00:00",
        finished_at="2026-12-03T08:04:44+00:00",
        place=None,
        cost_usd=0.37,
        merge_status="merged",
        may_stop=False,
        stopping=False,
        max_actions=23,
        token_name="ci-checks",
    ),
    testers=[PersonaLine("skims", "Reads quickly", "finished", 9, 2)],
    done=1,
    groups=[GroupView("Renaming a list", "bug", "major", ["/lists/7"], [FINDING])],
    ungrouped=[FINDING],
    note="These are the testers' observations.",
    hosts=HostsView(["cdn.example.org"], ["ads.example.net"], 3),
)

SETTINGS_REPLY: dict[str, Any] = {
    "values": {"queued_runs": {"value": "9", "set": "9", "source": "settings"}},
    "key": {"last4": "pqrs", "source": "environment"},
    "people": [
        {
            "id": 61,
            "login": "mona",
            "ceiling_usd": "40.00",
            "ceiling_set": "40.00",
            "today_usd": "0.37",
            "month_usd": "3.10",
        }
    ],
    "personas": ["skims", "low-vision"],
    "organisation": True,
}
SETTINGS = SettingsView(
    values={"queued_runs": SettingValue("9", "9", "settings")},
    key=KeyView("pqrs", "environment"),
    people=[PersonSpend(61, "mona", "40.00", "40.00", "0.37", "3.10")],
    personas=["skims", "low-vision"],
    organisation=True,
)

AUDIT_REPLY: dict[str, Any] = {
    "entries": [
        {
            "id": 88,
            "at": "2026-12-03T08:00:00+00:00",
            "action": "key_changed",
            "login": "mona",
            "detail": "",
        }
    ],
    "more": True,
}
AUDIT = AuditPage([AuditEntry(88, "2026-12-03T08:00:00+00:00", "key_changed", "mona", "")], True)


def test_a_list_of_runs_parses_without_a_socket() -> None:
    assert parse_runs(LISTING_REPLY) == LISTING


def test_a_garbled_list_of_runs_is_refused() -> None:
    with pytest.raises(OrchestratorError):
        parse_runs({"id": RUN})


def test_a_run_page_reply_parses_without_a_socket() -> None:
    assert parse_run_page(RUN_PAGE_REPLY) == RUN_PAGE


def test_a_garbled_run_page_reply_is_refused() -> None:
    with pytest.raises(OrchestratorError):
        parse_run_page({"run": "not an object"})


def test_a_settings_reply_parses_without_a_socket() -> None:
    assert parse_settings(SETTINGS_REPLY) == SETTINGS


def test_a_garbled_settings_reply_is_refused() -> None:
    with pytest.raises(OrchestratorError):
        parse_settings({**SETTINGS_REPLY, "people": "mona"})


def test_an_audit_page_reply_parses_without_a_socket() -> None:
    assert parse_audit_page(AUDIT_REPLY) == AUDIT


def test_a_garbled_audit_page_reply_is_refused() -> None:
    with pytest.raises(OrchestratorError):
        parse_audit_page({"entries": [{"id": "eighty-eight"}], "more": False})


TOKEN_REPLY: dict[str, Any] = {
    "id": 41,
    "name": "ci-checks",
    "scope": "runs",
    "repositories": ["acme/blog", "acme/shop"],
    "allowance_usd": "7.50",
    "expires_at": "2027-01-09T09:30:00+00:00",
    "last_used_at": None,
}
TOKENS_REPLY: dict[str, Any] = {
    "tokens": [TOKEN_REPLY, {**TOKEN_REPLY, "id": 40, "allowance_usd": None, "expires_at": None}],
    "allowance_most": "12.00",
    "allowance_default": "5.00",
}
TOKENS = TokensView(
    tokens=(
        TokenRow(
            41,
            "ci-checks",
            "runs",
            ("acme/blog", "acme/shop"),
            "7.50",
            TOKEN_REPLY["expires_at"],
            None,
        ),
        TokenRow(40, "ci-checks", "runs", ("acme/blog", "acme/shop"), None, None, None),
    ),
    allowance_most="12.00",
    allowance_default="5.00",
)
HOLDER_REPLY: dict[str, Any] = {
    "person": 583231,
    "login": "octocat",
    "name": "ci-checks",
    "scope": "read",
    "limited": True,
    "repositories": ["acme/shop"],
    "allowance_usd": None,
}


def test_a_tokens_reply_parses_without_a_socket() -> None:
    assert parse_tokens(TOKENS_REPLY) == TOKENS


def test_a_token_holder_reply_parses_without_a_socket() -> None:
    assert parse_token_holder(HOLDER_REPLY) == TokenHolder(
        583231, "octocat", "read", True, ("acme/shop",), None, "ci-checks"
    )
    assert parse_token_holder({**HOLDER_REPLY, "allowance_usd": "2.00"}).allowance_usd == "2.00"


@pytest.mark.parametrize(
    "reply",
    [
        {key: value for key, value in TOKENS_REPLY.items() if key != "allowance_most"},
        {**TOKENS_REPLY, "tokens": [{k: v for k, v in TOKEN_REPLY.items() if k != "name"}]},
        {**TOKENS_REPLY, "tokens": [{**TOKEN_REPLY, "id": "41"}]},
        {**TOKENS_REPLY, "tokens": [{**TOKEN_REPLY, "repositories": ["acme/shop", 7]}]},
        {**TOKENS_REPLY, "tokens": "ci-checks"},
    ],
    ids=["missing field", "missing field of a token", "wrong type", "number in list", "not a list"],
)
def test_a_garbled_tokens_reply_is_refused(reply: dict[str, Any]) -> None:
    with pytest.raises(OrchestratorError):
        parse_tokens(reply)


@pytest.mark.parametrize(
    "reply",
    [
        {key: value for key, value in HOLDER_REPLY.items() if key != "login"},
        {**HOLDER_REPLY, "limited": "yes"},
        {**HOLDER_REPLY, "person": True},
        {**HOLDER_REPLY, "repositories": ["acme/shop", 7]},
        {**HOLDER_REPLY, "allowance_usd": 2},
    ],
    ids=["missing field", "wrong type", "a bool for a number", "number in list", "a number"],
)
def test_a_garbled_token_holder_reply_is_refused(reply: dict[str, Any]) -> None:
    with pytest.raises(OrchestratorError):
        parse_token_holder(reply)


def test_an_answer_for_a_run_awaiting_approval_parses_with_its_estimate() -> None:
    reply = {
        "run_id": RUN,
        "state": "awaiting_approval",
        "place": 0,
        "estimate_usd": "5.00",
        "allowance_usd": "4.00",
        "lapses_at": "2026-12-12T09:30:00+00:00",
    }
    assert parse_started(reply) == Started(
        RUN,
        0,
        "awaiting_approval",
        Awaiting("5.00", "4.00", "2026-12-12T09:30:00+00:00"),
    )


def test_an_answer_for_a_queued_run_parses_as_before() -> None:
    assert parse_started({"run_id": RUN, "place": 3}) == Started(RUN, 3, "queued", None)
    assert parse_started({"run_id": RUN, "state": "queued", "place": 3}) == Started(RUN, 3)


def test_a_page_for_a_run_awaiting_approval_parses_with_its_notice() -> None:
    run = {
        **RUN_PAGE_REPLY["run"],
        "state": "awaiting_approval",
        "awaiting": {
            "estimate_usd": "7.00",
            "allowance_usd": "3.25",
            "lapses_at": "2026-12-11T15:02:00+00:00",
        },
        "may_approve": True,
        "spent_today_usd": "1.85",
    }
    parsed = parse_run_page({**RUN_PAGE_REPLY, "run": run})
    assert parsed.run.awaiting == Awaiting("7.00", "3.25", "2026-12-11T15:02:00+00:00")
    assert (parsed.run.may_approve, parsed.run.spent_today_usd) == (True, "1.85")


def test_a_page_without_the_notice_parses_with_the_defaults() -> None:
    parsed = parse_run_page(RUN_PAGE_REPLY)
    assert (parsed.run.awaiting, parsed.run.may_approve, parsed.run.spent_today_usd) == (
        None,
        False,
        None,
    )
    assert replace(parsed.run) == RUN_PAGE.run


OAUTH_PERSON_REPLY: dict[str, Any] = {
    "id": 583231,
    "login": "octocat",
    "allowed": True,
    "admin": False,
    "checked_at": "2026-12-16T09:00:00+00:00",
    "repositories": ["acme/shop"],
    "void_before": "2026-12-15T09:00:00+00:00",
    "allowed_clients": ["claude.ai", "zed.example"],
}


def test_an_oauth_person_reply_parses_without_a_socket() -> None:
    assert parse_oauth_person(OAUTH_PERSON_REPLY) == PersonAccess(
        583231,
        "octocat",
        True,
        False,
        "2026-12-16T09:00:00+00:00",
        ["acme/shop"],
        void_before="2026-12-15T09:00:00+00:00",
        allowed_clients=("claude.ai", "zed.example"),
    )
    plain = {k: v for k, v in OAUTH_PERSON_REPLY.items() if k != "void_before"}
    assert parse_person_access(plain).void_before is None
    assert parse_person_access({**plain, "void_before": None}).void_before is None


@pytest.mark.parametrize("allowed", [None, [7], "claude.ai"])
def test_an_oauth_person_without_the_allowed_clients_is_garbled(allowed: object) -> None:
    reply = {k: v for k, v in OAUTH_PERSON_REPLY.items() if k != "allowed_clients"}
    if allowed is not None:
        reply["allowed_clients"] = allowed
    with pytest.raises(OrchestratorError, match="does not understand"):
        parse_oauth_person(reply)
    # A reply to `person` needs none.
    assert parse_person_access(reply).allowed_clients == ()


def test_a_client_approval_reply_parses_without_a_socket() -> None:
    reply = {"scope": "runs", "repositories": ["acme/shop"], "allowance": "3.25"}
    assert parse_client_approved(reply) == ClientApproved("runs", ("acme/shop",), "3.25")
    assert parse_client_approved({**reply, "allowance": None}).allowance_usd is None


@pytest.mark.parametrize(
    "parse, reply",
    [
        (parse_person_access, {**OAUTH_PERSON_REPLY, "allowed": "yes"}),
        (parse_person_access, {**OAUTH_PERSON_REPLY, "repositories": ["acme/shop", 7]}),
        (parse_person_access, {**OAUTH_PERSON_REPLY, "void_before": 7}),
        (parse_client_approved, {"scope": "runs", "repositories": [], "allowance": 3}),
        (parse_client_approved, {"repositories": [], "allowance": None}),
        (parse_client_approved, {"scope": "runs", "repositories": "acme/shop", "allowance": None}),
        (parse_client_approved, "garbled"),
    ],
    ids=[
        "a flag that is not one",
        "a number in the list",
        "a void time that is not text",
        "an allowance that is not text",
        "no scope",
        "repositories that are not a list",
        "not an object",
    ],
)
def test_a_garbled_oauth_reply_is_an_orchestrator_error(parse: Any, reply: object) -> None:
    with pytest.raises(OrchestratorError):
        parse(reply)


def test_the_clients_name_parses_on_a_listing_and_a_page_and_defaults_to_empty() -> None:
    listing = parse_runs([{**LISTING_REPLY[0], "client_name": "Claude"}])
    assert listing[0].client_name == "Claude"
    assert parse_runs(LISTING_REPLY)[0].client_name == ""
    page = parse_run_page(
        {**RUN_PAGE_REPLY, "run": {**RUN_PAGE_REPLY["run"], "client_name": "Claude"}}
    )
    assert page.run.client_name == "Claude"
    assert parse_run_page(RUN_PAGE_REPLY).run.client_name == ""


DOCUMENT_REPLY: dict[str, Any] = {
    "name": "Claude",
    "redirect_uris": ["https://claude.ai/api/mcp/auth_callback"],
    "max_age": 3600,
}


def test_a_client_document_reply_parses_without_a_socket() -> None:
    assert parse_client_document(DOCUMENT_REPLY) == ClientDocument(
        "Claude", ("https://claude.ai/api/mcp/auth_callback",), 3600
    )
    assert parse_client_document({**DOCUMENT_REPLY, "name": ""}).name == ""


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "n" * 256},
        {"redirect_uris": []},
        {"redirect_uris": [f"https://h{n}.example/cb" for n in range(11)]},
        {"redirect_uris": ["https://zed.example;script-src/cb"]},
        {"max_age": 299},
        {"max_age": 86401},
        {"max_age": "3600"},
        {"name": 7},
    ],
)
def test_a_client_document_out_of_bounds_is_garbled(fields: dict[str, Any]) -> None:
    with pytest.raises(OrchestratorError, match="does not understand"):
        parse_client_document({**DOCUMENT_REPLY, **fields})
