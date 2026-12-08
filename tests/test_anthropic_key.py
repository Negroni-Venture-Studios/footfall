"""The Anthropic key on the orchestrator's volume."""

import logging
import stat
from pathlib import Path

import pytest

from footfall import anthropic_key
from footfall.anthropic_key import KEY_FILE, KeyRefused, read, save
from footfall.keyfiles import write_key

KEY = "sk-ant-test-abcdefghijklmnopqrstuvwxyz"


def test_a_key_pasted_with_white_space_around_it_is_kept_without_it(tmp_path: Path) -> None:
    keys = tmp_path / "keys"
    assert save(keys, f"  {KEY}\n") == "wxyz"
    assert (keys / KEY_FILE).read_text() == KEY
    assert stat.S_IMODE((keys / KEY_FILE).stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "text",
    ["a" * 19, "a" * 257, "sk-ant-test-abc def-ghijklmnop", "sk-ant-test-abcdefghijklmnopé"],
)
def test_a_key_of_the_wrong_shape_is_refused_and_not_written(tmp_path: Path, text: str) -> None:
    keys = tmp_path / "keys"
    with pytest.raises(KeyRefused) as caught:
        save(keys, text)
    assert str(caught.value) == (
        "An Anthropic key is 20 to 256 letters, digits, hyphens, and underscores."
    )
    assert not (keys / KEY_FILE).exists()


def test_the_file_wins_over_the_environment(tmp_path: Path) -> None:
    save(tmp_path / "keys", KEY)
    environ = {"ANTHROPIC_API_KEY": "sk-ant-test-from-the-environment"}
    assert read(tmp_path / "keys", environ) == (KEY, "settings")


def test_the_environment_serves_when_there_is_no_file(tmp_path: Path) -> None:
    environ = {"ANTHROPIC_API_KEY": "sk-ant-test-from-the-environment"}
    assert read(tmp_path / "keys", environ) == ("sk-ant-test-from-the-environment", "environment")


def test_no_file_and_no_environment_is_no_key(tmp_path: Path) -> None:
    assert read(tmp_path / "keys", {}) is None
    assert read(tmp_path / "keys", {"ANTHROPIC_API_KEY": ""}) is None


def test_an_unusable_key_file_is_no_key_and_its_text_is_never_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    keys = tmp_path / "keys"
    save(keys, KEY)
    (keys / KEY_FILE).chmod(0o644)
    with caplog.at_level(logging.DEBUG):
        assert read(keys, {}) is None
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert str(keys / KEY_FILE) in errors[0].getMessage()
    assert "0644" in errors[0].getMessage()
    assert KEY not in caplog.text
    assert "abcdefghij" not in caplog.text


def test_an_unusable_file_does_not_fall_back_to_the_environment(tmp_path: Path) -> None:
    keys = tmp_path / "keys"
    save(keys, KEY)
    (keys / KEY_FILE).chmod(0o644)
    assert read(keys, {"ANTHROPIC_API_KEY": "sk-ant-test-from-the-environment"}) is None


def test_a_file_that_holds_text_of_the_wrong_shape_is_no_key_and_is_not_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_key(tmp_path / "keys", KEY_FILE, "not a key at all, with spaces in it")
    with caplog.at_level(logging.DEBUG):
        assert read(tmp_path / "keys", {}) is None
    assert "with spaces" not in caplog.text
    assert anthropic_key.KEY_FILE in caplog.text


def test_a_key_folder_that_cannot_be_looked_at_is_no_key_and_is_logged(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "plain").write_text("a file, not a folder")
    keys = tmp_path / "plain" / "keys"
    with caplog.at_level(logging.DEBUG):
        assert read(keys, {"ANTHROPIC_API_KEY": "sk-ant-test-from-the-environment"}) is None
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert str(keys) in errors[0].getMessage()
    assert "sk-ant-test" not in caplog.text
