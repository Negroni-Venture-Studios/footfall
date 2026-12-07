"""`footfall doctor` in the dev stack, under gVisor.

The orchestrator's service starts a check run through the real runner: a probe app in a test
container, then the browsers, which open the probe's page. Only the proxy lets the probe reach
`example.com`, and nothing reaches `1.1.1.1` or the metadata address. The host's checks, of the
disk, the memory limits and the certificate, are in `deploy/footfall` and are not part of what
the container prints.
"""

import pytest

from footfall.orchestrator.doctor import SANDBOX_NAMES
from tests.isolation.live import WORKSPACES, ProxyLog, allowed, footfall

pytestmark = pytest.mark.isolation


def test_footfall_doctor_passes_every_sandbox_check_under_gvisor(proxy_log: ProxyLog) -> None:
    done = footfall("doctor", timeout=600)
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-4000:]
    lines = done.stdout.splitlines()
    assert [line.split(": ")[0] for line in lines] == [f"ok    {name}" for name in SANDBOX_NAMES]
    # The check run's workspace is gone, which the orchestrator deletes as the run ends.
    assert [p.name for p in WORKSPACES.iterdir() if p.name.startswith("r_")] == []
    # The proxy let the probe through to example.com, and to no other host.
    decisions = proxy_log.all_decisions()
    assert any("host=example.com" in line.split() and allowed(line) for line in decisions)
    assert not [
        line for line in decisions if allowed(line) and "host=example.com" not in line.split()
    ]
