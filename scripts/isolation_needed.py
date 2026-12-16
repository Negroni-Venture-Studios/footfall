"""Whether a pull request's changes can touch what the isolation tests cover.

The isolation workflow gives this script the changed files' paths on standard input, one to a
line, as `git diff --name-only` prints them. It prints `isolation=true` or `isolation=false`
for $GITHUB_OUTPUT. The isolation tests never read the documents, the Markdown files at the top
of the repository, or the web pages' static files, so a change made only of those skips them.
Any other path runs them, and so does a change with no paths at all.
"""

import sys
from collections.abc import Iterable

SKIPPED_FOLDERS = ("docs/", "footfall/web/static/")


def needs_isolation(lines: Iterable[str]) -> bool:
    """Whether any of the paths could change what the isolation tests cover."""
    paths = [path for path in (line.strip() for line in lines) if path]
    return not paths or not all(_skipped(path) for path in paths)


def _skipped(path: str) -> bool:
    return path.startswith(SKIPPED_FOLDERS) or ("/" not in path and path.endswith(".md"))


if __name__ == "__main__":
    print(f"isolation={'true' if needs_isolation(sys.stdin) else 'false'}")
