"""The recorded run that the documentation's screenshots show: Footfall reads it as it reads
the orchestrator's replies, it holds only those replies, and it holds nothing private."""

import re

from footfall.orchestrator.instance_settings import LABELS
from tests.screenshot_fixture import FIXTURE, RUN_ID, load

EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PRIVATE = ("aallan", "footfall-trial")
KEY_END = re.compile(r"ends in (\w+)")


def test_footfall_reads_the_fixture_as_it_reads_a_reply() -> None:
    recorded = load()
    assert recorded.page.run.id == RUN_ID
    assert recorded.page.run.mode == "full"
    assert recorded.page.run.repository == "Negroni-Venture-Studios/tiny-tasks"
    assert recorded.page.run.started_by_login == "octocat"
    assert RUN_ID in [line.id for line in recorded.runs]
    assert {line.started_by_login for line in recorded.runs} == {"octocat"}
    # The setup code, the App's creation, and its installation come before anyone signs in.
    assert {entry.login for entry in recorded.audit.entries} == {"octocat", ""}
    assert {person.login for person in recorded.settings.people} == {"octocat"}


def test_the_fixture_holds_only_the_replies() -> None:
    """The framed run page shows no tester's screenshot, so the fixture keeps none."""
    files = sorted(path.name for path in FIXTURE.rglob("*") if path.is_file())
    assert files == ["audit.json", "run.json", "runs.json", "settings.json"]


def test_the_fixture_holds_nothing_private() -> None:
    for path in FIXTURE.rglob("*.json"):
        text = path.read_text(encoding="utf-8")
        assert not EMAIL.search(text), path.name
        for word in PRIVATE:
            assert word not in text, f"{word} in {path.name}"
        assert set(KEY_END.findall(text)) <= {"wxyz"}, path.name
    key = load().settings.key
    assert key is not None and key.last4 == "wxyz"


def test_settings_shows_footfalls_defaults() -> None:
    settings = load().settings
    assert settings.values
    for name, value in settings.values.items():
        assert value.source == "default", name
        assert value.set == "", name
    assert {person.ceiling_set for person in settings.people} == {""}


def test_the_audit_log_agrees_with_settings() -> None:
    """The newest change the audit log shows to each value ends where Settings shows it."""
    recorded = load()
    shown = {LABELS[name]: value.value for name, value in recorded.settings.values.items()}
    shown |= {f"ceiling for {p.login}": f"${p.ceiling_usd}" for p in recorded.settings.people}
    newest: dict[str, str] = {}
    for entry in sorted(recorded.audit.entries, key=lambda entry: entry.id):
        if entry.action == "setting_changed":
            label, change = entry.detail.split(": ", 1)
            newest[label] = change.rsplit(" to ", 1)[1]
    assert newest
    for label, value in newest.items():
        assert value == shown[label], label


def test_the_fixture_is_small() -> None:
    files = [path for path in FIXTURE.rglob("*") if path.is_file()]
    assert all(path.stat().st_size < 500 * 1024 for path in files)
    assert sum(path.stat().st_size for path in files) < 2 * 1024 * 1024
