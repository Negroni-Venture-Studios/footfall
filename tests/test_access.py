"""Who may sign in, who is an admin, and which repositories each person can read."""

import asyncio
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest

from footfall.access import AT_ONCE, Verdict, check
from footfall.github import GitHub, GitHubUnavailable
from footfall.runs.models import Instance
from tests.github_fake import FakeGitHub, client_for, github_fake

OWNER = "Negroni-Venture-Studios"
TOKEN = "ghs_fake_1"  # what the fake hands out first
MONA = 1001
READABLE = (f"{OWNER}/api", f"{OWNER}/web")


def instance(*, organisation: bool = True, team: str = "") -> Instance:
    """An instance built in memory and never saved; `check` does no database work."""
    return Instance(
        app_id=4242,
        slug="footfall-test",
        client_id="Iv23liClient",
        owner_id=9001 if organisation else 583231,
        owner_login=OWNER if organisation else "octocat",
        organisation=organisation,
        created_at=datetime(2026, 12, 7, tzinfo=UTC),
        installation_id=77,
        team=team,
    )


@pytest.fixture
def pool() -> Iterator[ThreadPoolExecutor]:
    """The access check's own threads, as `Accounts` keeps them."""
    with ThreadPoolExecutor(max_workers=AT_ONCE) as threads:
        yield threads


def stocked(fake: FakeGitHub, login: str = "mona") -> GitHub:
    """A client for `fake`, whose installation token is `TOKEN` and which holds two
    repositories that `login` can read."""
    fake.accept_installation_token(TOKEN)
    fake.repositories = list(READABLE)
    for name in READABLE:
        fake.permissions[(name, login)] = "read"
    return client_for(fake)


@pytest.mark.parametrize(
    ("membership", "team", "on_team", "expected"),
    [
        ({"state": "active", "role": "admin"}, "", False, Verdict(True, True, "", READABLE)),
        ({"state": "active", "role": "member"}, "", False, Verdict(True, False, "", READABLE)),
        (
            {"state": "pending", "role": "member"},
            "",
            False,
            Verdict(False, False, f"mona has not accepted the invitation to {OWNER}.", ()),
        ),
        (None, "", False, Verdict(False, False, f"mona is not a member of {OWNER}.", ())),
        (
            {"state": "active", "role": "billing_manager"},
            "",
            False,
            Verdict(False, False, f"mona is not a member of {OWNER}.", ()),
        ),
        (
            {"state": "active", "role": "member"},
            "testers",
            True,
            Verdict(True, False, "", READABLE),
        ),
        (
            {"state": "active", "role": "member"},
            "testers",
            False,
            Verdict(
                False,
                False,
                f"Only the owners of {OWNER} and the members of its team testers may sign in.",
                (),
            ),
        ),
        ({"state": "active", "role": "admin"}, "testers", False, Verdict(True, True, "", READABLE)),
    ],
)
async def test_an_organisations_instance(
    membership: dict[str, str] | None,
    team: str,
    on_team: bool,
    expected: Verdict,
    pool: ThreadPoolExecutor,
) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        if membership is not None:
            fake.members[(OWNER, "mona")] = membership
        if on_team:
            fake.teams[(OWNER, team, "mona")] = "active"
        assert await check(github, TOKEN, instance(team=team), MONA, "mona", pool=pool) == expected


async def test_a_member_whose_place_on_the_team_is_pending_is_refused(
    pool: ThreadPoolExecutor,
) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.teams[(OWNER, "testers", "mona")] = "pending"
        verdict = await check(github, TOKEN, instance(team="testers"), MONA, "mona", pool=pool)
    assert verdict.allowed is False
    assert verdict.repositories == ()


async def test_a_personal_instance_lets_in_its_owner_alone(pool: ThreadPoolExecutor) -> None:
    with github_fake() as fake:
        github = stocked(fake, "octocat")
        fake.permissions[(READABLE[0], "mona")] = "admin"
        personal = instance(organisation=False)
        owner = await check(github, TOKEN, personal, 583231, "octocat", pool=pool)
        stranger = await check(github, TOKEN, personal, MONA, "mona", pool=pool)
    assert owner == Verdict(True, True, "", READABLE)
    assert stranger == Verdict(False, False, "Only octocat may sign in to this instance.", ())


async def test_only_repositories_with_a_permission_are_readable(pool: ThreadPoolExecutor) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        names = [f"{OWNER}/{word}" for word in ("a-read", "b-write", "c-admin", "d-none", "e-404")]
        fake.repositories = names
        for name, permission in zip(names, ("read", "write", "admin", "none"), strict=False):
            fake.permissions[(name, "mona")] = permission
        verdict = await check(github, TOKEN, instance(), MONA, "mona", pool=pool)
    assert verdict.repositories == tuple(names[:3])


async def test_a_refused_person_costs_no_repository_calls(pool: ThreadPoolExecutor) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        await check(github, TOKEN, instance(), MONA, "mona", pool=pool)
        paths = [request.path for request in fake.requests]
    assert paths == [f"/orgs/{OWNER}/memberships/mona"]


async def test_a_person_sees_the_hundred_and_first_repository(pool: ThreadPoolExecutor) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        names = [f"{OWNER}/r{number:03d}" for number in range(101)]
        fake.repositories = names
        for name in names:
            fake.permissions[(name, "mona")] = "read"
        verdict = await check(github, TOKEN, instance(), MONA, "mona", pool=pool)
    assert verdict.repositories == tuple(names)


async def test_an_admin_is_asked_for_permissions_like_anyone_else(pool: ThreadPoolExecutor) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "admin"}
        fake.permissions[(READABLE[1], "mona")] = "none"
        verdict = await check(github, TOKEN, instance(), MONA, "mona", pool=pool)
        asked = [r.path for r in fake.requests if r.path.endswith("/permission")]
    assert verdict.repositories == (READABLE[0],)
    assert len(asked) == 2


async def test_github_not_answering_fails_the_whole_check(pool: ThreadPoolExecutor) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        fake.fail[f"/repos/{READABLE[1]}/collaborators/mona/permission"] = (503, {})
        with pytest.raises(GitHubUnavailable):
            await check(github, TOKEN, instance(), MONA, "mona", pool=pool)


def test_the_fake_holds_answers_until_eight_are_in_flight() -> None:
    """On a slow machine the eighth request can reach the fake after the first is answered.
    The fake holds every answer until eight are in flight, so the count does not depend on
    how fast the machine is."""
    with github_fake() as fake, ThreadPoolExecutor(max_workers=8) as threads:
        fake.hold_until = 8
        fake.delay = 0.1

        def ask(number: int) -> None:
            time.sleep(number * 0.15)  # slower than the delay, as a slow machine is
            address = f"{fake.url}/zen"
            try:
                with urlopen(address, timeout=5) as answer:  # noqa: S310  # the fake's own address
                    answer.read()
            except HTTPError as error:  # the fake refuses a request without a token
                error.close()  # Python 3.14 warns of an error dropped unclosed

        list(threads.map(ask, range(8)))
    assert fake.most_at_once == 8


async def test_permission_checks_run_eight_at_once(pool: ThreadPoolExecutor) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        names = [f"{OWNER}/r{number:02d}" for number in range(20)]
        fake.repositories = names
        for name in names:
            fake.permissions[(name, "mona")] = "read"
        fake.hold_until = 8
        fake.held = "/permission"
        fake.delay = 0.2  # time for a ninth to arrive, if the check sent one
        await check(github, TOKEN, instance(), MONA, "mona", pool=pool)
        assert (AT_ONCE, fake.most_at_once) == (8, 8)


async def test_permission_checks_run_eight_at_once_whatever_the_default_threads(
    pool: ThreadPoolExecutor,
) -> None:
    """A machine with few processors has a small default pool, which is not the check's."""
    loop = asyncio.get_running_loop()
    with ThreadPoolExecutor(max_workers=2) as few, github_fake() as fake:
        loop.set_default_executor(few)
        github = stocked(fake)
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        names = [f"{OWNER}/r{number:02d}" for number in range(20)]
        fake.repositories = names
        for name in names:
            fake.permissions[(name, "mona")] = "read"
        fake.hold_until = AT_ONCE
        fake.held = "/permission"
        fake.delay = 0.2  # time for one more to arrive, if the check sent it
        await check(github, TOKEN, instance(), MONA, "mona", pool=pool)
        assert fake.most_at_once == AT_ONCE


async def test_a_failure_cancels_the_checks_still_waiting(pool: ThreadPoolExecutor) -> None:
    with github_fake() as fake:
        github = stocked(fake)
        fake.members[(OWNER, "mona")] = {"state": "active", "role": "member"}
        names = [f"{OWNER}/r{number:02d}" for number in range(40)]
        fake.repositories = names
        for name in names:
            fake.permissions[(name, "mona")] = "read"
        fake.delay = 0.05
        fake.fail[f"/repos/{names[0]}/collaborators/mona/permission"] = (503, {})
        with pytest.raises(GitHubUnavailable):
            await check(github, TOKEN, instance(), MONA, "mona", pool=pool)
        await asyncio.sleep(0.5)  # long enough for any call left running to be seen
        asked = [r for r in fake.requests if r.path.endswith("/permission")]
    assert len(asked) < len(names)
