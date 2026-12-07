"""The setup code: its alphabet, what is kept in the web database, and how many tries and how
long it has."""

import hashlib
import re
from datetime import UTC, datetime, timedelta

import pytest
from django.forms.models import model_to_dict

from footfall.setup_code import ALPHABET, LIFETIME, MOST_WRONG, Outcome, check, issue
from footfall.web.models import SetupCode

pytestmark = pytest.mark.usefixtures("web_database")

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


def test_a_code_is_twelve_characters_from_the_alphabet() -> None:
    code = issue(NOW)
    assert re.fullmatch(r"[2-9A-Z]{4}-[2-9A-Z]{4}-[2-9A-Z]{4}", code)
    assert set(code.replace("-", "")) <= set(ALPHABET)


def test_the_alphabet_has_no_look_alikes() -> None:
    assert not set("01ILOU") & set(ALPHABET)
    assert len(set(ALPHABET)) == len(ALPHABET) == 30


def test_only_the_hash_is_kept() -> None:
    code = issue(NOW)
    row = SetupCode.objects.get()
    assert row.code_hash == hashlib.sha256(code.replace("-", "").encode()).hexdigest()
    assert code.replace("-", "") not in repr(model_to_dict(row))


def test_a_code_typed_in_lower_case_with_spaces_is_accepted() -> None:
    code = issue(NOW)
    typed = " " + code.replace("-", " ").lower() + "\n"
    assert check(typed, NOW + timedelta(minutes=1)) is Outcome.ACCEPTED


def test_the_code_works_once() -> None:
    code = issue(NOW)
    assert check(code, NOW) is Outcome.ACCEPTED
    assert check(code, NOW) is Outcome.CLOSED


def test_the_code_stops_working_after_24_hours() -> None:
    code = issue(NOW)
    assert check(code, NOW + LIFETIME) is Outcome.CLOSED
    code = issue(NOW)
    assert check(code, NOW + LIFETIME - timedelta(seconds=1)) is Outcome.ACCEPTED


def test_the_right_code_after_ten_wrong_tries_is_refused() -> None:
    code = issue(NOW)
    for _ in range(MOST_WRONG):
        assert check("2222-2222-2222", NOW) is Outcome.WRONG
    assert check(code, NOW) is Outcome.CLOSED
    assert SetupCode.objects.get().wrong_tries == MOST_WRONG


def test_the_right_code_after_nine_wrong_tries_is_accepted() -> None:
    code = issue(NOW)
    for _ in range(MOST_WRONG - 1):
        check("2222-2222-2222", NOW)
    assert check(code, NOW) is Outcome.ACCEPTED


def test_a_character_outside_the_alphabet_is_a_wrong_try() -> None:
    issue(NOW)
    assert check("OOOO-OOOO-OOOO", NOW) is Outcome.WRONG
    assert SetupCode.objects.get().wrong_tries == 1


def test_a_new_code_replaces_the_old_one() -> None:
    old, new = issue(NOW), issue(NOW)
    assert SetupCode.objects.count() == 1
    assert check(old, NOW) is Outcome.WRONG
    assert check(new, NOW) is Outcome.ACCEPTED


def test_with_no_code_issued_every_try_is_closed() -> None:
    assert check("ABCD-EFGH-JKMN", NOW) is Outcome.CLOSED


def test_an_expired_code_is_closed_and_counts_no_wrong_try() -> None:
    issue(NOW)
    assert check("2222-2222-2222", NOW + LIFETIME) is Outcome.CLOSED
    assert SetupCode.objects.get().wrong_tries == 0


def test_a_used_code_is_closed_and_counts_no_wrong_try() -> None:
    code = issue(NOW)
    assert check(code, NOW) is Outcome.ACCEPTED
    assert check("2222-2222-2222", NOW) is Outcome.CLOSED
    assert SetupCode.objects.get().wrong_tries == 0
