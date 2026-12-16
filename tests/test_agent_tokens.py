"""Agent tokens in the run database: making, listing, revoking, and looking them up."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from footfall import agent_tokens, spend
from footfall.agent_tokens import (
    TokenRefused,
    drop_expired,
    holds_token,
    listing,
    look_up,
    make,
    revoke,
    revoke_all,
)
from footfall.runs.models import AgentToken, AgentTokenRepository, AuditEvent, Person, Readable
from footfall.token_value import digest, new_value

pytestmark = pytest.mark.usefixtures("database")

NOW = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)
CAP = Decimal("12.00")
OCTOCAT = 583231
ALLOWANCE = "The allowance must be dollars from 0 to 12.00, with at most two decimal places, not "


def _person(github_id: int = OCTOCAT, login: str = "octocat", *, allowed: bool = True) -> Person:
    person = Person.objects.create(
        github_id=github_id, login=login, allowed=allowed, checked_at=NOW
    )
    for repository in ("acme/shop", "acme/blog"):
        Readable.objects.create(person=person, repository=repository)
    return person


def _make(person: Person, **options: object) -> int:
    fields: dict[str, object] = {
        "name": "ci-checks",
        "scope": "runs",
        "repositories": [],
        "expires": "90",
        "allowance": "",
        "digest": digest(new_value()),
        "cap": CAP,
        "default": Decimal("5.00"),
        "now": NOW,
    }
    fields.update(options)
    return make(person, **fields)  # type: ignore[arg-type]


def _audit() -> list[tuple[str, int | None, str, str]]:
    return list(
        AuditEvent.objects.order_by("id").values_list("action", "person_id", "login", "detail")
    )


def test_a_token_keeps_what_the_form_said() -> None:
    person = _person()
    made = _make(
        person,
        name="ci-checks",
        scope="runs",
        repositories=["acme/shop"],
        expires="30",
        allowance="7.50",
    )
    assert listing(person, NOW, CAP) == [
        {
            "id": made,
            "name": "ci-checks",
            "scope": "runs",
            "repositories": ["acme/shop"],
            "allowance_usd": "7.50",
            "expires_at": (NOW + timedelta(days=30)).isoformat(),
            "last_used_at": None,
        }
    ]


def test_a_token_that_never_expires_has_no_expiry_and_the_newest_comes_first() -> None:
    person = _person()
    _make(person, name="first", expires="never")
    _make(person, name="second", expires="365", now=NOW + timedelta(minutes=1))
    listed = listing(person, NOW + timedelta(minutes=2), CAP)
    assert [(one["name"], one["expires_at"]) for one in listed] == [
        ("second", (NOW + timedelta(minutes=1, days=365)).isoformat()),
        ("first", None),
    ]


def test_a_blank_allowance_is_the_default_or_the_cap() -> None:
    person = _person()
    _make(person, name="default", allowance=" ")
    _make(person, name="capped", allowance="", cap=Decimal("3.00"))
    allowances = {one["name"]: one["allowance_usd"] for one in listing(person, NOW, CAP)}
    assert allowances == {"default": "5.00", "capped": "3.00"}


def test_a_blank_allowance_takes_the_default_it_is_given() -> None:
    person = _person()
    _make(person, name="given", allowance="", cap=Decimal("7.50"), default=Decimal("3.25"))
    _make(person, name="lower", allowance="", cap=Decimal("2.10"), default=Decimal("3.25"))
    allowances = {one["name"]: one["allowance_usd"] for one in listing(person, NOW, CAP)}
    assert allowances == {"given": "3.25", "lower": "2.10"}


def test_the_listing_cuts_an_allowance_to_the_cap() -> None:
    person = _person()
    _make(person, allowance="9.00")
    assert [one["allowance_usd"] for one in listing(person, NOW, Decimal("9.40"))] == ["9.00"]
    assert [one["allowance_usd"] for one in listing(person, NOW, Decimal("4.00"))] == ["4.00"]
    assert AgentToken.objects.get().allowance_usd == Decimal("9.00")


@pytest.mark.parametrize("text", ["0", "0.00", "12"])
def test_the_allowance_is_from_0_to_the_cap(text: str) -> None:
    person = _person()
    _make(person, allowance=text)
    [token] = listing(person, NOW, CAP)
    assert Decimal(str(token["allowance_usd"])) == Decimal(text)


@pytest.mark.parametrize("text", ["12.01", "-1", "1.005", "five", "nan", "1e3", "1" * 27, "1" * 40])
def test_an_allowance_outside_0_to_the_cap_is_refused(text: str) -> None:
    person = _person()
    with pytest.raises(TokenRefused) as refused:
        _make(person, allowance=text)
    assert str(refused.value) == f"{ALLOWANCE}'{text}'."
    assert not AgentToken.objects.exists()


def test_a_read_only_token_keeps_no_allowance() -> None:
    person = _person()
    _make(person, scope="read", allowance="9")
    _make(person, name="also-read", scope="read", allowance="five")
    assert [one["allowance_usd"] for one in listing(person, NOW, CAP)] == [None, None]
    assert set(AgentToken.objects.values_list("allowance_usd", flat=True)) == {None}


@pytest.mark.parametrize("name", ["", "x" * 65, "ci checks", "ci/checks"])
def test_a_name_is_checked(name: str) -> None:
    person = _person()
    with pytest.raises(TokenRefused) as refused:
        _make(person, name=name)
    assert str(refused.value) == (
        "A token's name must be 1 to 64 letters, digits, dots, hyphens, and underscores."
    )
    assert not AgentToken.objects.exists()


def test_a_name_is_used_once_by_each_person() -> None:
    person = _person()
    _make(person, name="ci-checks")
    _make(_person(9919, "hubot"), name="ci-checks")
    _make(person, name="x" * 64)
    _make(person, name="v1.2_build-3")
    with pytest.raises(TokenRefused) as refused:
        _make(person, name="ci-checks")
    assert str(refused.value) == "You already have a token called ci-checks."
    assert AgentToken.objects.filter(person=person).count() == 3


def test_an_expired_tokens_name_can_be_used_again() -> None:
    person = _person()
    hubot = _person(9919, "hubot")
    old = _make(person, name="ci-checks", expires="30", repositories=["acme/shop"])
    theirs = _make(hubot, name="ci-checks", expires="30")
    later = NOW + timedelta(days=30)
    new = _make(person, name="ci-checks", now=later)
    assert new != old
    assert set(AgentToken.objects.values_list("id", flat=True)) == {new, theirs}
    assert not AgentTokenRepository.objects.exists()
    assert [one["name"] for one in listing(person, later, CAP)] == ["ci-checks"]
    assert [action for action, *_ in _audit()] == ["token_made"] * 3


def test_the_allowance_is_read_by_the_one_rule_in_spend() -> None:
    assert vars(agent_tokens)["allowance_of"] is spend.allowance_of


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"scope": "admin"}, "Choose what the token can do."),
        ({"expires": "7"}, "Choose when the token expires."),
        ({"repositories": ["acme/shop", "acme/secret"]}, "You cannot read acme/secret on GitHub."),
        ({"repositories": ["not a repository"]}, "You cannot read not a repository on GitHub."),
    ],
)
def test_a_forged_form_makes_no_token(options: dict[str, object], message: str) -> None:
    person = _person()
    with pytest.raises(TokenRefused) as refused:
        _make(person, **options)
    assert str(refused.value) == message
    assert not AgentToken.objects.exists()
    assert not AgentTokenRepository.objects.exists()
    assert not AuditEvent.objects.exists()


def test_making_and_revoking_go_in_the_audit_log() -> None:
    person = _person()
    made = _make(person, name="ci-checks", scope="runs")
    _make(person, name="reader", scope="read")
    revoke(person, made, NOW + timedelta(hours=1))
    assert _audit() == [
        ("token_made", OCTOCAT, "octocat", "ci-checks, start and read runs"),
        ("token_made", OCTOCAT, "octocat", "reader, read runs"),
        ("token_revoked", OCTOCAT, "octocat", "ci-checks"),
    ]
    assert [one["name"] for one in listing(person, NOW, CAP)] == ["reader"]


def test_another_persons_token_cannot_be_revoked() -> None:
    person = _person()
    other = _person(9919, "hubot")
    made = _make(person, repositories=["acme/shop"])
    with pytest.raises(TokenRefused) as refused:
        revoke(other, made, NOW)
    assert str(refused.value) == "There is no such token."
    assert AgentToken.objects.filter(id=made).exists()
    assert AgentTokenRepository.objects.filter(token_id=made).exists()
    with pytest.raises(TokenRefused):
        revoke(person, made + 1, NOW)
    assert [action for action, *_ in _audit()] == ["token_made"]


def test_a_lookup_finds_the_person_scope_repositories_and_allowance() -> None:
    person = _person()
    value = new_value()
    _make(person, digest=digest(value), allowance="7.50")
    assert look_up(digest(value), NOW) == {
        "person": OCTOCAT,
        "login": "octocat",
        "name": "ci-checks",
        "scope": "runs",
        "limited": False,
        "repositories": ["acme/blog", "acme/shop"],
        "allowance_usd": "7.50",
    }


def test_a_lookup_answers_the_tokens_name() -> None:
    person = _person()
    value = new_value()
    _make(person, name="nightly.build", digest=digest(value))
    assert look_up(digest(value), NOW)["name"] == "nightly.build"


def test_a_limited_token_reaches_what_its_owner_still_reads() -> None:
    person = _person()
    shop, both = digest(new_value()), digest(new_value())
    _make(person, name="shop", digest=shop, repositories=["acme/shop"], scope="read")
    _make(person, name="both", digest=both, repositories=["acme/shop", "acme/blog"])
    found = look_up(shop, NOW)
    assert (found["limited"], found["repositories"], found["allowance_usd"]) == (
        True,
        ["acme/shop"],
        None,
    )
    Readable.objects.filter(person=person, repository="acme/shop").delete()
    found = look_up(shop, NOW)
    assert (found["limited"], found["repositories"]) == (True, [])
    found = look_up(both, NOW)
    assert (found["limited"], found["repositories"]) == (True, ["acme/blog"])


def test_a_lookup_refuses_alike() -> None:
    person = _person()
    gone = _person(9919, "hubot", allowed=False)
    expired, refused_person = digest(new_value()), digest(new_value())
    _make(person, digest=expired, expires="30")
    _make(gone, digest=refused_person, expires="never")
    for unknown in (digest(new_value()), expired, refused_person):
        with pytest.raises(TokenRefused) as refused:
            look_up(unknown, NOW + timedelta(days=30))
        assert str(refused.value) == "That token is not valid."
    assert look_up(expired, NOW + timedelta(days=30) - timedelta(seconds=1))["person"] == OCTOCAT


def test_a_lookup_records_use_once_a_minute() -> None:
    person = _person()
    value = digest(new_value())
    made = _make(person, digest=value)

    def last_used() -> datetime | None:
        return AgentToken.objects.get(id=made).last_used_at

    look_up(value, NOW)
    assert last_used() == NOW
    look_up(value, NOW + timedelta(seconds=30))
    assert last_used() == NOW
    look_up(value, NOW + timedelta(seconds=61))
    assert last_used() == NOW + timedelta(seconds=61)
    assert listing(person, NOW, CAP)[0]["last_used_at"] == (NOW + timedelta(seconds=61)).isoformat()


def test_expired_tokens_are_dropped_and_hidden() -> None:
    person = _person()
    _make(person, name="short", expires="30", repositories=["acme/shop"])
    _make(person, name="long", expires="90")
    _make(person, name="forever", expires="never")
    later = NOW + timedelta(days=30)
    assert [one["name"] for one in listing(person, later, CAP)] == ["forever", "long"]
    assert holds_token(OCTOCAT, later)
    assert drop_expired(later) == 1
    assert set(AgentToken.objects.values_list("name", flat=True)) == {"long", "forever"}
    assert not AgentTokenRepository.objects.exists()
    assert not AuditEvent.objects.exclude(action="token_made").exists()


def test_holding_a_token_means_an_unexpired_one() -> None:
    _person()
    assert not holds_token(OCTOCAT, NOW)
    _make(Person.objects.get(github_id=OCTOCAT), expires="30")
    assert holds_token(OCTOCAT, NOW)
    assert not holds_token(OCTOCAT, NOW + timedelta(days=30))
    assert not holds_token(9919, NOW)


def test_revoking_all_records_each_token() -> None:
    person = _person()
    other = _person(9919, "hubot")
    _make(person, name="ci-checks")
    _make(person, name="nightly", scope="read")
    _make(other, name="kept")
    assert revoke_all(OCTOCAT, "octocat", NOW) == 2
    assert not AgentToken.objects.filter(person=person).exists()
    assert AgentToken.objects.filter(person=other).exists()
    assert [row for row in _audit() if row[0] == "token_revoked"] == [
        ("token_revoked", OCTOCAT, "octocat", "ci-checks, when access ended"),
        ("token_revoked", OCTOCAT, "octocat", "nightly, when access ended"),
    ]
    assert revoke_all(OCTOCAT, "octocat", NOW) == 0
