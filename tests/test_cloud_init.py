"""The droplet's cloud-init file, read as text. `cloud-init schema` checks its shape in CI.

Its last step, the bootstrap that installs Footfall, also runs here under dash, with fakes of
`curl` and `sh` first on PATH. A release on GitHub is a folder that scripts/release_files.sh
writes, which the `curl` fake serves.
"""

import hashlib
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TEXT = (ROOT / "deploy" / "cloud-init.yaml").read_text()


def test_it_is_cloud_config() -> None:
    assert TEXT.startswith("#cloud-config\n")


def test_it_makes_the_32_gib_disk_limit_for_runs() -> None:
    assert "fallocate -l 32G /var/lib/footfall-runs.ext4" in TEXT
    assert "mkfs.ext4 -q -F /var/lib/footfall-runs.ext4" in TEXT
    fstab = "/var/lib/footfall-runs.ext4 /var/lib/footfall-runs ext4 loop,nodev,nosuid 0 0"
    assert fstab in TEXT
    assert "noexec" not in TEXT
    assert "chown root:root /var/lib/footfall-runs\n" in TEXT
    assert "chmod 0700 /var/lib/footfall-runs\n" in TEXT


def test_the_disk_is_formatted_only_when_it_holds_no_ext4() -> None:
    guard = (
        '    if [ "$(blkid -o value -s TYPE /var/lib/footfall-runs.ext4 || true)"'
        ' != "ext4" ]; then\n'
        "      mkfs.ext4 -q -F /var/lib/footfall-runs.ext4\n"
        "    fi\n"
    )
    assert guard in TEXT
    assert TEXT.count("mkfs.ext4") == 1


def test_the_backing_file_is_made_private_on_every_run() -> None:
    """A first run that died after fallocate must not leave the file with its default mode."""
    create, after = TEXT.split("    if [ ! -e /var/lib/footfall-runs.ext4 ]; then\n", 1)[1].split(
        "\n    fi\n", 1
    )
    assert "fallocate -l 32G /var/lib/footfall-runs.ext4" in create
    assert "chmod 0600" not in create
    assert "    chmod 0600 /var/lib/footfall-runs.ext4\n" in after
    assert after.index("chmod 0600") < after.index("mkfs.ext4")


def test_the_firewall_and_disk_come_before_the_installs() -> None:
    """One failed install stops the steps after it, so the safeguards run first."""
    firewall = TEXT.index("ufw --force enable")
    ssh = TEXT.index("systemctl try-reload-or-restart ssh")
    disk = TEXT.index("mkfs.ext4")
    docker = TEXT.index("download.docker.com")
    gvisor = TEXT.index("runsc install")
    footfall = TEXT.index('sh "$bootstrap/footfall" update')
    assert firewall < ssh < disk < docker < gvisor < footfall


def test_it_adds_2_gib_of_swap() -> None:
    assert "filename: /swapfile" in TEXT
    assert "size: 2147483648" in TEXT
    assert "maxsize: 2147483648" in TEXT


def test_the_firewall_allows_only_ssh_and_the_web() -> None:
    assert re.findall(r"ufw allow (\S+)", TEXT) == ["22/tcp", "80/tcp", "443"]
    assert "ufw default deny incoming" in TEXT and "ufw --force enable" in TEXT


def test_ssh_takes_keys_only_and_comes_first() -> None:
    assert "ssh_pwauth: false" in TEXT
    assert "/etc/ssh/sshd_config.d/10-footfall.conf" in TEXT
    assert "PasswordAuthentication no" in TEXT and "KbdInteractiveAuthentication no" in TEXT


def test_docker_and_gvisor_come_from_their_own_repositories() -> None:
    assert "https://download.docker.com/linux/ubuntu" in TEXT
    assert "https://storage.googleapis.com/gvisor/releases" in TEXT
    assert "runsc install" in TEXT


def test_it_installs_git_because_the_footfall_command_clones_with_it() -> None:
    """`footfall update --build` clones the repository, so the droplet needs git."""
    packages = re.search(r"^packages:\n((?:  - .*\n)+)", TEXT, re.MULTILINE)
    assert packages
    assert "  - git\n" in packages[1]
    assert "  - gnupg\n" in packages[1]  # gVisor's key is added with gpg --dearmor


def test_it_turns_on_unattended_upgrades() -> None:
    assert "  - unattended-upgrades\n" in TEXT
    assert "/etc/apt/apt.conf.d/20auto-upgrades" in TEXT
    assert 'APT::Periodic::Update-Package-Lists "1";' in TEXT
    assert 'APT::Periodic::Unattended-Upgrade "1";' in TEXT


def test_it_holds_no_secret() -> None:
    lines = [line for line in TEXT.splitlines() if "PasswordAuthentication" not in line]
    assert not re.search(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]", "\n".join(lines))


def runcmd_steps() -> list[str]:
    """Each step of runcmd, from its `  - ` to the next, without the comments between them."""
    steps = TEXT.split("\nruncmd:\n", 1)[1].split("\n  - ")
    return [
        "\n".join(line for line in step.splitlines() if not line.startswith("  #"))
        for step in steps[1:]
    ]


SHELL = shutil.which("dash") or "sh"
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
RELEASES = "https://github.com/Negroni-Venture-Studios/footfall/releases"
DIGESTS = {
    "footfall": "sha256:" + "a" * 64,
    "footfall-browsers": "sha256:" + "b" * 64,
    "footfall-python3.13": "sha256:" + "c" * 64,
    "footfall-node26": "sha256:" + "d" * 64,
}
# curl logs its arguments. GitHub's latest release is wherever FAKE_LATEST says it redirects.
# A release's files are in FAKE_RELEASES/<tag>/, and a file that is not there is a 404.
FAKE_CURL = """#!/bin/sh
echo "curl $*" >> "$FAKE_LOG"
out=
prev=
for url; do
  [ "$prev" != -o ] || out=$url
  prev=$url
done
case $url in
  */releases/latest)
    [ -z "$FAKE_LATEST_FAILS" ] || { echo 'curl: (6) Could not resolve host' >&2; exit 6; }
    printf '%s' "$FAKE_LATEST"
    ;;
  */releases/download/*/*)
    rest=${url#*/releases/download/}
    file=$FAKE_RELEASES/${rest%%/*}/${rest#*/}
    [ -f "$file" ] || { echo 'curl: (22) The requested URL returned error: 404' >&2; exit 22; }
    cp "$file" "$out"
    ;;
  *) exit 22 ;;
esac
"""
# The bootstrap's run of the command: what it ran, and the checksum of the file it ran.
FAKE_SH = """#!/bin/sh
echo "sh $* $(sha256sum "$1" | cut -d ' ' -f 1)" >> "$FAKE_LOG"
exit "$FAKE_UPDATE_STATUS"
"""


def bootstrap_script() -> str:
    last = runcmd_steps()[-1]
    assert last.startswith("|\n")
    return textwrap.dedent(last.split("\n", 1)[1])


class Droplet:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.fakes = tmp_path / "fakes"
        self.fakes.mkdir()
        for name, body in (("curl", FAKE_CURL), ("sh", FAKE_SH)):
            (self.fakes / name).write_text(body)
            (self.fakes / name).chmod(0o755)
        self.temp = tmp_path / "tmp"
        self.temp.mkdir()
        self.logfile = tmp_path / "fake.log"
        self.logfile.write_text("")
        self.releases = tmp_path / "releases"

    def publish(self, tag: str = "v0.3.0") -> Path:
        folder = self.releases / tag
        result = subprocess.run(
            [
                SHELL,
                str(ROOT / "scripts" / "release_files.sh"),
                str(folder),
                *(f"{name}={digest}" for name, digest in DIGESTS.items()),
            ],
            capture_output=True,
            text=True,
            env={"PATH": SYSTEM_PATH, "LC_ALL": "C"},
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        return folder

    def run(
        self,
        latest: str = f"{RELEASES}/tag/v0.3.0",
        latest_fails: bool = False,
        update_status: int = 0,
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [SHELL, "-c", bootstrap_script()],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{self.fakes}:{SYSTEM_PATH}",
                "LC_ALL": "C",
                "TMPDIR": str(self.temp),
                "FAKE_LOG": str(self.logfile),
                "FAKE_LATEST": latest,
                "FAKE_LATEST_FAILS": "1" if latest_fails else "",
                "FAKE_RELEASES": str(self.releases),
                "FAKE_UPDATE_STATUS": str(update_status),
            },
            check=False,
            timeout=30,
        )

    def lines(self, command: str) -> list[str]:
        return [x for x in self.logfile.read_text().splitlines() if x.startswith(command + " ")]

    def leftovers(self) -> list[Path]:
        return list(self.temp.iterdir())


@pytest.fixture
def droplet(tmp_path: Path) -> Droplet:
    return Droplet(tmp_path)


def test_it_installs_the_latest_release_last() -> None:
    assert TEXT.index("systemctl restart docker") < TEXT.index('sh "$bootstrap/footfall" update')
    assert 'sh "$bootstrap/footfall" update' in runcmd_steps()[-1]


def test_the_bootstrap_runs_the_latest_releases_command_once_it_matches(droplet: Droplet) -> None:
    droplet.publish()
    result = droplet.run()
    assert result.returncode == 0, result.stderr
    command = hashlib.sha256((ROOT / "deploy" / "footfall").read_bytes()).hexdigest()
    ran = droplet.lines("sh")
    assert len(ran) == 1
    assert ran[0].startswith(f"sh {droplet.temp}/")
    assert ran[0].endswith(f"/footfall update {command}")
    curls = droplet.lines("curl")
    looked_up = [line for line in curls if line.endswith(f" {RELEASES}/latest")]
    assert len(looked_up) == 1
    assert " --head " in looked_up[0]
    assert "-fsSL" in looked_up[0]
    assert " --write-out %{url_effective} " in looked_up[0]
    fetched = sorted(line.rsplit(" ", 1)[1] for line in curls if "/download/" in line)
    assert fetched == [
        f"{RELEASES}/download/v0.3.0/deploy.sha256",
        f"{RELEASES}/download/v0.3.0/footfall",
    ]
    assert droplet.leftovers() == []


def test_a_command_that_does_not_match_its_checksum_never_runs(droplet: Droplet) -> None:
    folder = droplet.publish()
    with (folder / "footfall").open("a") as command:
        command.write("echo changed on the way\n")
    result = droplet.run()
    assert result.returncode != 0
    assert droplet.lines("sh") == []
    assert "does not match" in result.stderr
    assert droplet.leftovers() == []


@pytest.mark.parametrize("missing", ["footfall", "deploy.sha256"])
def test_a_release_without_its_command_or_checksums_stops(droplet: Droplet, missing: str) -> None:
    (droplet.publish() / missing).unlink()
    result = droplet.run()
    assert result.returncode != 0
    assert droplet.lines("sh") == []
    assert droplet.leftovers() == []


@pytest.mark.parametrize(
    "latest", [RELEASES, f"{RELEASES}/latest", f"{RELEASES}/tag/", f"{RELEASES}/tag/v0.3.0/x"]
)
def test_no_latest_release_stops_before_any_download(droplet: Droplet, latest: str) -> None:
    droplet.publish()
    result = droplet.run(latest=latest)
    assert result.returncode != 0
    assert "Could not find Footfall's latest release on GitHub." in result.stderr
    assert [line for line in droplet.lines("curl") if "/download/" in line] == []
    assert droplet.lines("sh") == []
    assert droplet.leftovers() == []


def test_a_failed_lookup_stops_before_any_download(droplet: Droplet) -> None:
    droplet.publish()
    result = droplet.run(latest_fails=True)
    assert result.returncode != 0
    assert [line for line in droplet.lines("curl") if "/download/" in line] == []
    assert droplet.lines("sh") == []
    assert droplet.leftovers() == []


def test_a_failed_update_fails_the_step_and_leaves_nothing(droplet: Droplet) -> None:
    droplet.publish()
    result = droplet.run(update_status=1)
    assert result.returncode != 0
    assert len(droplet.lines("sh")) == 1
    assert droplet.leftovers() == []


def test_it_never_installs_a_branch() -> None:
    for text in ("--build", "FOOTFALL_REF", "raw.githubusercontent.com", "/main/"):
        assert text not in TEXT, text
