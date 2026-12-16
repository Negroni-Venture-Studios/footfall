"""What Settings holds, how each value resolves, and how a change is checked and recorded."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from footfall.orchestrator.instance_settings import (
    ENVIRONMENT,
    NAMES,
    SettingsRefused,
    change,
    load,
    parse,
    resolve,
)
from footfall.orchestrator.settings import load_limits
from footfall.personas import load_devices, load_personas
from footfall.runs.models import AuditEvent, Instance, InstanceSettings
from footfall.tester.model import DEFAULT_MODEL

PERSONA_IDS = tuple(load_personas(load_devices()))
NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)

# One text each rule accepts and one it refuses, with the parsed value of the good one.
GOOD_AND_BAD: dict[str, tuple[str, object, str]] = {
    "model": ("claude-opus-5-5", "claude-opus-5-5", "claude-9-9"),
    "personas_per_run": ("8", 8, "33"),
    "personas_at_once": ("6", 6, "0"),
    "queued_runs": ("31", 31, "1.5"),
    "run_ceiling_usd": ("7.5", Decimal("7.50"), "1000.01"),
    "day_ceiling_usd": ("80", Decimal("80.00"), "-4"),
    "default_allowance_usd": ("3.25", Decimal("3.25"), "1000.01"),
    "allowance_cap_usd": ("7.5", Decimal("7.50"), "-1"),
    "team": ("qa-team", "qa-team", "not a slug"),
    "retention_days": ("30", 30, "four"),
    "default_personas": (
        f"{PERSONA_IDS[0]}, {PERSONA_IDS[1]}",
        [PERSONA_IDS[0], PERSONA_IDS[1]],
        "nobody-of-that-name",
    ),
    "max_actions": ("45", 45, "201"),
    "allowed_clients": (
        "claude.ai, zed.example",
        ["claude.ai", "zed.example"],
        "https://claude.ai",
    ),
}


def test_the_names_and_the_good_texts_agree() -> None:
    assert set(GOOD_AND_BAD) == set(NAMES)


def test_a_value_resolves_from_settings_then_the_environment_then_its_default() -> None:
    base = load_limits({})
    found = resolve(None, "", base)
    assert found.personas_per_run == 12
    assert found.run_ceiling_usd == Decimal("12")
    assert found.max_actions == 30
    assert found.model == DEFAULT_MODEL
    assert found.default_personas == PERSONA_IDS
    assert found.team == ""
    assert set(found.sources) == set(NAMES)
    assert set(found.sources.values()) == {"default"}

    from_environment = resolve(None, "", load_limits({"FOOTFALL_MAX_QUEUED_RUNS": "7"}))
    assert from_environment.queued_runs == 7
    assert from_environment.sources["queued_runs"] == "environment"
    assert from_environment.sources["retention_days"] == "default"

    row = InstanceSettings(queued_runs=3)
    from_settings = resolve(row, "qa-team", load_limits({"FOOTFALL_MAX_QUEUED_RUNS": "7"}))
    assert from_settings.queued_runs == 3
    assert from_settings.sources["queued_runs"] == "settings"
    assert from_settings.team == "qa-team"
    assert from_settings.sources["team"] == "settings"


def test_the_limits_an_effective_gives_carry_the_resolved_values() -> None:
    row = InstanceSettings(personas_at_once=5, run_ceiling_usd=Decimal("3.50"))
    limits = resolve(row, "", load_limits({"FOOTFALL_RETENTION_DAYS": "9"})).limits()
    assert limits.personas_at_once == 5
    assert limits.run_ceiling_usd == Decimal("3.50")
    assert limits.retention_days == 9
    assert limits.day_ceiling_usd == 50.0


def test_every_name_with_a_footfall_setting_is_listed() -> None:
    assert set(ENVIRONMENT) <= set(NAMES)
    assert ENVIRONMENT["queued_runs"] == "FOOTFALL_MAX_QUEUED_RUNS"
    assert ENVIRONMENT["run_ceiling_usd"] == "FOOTFALL_RUN_COST_CEILING_USD"


@pytest.mark.parametrize("name", NAMES)
def test_each_value_is_parsed_by_its_rule(name: str) -> None:
    good, value, bad = GOOD_AND_BAD[name]
    assert parse(name, good, persona_ids=PERSONA_IDS, organisation=True) == value
    with pytest.raises(SettingsRefused):
        parse(name, bad, persona_ids=PERSONA_IDS, organisation=True)


def test_days_runs_are_kept_run_to_a_hundred_years() -> None:
    assert parse("retention_days", "36500", persona_ids=PERSONA_IDS, organisation=True) == 36500
    with pytest.raises(SettingsRefused, match=r"from 1 to 36500, not '36501'"):
        parse("retention_days", "36501", persona_ids=PERSONA_IDS, organisation=True)


def test_a_model_for_a_script_is_refused() -> None:
    with pytest.raises(SettingsRefused, match="model"):
        parse("model", "fake:script.json", persona_ids=PERSONA_IDS, organisation=True)


def test_a_personal_instance_has_no_team() -> None:
    with pytest.raises(SettingsRefused, match=r"Only an organisation's instance has a team."):
        parse("team", "qa-team", persona_ids=PERSONA_IDS, organisation=False)


def test_a_persona_listed_twice_is_refused() -> None:
    twice = f"{PERSONA_IDS[0]},{PERSONA_IDS[0]}"
    with pytest.raises(SettingsRefused, match="twice"):
        parse("default_personas", twice, persona_ids=PERSONA_IDS, organisation=True)


@pytest.mark.parametrize("name", NAMES)
def test_blank_text_clears_a_value(name: str) -> None:
    assert parse(name, "  ", persona_ids=PERSONA_IDS, organisation=True) is None


@pytest.mark.usefixtures("database")
def test_a_change_that_breaks_a_rule_between_values_saves_nothing() -> None:
    base = load_limits({"FOOTFALL_MAX_PERSONAS_AT_ONCE": "12"})
    texts = {"personas_per_run": "13", "queued_runs": "5"}
    with pytest.raises(SettingsRefused, match=r"(?i)personas in a run.*personas running at once"):
        change(583231, "octocat", texts, base, now=NOW)
    assert not InstanceSettings.objects.exists()
    assert not AuditEvent.objects.exists()


@pytest.mark.usefixtures("database")
def test_default_personas_above_personas_in_a_run_save_nothing() -> None:
    base = load_limits({})
    texts = {"personas_per_run": "1", "default_personas": f"{PERSONA_IDS[0]},{PERSONA_IDS[1]}"}
    with pytest.raises(SettingsRefused, match=r"(?i)default personas.*personas in a run"):
        change(583231, "octocat", texts, base, now=NOW)
    assert not InstanceSettings.objects.exists()


@pytest.mark.usefixtures("database")
def test_a_change_records_one_audit_entry_per_value_it_changes() -> None:
    base = load_limits(
        {"FOOTFALL_MAX_PERSONAS_AT_ONCE": "12", "FOOTFALL_MAX_PERSONAS_PER_RUN": "6"}
    )
    InstanceSettings.objects.create(queued_runs=4)
    texts = {"personas_at_once": "8", "retention_days": "21", "queued_runs": "4"}

    changed = change(583231, "octocat", texts, base, now=NOW)

    assert changed == ["personas_at_once", "retention_days"]
    entries = list(AuditEvent.objects.order_by("id"))
    assert [(e.action, e.person_id, e.login, e.at) for e in entries] == [
        (AuditEvent.Action.SETTING_CHANGED, 583231, "octocat", NOW)
    ] * 2
    assert [e.detail for e in entries] == [
        "Personas running at once: 12 to 8",
        "Days runs are kept: 14 to 21",
    ]
    row = InstanceSettings.objects.get()
    assert (row.personas_at_once, row.retention_days, row.queued_runs) == (8, 21, 4)


@pytest.mark.usefixtures("database")
def test_an_amount_is_audited_in_dollars_to_the_cent() -> None:
    base = load_limits({"FOOTFALL_RUN_COST_CEILING_USD": "12"})
    texts = {"run_ceiling_usd": "7.5", "day_ceiling_usd": "80"}

    change(583231, "octocat", texts, base, now=NOW)

    assert [e.detail for e in AuditEvent.objects.order_by("id")] == [
        "Cost ceiling for a run: $12.00 to $7.50",
        "Daily ceiling for this instance: $50.00 to $80.00",
    ]
    change(583231, "octocat", {"run_ceiling_usd": ""}, base, now=NOW)
    details = [e.detail for e in AuditEvent.objects.order_by("id")]
    assert (
        details[-1] == "Cost ceiling for a run: back to $12.00 from FOOTFALL_RUN_COST_CEILING_USD"
    )


def test_a_refusal_reads_as_a_sentence_with_the_page_label() -> None:
    with pytest.raises(SettingsRefused) as refused:
        parse("queued_runs", "0", persona_ids=PERSONA_IDS, organisation=True)
    assert str(refused.value) == (
        "Runs waiting in the queue must be a whole number from 1 to 999999999, not '0'."
    )


@pytest.mark.usefixtures("database")
def test_clearing_a_value_says_where_it_falls_back_to() -> None:
    base = load_limits(
        {"FOOTFALL_MAX_PERSONAS_AT_ONCE": "12", "FOOTFALL_MAX_PERSONAS_PER_RUN": "6"}
    )
    InstanceSettings.objects.create(personas_at_once=8, retention_days=21)

    changed = change(
        583231, "octocat", {"personas_at_once": "", "retention_days": ""}, base, now=NOW
    )

    assert changed == ["personas_at_once", "retention_days"]
    assert [e.detail for e in AuditEvent.objects.order_by("id")] == [
        "Personas running at once: back to 12 from FOOTFALL_MAX_PERSONAS_AT_ONCE",
        "Days runs are kept: back to the default, 14",
    ]
    row = InstanceSettings.objects.get()
    assert (row.personas_at_once, row.retention_days) == (None, None)


@pytest.mark.usefixtures("database")
def test_the_team_is_saved_on_the_instance_and_load_reads_it_back() -> None:
    Instance.objects.create(
        app_id=1,
        slug="footfall",
        client_id="x",
        owner_id=2,
        owner_login="negroni",
        organisation=True,
        created_at=NOW,
    )
    base = load_limits({})

    assert change(1, "octocat", {"team": "qa-team", "max_actions": "50"}, base, now=NOW) == [
        "team",
        "max_actions",
    ]

    assert Instance.objects.get().team == "qa-team"
    found = load(base)
    assert (found.team, found.sources["team"]) == ("qa-team", "settings")
    assert (found.max_actions, found.sources["max_actions"]) == (50, "settings")
    assert (
        AuditEvent.objects.get(detail__startswith="Team").detail
        == "Team that may sign in: none to qa-team"
    )


@pytest.mark.usefixtures("database")
def test_a_team_on_a_personal_instance_is_refused() -> None:
    Instance.objects.create(
        app_id=1,
        slug="footfall",
        client_id="x",
        owner_id=2,
        owner_login="octocat",
        organisation=False,
        created_at=NOW,
    )
    with pytest.raises(SettingsRefused, match=r"Only an organisation's instance has a team."):
        change(1, "octocat", {"team": "qa-team"}, load_limits({}), now=NOW)


def _organisation() -> None:
    Instance.objects.create(
        app_id=1,
        slug="footfall",
        client_id="x",
        owner_id=2,
        owner_login="negroni",
        organisation=True,
        created_at=NOW,
    )


@pytest.mark.usefixtures("database")
def test_a_default_personas_change_from_every_persona_names_what_was_removed() -> None:
    base = load_limits({})
    kept = PERSONA_IDS[:2]

    change(1, "octocat", {"default_personas": ",".join(kept)}, base, now=NOW)

    detail = AuditEvent.objects.get().detail
    assert len(detail) <= 200
    assert detail.startswith("Default personas: removed ")
    assert PERSONA_IDS[-1] in detail
    assert "added" not in detail


@pytest.mark.usefixtures("database")
def test_a_default_personas_change_names_what_was_added_and_what_was_removed() -> None:
    base = load_limits({})
    InstanceSettings.objects.create(default_personas=[PERSONA_IDS[0], PERSONA_IDS[1]])

    change(1, "octocat", {"default_personas": f"{PERSONA_IDS[1]},{PERSONA_IDS[2]}"}, base, now=NOW)

    assert AuditEvent.objects.get().detail == (
        f"Default personas: added {PERSONA_IDS[2]}; removed {PERSONA_IDS[0]}"
    )


@pytest.mark.usefixtures("database")
def test_clearing_the_default_personas_says_every_persona() -> None:
    InstanceSettings.objects.create(default_personas=[PERSONA_IDS[0]])

    changed = change(1, "octocat", {"default_personas": " "}, load_limits({}), now=NOW)

    assert changed == ["default_personas"]
    assert AuditEvent.objects.get().detail == "Default personas: back to every persona"
    assert InstanceSettings.objects.get().default_personas is None


@pytest.mark.usefixtures("database")
def test_default_personas_equal_to_the_effective_default_are_saved_and_say_every_persona() -> None:
    changed = change(
        1, "octocat", {"default_personas": ",".join(PERSONA_IDS)}, load_limits({}), now=NOW
    )

    assert changed == ["default_personas"]
    assert AuditEvent.objects.get().detail == "Default personas: back to every persona"
    assert InstanceSettings.objects.get().default_personas == list(PERSONA_IDS)


@pytest.mark.usefixtures("database")
def test_personas_in_a_run_can_drop_below_the_default_personas_not_set_in_settings() -> None:
    base = load_limits({})
    assert len(PERSONA_IDS) > 6

    assert change(1, "octocat", {"personas_per_run": "6"}, base, now=NOW) == ["personas_per_run"]

    assert load(base).personas_per_run == 6


@pytest.mark.usefixtures("database")
def test_no_detail_runs_past_the_audit_log_s_limit() -> None:
    long = "x" * 100
    InstanceSettings.objects.create(model=long)  # an old value of any length

    change(1, "octocat", {"model": "claude-opus-5-5"}, load_limits({}), now=NOW)

    assert len(AuditEvent.objects.get().detail) <= 200


@pytest.mark.usefixtures("database")
def test_a_team_change_alone_makes_no_settings_row() -> None:
    _organisation()

    assert change(1, "octocat", {"team": "qa-team"}, load_limits({}), now=NOW) == ["team"]

    assert not InstanceSettings.objects.exists()


def test_a_model_the_admin_cannot_choose_is_refused_without_naming_scripts() -> None:
    with pytest.raises(SettingsRefused) as refused:
        parse("model", "claude-9-9", persona_ids=PERSONA_IDS, organisation=True)
    assert "claude-opus-5-5" in str(refused.value)
    assert "fake" not in str(refused.value)


@pytest.mark.parametrize("text", ["0.001", "lots", "-2", "0", "1000.01", "1.234"])
def test_a_bad_run_ceiling_always_states_its_range(text: str) -> None:
    with pytest.raises(SettingsRefused, match=r"from 0\.01 to 1000"):
        parse("run_ceiling_usd", text, persona_ids=PERSONA_IDS, organisation=True)


def test_the_allowances_resolve_from_settings_then_their_defaults() -> None:
    base = replace(load_limits({}), run_ceiling_usd=Decimal("9.40"))
    found = resolve(None, "", base)
    assert (found.default_allowance_usd, found.allowance_cap_usd) == (
        Decimal("5.00"),
        Decimal("9.40"),
    )
    assert found.sources["default_allowance_usd"] == "default"
    assert found.sources["allowance_cap_usd"] == "default"

    row = InstanceSettings(default_allowance_usd=Decimal("3.25"), allowance_cap_usd=Decimal("7.50"))
    found = resolve(row, "", base)
    assert (found.default_allowance_usd, found.allowance_cap_usd) == (
        Decimal("3.25"),
        Decimal("7.50"),
    )
    assert found.sources["default_allowance_usd"] == "settings"
    assert found.sources["allowance_cap_usd"] == "settings"


def test_the_cap_follows_a_run_ceiling_set_in_settings() -> None:
    found = resolve(InstanceSettings(run_ceiling_usd=Decimal("8.60")), "", load_limits({}))
    assert found.allowance_cap_usd == Decimal("8.60")
    assert found.sources["allowance_cap_usd"] == "default"


@pytest.mark.parametrize("name", ["default_allowance_usd", "allowance_cap_usd"])
def test_an_allowance_setting_is_dollars_from_0_to_1000(name: str) -> None:
    for text, value in (
        ("0", Decimal("0.00")),
        ("0.5", Decimal("0.50")),
        ("1000", Decimal("1000.00")),
    ):
        assert parse(name, text, persona_ids=PERSONA_IDS, organisation=True) == value
    label = "Default allowance" if name == "default_allowance_usd" else "Highest allowance"
    for bad in ("-1", "1.234", "1000.01", "1e3"):
        with pytest.raises(SettingsRefused) as refused:
            parse(name, bad, persona_ids=PERSONA_IDS, organisation=True)
        assert str(refused.value) == (
            f"{label} must be dollars from 0 to 1000, with at most two decimal places, not {bad!r}."
        )


@pytest.mark.usefixtures("database")
def test_a_changed_allowance_is_recorded_in_the_audit_log() -> None:
    change(583231, "octocat", {"default_allowance_usd": "3.25"}, load_limits({}), now=NOW)
    [entry] = AuditEvent.objects.all()
    assert entry.action == AuditEvent.Action.SETTING_CHANGED
    assert entry.detail.startswith("Default allowance: ")
    assert "$3.25" in entry.detail


def _allowed(text: str) -> object:
    return parse("allowed_clients", text, persona_ids=PERSONA_IDS, organisation=True)


def test_allowed_clients_take_one_host_on_each_line() -> None:
    assert _allowed("claude.ai\r\nZed.example\n\n") == ["claude.ai", "zed.example"]
    assert _allowed("claude.ai, zed.example") == ["claude.ai", "zed.example"]


@pytest.mark.parametrize(
    "text",
    ["https://claude.ai", "claude.ai/x", "*.claude.ai", "localhost", "10.0.0.1", "claude.ai;x"],
)
def test_allowed_clients_refuse_what_is_not_a_host_name(text: str) -> None:
    with pytest.raises(SettingsRefused) as refused:
        _allowed(text)
    assert str(refused.value) == f"Allowed clients holds '{text}', which is not a host name."


def test_allowed_clients_refuse_a_host_listed_twice() -> None:
    with pytest.raises(SettingsRefused) as refused:
        _allowed("claude.ai\nCLAUDE.AI")
    assert str(refused.value) == "Allowed clients lists 'claude.ai' twice."


def test_allowed_clients_list_at_most_20_hosts() -> None:
    assert len(_allowed("\n".join(f"h{n}.example" for n in range(1, 21)))) == 20  # type: ignore[arg-type]
    with pytest.raises(SettingsRefused) as refused:
        _allowed("\n".join(f"h{n}.example" for n in range(1, 22)))
    assert str(refused.value) == "Allowed clients must list at most 20 hosts."


@pytest.mark.usefixtures("database")
def test_an_allowed_clients_change_names_what_was_added_and_removed() -> None:
    InstanceSettings.objects.create(allowed_clients=["zed.example"])

    change(1, "octocat", {"allowed_clients": "claude.ai"}, load_limits({}), now=NOW)

    assert (
        AuditEvent.objects.get().detail == "Allowed clients: added claude.ai; removed zed.example"
    )
    assert InstanceSettings.objects.get().allowed_clients == ["claude.ai"]


@pytest.mark.usefixtures("database")
def test_clearing_the_allowed_clients_says_any_client() -> None:
    InstanceSettings.objects.create(allowed_clients=["zed.example"])

    changed = change(1, "octocat", {"allowed_clients": " "}, load_limits({}), now=NOW)

    assert changed == ["allowed_clients"]
    assert AuditEvent.objects.get().detail == "Allowed clients: back to any client"
    assert InstanceSettings.objects.get().allowed_clients is None
    assert resolve(InstanceSettings.objects.get(), "", load_limits({})).allowed_clients == ()
