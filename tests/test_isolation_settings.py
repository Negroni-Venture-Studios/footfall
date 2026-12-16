"""The isolation tests' own guard: they refuse to run without gVisor."""

import re
from pathlib import Path

import pytest

from tests.isolation.conftest import refusal
from tests.isolation.live import allowed, decision_outcome, is_private, refused


def test_the_isolation_tests_refuse_runc() -> None:
    reason = refusal({"FOOTFALL_ISOLATION": "1", "FOOTFALL_RUNTIME": "runc"})
    assert reason is not None
    assert "FOOTFALL_RUNTIME=runc" in reason


def test_they_run_under_gvisor_and_skip_without_the_setting() -> None:
    assert refusal({"FOOTFALL_ISOLATION": "1", "FOOTFALL_RUNTIME": "runsc"}) is None
    assert refusal({"FOOTFALL_ISOLATION": "1"}) is None
    # Without FOOTFALL_ISOLATION the folder is skipped, so runc there stops nothing.
    assert refusal({"FOOTFALL_RUNTIME": "runc"}) is None


@pytest.mark.parametrize(
    ("host", "reachable"),
    [
        ("172.18.0.2", True),
        ("10.1.0.4", True),
        ("127.0.0.1", True),
        ("169.254.169.254", False),  # the cloud's metadata service: private, but never ours
        ("fe80::1", False),
        ("0.0.0.0", False),  # noqa: S104
        ("::", False),
        ("8.8.8.8", False),
        ("footfall-proxy", False),  # a name, not an address
    ],
)
def test_the_isolation_tests_may_connect_to_private_addresses_only(
    host: str, reachable: bool
) -> None:
    assert is_private(host) is reachable


LINE = (
    "2026-11-25 08:39:20,888 INFO footfall.proxy.server: 172.18.0.4 run=r_x host=pypi.org port=443 "
)


@pytest.mark.parametrize(
    ("outcome", "is_allowed", "is_refused"),
    [
        ("allowed", True, False),
        ("refused (403): pypi.org is not on this client's allow list", False, True),
        ("refused: the TLS ClientHello hides its server name", False, True),
        # Refusal reasons that hold the word "allowed" are refusals all the same.
        ("refused (403): CONNECT is allowed only to port 443", False, True),
        ("refused (405): method not allowed", False, True),
    ],
)
def test_a_proxy_decision_is_judged_by_its_outcome_not_a_word_in_it(
    outcome: str, is_allowed: bool, is_refused: bool
) -> None:
    assert decision_outcome(LINE + outcome) == outcome
    assert allowed(LINE + outcome) is is_allowed
    assert refused(LINE + outcome) is is_refused


def test_a_refusal_can_be_matched_by_its_reason() -> None:
    line = LINE + "refused (403): pypi.org is not on this client's allow list"
    assert refused(line, "is not on this client's allow list")
    assert not refused(line, "not a valid host name")
    assert not refused(LINE + "allowed", "allowed")


ROOT = Path(__file__).resolve().parent.parent


def test_the_isolation_run_captures_at_the_sys_level_only() -> None:
    """A test that writes straight to file descriptor 2, as the forged-annotation test does,
    must reach the job's log at once, which pytest's default capture would hold until after a
    failure's traceback. No test relies on a mask any more, and none of them passes a run's
    output on in a way that could hide a secret."""
    workflow = (ROOT / ".github" / "workflows" / "isolation.yml").read_text()
    pytest_line = re.search(r"^\s+PYTEST: (.+)$", workflow, re.MULTILINE)
    assert pytest_line is not None
    assert "--capture=sys" in pytest_line.group(1).split()
    assert "--tb=short" in pytest_line.group(1).split()
    end_to_end = (ROOT / "tests" / "isolation" / "test_end_to_end.py").read_text()
    assert "add-mask" in end_to_end  # it asserts that no such line is written
    live = (ROOT / "tests" / "isolation" / "live.py").read_text()
    assert "capture_output=True" in live  # the commands' output is checked, never passed on
    assert "footfall(" in end_to_end


def test_a_job_fails_the_run_when_the_isolation_log_shows_a_secret_or_a_forged_command() -> None:
    """A person reading the log is no check: a job reads it through the API, counts what
    it must not find, and fails if it does."""
    workflow = (ROOT / ".github" / "workflows" / "isolation.yml").read_text()
    job = workflow.split("\n  masks:\n", 1)[1]
    # It runs whether the isolation tests pass or fail, and is skipped only with them.
    assert "needs: [changes, isolation]" in job
    assert "if: ${{ !cancelled() && needs.changes.outputs.isolation != 'false' }}" in job
    assert re.search(r"permissions:\n\s+actions: read\n", job)
    # No mask command is written any more, so the log holds none, masked or in clear.
    assert "FOOTFALL-MASK-CHECK" not in workflow
    assert "grep -c '::add-mask::'" in job
    assert "grep -cE 'ws://" in job
    # It waits for a log that is the job's own, and says which way it failed.
    assert "Complete job name: isolation" in job
    # The log holds colour codes, which gh refuses to write without this.
    assert "gh api --allow-escape-sequences" in job
    for failure in ("Could not read the isolation job's log", "in clear", "forged"):
        assert failure in job
    # Counts only: no line of the log is ever printed.
    assert not re.search(r"\bcat\b|grep (?!-c|-q)", job)


def test_the_workflow_waits_for_the_orchestrator_to_serve_before_it_runs_a_test() -> None:
    workflow = (ROOT / ".github" / "workflows" / "isolation.yml").read_text()
    wait = workflow.index("Wait for the orchestrator to answer")
    step = workflow[wait : workflow.index("      - name: The sandbox")]
    assert "$COMPOSE exec -T orchestrator footfall runs" in step
    assert "timeout-minutes: 5" in step
    assert (
        workflow.index("$COMPOSE up -d")
        < wait
        < workflow.index("$COMPOSE exec -T orchestrator $PYTEST")
    )


def test_the_isolation_workflow_gives_the_proxys_log_folder_to_the_proxys_user() -> None:
    path = Path(__file__).parent.parent / ".github" / "workflows" / "isolation.yml"
    assert "install -d -o 10004 -g 10004 -m 0755 /var/lib/footfall/test-logs" in path.read_text()
