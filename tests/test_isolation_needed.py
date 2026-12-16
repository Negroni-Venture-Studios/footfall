"""scripts/isolation_needed.py, run as the isolation workflow runs it."""

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "isolation_needed.py"


def _answer(*paths: str) -> str:
    done = subprocess.run(
        [sys.executable, "-I", str(SCRIPT)],
        input="".join(f"{path}\n" for path in paths),
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


def test_documents_and_static_files_alone_skip_isolation() -> None:
    answer = _answer(
        "docs/design.md",
        "docs/images/mockups/tokens.png",
        "footfall/web/static/footfall.css",
        "CHANGELOG.md",
    )
    assert answer == "isolation=false\n"


def test_any_other_file_runs_isolation() -> None:
    assert _answer("docs/design.md", "footfall/proxy/policy.py") == "isolation=true\n"
    assert _answer("docsx/build.py") == "isolation=true\n"


def test_markdown_inside_the_package_runs_isolation() -> None:
    assert _answer("footfall/tester/personas/low-vision.md") == "isolation=true\n"


def test_no_paths_run_isolation() -> None:
    assert _answer() == "isolation=true\n"


def test_a_quoted_path_runs_isolation() -> None:
    """git quotes a path with unusual characters. The script does not unquote it."""
    assert _answer('"docs/caf\\303\\251.md"') == "isolation=true\n"


def test_a_file_moved_into_docs_runs_isolation() -> None:
    """With renames off, git lists a moved file's old path as well as its new one."""
    assert _answer("docs/policy.py", "footfall/proxy/policy.py") == "isolation=true\n"
