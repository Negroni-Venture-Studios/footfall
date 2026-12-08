"""The Settings page: who may see it, what it shows, and what it sends the orchestrator."""

from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client

from footfall.orchestrator.client import (
    KeyView,
    PersonAccess,
    PersonSpend,
    SettingsView,
    SettingValue,
)
from footfall.orchestrator.instance_settings import ENVIRONMENT, NAMES, PERSON_DAY_CEILING_USD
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
    assert "Ends in wxyz." in body
    assert "Replace the key" in body
    assert 'type="password"' in body
    assert 'autocomplete="off"' in body
    admin.settings_view = view(key=None)
    body = client.get("/settings").content.decode()
    assert "None yet. Footfall refuses full runs until you add one." in body
    assert "Add the key" in body


def test_a_personal_instance_has_no_team_field(client: Client, admin: FakeOrchestrator) -> None:
    admin.settings_view = view(organisation=False)
    body = client.get("/settings").content.decode()
    assert "Team that may sign in" not in body
    client.post("/settings", {"model": "m"})
    assert "team" not in calls(admin, "change_settings")[0]["values"]  # type: ignore[operator]


def test_saving_sends_every_value_and_redirects_with_saved(
    client: Client, admin: FakeOrchestrator
) -> None:
    form = {
        "model": " claude-opus-z ",
        "personas_per_run": "3",
        "personas_at_once": "",
        "queued_runs": "11",
        "max_actions": "40",
        "run_ceiling_usd": "2.50",
        "day_ceiling_usd": "",
        "team": "reviewers",
        "retention_days": "90",
        "default_personas": ["cy", "ada", "unknown"],
    }
    response = client.post("/settings", form)
    assert (response.status_code, response["Location"]) == (
        302,
        "/settings?saved=1",
    )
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
                "run_ceiling_usd": "2.50",
                "day_ceiling_usd": "",
                "team": "reviewers",
                "retention_days": "90",
                "default_personas": "ada,cy",
            },
        }
    ]
    assert '<p role="status">Saved.</p>' in client.get(response["Location"]).content.decode()
    assert "Saved." not in client.get("/settings").content.decode()


def test_a_refused_change_shows_the_message_with_status_400(
    client: Client, admin: FakeOrchestrator
) -> None:
    admin.refusals["change_settings"] = "Personas in a run (9) must not be above 4."
    response = client.post("/settings", {"personas_per_run": "9", "default_personas": ["cy"]})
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
    assert (response.status_code, response["Location"]) == (302, "/settings?saved=1")
    followed = client.get(response["Location"]).content.decode()
    assert SECRET not in followed
    assert SECRET[:-4] not in followed
    assert "Ends in wxyz." in followed


def test_a_refused_key_is_never_put_back(client: Client, admin: FakeOrchestrator) -> None:
    admin.refusals["set_key"] = "That is not an Anthropic key."
    response = client.post("/settings/key", {"key": SECRET})
    body = response.content.decode()
    assert response.status_code == 400
    assert "That is not an Anthropic key." in body
    assert 'role="alert"' in body
    assert SECRET not in body
    assert SECRET[:-4] not in body
    assert 'id="key" name="key" type="password"' in body
    assert 'value="' + SECRET[:6] not in body


def test_a_persons_ceiling_is_sent_and_a_refusal_keeps_what_was_typed(
    client: Client, admin: FakeOrchestrator
) -> None:
    response = client.post("/settings/people/42", {"ceiling": " 12.50 "})
    assert (response.status_code, response["Location"]) == (302, "/settings?saved=1")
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
        ("/settings", {"model": "m"}),
        ("/settings/key", {"key": SECRET}),
        ("/settings/people/42", {"ceiling": "5"}),
    ):
        assert checking.post(address, form).status_code == 403
        assert checking.post(address, {**form, "csrfmiddlewaretoken": token}).status_code == 302
    assert len(calls(admin, "change_settings")) == 1


def test_the_home_page_links_an_admin_to_settings_and_the_audit_log(
    client: Client, admin: FakeOrchestrator
) -> None:
    body = client.get("/").content.decode()
    assert 'href="/settings"' in body
    assert 'href="/audit"' in body
    admin.people[OCTOCAT] = PersonAccess(OCTOCAT, "octocat", True, False, "", [])
    body = client.get("/").content.decode()
    assert 'href="/settings"' not in body
    assert 'href="/audit"' not in body


def test_the_settings_addresses_take_only_their_methods(
    client: Client, admin: FakeOrchestrator
) -> None:
    assert client.get("/settings/key").status_code == 405
    assert client.get("/settings/people/42").status_code == 405
    assert client.put("/settings").status_code == 405


def test_no_persona_ticked_sends_a_blank_list(client: Client, admin: FakeOrchestrator) -> None:
    client.post("/settings", {"model": "m"})
    values = calls(admin, "change_settings")[0]["values"]
    assert values["default_personas"] == ""  # type: ignore[index]


def test_a_refused_change_posted_to_the_saved_address_does_not_say_saved(
    client: Client, admin: FakeOrchestrator
) -> None:
    admin.refusals["change_settings"] = "Days to keep a run must be a whole number."
    response = client.post("/settings?saved=1", {"retention_days": "x"})
    body = response.content.decode()
    assert response.status_code == 400
    assert "Days to keep a run must be a whole number." in body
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
    assert 'value="40.00" aria-label' not in body[first:second]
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


def test_the_home_links_are_a_list_in_a_labelled_nav(
    client: Client, admin: FakeOrchestrator
) -> None:
    body = client.get("/").content.decode()
    assert '<nav aria-label="Admin"><ul>' in body
    assert '<li><a href="/settings">Settings</a></li>' in body
    assert '<li><a href="/audit">Audit log</a></li>' in body


def test_the_pages_default_ceiling_text_matches_the_orchestrators(
    client: Client, admin: FakeOrchestrator
) -> None:
    body = client.get("/settings").content.decode()
    assert f"A blank ceiling means the default of ${PERSON_DAY_CEILING_USD:.0f}." in body
