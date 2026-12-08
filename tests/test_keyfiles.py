"""The orchestrator's key files: the App's private key, client secret and webhook secret."""

import os
import stat
from pathlib import Path

import pytest

from footfall.keyfiles import KeyFileError, KeyFileMissing, read_key, write_key


def test_a_key_file_is_written_with_mode_0600_in_a_folder_with_mode_0700(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "github-app.pem", "PEM TEXT")
    assert stat.S_IMODE((tmp_path / "keys").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "keys" / "github-app.pem").stat().st_mode) == 0o600
    assert read_key(tmp_path / "keys", "github-app.pem") == "PEM TEXT"


def test_writing_a_key_again_replaces_it(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "k", "first")
    write_key(tmp_path / "keys", "k", "second")
    assert read_key(tmp_path / "keys", "k") == "second"
    assert [p.name for p in (tmp_path / "keys").iterdir()] == ["k"]


def test_a_key_file_others_can_read_is_refused(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "k", "text")
    (tmp_path / "keys" / "k").chmod(0o644)
    with pytest.raises(KeyFileError, match="mode"):
        read_key(tmp_path / "keys", "k")


def test_a_folder_others_can_enter_is_refused(tmp_path: Path) -> None:
    (tmp_path / "keys").mkdir()
    (tmp_path / "keys").chmod(0o755)
    with pytest.raises(KeyFileError, match="folder"):
        write_key(tmp_path / "keys", "k", "text")
    assert list((tmp_path / "keys").iterdir()) == []


def test_a_link_in_place_of_a_key_file_is_refused(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "real", "text")
    (tmp_path / "keys" / "k").symlink_to(tmp_path / "keys" / "real")
    with pytest.raises(KeyFileError):
        read_key(tmp_path / "keys", "k")
    with pytest.raises(KeyFileError):
        write_key(tmp_path / "keys", "k", "other")
    assert read_key(tmp_path / "keys", "real") == "text"


def test_a_missing_key_file_is_an_error_that_names_it(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "other", "text")
    with pytest.raises(KeyFileError, match=r"github-app\.pem"):
        read_key(tmp_path / "keys", "github-app.pem")


def test_a_stale_temporary_file_of_the_old_name_does_not_stop_a_write(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "k", "first")
    (tmp_path / "keys" / f".k.{os.getpid()}.tmp").write_text("left by a crash")
    write_key(tmp_path / "keys", "k", "second")
    assert read_key(tmp_path / "keys", "k") == "second"


def test_a_pipe_in_place_of_a_key_file_is_refused_without_blocking(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "other", "text")
    os.mkfifo(tmp_path / "keys" / "k", 0o600)
    with pytest.raises(KeyFileError, match="regular"):
        read_key(tmp_path / "keys", "k")


def test_a_missing_key_file_is_missing(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "one", "text")
    with pytest.raises(KeyFileMissing) as caught:
        read_key(tmp_path / "keys", "another")
    assert isinstance(caught.value, KeyFileError)
    assert "another" in str(caught.value) and "is missing" in str(caught.value)
