"""The Settings page: who may see it, what it shows, and what it sends the orchestrator."""

from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client

from footfall.orchestrator.client import (
    AuditEntry,
    AuditPage,
    KeyView,
    OrchestratorRefused,
    PersonAccess,
    PersonSpend,
    SettingsView,
    SettingValue,
)
from footfall.orchestrator.instance_settings import (
    ENVIRONMENT,
    NAMES,
    NOT_AN_ADMIN,
    PERSON_DAY_CEILING_USD,
)
from tests.test_web import DOMAIN, INSTALLED, OCTOCAT, orchestrator, sign_in, the_domain
from tests.web_fakes import FakeOrchestrator

__all__ = ["orchestrator", "the_domain"]  # the autouse fixtures of the web tests
KEY = KeyView("wxyz", "settings")
SECRET = "sk-ant-api03-Zq9XmadeUpKeyForTests-wxyz"
ADDRESSES = ["/settings", "/settings/key", "/settings/people/42"]


def value(effective: str, held: str = "", source: str = "default") -> SettingValue:
    return SettingValue(effective, held, source)  # type: ignore[arg-type]


def view(*, organisation: bool = True, key: KeyView | None = KEY) -> SettingsView:
    values = {name: value(f"eff-{name}") for name in NAMES}
    values["model"] = value("claude-sonnet-x", "claude-opus-y", "settings")
    values["personas_per_run"] = value("7", "", "environment")
    values["default_personas"] = value("ada, bo, cy", "bo", "settings")
    values["day_ceiling_usd"] = value("50.00")
    return SettingsView(
        values=values,
        key=key,
        people=[PersonSpend(42, "octocat", "25.00", "31.50", "1.25", "9.75")],
        personas=["ada", "bo", "cy"],
        organisation=organisation,
    )


@pytest.fixture
def admin(client: Client, orchestrator: FakeOrchestrator) -> FakeOrchestrator:
    sign_in(client, orchestrator)
    orchestrator.settings_view = view()
    return orchestrator


@pytest.fixture
def client(web_database: Path) -> Client:
    return Client(HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")


def calls(orchestrator: FakeOrchestrator, name: str) -> list[dict[str, object]]:
    return [fields for operation, fields in orchestrator.calls if operation == name]


def changed(orchestrator: FakeOrchestrator) -> list[object]:
    """The values each change of settings sent the orchestrator, in order."""
    return [fields["values"] for fields in calls(orchestrator, "change_settings")]


def section_of(body: str, section: str) -> str:
    """The section of the Settings page with the id `section`."""
    start = body.index(f'<section class="settings-section" id="{section}"')
    return body[start : body.index("</section>", start)]


def test_a_person_who_is_not_an_admin_gets_403_from_every_settings_address(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    sign_in(client, orchestrator)
    orchestrator.people[OCTOCAT] = PersonAccess(OCTOCAT, "octocat", True, False, "", [])
    for response in (client.get("/settings"), *(client.post(a) for a in ADDRESSES)):
        assert response.status_code == 403
        assert response["Cache-Control"] == "no-store"
        assert "Only an admin can see this page." in response.content.decode()
    assert not calls(orchestrator, "settings")
    assert not calls(orchestrator, "change_settings")
    assert not calls(orchestrator, "set_key")
    assert not calls(orchestrator, "set_person_ceiling")


def test_someone_signed_out_is_sent_to_sign_in(
    client: Client, orchestrator: FakeOrchestrator
) -> None:
    orchestrator.app = INSTALLED
    for response in (client.get("/settings"), *(client.post(a) for a in ADDRESSES)):
        assert (response.status_code, response["Location"]) == (302, "/signin")
        assert response["Cache-Control"] == "no-store"


def test_the_page_shows_each_value_and_where_it_comes_from(
    client: Client, admin: FakeOrchestrator
) -> None:
    response = client.get("/settings")
    body = response.content.decode()
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    for label in (
        "Default model",
        "Personas in a run",
        "Personas running at once",
        "Runs waiting in the queue",
        "Actions for each persona",
        "Cost ceiling for a run, in dollars",
        "Daily ceiling for this instance, in dollars",
        "Team that may sign in",
        "Leave it empty to let every member sign in.",
        "Days runs are kept",
        "Default personas",
    ):
        assert label in body
    assert 'value="claude-opus-y" placeholder="claude-sonnet-x"' in body
    assert 'value="" placeholder="eff-queued_runs"' in body
    assert "Set here." in body
    assert f"From {ENVIRONMENT['personas_per_run']}." in body
    assert "The default." in body
    assert 'value="bo" checked' in body
    assert 'value="ada" checked' not in body
    assert "<script" not in body
    assert " style=" not in body


def test_the_page_shows_only_the_keys_last_four_characters(
    client: Client, admin: FakeOrchestrator
) -> None:
    body = client.get("/settings").content.decode()
    assert 'Ends in <span class="mono">wxyz</span>.' in body
    assert "Replace the key" in body
    assert 'type="password"' in body
    assert 'autocomplete="off"' in body
    admin.settings_view = view(key=None)
    body = client.get("/settings").content.decode()
    assert "None yet. Footfall refuses full runs until you add one." in body
    assert "Add the key" in body


def test_the_page_links_to_the_apps_settings_on_github(
    client: Client, admin: FakeOrchestrator
) -> None:
    body = client.get("/settings").content.decode()
    assert (
        '<a href="https://github.com/organizations/negroni/settings/apps/footfall-test">'
        "Open the App's settings on GitHub</a>"
    ) in body
    assert "Its Advanced page lists each webhook delivery and Footfall's answer." in body


def test_the_page_has_no_link_when_the_orchestrator_gives_no_address(
    client: Client, admin: FakeOrchestrator
) -> None:
    admin.app = replace(admin.app, settings_url=None)
    body = client.get("/settings").content.decode()
    assert "settings on GitHub" not in body


def test_a_personal_instance_has_no_team_field(client: Client, admin: FakeOrchestrator) -> None:
    admin.settings_view = view(organisation=False)
    body = client.get("/settings").content.decode()
    assert "Team that may sign in" not in body
    client.post("/settings", {"section": "records", "team": "reviewers", "retention_days": "5"})
    assert changed(admin) == [{"retention_days": "5"}]


def test_saving_runs_sends_its_values_and_the_personas(
    client: Client, admin: FakeOrchestrator
) -> None:
    form = {
        "section": "runs",
        "model": " claude-opus-z ",
        "personas_per_run": "3",
        "personas_at_once": "",
        "queued_runs": "11",
        "max_actions": "40",
        "run_ceiling_usd": "2.50",
        "retention_days": "90",
        "default_personas": ["cy", "ada", "unknown"],
    }
    response = client.post("/settings", form)
    assert (response.status_code, response["Location"]) == (302, "/settings?saved=runs#runs")
    assert response["Cache-Control"] == "no-store"
    assert calls(admin, "change_settings") == [
        {
            "by": OCTOCAT,
            "values": {
                "model": "claude-opus-z",
                "personas_per_run": "3",
                "personas_at_once": "",
                "queued_runs": "11",
                "max_actions": "40",
                "default_personas": "ada,cy",
            },
        }
    ]


def test_saving_spending_sends_only_its_two_values(client: Client, admin: FakeOrchestrator) -> None:
    form = {
        "section": "spending",
        "run_ceiling_usd": " 5 ",
        "day_ceiling_usd": "",
        "model": "claude-fable-5-2",
        "retention_days": "3",
        "default_personas": ["ada"],
    }
    response = client.post("/settings", form)
    assert response["Location"] == "/settings?saved=spending#spending"
    assert changed(admin) == [{"run_ceiling_usd": "5", "day_ceiling_usd": ""}]


def test_saving_records_leaves_out_the_team_without_an_organisation(
    client: Client, admin: FakeOrchestrator
) -> None:
    form = {"section": "records", "team": "reviewers", "retention_days": "90", "model": "m"}
    response = client.post("/settings", form)
    assert response["Location"] == "/settings?saved=records#records"
    admin.settings_view = view(organisation=False)
    client.post("/settings", form)
    assert changed(admin) == [
        {"team": "reviewers", "retention_days": "90"},
        {"retention_days": "90"},
    ]


@pytest.mark.parametrize("section", ["", "key", "people", "everything", None])
def test_a_form_that_names_no_section_saves_nothing(
    client: Client, admin: FakeOrchestrator, section: str | None
) -> None:
    form = {"model": "m", "retention_days": "90"}
    response = client.post("/settings", form if section is None else {**form, "section": section})
    body = response.content.decode()
    assert response.status_code == 400
    assert response["Cache-Control"] == "no-store"
    assert (
        '<p class="error" role="alert">Nothing was saved. Use a section&#x27;s Save button.</p>'
        in body
    )
    assert "Saved." not in body
    assert changed(admin) == []


def test_saved_shows_in_the_saved_section_only(client: Client, admin: FakeOrchestrator) -> None:
    body = client.get("/settings?saved=spending").content.decode()
    assert '<span class="saved" role="status">' in section_of(body, "spending")
    assert "Saved." in section_of(body, "spending")
    assert body.count("Saved.") == 1
    for other in ("bogus", "1", ""):
        assert "Saved." not in client.get(f"/settings?saved={other}").content.decode()
    assert "Saved." not in client.get("/settings").content.decode()


def test_the_key_and_a_persons_ceiling_return_to_their_sections(
    client: Client, admin: FakeOrchestrator
) -> None:
    key = client.post("/settings/key", {"key": SECRET})
    person = client.post("/settings/people/42", {"ceiling": "12"})
    assert key["Location"] == "/settings?saved=key#key"
    assert person["Location"] == "/settings?saved=people#people"
    for section in ("key", "people"):
        body = client.get(f"/settings?saved={section}").content.decode()
        assert "Saved." in section_of(body, section)
        assert body.count("Saved.") == 1


def test_each_section_is_a_row_with_its_own_form(client: Client, admin: FakeOrchestrator) -> None:
    body = client.get("/settings").content.decode()
    assert body.count('<section class="settings-section"') == 7
    for section in ("runs", "spending", "agents", "records"):
        part = section_of(body, section)
        assert part.count('<form class="form" method="post" action="/settings">') == 1
        assert f'<input type="hidden" name="section" value="{section}">' in part
    assert 'name="model"' in section_of(body, "runs")
    assert 'name="default_personas"' in section_of(body, "runs")
    assert 'name="run_ceiling_usd"' in section_of(body, "spending")
    assert 'name="retention_days"' in section_of(body, "records")
    assert 'action="/settings/key"' in section_of(body, "key")
    assert 'action="/settings/people/42"' in section_of(body, "people")
    admin.app = replace(admin.app, settings_url=None)
    body = client.get("/settings").content.decode()
    assert body.count('<section class="settings-section"') == 6


def test_a_refused_section_keeps_what_was_typed_and_the_rest_as_held(
    client: Client, admin: FakeOrchestrator
) -> None:
    admin.refusals["change_settings"] = "Cost ceiling for a run must be above 0."
    form = {"section": "spending", "run_ceiling_usd": "-9", "model": "typed-elsewhere"}
    body = client.post("/settings", form).content.decode()
    assert 'value="-9"' in section_of(body, "spending")
    assert 'value="claude-opus-y" placeholder="claude-sonnet-x"' in section_of(body, "runs")
    assert "typed-elsewhere" not in body
    assert 'value="bo" checked' in body


def test_a_refused_change_shows_the_message_with_status_400(
    client: Client, admin: FakeOrchestrator
) -> None:
    admin.refusals["change_settings"] = "Personas in a run (9) must not be above 4."
    form = {"section": "runs", "personas_per_run": "9", "default_personas": ["cy"]}
    response = client.post("/settings", form)
    body = response.content.decode()
    assert response.status_code == 400
    assert response["Cache-Control"] == "no-store"
    assert '<p class="error" role="alert">Personas in a run (9) must not be above 4.</p>' in body
    assert 'value="9"' in body
    assert 'value="cy" checked' in body
    assert "Saved." not in body


def test_replacing_the_key_sends_it_and_never_renders_it(
    client: Client, admin: FakeOrchestrator
) -> None:
    response = client.post("/settings/key", {"key": SECRET})
    assert calls(admin, "set_key") == [{"by": OCTOCAT, "key": SECRET}]
    assert (response.status_code, response["Location"]) == (302, "/settings?saved=key#key")
    followed = client.get(response["Location"]).content.decode()
    assert SECRET not in followed
    assert SECRET[:-4] not in followed
    assert 'Ends in <span class="mono">wxyz</span>.' in followed


def test_a_refused_key_is_never_put_back(client: Client, admin: FakeOrchestrator) -> None:
    admin.refusals["set_key"] = "That is not an Anthropic key."
    response = client.post("/settings/key", {"key": SECRET})
    body = response.content.decode()
    assert response.status_code == 400
    assert "That is not an Anthropic key." in body
    assert 'role="alert"' in body
    assert SECRET not in body
    assert SECRET[:-4] not in body
    assert 'id="key-new" name="key" type="password"' in body
    assert 'value="' + SECRET[:6] not in body


def test_a_persons_ceiling_is_sent_and_a_refusal_keeps_what_was_typed(
    client: Client, admin: FakeOrchestrator
) -> None:
    response = client.post("/settings/people/42", {"ceiling": " 12.50 "})
    assert (response.status_code, response["Location"]) == (302, "/settings?saved=people#people")
    assert calls(admin, "set_person_ceiling") == [{"by": OCTOCAT, "person": 42, "usd": "12.50"}]
    admin.refusals["set_person_ceiling"] = "A person's daily ceiling must be above 0."
    refused = client.post("/settings/people/42", {"ceiling": "-3"})
    body = refused.content.decode()
    assert refused.status_code == 400
    assert "A person&#x27;s daily ceiling must be above 0." in body
    assert 'value="-3"' in body
    assert "octocat" in body
    assert "$1.25" in body
    assert "$9.75" in body
    assert 'placeholder="25.00"' in body


def test_each_form_needs_the_csrf_token(client: Client, admin: FakeOrchestrator) -> None:
    assert client.get("/settings").status_code == 200  # sets the CSRF cookie
    checking = Client(
        enforce_csrf_checks=True,
        HTTP_HOST=DOMAIN,
        HTTP_X_FORWARDED_PROTO="https",
        HTTP_ORIGIN=f"https://{DOMAIN}",
        HTTP_REFERER=f"https://{DOMAIN}/",
    )
    checking.cookies = client.cookies
    token = client.cookies[settings.CSRF_COOKIE_NAME].value
    for address, form in (
        ("/settings", {"section": "runs", "model": "m"}),
        ("/settings/key", {"key": SECRET}),
        ("/settings/people/42", {"ceiling": "5"}),
    ):
        assert checking.post(address, form).status_code == 403
        assert checking.post(address, {**form, "csrfmiddlewaretoken": token}).status_code == 302
    assert len(calls(admin, "change_settings")) == 1


def test_the_settings_addresses_take_only_their_methods(
    client: Client, admin: FakeOrchestrator
) -> None:
    assert client.get("/settings/key").status_code == 405
    assert client.get("/settings/people/42").status_code == 405
    assert client.put("/settings").status_code == 405


def test_no_persona_ticked_sends_a_blank_list(client: Client, admin: FakeOrchestrator) -> None:
    client.post("/settings", {"section": "runs", "model": "m"})
    values = calls(admin, "change_settings")[0]["values"]
    assert values["default_personas"] == ""  # type: ignore[index]


def test_a_refused_change_posted_to_the_saved_address_does_not_say_saved(
    client: Client, admin: FakeOrchestrator
) -> None:
    admin.refusals["change_settings"] = "Days runs are kept must be a whole number."
    response = client.post("/settings?saved=records", {"section": "records", "retention_days": "x"})
    body = response.content.decode()
    assert response.status_code == 400
    assert "Days runs are kept must be a whole number." in body
    assert "Saved." not in body


def test_each_persons_ceiling_form_belongs_to_that_person(
    client: Client, admin: FakeOrchestrator
) -> None:
    base = view()
    admin.settings_view = SettingsView(
        values=base.values,
        key=base.key,
        people=[
            PersonSpend(7, "ada", "25.00", "", "0.00", "0.00"),
            PersonSpend(42, "octocat", "40.00", "40.00", "1.25", "9.75"),
        ],
        personas=base.personas,
        organisation=True,
    )
    body = client.get("/settings").content.decode()
    first = body.index('action="/settings/people/7"')
    second = body.index('action="/settings/people/42"')
    assert 'value="40.00"' not in body[first:second]
    assert 'placeholder="25.00"' in body[first:second]
    assert 'value="40.00" placeholder="40.00"' in body[second:]
    client.post("/settings/people/42", {"ceiling": "30"})
    assert calls(admin, "set_person_ceiling") == [{"by": OCTOCAT, "person": 42, "usd": "30"}]


def test_each_note_is_tied_to_its_input(client: Client, admin: FakeOrchestrator) -> None:
    body = client.get("/settings").content.decode()
    assert 'id="model" ' in body and 'aria-describedby="model-source"' in body
    assert '<p class="source" id="model-source">Set here.</p>' in body
    assert 'aria-describedby="team-source"' in body
    assert 'id="team-source">The default. Leave it empty to let every member sign in.' in body


def test_the_pages_default_ceiling_text_matches_the_orchestrators(
    client: Client, admin: FakeOrchestrator
) -> None:
    body = client.get("/settings").content.decode()
    assert f"A blank ceiling means the default of ${PERSON_DAY_CEILING_USD:.2f}." in body


def entry(number: int, action: str, login: str = "octocat", detail: str = "") -> AuditEntry:
    return AuditEntry(number, f"2026-12-08T14:03:{number % 60:02d}+00:00", action, login, detail)


def test_the_audit_log_is_for_admins_only(client: Client, orchestrator: FakeOrchestrator) -> None:
    orchestrator.app = INSTALLED
    assert client.get("/audit").status_code == 302
    sign_in(client, orchestrator)
    orchestrator.people[OCTOCAT] = PersonAccess(OCTOCAT, "octocat", True, False, "", [])
    response = client.get("/audit")
    assert response.status_code == 403
    assert response["Cache-Control"] == "no-store"
    assert "Only an admin can see this page." in response.content.decode()
    assert not calls(orchestrator, "audit_log")
    assert client.post("/audit").status_code == 405


def test_the_audit_log_keeps_the_orchestrators_order_and_shows_readable_actions(
    client: Client, admin: FakeOrchestrator
) -> None:
    names = [
        ("setup_code_used", "Setup code used"),
        ("setup_code_wrong", "Wrong setup code"),
        ("app_created", "App created"),
        ("app_installed", "App installed"),
        ("app_uninstalled", "App uninstalled"),
        ("signed_in", "Signed in"),
        ("sign_in_refused", "Sign-in refused"),
        ("access_lost", "Access lost"),
        ("role_changed", "Role changed"),
        ("setting_changed", "Setting changed"),
        ("key_changed", "Anthropic key replaced"),
        ("run_started", "Run started"),
        ("run_stopped", "Run stopped"),
        ("token_made", "Token made"),
        ("token_revoked", "Token revoked"),
        ("client_approved", "Client approved"),
        ("client_revoked", "Client revoked"),
    ]
    entries = [entry(60 - n, action) for n, (action, _) in enumerate(names)]
    entries[0] = AuditEntry(99, "2026-12-08T14:03:59+00:00", "setup_code_used", "", "<b>x</b> & y")
    entries.append(entry(5, "brand_new_action"))
    admin.audit_pages[None] = AuditPage(entries=entries, more=False)
    response = client.get("/audit")
    body = response.content.decode()
    assert response.status_code == 200
    assert response["Cache-Control"] == "no-store"
    assert calls(admin, "audit_log") == [{"by": OCTOCAT, "before": None}]
    assert '<h1 class="page-title">Audit log</h1>' in body
    for heading in ("When (UTC)", "Who", "What", "Detail"):
        assert f'<th scope="col">{heading}</th>' in body
    assert "2026-12-08 14:03" in body
    assert "2026-12-08T14" not in body
    positions = [body.index(f'<td class="full">{label}</td>') for _, label in names]
    assert positions == sorted(positions)
    assert "Not signed in" in body
    assert '<td class="full">brand_new_action</td>' in body
    assert "&lt;b&gt;x&lt;/b&gt; &amp; y" in body
    assert "<b>x</b>" not in body
    assert "Older entries" not in body
    assert "Nothing yet." not in body


def test_an_empty_audit_log_says_so(client: Client, admin: FakeOrchestrator) -> None:
    body = client.get("/audit").content.decode()
    assert "Nothing yet." in body
    assert "<table" not in body


def test_older_entries_follow_the_before_link(client: Client, admin: FakeOrchestrator) -> None:
    admin.audit_pages[None] = AuditPage(
        entries=[entry(80, "signed_in"), entry(31, "role_changed")], more=True
    )
    admin.audit_pages[31] = AuditPage(entries=[entry(30, "app_created")], more=False)
    first = client.get("/audit").content.decode()
    assert '<a href="/audit?before=31">Older entries</a>' in first
    second = client.get("/audit?before=31").content.decode()
    assert '<td class="full">App created</td>' in second
    assert "Older entries" not in second
    assert calls(admin, "audit_log") == [
        {"by": OCTOCAT, "before": None},
        {"by": OCTOCAT, "before": 31},
    ]


@pytest.mark.parametrize("before", ["0", "x", "-3", "", "1.5", "+4", "٣"])
def test_a_bad_before_value_gets_400(client: Client, admin: FakeOrchestrator, before: str) -> None:
    response = client.get("/audit", {"before": before})
    assert response.status_code == 400
    assert response["Cache-Control"] == "no-store"
    assert "before" in response.content.decode()
    assert not calls(admin, "audit_log")


def test_the_audit_log_shows_the_time_in_utc(client: Client, admin: FakeOrchestrator) -> None:
    admin.audit_pages[None] = AuditPage(
        entries=[AuditEntry(5, "2026-12-08T15:03:00+01:00", "signed_in", "octocat", "")],
        more=False,
    )
    body = client.get("/audit").content.decode()
    assert '<td class="when">2026-12-08 14:03</td>' in body
    assert "15:03" not in body


def test_the_audit_log_is_one_table_that_stacks_on_a_phone(
    client: Client, admin: FakeOrchestrator
) -> None:
    changed_at = "2026-12-09T14:55:00+00:00"
    detail = "Days runs are kept: 14 to 30"
    admin.audit_pages[None] = AuditPage(
        entries=[AuditEntry(7, changed_at, "setting_changed", "octocat", detail)], more=True
    )
    body = client.get("/audit").content.decode()
    assert body.count("<table") == 1
    assert '<div class="table-wrap"><table class="data stack">' in body
    assert (
        '<tr><td class="when">2026-12-09 14:55</td><td>octocat</td>'
        '<td class="full">Setting changed</td>'
        f'<td class="muted full">{detail}</td></tr>'
    ) in body
    assert '<p class="source"><a href="/audit?before=7">Older entries</a></p>' in body


# A refusal from `settings` or `audit_log`: an admin who lost the role since signing in is turned
# away as anyone else is, and any other refusal shows the page the other views show.

READS = [
    ("GET", "/settings", "settings"),
    ("POST", "/settings", "settings"),
    ("GET", "/audit", "audit_log"),
]


@pytest.mark.parametrize(("method", "address", "operation"), READS)
def test_an_admin_who_is_no_longer_one_gets_the_admins_only_page(
    client: Client, admin: FakeOrchestrator, method: str, address: str, operation: str
) -> None:
    admin.refusals[operation] = NOT_AN_ADMIN
    response = client.generic(method, address)
    assert response.status_code == 403
    assert response["Cache-Control"] == "no-store"
    assert "Only an admin can see this page." in response.content.decode()
    assert not calls(admin, "change_settings")


@pytest.mark.parametrize(("method", "address", "operation"), READS)
def test_any_other_refusal_gets_the_unavailable_page(
    client: Client, admin: FakeOrchestrator, method: str, address: str, operation: str
) -> None:
    admin.refusals[operation] = "this orchestrator has no database"
    response = client.generic(method, address)
    assert response.status_code == 503
    assert response["Cache-Control"] == "no-store"
    body = response.content.decode()
    assert "Footfall is starting or stopping" in body
    assert "no database" not in body
    assert not calls(admin, "change_settings")


@pytest.mark.parametrize("operation", ["set_key", "set_person_ceiling"])
def test_a_page_that_cannot_be_read_after_a_refused_post_gets_the_refusal_page(
    client: Client, admin: FakeOrchestrator, operation: str
) -> None:
    async def refused(*args: object, **kwargs: object) -> None:
        admin.refusals["settings"] = NOT_AN_ADMIN
        raise OrchestratorRefused("That did not work.")

    setattr(admin, operation, refused)
    address = "/settings/key" if operation == "set_key" else "/settings/people/42"
    response = client.post(address, {"key": SECRET, "ceiling": "3"})
    assert response.status_code == 403
    assert "Only an admin can see this page." in response.content.decode()


def test_the_page_takes_the_persons_default_ceiling_from_settings(
    client: Client, admin: FakeOrchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("footfall.web.admin.PERSON_DAY_CEILING_USD", Decimal("31"))
    body = client.get("/settings").content.decode()
    assert "A blank ceiling means the default of $31.00." in body


AGENTS_SOURCE = (
    "Runs estimated above a token&#x27;s or a client&#x27;s allowance wait for approval."
)


def test_settings_has_the_agents_section(client: Client, admin: FakeOrchestrator) -> None:
    admin.settings_view = replace(
        view(),
        values={
            **view().values,
            "default_allowance_usd": value("5.00"),
            "allowance_cap_usd": value("9.40"),
        },
    )
    body = client.get("/settings").content.decode()
    part = section_of(body, "agents")
    assert body.index('id="spending"') < body.index('id="agents"') < body.index('id="people"')
    assert '<h2 id="agents-h">Agents</h2>' in part
    assert "Limits for the runs that coding agents start." in part
    assert 'for="default_allowance_usd">Default allowance, in dollars<' in part
    assert 'for="allowance_cap_usd">Highest allowance, in dollars<' in part
    assert '<input type="hidden" name="section" value="agents">' in part
    assert 'placeholder="5.00"' in part
    assert 'placeholder="9.40"' in part
    assert f'id="default_allowance_usd-source">{AGENTS_SOURCE} The default.</p>' in part
    assert 'id="allowance_cap_usd-source">The default is the ceiling for a run.</p>' in part


ALLOWED_HINT = (
    "One host on each line. When it lists hosts, Footfall accepts only clients from them and "
    "refuses clients that register themselves. Leave it empty to allow any client. "
    '<span class="mono">claude.ai</span> covers Claude Code and Claude\'s web, desktop, '
    "and mobile apps."
)
TEXTAREA = (
    '<textarea class="mono-input" id="allowed_clients" name="allowed_clients" rows="3" '
    'aria-describedby="allowed_clients-source">'
)


def test_the_agents_section_holds_the_allowed_clients_as_the_mockup_does(
    client: Client, admin: FakeOrchestrator
) -> None:
    admin.settings_view = replace(
        view(),
        values={
            **view().values,
            "allowed_clients": value(
                "claude.ai\nzed.example", "claude.ai\nzed.example", "settings"
            ),
        },
    )
    part = section_of(client.get("/settings").content.decode(), "agents")
    assert f"{TEXTAREA}claude.ai\nzed.example</textarea>" in part
    assert f'<p class="source" id="allowed_clients-source">{ALLOWED_HINT}</p>' in part
    assert '<label for="allowed_clients">Allowed clients</label>' in part


def test_an_allowance_set_here_says_so(client: Client, admin: FakeOrchestrator) -> None:
    admin.settings_view = replace(
        view(),
        values={
            **view().values,
            "default_allowance_usd": value("3.25", "3.25", "settings"),
            "allowance_cap_usd": value("7.50", "7.50", "settings"),
        },
    )
    part = section_of(client.get("/settings").content.decode(), "agents")
    assert f'id="default_allowance_usd-source">{AGENTS_SOURCE} Set here.</p>' in part
    assert 'id="allowance_cap_usd-source">Set here.</p>' in part
    assert 'value="3.25"' in part
    assert 'value="7.50"' in part


def test_saving_the_agents_section_sends_only_its_values(
    client: Client, admin: FakeOrchestrator
) -> None:
    form = {
        "section": "agents",
        "default_allowance_usd": "3.25",
        "allowance_cap_usd": "7.50",
        "allowed_clients": "claude.ai\nzed.example",
        "run_ceiling_usd": "1",
    }
    response = client.post("/settings", form)
    assert response["Location"] == "/settings?saved=agents#agents"
    assert changed(admin) == [
        {
            "default_allowance_usd": "3.25",
            "allowance_cap_usd": "7.50",
            "allowed_clients": "claude.ai\nzed.example",
        }
    ]


def test_saving_another_section_does_not_send_the_allowed_clients(
    client: Client, admin: FakeOrchestrator
) -> None:
    client.post("/settings", {"section": "spending", "run_ceiling_usd": "1"})
    assert all("allowed_clients" not in values for values in changed(admin))  # type: ignore[operator]


def test_a_refused_list_keeps_what_was_typed(client: Client, admin: FakeOrchestrator) -> None:
    async def refused(by: int, values: object) -> list[str]:
        raise OrchestratorRefused("Allowed clients lists 'claude.ai' twice.")

    admin.change_settings = refused  # type: ignore[method-assign]
    response = client.post(
        "/settings", {"section": "agents", "allowed_clients": "claude.ai\nclaude.ai"}
    )
    body = response.content.decode()
    assert response.status_code == 400
    assert f"{TEXTAREA}claude.ai\nclaude.ai</textarea>" in body


def test_the_audit_log_names_approvals_declines_and_lapses(
    client: Client, admin: FakeOrchestrator
) -> None:
    entries = [
        AuditEntry(1, "2026-12-11T15:02:00+00:00", "run_approved", "octocat", "x"),
        AuditEntry(2, "2026-12-11T15:03:00+00:00", "run_declined", "octocat", "y"),
        AuditEntry(3, "2026-12-12T15:02:00+00:00", "run_lapsed", "", "z"),
    ]
    admin.audit_pages[None] = AuditPage(entries=entries, more=False)
    body = client.get("/audit").content.decode()
    for words in ("Run approved", "Run declined", "Run lapsed"):
        assert words in body
