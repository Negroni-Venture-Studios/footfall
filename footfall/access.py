"""Who may sign in, who is an admin, and which repositories a person can read.

`check` asks GitHub with the installation's token. It does no database work and keeps
nothing: the caller saves the verdict.
"""

import asyncio
import functools
from concurrent.futures import Executor
from dataclasses import dataclass
from typing import Final

from footfall.github import GitHub
from footfall.runs.models import Instance

__all__ = ["AT_ONCE", "InstallationGone", "Verdict", "check"]

AT_ONCE: Final = 8  # permission checks in flight at once, the size of the caller's pool


class InstallationGone(Exception):
    """GitHub no longer lets the App act: `deleted` is true when the installation is gone for
    good, false when it is suspended. `reason` is for the person on the page."""

    def __init__(self, reason: str, *, deleted: bool) -> None:
        super().__init__(reason)
        self.reason = reason
        self.deleted = deleted


@dataclass(frozen=True)
class Verdict:
    """Whether the person may sign in and whether they are an admin; why not, when they may
    not; and the repositories they can read, as `owner/name`, in the order GitHub listed them."""

    allowed: bool
    admin: bool
    reason: str
    repositories: tuple[str, ...]


def _refused(reason: str) -> Verdict:
    return Verdict(False, False, reason, ())


async def _standing(github: GitHub, token: str, instance: Instance, login: str) -> tuple[bool, str]:
    """Whether `login` is an admin of an organisation's instance, and why they may not sign in,
    or an empty reason when they may."""
    owner = instance.owner_login
    member = await asyncio.to_thread(github.membership, token, owner, login)
    if member is None or member.role not in ("admin", "member"):
        return False, f"{login} is not a member of {owner}."
    if member.state == "pending":
        return False, f"{login} has not accepted the invitation to {owner}."
    if member.role == "admin":
        return True, ""
    if instance.team and not await asyncio.to_thread(
        github.on_team, token, owner, instance.team, login
    ):
        return False, (
            f"Only the owners of {owner} and the members of its team {instance.team} may sign in."
        )
    return False, ""


async def check(
    github: GitHub,
    token: str,
    instance: Instance,
    person_id: int,
    login: str,
    *,
    pool: Executor,
) -> Verdict:
    """Whether `login`, GitHub's person `person_id`, may sign in to `instance`, and what they
    can read. Raises `GitHubUnavailable` if GitHub does not answer; no partial list is made.

    The permission calls run on `pool`, which the caller keeps for them with `AT_ONCE`
    threads, so that no machine runs more than that many at once, and none fewer."""
    if instance.organisation:
        admin, reason = await _standing(github, token, instance, login)
        if reason:
            return _refused(reason)
    elif person_id == instance.owner_id:
        admin = True
    else:
        return _refused(f"Only {instance.owner_login} may sign in to this instance.")
    names = await asyncio.to_thread(github.repositories, token)
    loop = asyncio.get_running_loop()
    # Each check takes at most `AT_ONCE` places in the pool's queue, so that a sign-in waits
    # behind no more of an hourly check's calls than that.
    slots = asyncio.Semaphore(AT_ONCE)

    async def permission(name: str) -> str:
        async with slots:
            call = functools.partial(github.permission, token, name, login)
            return await loop.run_in_executor(pool, call)

    # A failed call cancels the ones still waiting. The first error is raised as itself, so
    # that a caller catches `GitHubUnavailable` as it would from any other call.
    try:
        async with asyncio.TaskGroup() as group:
            asked = [group.create_task(permission(name)) for name in names]
    except ExceptionGroup as failed:
        raise failed.exceptions[0] from None
    readable = tuple(
        name
        for name, level in zip(names, (task.result() for task in asked), strict=True)
        if level != "none"
    )
    return Verdict(True, admin, "", readable)
