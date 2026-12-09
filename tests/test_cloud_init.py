"""The droplet's cloud-init file, read as text. `cloud-init schema` checks its shape in CI."""

import re
from pathlib import Path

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
    footfall = TEXT.index('sh "$bootstrap" update')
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


def test_it_installs_the_command_and_the_latest_release_last() -> None:
    """The latest release's own footfall update checks every file, pins each image, and
    installs the footfall command itself.
    """
    last = runcmd_steps()[-1]
    lines = [line.strip() for line in last.splitlines()]
    assert lines == [
        "|",
        "set -e",
        "bootstrap=$(mktemp)",
        'curl -fsSL --retry 5 -o "$bootstrap" '
        "https://github.com/Negroni-Venture-Studios/footfall/releases/latest/download/footfall",
        'sh "$bootstrap" update',
        'rm -f "$bootstrap"',
    ]
    assert TEXT.index("systemctl restart docker") < TEXT.index('sh "$bootstrap" update')


def test_it_never_installs_a_branch() -> None:
    for text in ("--build", "FOOTFALL_REF", "raw.githubusercontent.com", "/main/"):
        assert text not in TEXT, text
