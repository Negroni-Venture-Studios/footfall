"""Keeping the tested app's output from acting as a workflow command in a GitHub Actions log.

The runner reads a step's output for workflow commands: `::command::` at the start of a line,
and the older `##[command]` anywhere in one. Text that can come from the code under test is
stripped of the characters that show nothing and passed through `no_legacy_commands` before
Footfall prints it, so that it is shown as text and never read as a command.

Footfall registers no secret with `::add-mask::`. Its output reaches a job log through
`docker compose logs`, which prefixes each line, so a mask command written there would print
the secret it was meant to hide. The secrets stay out of the output instead.
"""

import re

__all__ = ["no_legacy_commands"]

# Unicode's default-ignorable code points (DerivedCoreProperties.txt): characters that show
# nothing, some of which cleaning keeps, such as the Mongolian variation selectors and the
# Hangul fillers.
_IGNORABLE = (
    "\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
    "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3"
    "\U0001d173-\U0001d17a\U000e0000-\U000e0fff"
)
# The older form of a workflow command, `##[`, which the runner looks for anywhere in a line,
# with any characters that show nothing between its own, which a comparison could skip.
_LEGACY_COMMAND = re.compile(f"#[{_IGNORABLE}]*#[{_IGNORABLE}]*\\[")


def no_legacy_commands(text: str) -> str:
    """`text` with every `##[` broken, so that the runner finds no command in the older form.

    The runner looks for `##[` anywhere in a line of a step's output, in a comparison that
    can skip characters that show nothing, so text that can come from the code under test is
    stripped of those first, and then passed through this, before Footfall prints it. A
    `##[` with default-ignorable characters between its own, which stripping keeps, is
    broken too, and loses them.
    """
    return _LEGACY_COMMAND.sub("## [", text)
