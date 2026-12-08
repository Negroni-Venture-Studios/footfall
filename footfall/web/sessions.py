"""Sessions kept in the web database, each marked with whose it is, so that ending a person's
access can end every session they hold."""

from typing import Any, Final, cast

from django.contrib.sessions.backends.db import SessionStore as DatabaseSessionStore
from django.utils import timezone

from footfall.web.models import PersonSession

PERSON: Final = "person"


class SessionStore(DatabaseSessionStore):
    @classmethod
    def get_model_class(cls) -> type[PersonSession]:
        return PersonSession

    def create_model_instance(self, data: dict[str, Any]) -> PersonSession:
        instance = cast(PersonSession, super().create_model_instance(data))
        instance.person = data.get(PERSON)
        return instance

    async def acreate_model_instance(self, data: dict[str, Any]) -> PersonSession:
        """The same for a session saved asynchronously, as the sign-in callback's is."""
        instance = cast(PersonSession, await super().acreate_model_instance(data))
        instance.person = data.get(PERSON)
        return instance


def end_sessions_of(person_id: int) -> int:
    """Delete every session of `person_id`, and return how many there were."""
    deleted, _ = PersonSession.objects.filter(person=person_id).delete()
    return deleted


def end_expired_sessions() -> int:
    """Delete every session past its end, and return how many there were. Django deletes
    none by itself, and a sign-in that is never finished leaves one."""
    deleted, _ = PersonSession.objects.filter(expire_date__lt=timezone.now()).delete()
    return deleted
