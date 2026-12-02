"""Keeping the tested app's output from acting as a workflow command."""

import pytest

from footfall.actions import no_legacy_commands


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("##[error]x", "## [error]x"),
        ("a ##[add-mask]b ##[c", "a ## [add-mask]b ## [c"),
        ("###[x", "### [x"),
        ("##[##[x", "## [## [x"),
        ("# #[ and ## [ stay", "# #[ and ## [ stay"),
    ],
)
def test_no_command_in_the_older_form_survives(text: str, shown: str) -> None:
    assert no_legacy_commands(text) == shown
    assert "##[" not in no_legacy_commands(text)
