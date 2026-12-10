"""The footfall command for the host, run as the droplet runs it.

The script runs under dash when this machine has it, since Ubuntu's sh is dash. Fakes of
`id`, `docker`, `curl`, `getent`, `git`, `install`, `chown`, `flock`, `sleep`, `sync`, and
`sha256sum` come first on PATH. Each logs its arguments and prints what the real tool prints.
FOOTFALL_HOME and FOOTFALL_BIN point into tmp_path, so nothing here touches /opt, /usr/local, or
/var/lib.
A release on GitHub is a folder that scripts/release_files.sh writes, which the `curl` fake
serves.
"""

import os
import pty
import re
import shutil
import stat
import subprocess
from collections.abc import Mapping
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "deploy" / "footfall"
SHELL = shutil.which("dash") or "sh"
# What the fakes run for the real tools. macOS keeps sha256sum in /sbin.
SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
REAL_SHA256SUM = shutil.which("sha256sum", path=SYSTEM_PATH) or "sha256sum"

DOMAIN = "footfall.example"
V4 = "192.0.2.10"
V6 = "2001:db8::10"
CODE = "H4R7P2KX9M3T"
COMMIT = "9f3c1a7be2d4056a8b1e7c3d5f9a0b2c4e6d8f13"
TAG = "build-9f3c1a7be2d4"
REGISTRY = "ghcr.io/negroni-venture-studios"
IMAGES = {
    "footfall": ("images/footfall", "1"),
    "footfall-browsers": ("images/browsers", "2"),
    "footfall-python3.13": ("images/python", "3"),
    "footfall-node26": ("images/node", "4"),
}
OLD_COMMIT = "0123456789abcdef0123456789abcdef01234567"
OLD_TAG = "build-0123456789ab"
RELEASES = "https://github.com/Negroni-Venture-Studios/footfall/releases"
VERSION = "0.3.0"
RELEASE = "v0.3.0"
LATEST = f"{RELEASES}/tag/{RELEASE}"
DIGESTS = {
    "footfall": "sha256:" + "a" * 64,
    "footfall-browsers": "sha256:" + "b" * 64,
    "footfall-python3.13": "sha256:" + "c" * 64,
    "footfall-node26": "sha256:" + "d" * 64,
}
# What a later release publishes, so that a test can tell its pins from the installed ones.
NEWER_DIGESTS = {
    "footfall": "sha256:" + "e" * 64,
    "footfall-browsers": "sha256:" + "f" * 64,
    "footfall-python3.13": "sha256:" + "1" * 64,
    "footfall-node26": "sha256:" + "2" * 64,
}
PINS = {
    "footfall": "FOOTFALL_IMAGE_PIN",
    "footfall-browsers": "FOOTFALL_BROWSERS_PIN",
    "footfall-python3.13": "FOOTFALL_PYTHON_PIN",
    "footfall-node26": "FOOTFALL_NODE_PIN",
}
ASSETS = (
    "compose.yaml",
    "Caddyfile",
    "footfall",
    "deploy.sha256",
    *(f"{name}.digest" for name in DIGESTS),
)


BUILD_ENV = f"FOOTFALL_VERSION={OLD_TAG}\nFOOTFALL_REF=main\nFOOTFALL_COMMIT={OLD_COMMIT}\n"


def release_env(version: str = VERSION, digests: Mapping[str, str] = DIGESTS) -> str:
    """version.env as update writes it for a release: the version and each image's pin."""
    pins = "".join(f"{PINS[name]}=@{digests[name]}\n" for name in IMAGES)
    return f"FOOTFALL_VERSION={version}\n{pins}"


# What each fake does. Each one logs its name and arguments first.
PRELUDE = '#!/bin/sh\nprintf \'%s %s\\n\' "${0##*/}" "$*" >> "$FAKE_LOG"\n'
FAKES = {
    "id": '[ "$1" = "-u" ] && echo "${FAKE_UID:-0}"\n',
    # With FAKE_CHOWN_FAILS, a chown of the new footfall command fails, as a full disk might.
    "chown": """\
case "$*" in
  *footfall.new) [ -z "${FAKE_CHOWN_FAILS:-}" ] || exit 1 ;;
esac
""",
    "hostname": 'echo "${FAKE_HOSTNAME:-footfall.example}"\n',
    # The mount of the runs' disk, as `findmnt --noheadings --output FSTYPE,SIZE,AVAIL` prints it.
    "findmnt": """\
[ -z "${FAKE_NO_MOUNT:-}" ] || exit 1
printf '%s %s %s\\n' "${FAKE_FSTYPE:-ext4}" 8G 7.6G
""",
    # `df -P -k /`: a header and a line, with the free kibibytes in the fourth column.
    "df": """\
printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n'
printf '/dev/vda1 62914560 1000 %s 3%% /\\n' "${FAKE_FREE_KIB:-41943040}"
""",
    "install": "exit 0\n",
    "sleep": "exit 0\n",
    "sync": "exit 0\n",
    "sha256sum": 'exec "$REAL_SHA256SUM" "$@"\n',
    "flock": '[ -z "${FAKE_LOCK_HELD:-}" ]\n',
    # curl without -f exits 0 on any answer and prints the status after the body. GitHub's
    # latest release is wherever FAKE_LATEST says it redirects. Only a curl that follows the
    # redirect and writes out the address it ended at learns it. Any other gets back the address
    # it asked for. A release's files are in FAKE_RELEASES/<tag>/, and a file that is not there
    # is a 404.
    "curl": """\
out=
prev=
for url; do
  [ "$prev" != --output ] || out=$url
  prev=$url
done
case $url in
  */releases/latest)
    [ -z "${FAKE_LATEST_FAILS:-}" ] || { echo 'curl: (6) Could not resolve host' >&2; exit 6; }
    ended=$url
    case " $* " in *" --location "*) ended=$FAKE_LATEST ;; esac
    case " $* " in *" --write-out %{url_effective} "*) ;; *) ended=$url ;; esac
    printf '%s' "$ended"
    exit 0
    ;;
  */releases/download/*/*)
    rest=${url#*/releases/download/}
    file=$FAKE_RELEASES/${rest%%/*}/${rest#*/}
    printf 'folder %s\\n' "$(ls -ld "${out%/*}" | cut -c 1-10)" >> "$FAKE_LOG"
    if [ -f "$file" ]; then
      cp "$file" "$out"
      exit 0
    fi
    echo 'curl: (22) The requested URL returned error: 404' >&2
    exit 22
    ;;
  */health)
    [ -z "${FAKE_CERTIFICATE_BAD:-}" ] || { echo 'curl: (60) certificate problem' >&2; exit 60; }
    # The web process starts after the stack: FAKE_HEALTH_LATE tries fail first.
    tries=$(cat "$FAKE_LOG.health-tries" 2>/dev/null || echo 0)
    echo $((tries + 1)) > "$FAKE_LOG.health-tries"
    if [ "$tries" -lt "${FAKE_HEALTH_LATE:-0}" ]; then
      echo 'curl: (7) Failed to connect' >&2
      exit 7
    fi
    printf 'ok'
    exit 0
    ;;
  */ipv4/address) body=${FAKE_V4:-}; code=${FAKE_V4_STATUS:-} ;;
  */ipv6/address) body=${FAKE_V6:-}; code=${FAKE_V6_STATUS:-} ;;
  *) body=; code=404 ;;
esac
if [ -z "$code" ]; then
  if [ -n "$body" ]; then code=200; else code=404; fi
fi
[ "$code" = 200 ] || body=
printf '%s\\n%s' "$body" "$code"
""",
    # `getent ahosts*` prints each address three times. A name it does not know prints nothing
    # and exits 2. glibc answers ahostsv6 for a name with only A records with mapped addresses.
    "getent": """\
family=$1
name=$2
# A literal address, or a name the test lists: glibc answers with the canonical form.
canonical=$(awk -v n="$name" '$1 == n { print $2 }' "$FAKE_LITERALS")
if [ -n "$canonical" ]; then
  for kind in STREAM DGRAM RAW; do printf '%-15s %s\\n' "$canonical" "$kind"; done
  exit 0
fi
case $name in *:*) exit 2 ;; esac
answers=$(awk -v n="$name" '$1 == n { print $2 }' "$FAKE_DNS")
[ -n "$answers" ] || exit 2
v4=$(echo "$answers" | grep -v : || true)
v6=$(echo "$answers" | grep : || true)
if [ "$family" = ahostsv4 ]; then
  list=$v4
else
  list=$v6
  if [ -z "$list" ]; then
    list=$(echo "$v4" | sed 's/^/::ffff:/')
  fi
fi
[ -n "$list" ] || exit 2
for addr in $list; do
  printf '%-15s STREAM %s\\n' "$addr" "$name"
  printf '%-15s DGRAM\\n' "$addr"
  printf '%-15s RAW\\n' "$addr"
done
""",
    "git": """\
case $1 in
  clone)
    for target; do :; done
    mkdir -p "$target/deploy" "$target/images/footfall" "$target/images/browsers" \\
      "$target/images/python" "$target/images/node"
    [ -z "${FAKE_CLONE_FAILS:-}" ] || exit 128
    cp "$FAKE_DEPLOY/compose.yaml" "$FAKE_DEPLOY/Caddyfile" \\
      "$FAKE_DEPLOY/footfall" "$target/deploy/"
    [ -z "${FAKE_MISSING_DEPLOY:-}" ] || rm -f "$target/deploy/$FAKE_MISSING_DEPLOY"
    ;;
  -C) [ -z "${FAKE_REVPARSE_FAILS:-}" ] || exit 128; echo "$FAKE_COMMIT" ;;
esac
""",
    "docker": """\
id() { printf 'sha256:%064d\\n' 0 | tr 0 "$1"; }
case $1 in
  build)
    for tag in "$@"; do
      case $tag in
        */"$FAKE_FAILING_BUILD":*) [ -z "$FAKE_FAILING_BUILD" ] || exit 1 ;;
      esac
    done
    ;;
  pull)
    for ref; do :; done
    case $ref in
      */"$FAKE_FAILING_PULL":*) [ -z "$FAKE_FAILING_PULL" ] || exit 1 ;;
    esac
    ;;
  image)
    for ref; do :; done
    case $ref in
      */"$FAKE_MISSING_IMAGE":*) [ -z "$FAKE_MISSING_IMAGE" ] || exit 1 ;;
    esac
    case $ref in
      */footfall:*) id 1 ;;
      */footfall-browsers:*) id 2 ;;
      */footfall-python3.13:*) id 3 ;;
      */footfall-node26:*) id 4 ;;
      *) exit 1 ;;
    esac
    ;;
  inspect)
    for name; do :; done
    if [ "$name" = "${FAKE_NO_MEMORY_LIMIT:-}" ]; then echo 0; exit 0; fi
    echo 536870912
    ;;
  compose)
    case "$*" in
      *"up -d --remove-orphans") [ -z "${FAKE_UP_FAILS:-}" ] ;;
      *"exec -T orchestrator footfall doctor")
        echo 'ok    gVisor runs the test containers'
        [ -z "${FAKE_SANDBOX_FAILS:-}" ] || { echo 'FAIL  The browsers start: no'; exit 1; }
        ;;
      *"exec -T orchestrator footfall runs") [ -z "${FAKE_ORCHESTRATOR_DOWN:-}" ] ;;
      *"exec -T web footfall setup-code" | *"exec web footfall setup-code")
        # The web process makes its database as it starts: FAKE_WEB_NOT_READY tries fail first.
        tries=$(cat "$FAKE_LOG.web-tries" 2>/dev/null || echo 0)
        echo $((tries + 1)) > "$FAKE_LOG.web-tries"
        if [ "$tries" -lt "${FAKE_WEB_NOT_READY:-0}" ]; then
          echo 'footfall setup-code: the web database is not ready yet' >&2
          exit 1
        fi
        if [ -n "${FAKE_APP_EXISTS:-}" ]; then
          echo "$FAKE_APP_EXISTS"
          exit 3
        fi
        echo "$FAKE_CODE"
        ;;
    esac
    ;;
esac
""",
}


class Host:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.home = tmp_path / "opt" / "footfall"
        self.bin = tmp_path / "bin"
        self.fakes = tmp_path / "fakes"
        self.logfile = tmp_path / "fake.log"
        self.bin.mkdir()
        self.fakes.mkdir()
        self.logfile.write_text("")
        for name, body in FAKES.items():
            fake = self.fakes / name
            fake.write_text(PRELUDE + body)
            fake.chmod(0o755)

    def path(self, name: str) -> Path:
        return self.home / name

    def log(self) -> str:
        return self.logfile.read_text()

    def lines(self, command: str) -> list[str]:
        return [x for x in self.log().splitlines() if x.startswith(command + " ")]

    def env_file(self) -> dict[str, str]:
        text = self.path("footfall.env").read_text()
        return dict(line.split("=", 1) for line in text.splitlines())

    @property
    def code_printed(self) -> str:
        return CODE

    def compose(self, *words: str) -> str:
        home = self.home
        return (
            f"docker compose --project-name footfall --project-directory {home} "
            f"--file {home}/compose.yaml --env-file {home}/footfall.env "
            f"--env-file {home}/version.env {' '.join(words)}"
        )

    def publish(self, tag: str = RELEASE, digests: Mapping[str, str] = DIGESTS) -> Path:
        """A release on GitHub with this tag, as the release workflow attaches its files."""
        folder = self.tmp / "releases" / tag
        result = subprocess.run(
            [
                SHELL,
                str(ROOT / "scripts" / "release_files.sh"),
                str(folder),
                *(f"{name}={digest}" for name, digest in digests.items()),
            ],
            capture_output=True,
            text=True,
            env={"PATH": SYSTEM_PATH, "LC_ALL": "C"},
            check=False,
            timeout=30,
        )
        assert result.returncode == 0, result.stderr
        return folder

    def install_previous(self, env: bool = True, release: str | None = None) -> None:
        """What an earlier update and setup left: the files, as a set. With a release, its
        version.env is that release's, with the four pins.
        """
        self.home.mkdir(parents=True, exist_ok=True)
        files = {
            "compose.yaml": ("old compose\n", 0o644),
            "Caddyfile": ("old caddyfile\n", 0o644),
            "version.env": (
                release_env(release) if release else BUILD_ENV,
                0o644,
            ),
        }
        if env:
            files["footfall.env"] = (
                f"FOOTFALL_DOMAIN={DOMAIN}\nFOOTFALL_SERVER_ADDRESSES={V4}\n"
                "FOOTFALL_SECRET_KEY=" + "ab" * 32 + "\n",
                0o600,
            )
        for name, (text, mode) in files.items():
            (self.home / name).write_text(text)
            (self.home / name).chmod(mode)
        (self.home / "src").mkdir(exist_ok=True)
        (self.home / "src" / "marker").write_text("old\n")
        (self.bin / "footfall").write_text("#!/bin/sh\necho old\n")
        (self.bin / "footfall").chmod(0o755)

    def snapshot(self) -> dict[str, tuple[bytes, int]]:
        found = {}
        for folder in (self.home, self.bin):
            for item in sorted(folder.rglob("*")):
                if item.name == ".lock":
                    continue
                mode = stat.S_IMODE(item.stat().st_mode)
                data = item.read_bytes() if item.is_file() else b""
                found[str(item)] = (data, mode)
        return found

    def run(
        self,
        *args: str,
        stdin: str = "",
        v4: str | None = V4,
        v6: str | None = V6,
        meta_v6: str | None = None,
        v6_status: str = "",
        dns_v4: list[str] | None = None,
        dns_v6: list[str] | None = None,
        env: Mapping[str, str] | None = None,
        failing_build: str = "",
        uid: int = 0,
        lock_held: bool = False,
        orchestrator_down: bool = False,
        clone_fails: bool = False,
        stdin_fd: int | None = None,
        latest: str = LATEST,
    ) -> subprocess.CompletedProcess[str]:
        domain = stdin.strip().lower() or DOMAIN
        answers = (dns_v4 if dns_v4 is not None else [v4] if v4 else []) + (
            dns_v6 if dns_v6 is not None else [v6] if v6 else []
        )
        dns = self.tmp / "dns"
        dns.write_text("".join(f"{domain} {address}\n" for address in answers))
        literals = self.tmp / "literals"
        literals.write_text(f"{meta_v6 or v6} {v6}\n" if v6 else "")
        deploy = self.tmp / "deploy"
        if not deploy.exists():
            deploy.mkdir()
            for name in ("compose.yaml", "Caddyfile", "footfall"):
                shutil.copy(ROOT / "deploy" / name, deploy / name)
        full = {
            "PATH": f"{self.fakes}:/usr/bin:/bin",
            "LC_ALL": "C",
            "FOOTFALL_HOME": str(self.home),
            "FOOTFALL_BIN": str(self.bin),
            "FAKE_LOG": str(self.logfile),
            "FAKE_UID": str(uid),
            "FAKE_V4": v4 or "",
            "FAKE_V6": meta_v6 or v6 or "",
            "FAKE_V6_STATUS": v6_status,
            "FAKE_LITERALS": str(literals),
            "FAKE_DNS": str(dns),
            "FAKE_DEPLOY": str(deploy),
            "FAKE_COMMIT": COMMIT,
            "FAKE_CODE": CODE,
            "FAKE_FAILING_BUILD": failing_build,
            "FAKE_LOCK_HELD": "1" if lock_held else "",
            "FAKE_ORCHESTRATOR_DOWN": "1" if orchestrator_down else "",
            "FAKE_CLONE_FAILS": "1" if clone_fails else "",
            "FAKE_LATEST": latest,
            "FAKE_RELEASES": str(self.tmp / "releases"),
            "FAKE_FAILING_PULL": "",
            "FAKE_MISSING_IMAGE": "",
            "REAL_SHA256SUM": REAL_SHA256SUM,
            **(env or {}),
        }
        return subprocess.run(
            [SHELL, str(SCRIPT), *args],
            input=None if stdin_fd is not None else stdin,
            stdin=stdin_fd,
            capture_output=True,
            text=True,
            env=full,
            cwd=self.tmp,
            check=False,
            timeout=30,
        )

    def setup(self, domain: str = DOMAIN, **kwargs: object) -> subprocess.CompletedProcess[str]:
        if not (self.home / "version.env").exists():
            self.install_previous(env=False)
        return self.run("setup", stdin=domain + "\n", **kwargs)  # type: ignore[arg-type]


@pytest.fixture
def host(tmp_path: Path) -> Host:
    return Host(tmp_path)


def test_the_script_is_executable_and_starts_with_set_eu() -> None:
    assert stat.S_IMODE(SCRIPT.stat().st_mode) == 0o755
    lines = SCRIPT.read_text().splitlines()
    assert lines[0] == "#!/bin/sh"
    assert "set -eu" in lines


def test_setup_writes_the_domain_the_addresses_and_a_key(host: Host) -> None:
    result = host.setup()
    assert result.returncode == 0, result.stderr
    env = host.env_file()
    assert env["FOOTFALL_DOMAIN"] == "footfall.example"
    assert env["FOOTFALL_SERVER_ADDRESSES"] == "192.0.2.10,2001:db8::10"
    assert re.fullmatch(r"[0-9a-f]{64}", env["FOOTFALL_SECRET_KEY"])
    assert stat.S_IMODE(host.path("footfall.env").stat().st_mode) == 0o600
    assert "https://footfall.example/setup" in result.stdout
    assert host.code_printed in result.stdout
    expected = (
        "Open https://footfall.example/setup and type this setup code. "
        f"It works once, within 24 hours.\n\n    {CODE}\n"
    )
    assert result.stdout == expected
    assert not host.path("footfall.env.new").exists()


def test_setup_reads_the_addresses_from_the_metadata_service(host: Host) -> None:
    host.setup()
    base = "http://169.254.169.254/metadata/v1/interfaces/public/0"
    assert any(line.endswith(f"{base}/ipv4/address") for line in host.lines("curl"))
    assert any(line.endswith(f"{base}/ipv6/address") for line in host.lines("curl"))


def test_setup_compares_the_metadata_ipv6_address_in_its_canonical_form(host: Host) -> None:
    """DigitalOcean gives the address in full and in capitals. DNS answers are compressed."""
    result = host.setup(
        v6="2001:db8::10",
        meta_v6="2001:0DB8:0000:0000:0000:0000:0000:0010",
        dns_v6=["2001:db8::10"],
    )
    assert result.returncode == 0, result.stderr
    assert host.env_file()["FOOTFALL_SERVER_ADDRESSES"] == "192.0.2.10,2001:db8::10"
    assert "getent ahostsv6 2001:0DB8:0000:0000:0000:0000:0000:0010" in host.log()


def test_setup_refuses_an_ipv6_address_that_getent_cannot_read(host: Host) -> None:
    host.install_previous(env=False)
    (host.tmp / "literals").write_text("")
    result = host.run("setup", stdin="footfall.example\n", meta_v6="2001:XYZ::1", v6=None)
    assert result.returncode == 1
    assert "metadata service" in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


@pytest.mark.parametrize(
    "body", ["localhost", "192.0.2.1", "::ffff:192.0.2.1", "2001:db8::10\nextra", "x" * 300, "1:2"]
)
def test_an_ipv6_body_that_is_not_an_ipv6_literal_is_refused(host: Host, body: str) -> None:
    host.install_previous(env=False)
    # The fake getent would turn any of these into ::1, as glibc does for a name or a literal.
    result = host.run("setup", stdin="footfall.example\n", v6="::1", meta_v6=body)
    assert result.returncode == 1
    assert "metadata service" in result.stderr
    assert "x" * 65 not in result.stderr
    assert "extra" not in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


def test_a_mapped_ipv4_address_from_getent_is_refused_as_the_droplets_ipv6(host: Host) -> None:
    """All hex and colons, so it passes the literal check. The fake getent echoes a listed
    literal in the form the test gives; it does not print glibc's `::ffff:192.0.2.1`."""
    host.install_previous(env=False)
    result = host.run(
        "setup", stdin="footfall.example\n", v6="::ffff:c000:201", meta_v6="::ffff:c000:201"
    )
    assert result.returncode == 1
    assert "metadata service" in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


@pytest.mark.parametrize("status", ["500", "503", "403"])
def test_only_a_404_means_the_droplet_has_no_ipv6(host: Host, status: str) -> None:
    result = host.setup(v6_status=status, dns_v4=[V4], dns_v6=[])
    assert result.returncode == 1
    assert "metadata service" in result.stderr
    assert status in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


def test_a_metadata_service_that_cannot_be_reached_stops_setup(host: Host) -> None:
    host.install_previous(env=False)
    broken = host.fakes / "curl"
    broken.write_text(PRELUDE + "exit 7\n")
    result = host.run("setup", stdin="footfall.example\n")
    assert result.returncode == 1
    assert "metadata service" in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


def test_setup_with_only_an_ipv4_address_writes_it_alone(host: Host) -> None:
    result = host.setup(v6=None, dns_v4=[V4], dns_v6=[])
    assert result.returncode == 0, result.stderr
    assert host.env_file()["FOOTFALL_SERVER_ADDRESSES"] == V4


def test_a_droplet_without_ipv6_accepts_a_domain_with_only_an_a_record(host: Host) -> None:
    """glibc answers `getent ahostsv6` for such a name with ::ffff:192.0.2.10. That is no AAAA."""
    result = host.setup(v6=None, dns_v4=[V4], dns_v6=[])
    assert result.returncode == 0, result.stderr
    probe = subprocess.run(
        [str(host.fakes / "getent"), "ahostsv6", DOMAIN],
        env={
            "FAKE_LOG": str(host.logfile),
            "FAKE_DNS": str(host.tmp / "dns"),
            "PATH": "/usr/bin:/bin",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert f"::ffff:{V4}" in probe.stdout  # the fake answers as glibc does


def test_setup_refuses_a_domain_with_an_address_that_is_not_the_droplets(host: Host) -> None:
    result = host.setup(v6=None, dns_v4=["192.0.2.10", "198.51.100.7"], dns_v6=[])
    assert result.returncode == 1
    assert "198.51.100.7" in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


def test_setup_needs_an_aaaa_record_when_the_droplet_has_ipv6(host: Host) -> None:
    result = host.setup(dns_v4=[V4], dns_v6=[])
    assert result.returncode == 1
    assert V6 in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


def test_setup_refuses_an_aaaa_record_that_is_not_the_droplets(host: Host) -> None:
    result = host.setup(dns_v4=[V4], dns_v6=["2001:db8::99"])
    assert result.returncode == 1
    assert "2001:db8::99" in result.stderr
    assert not host.path("footfall.env").exists()


def test_setup_refuses_an_aaaa_record_for_a_droplet_without_ipv6(host: Host) -> None:
    result = host.setup(v6=None, dns_v4=[V4], dns_v6=["2001:db8::99"])
    assert result.returncode == 1
    assert "2001:db8::99" in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


def test_setup_names_the_droplets_address_when_the_domain_does_not_resolve(host: Host) -> None:
    result = host.setup(dns_v4=[], dns_v6=[])
    assert result.returncode == 1
    assert V4 in result.stderr
    assert V6 in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


def test_setup_stops_when_the_metadata_service_gives_no_ipv4_address(host: Host) -> None:
    result = host.setup(v4=None, dns_v4=[V4])
    assert result.returncode == 1
    assert "IPv4" in result.stderr
    assert not host.path("footfall.env").exists()


def test_running_setup_again_keeps_the_secret_key(host: Host) -> None:
    host.setup()
    first = host.env_file()["FOOTFALL_SECRET_KEY"]
    result = host.setup("other.example")
    assert result.returncode == 0, result.stderr
    lines = host.path("footfall.env").read_text().splitlines()
    assert sorted(line.split("=")[0] for line in lines) == [
        "FOOTFALL_DOMAIN",
        "FOOTFALL_SECRET_KEY",
        "FOOTFALL_SERVER_ADDRESSES",
    ]
    assert host.env_file()["FOOTFALL_SECRET_KEY"] == first
    assert host.env_file()["FOOTFALL_DOMAIN"] == "other.example"


def test_setup_offers_the_current_domain_and_an_empty_answer_keeps_it(host: Host) -> None:
    host.setup()
    result = host.run("setup", stdin="\n")
    assert result.returncode == 0, result.stderr
    assert "Domain name for Footfall [footfall.example]: " in result.stderr
    assert host.env_file()["FOOTFALL_DOMAIN"] == "footfall.example"


def test_setup_lower_cases_the_domain(host: Host) -> None:
    result = host.setup("Footfall.Example")
    assert result.returncode == 0, result.stderr
    assert host.env_file()["FOOTFALL_DOMAIN"] == "footfall.example"


@pytest.mark.parametrize(
    "answer",
    [
        "x",
        "-x.example",
        "x-.example",
        "x..example",
        "http://x.example",
        "x.example/setup",
        "x example",
        "x.example.",
        ".x.example",
        "a" * 64 + ".example",
        "",
    ],
)
def test_setup_refuses_a_domain_that_is_not_a_host_name(host: Host, answer: str) -> None:
    result = host.setup(answer, dns_v4=[V4], dns_v6=[V6])
    assert result.returncode == 1
    assert "host name" in result.stderr
    assert not host.path("footfall.env").exists()
    assert host.lines("curl") == []
    assert "compose" not in host.log()


def test_setup_accepts_a_label_of_63_characters(host: Host) -> None:
    result = host.setup("a" * 63 + ".example")
    assert result.returncode == 0, result.stderr


def test_setup_refuses_when_footfall_is_not_installed(host: Host) -> None:
    result = host.run("setup", stdin="footfall.example\n")
    assert result.returncode == 1
    assert "Footfall is not installed. Run sudo footfall update first." in result.stderr
    assert not host.path("footfall.env").exists()
    assert "docker" not in host.log()


def test_setup_and_update_refuse_to_run_without_root(host: Host) -> None:
    host.install_previous(env=False)
    host.publish()
    setup = host.run("setup", stdin="footfall.example\n", uid=1000)
    update = host.run("update", "--build", env={"FOOTFALL_REF": "main"}, uid=1000)
    release = host.run("update", uid=1000)
    for result in (setup, update, release):
        assert result.returncode == 1
        assert "root" in result.stderr
    assert not host.path("footfall.env").exists()
    for command in ("git", "docker", "curl", "flock"):
        assert host.lines(command) == []


def test_setup_and_update_refuse_while_another_holds_the_lock(host: Host) -> None:
    host.install_previous(env=False)
    before = host.snapshot()
    host.publish()
    setup = host.run("setup", stdin="footfall.example\n", lock_held=True)
    update = host.run("update", "--build", env={"FOOTFALL_REF": "main"}, lock_held=True)
    release = host.run("update", lock_held=True)
    for result in (setup, update, release):
        assert result.returncode == 1
        assert "Another setup or update is running." in result.stderr
    assert len(host.lines("flock")) == 3
    for command in ("git", "docker", "curl", "install", "chown", "sha256sum"):
        assert host.lines(command) == []
    assert host.snapshot() == before


def test_the_lock_is_the_lock_file_in_the_home_folder(host: Host) -> None:
    host.setup()
    assert host.lines("flock") == ["flock -n 9"]
    assert host.path(".lock").exists()


def test_setup_makes_the_folders_with_their_owners_and_modes(host: Host) -> None:
    result = host.setup()
    assert result.returncode == 0, result.stderr
    assert host.lines("install") == [
        "install -d -o root -g root -m 0755 /var/lib/footfall",
        "install -d -o 10001 -g 10001 -m 0750 /var/lib/footfall/workspaces",
        "install -d -o 10001 -g 10001 -m 0700 /var/lib/footfall/data",
        "install -d -o 10002 -g 10002 -m 0700 /var/lib/footfall/web",
        "install -d -o 10001 -g 10003 -m 2750 /var/lib/footfall/results",
        "install -d -o 10005 -g 10005 -m 0700 /var/lib/footfall-caddy",
        "install -d -o 10005 -g 10005 -m 0700 /var/lib/footfall-caddy/data",
        "install -d -o 10005 -g 10005 -m 0700 /var/lib/footfall-caddy/config",
    ]


def test_setup_starts_the_stack_after_the_folders_and_waits_for_the_orchestrator(
    host: Host,
) -> None:
    result = host.setup()
    assert result.returncode == 0, result.stderr
    log = host.log()
    up = host.compose("up -d --remove-orphans")
    assert up in log
    assert log.index("install -d -o 10005 -g 10005 -m 0700 /var/lib/footfall-caddy/config") < (
        log.index(up)
    )
    assert log.index(up) < log.index(host.compose("exec -T orchestrator footfall runs"))
    assert log.index(host.compose("exec -T orchestrator footfall runs")) < log.index(
        host.compose("exec -T web footfall setup-code")
    )
    assert "exec -T orchestrator footfall setup-code" not in log
    assert host.lines("sleep") == []


def test_setup_asks_the_web_process_again_until_it_gives_a_code(host: Host) -> None:
    result = host.setup(env={"FAKE_WEB_NOT_READY": "3"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.count(CODE) == 1
    assert host.lines("docker").count(host.compose("exec -T web footfall setup-code")) == 4
    assert len(host.lines("sleep")) == 3
    # While it waits, what the web container says goes nowhere.
    assert "not ready" not in result.stderr


def test_setup_says_where_to_change_the_apps_addresses_once_the_app_exists(host: Host) -> None:
    # This covers deploy/footfall passing setup-code's lines through to its output;
    # tests/test_cli.py proves what setup-code prints.
    lines = [
        "The GitHub App exists, so there is no setup code. If the domain has changed, change "
        "the App's addresses on GitHub at https://github.com/settings/apps/footfall-test",
        "The App's addresses on footfall.example are:",
        "  Homepage URL: https://footfall.example",
        "  Callback URL: https://footfall.example/signin/callback",
        "  Setup URL: https://footfall.example/setup/installed",
        "  Webhook URL: https://footfall.example/github/webhook",
    ]
    result = host.setup(env={"FAKE_APP_EXISTS": "\n".join(lines)})
    assert result.returncode == 0, result.stderr
    for line in lines:
        assert line in result.stdout
    assert "Webhook URL: https://" in result.stdout
    assert "Open https://" not in result.stdout
    assert "setup code. It works once" not in result.stdout
    assert host.lines("docker").count(host.compose("exec -T web footfall setup-code")) == 1
    assert host.lines("sleep") == []


def test_setup_waits_up_to_60_seconds_for_a_setup_code(host: Host) -> None:
    result = host.setup(env={"FAKE_WEB_NOT_READY": "1000"})
    assert result.returncode == 1
    assert "The web process gave no setup code within 60 seconds." in result.stderr
    assert "docker logs footfall-web" in result.stderr
    assert len(host.lines("sleep")) == 60
    assert host.lines("docker").count(host.compose("exec -T web footfall setup-code")) == 61
    assert CODE not in result.stdout + result.stderr


def test_setup_waits_up_to_60_seconds_for_the_orchestrator(host: Host) -> None:
    result = host.setup(orchestrator_down=True)
    assert result.returncode == 1
    assert "did not answer within 60 seconds" in result.stderr
    assert len(host.lines("sleep")) == 60
    assert "setup-code" not in host.log()
    assert CODE not in result.stdout + result.stderr


def test_the_secrets_stay_out_of_standard_error_the_log_and_other_files(host: Host) -> None:
    result = host.setup()
    key = host.env_file()["FOOTFALL_SECRET_KEY"]
    assert CODE not in result.stderr
    assert key not in result.stdout + result.stderr + host.log()
    for item in host.tmp.rglob("*"):
        if item.is_file() and item != host.path("footfall.env") and item != host.logfile:
            text = item.read_bytes()
            assert key.encode() not in text, item
            assert CODE.encode() not in text, item


@pytest.mark.parametrize(
    "env",
    [{}, {"FOOTFALL_REF": ""}],
)
def test_update_needs_a_ref_and_build(host: Host, env: dict[str, str]) -> None:
    result = host.run("update", "--build", env=env)
    assert result.returncode == 2
    assert "Set FOOTFALL_REF to a branch and add --build." in result.stderr


def test_update_without_build_exits_2(host: Host) -> None:
    result = host.run("update", env={"FOOTFALL_REF": "main"})
    assert result.returncode == 2
    assert result.stderr == (
        "footfall update: FOOTFALL_REF names a branch to build. Add --build, or unset "
        "FOOTFALL_REF to install the latest release.\n"
    )
    assert host.log() == ""


@pytest.mark.parametrize(
    "ref",
    ["-x", "--upload-pack=touch", "a b", "a..b", "a;b", "/a", "a/", "a.lock", "a//b", "a" * 201],
)
def test_update_refuses_a_ref_that_could_be_an_option(host: Host, ref: str) -> None:
    result = host.run("update", "--build", env={"FOOTFALL_REF": ref})
    assert result.returncode == 2
    assert host.log() == ""
    assert not host.home.exists()


@pytest.mark.parametrize("ref", ["main", "phase-3-droplet", "release/1.2_x", "v1.0.0", "a" * 200])
def test_update_accepts_ordinary_refs(host: Host, ref: str) -> None:
    result = host.run("update", "--build", env={"FOOTFALL_REF": ref})
    assert result.returncode == 0, result.stderr
    clone = host.lines("git")[0]
    assert f"--branch {ref} -- https://github.com/Negroni-Venture-Studios/footfall.git" in clone


@pytest.mark.parametrize("failing", list(IMAGES))
def test_a_failed_build_replaces_nothing(host: Host, failing: str) -> None:
    host.install_previous()
    before = host.snapshot()
    result = host.run(
        "update", "--build", env={"FOOTFALL_REF": "phase-3-droplet"}, failing_build=failing
    )
    assert result.returncode == 1
    assert "The build failed. Nothing was changed." in result.stderr
    assert host.snapshot() == before
    assert "up -d" not in host.log()
    assert not host.path("src.new").exists()


def test_a_failed_clone_replaces_nothing(host: Host) -> None:
    host.install_previous()
    before = host.snapshot()
    result = host.run("update", "--build", env={"FOOTFALL_REF": "nope"}, clone_fails=True)
    assert result.returncode == 1
    assert "The build failed. Nothing was changed." in result.stderr
    assert host.snapshot() == before
    assert host.lines("docker") == []


@pytest.mark.parametrize(
    "env",
    [
        {"FAKE_REVPARSE_FAILS": "1"},
        {"FAKE_COMMIT": "9f3c1a7"},
        {"FAKE_COMMIT": "9F3C1A7BE2D4056A8B1E7C3D5F9A0B2C4E6D8F13"},
        {"FAKE_COMMIT": COMMIT + "0"},
        {"FAKE_COMMIT": ""},
        {"FAKE_MISSING_DEPLOY": "compose.yaml"},
        {"FAKE_MISSING_DEPLOY": "Caddyfile"},
        {"FAKE_MISSING_DEPLOY": "footfall"},
    ],
)
def test_a_clone_that_cannot_be_trusted_replaces_nothing(host: Host, env: dict[str, str]) -> None:
    host.install_previous()
    before = host.snapshot()
    result = host.run("update", "--build", env={"FOOTFALL_REF": "main", **env})
    assert result.returncode == 1
    assert "The build failed. Nothing was changed." in result.stderr
    assert host.snapshot() == before
    assert not host.path("src.new").exists()
    assert not [x for x in host.lines("docker") if x.startswith("docker build")]
    assert "up -d" not in host.log()


def test_update_builds_the_four_images_and_installs_the_files(host: Host) -> None:
    host.install_previous()
    result = host.run("update", "--build", env={"FOOTFALL_REF": "phase-3-droplet"})
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"Footfall phase-3-droplet at {COMMIT} is installed.\n"
    src_new = host.home / "src.new"
    assert host.lines("git")[1:] == [f"git -C {src_new} rev-parse HEAD"]
    builds = [line for line in host.lines("docker") if line.startswith("docker build")]
    assert builds == [
        f"docker build --tag {REGISTRY}/{name}:{TAG} --file {src_new}/{folder}/Dockerfile {src_new}"
        for name, (folder, _) in IMAGES.items()
    ]
    assert host.path("version.env").read_text() == (
        f"FOOTFALL_VERSION={TAG}\nFOOTFALL_REF=phase-3-droplet\nFOOTFALL_COMMIT={COMMIT}\n"
    )
    for name in ("compose.yaml", "Caddyfile"):
        assert host.path(name).read_bytes() == (ROOT / "deploy" / name).read_bytes()
    assert (host.bin / "footfall").read_bytes() == SCRIPT.read_bytes()
    assert not host.path("src.new").exists()
    assert not (host.home / "src" / "marker").exists()
    assert (host.home / "src" / "deploy" / "compose.yaml").exists()
    for leftover in (host.home.glob("*.new"), host.bin.glob("*.new")):
        assert list(leftover) == []
    # footfall.env was there, so the folders are prepared and the stack goes up
    assert len(host.lines("install")) == 8
    assert host.compose("up -d --remove-orphans") in host.log()
    assert host.path("footfall.env").read_text().count("\n") == 3


def test_update_installs_the_files_with_their_modes_and_owners(host: Host) -> None:
    host.install_previous()
    for name in ("compose.yaml", "Caddyfile", "version.env"):
        host.path(name).chmod(0o600)  # what a careless earlier install might have left
    env_before = host.path("footfall.env").read_bytes()
    result = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    assert result.returncode == 0, result.stderr
    modes = {
        name: stat.S_IMODE(host.path(name).stat().st_mode)
        for name in ("compose.yaml", "Caddyfile", "version.env", "footfall.env")
    }
    assert modes == {
        "compose.yaml": 0o644,
        "Caddyfile": 0o644,
        "version.env": 0o644,
        "footfall.env": 0o600,
    }
    assert stat.S_IMODE((host.bin / "footfall").stat().st_mode) == 0o755
    assert host.path("footfall.env").read_bytes() == env_before
    owners = set(host.lines("chown"))
    assert owners == {
        f"chown root:root {host.home}/{name}.new"
        for name in ("compose.yaml", "Caddyfile", "version.env")
    } | {f"chown root:root {host.bin}/footfall.new"}


def test_the_first_update_makes_the_home_folder_and_does_not_start_the_stack(host: Host) -> None:
    assert not host.home.exists()
    result = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(host.home.stat().st_mode) == 0o755
    assert f"chown root:root {host.home}" in host.lines("chown")
    assert host.path("version.env").exists()
    assert not host.path("footfall.env").exists()
    assert host.lines("install") == []
    assert "up -d" not in host.log()
    assert "compose" not in "".join(host.lines("docker"))


def test_version_prints_the_branch_the_commit_and_each_image(host: Host) -> None:
    host.install_previous()
    host.run("update", "--build", env={"FOOTFALL_REF": "phase-3-droplet"})
    result = host.run("version")
    assert result.returncode == 0, result.stderr
    ids = {name: "sha256:" + digit * 64 for name, (_, digit) in IMAGES.items()}
    assert result.stdout.splitlines() == [
        f"Footfall phase-3-droplet at {COMMIT}",
        *(f"{name}  {ids[name]}" for name in IMAGES),
    ]
    inspected = [line for line in host.lines("docker") if " image inspect " in line]
    assert inspected[-1] == (
        f"docker image inspect --format {{{{.Id}}}} {REGISTRY}/footfall-node26:{TAG}"
    )


def test_version_without_an_install_says_so(host: Host) -> None:
    result = host.run("version")
    assert result.returncode == 1
    assert "Footfall is not installed." in result.stderr
    assert host.lines("docker") == []


def test_an_orchestrator_command_goes_to_the_orchestrator(host: Host) -> None:
    host.install_previous()
    result = host.run("runs")
    assert result.returncode == 0, result.stderr
    assert "compose --project-name footfall" in host.log()
    assert "exec -T orchestrator footfall runs" in host.log()
    assert host.lines("docker") == [host.compose("exec -T orchestrator footfall runs")]


# The orchestrator's commands that start Footfall's services.
SERVICES = {"orchestrator", "runner", "proxy", "web"}
# A server's orchestrator mounts no folder of the host, so it has none to copy for a run.
FOLDER_COMMANDS = {"run", "test"}
# The commands the script on the host runs itself.
HOST_COMMANDS = {"setup", "update", "version", "doctor"}


def _orchestrator_commands() -> set[str]:
    source = (ROOT / "footfall" / "__main__.py").read_text()
    return set(re.findall(r'commands\.add_parser\(\s*"([a-z-]+)"', source))


def _passed_on() -> set[str]:
    return _orchestrator_commands() - SERVICES - FOLDER_COMMANDS - HOST_COMMANDS


def test_the_orchestrator_has_the_commands_these_tests_sort() -> None:
    assert SERVICES | FOLDER_COMMANDS | {"doctor", "runs", "setup-code"} <= _orchestrator_commands()


@pytest.mark.parametrize("command", sorted(_passed_on()))
def test_each_orchestrator_command_that_works_on_a_server_is_passed_on(
    host: Host, command: str
) -> None:
    host.install_previous()
    host.run(command, "r1")
    assert any(f" footfall {command} r1" in line for line in host.lines("docker"))


def test_a_mistyped_command_prints_the_hosts_usage(host: Host) -> None:
    host.install_previous()
    result = host.run("versio")
    assert result.returncode == 2
    assert result.stderr.startswith("footfall has no command called versio.\n")
    assert "Usage: footfall <command>" in result.stderr
    assert host.lines("docker") == []


@pytest.mark.parametrize("command", sorted(SERVICES | FOLDER_COMMANDS))
def test_a_command_that_means_nothing_on_a_server_prints_the_hosts_usage(
    host: Host, command: str
) -> None:
    host.install_previous()
    result = host.run(command)
    assert result.returncode == 2
    assert f"footfall has no command called {command}." in result.stderr
    assert host.lines("docker") == []


@pytest.mark.parametrize("flag", ["-h", "--help"])
def test_help_prints_the_hosts_usage(host: Host, flag: str) -> None:
    result = host.run(flag)
    assert result.returncode == 2
    assert result.stderr.startswith("Usage: footfall <command>")
    assert host.lines("docker") == []


def test_the_usage_lists_every_command_the_host_runs_or_passes_on(host: Host) -> None:
    result = host.run()
    listed = set(re.findall(r"^  ([a-z-]+)", result.stderr, re.MULTILINE))
    assert listed == _passed_on() | HOST_COMMANDS


def test_setup_code_goes_to_the_web_process(host: Host) -> None:
    host.install_previous()
    result = host.run("setup-code")
    assert result.returncode == 0, result.stderr
    assert result.stdout == CODE + "\n"
    assert host.lines("docker") == [host.compose("exec -T web footfall setup-code")]


def test_a_terminal_keeps_its_tty_for_the_web_process(host: Host) -> None:
    host.install_previous()
    master, slave = pty.openpty()
    try:
        result = host.run("setup-code", stdin_fd=slave)
    finally:
        os.close(master)
        os.close(slave)
    assert result.returncode == 0, result.stderr
    assert host.lines("docker") == [host.compose("exec web footfall setup-code")]


def test_the_arguments_of_another_command_reach_the_orchestrator_unchanged(host: Host) -> None:
    host.install_previous()
    host.run("results", "--json", "r1")
    assert host.lines("docker") == [host.compose("exec -T orchestrator footfall results --json r1")]


def test_a_terminal_keeps_its_tty_for_the_orchestrator(host: Host) -> None:
    host.install_previous()
    master, slave = pty.openpty()
    try:
        result = host.run("runs", stdin_fd=slave)
    finally:
        os.close(master)
        os.close(slave)
    assert result.returncode == 0, result.stderr
    assert host.lines("docker") == [host.compose("exec orchestrator footfall runs")]


def test_the_exit_status_of_the_orchestrator_command_comes_back(host: Host) -> None:
    host.install_previous()
    result = host.run("runs", orchestrator_down=True)
    assert result.returncode == 1


HOST_LINES = [
    "ok    The disk limit for runs is mounted: ext4, 8G, 7.6G left",
    "ok    The server's disk has room: 40 GiB free",
    "ok    Every service has a memory limit: footfall-caddy 512 MiB, footfall-web 512 MiB, "
    "footfall-orchestrator 512 MiB, footfall-runner 512 MiB, footfall-proxy 512 MiB",
    "ok    Footfall answers with a valid certificate: https://footfall.example/health answered ok",
]
SANDBOX_LINE = "ok    gVisor runs the test containers"


def test_a_host_check_that_passes_prints_its_detail_after_its_name(host: Host) -> None:
    host.install_previous()
    lines = host.run("doctor").stdout.splitlines()
    assert lines[0].startswith("ok    The disk limit for runs is mounted: ")
    assert "8G" in lines[0]
    assert "7.6G left" in lines[0]
    assert "512 MiB" in lines[2]
    assert lines[2].count("MiB") == 5


def test_doctor_prints_the_hosts_four_lines_then_the_orchestrators(host: Host) -> None:
    host.install_previous()
    result = host.run("doctor")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [*HOST_LINES, SANDBOX_LINE]
    assert host.lines("docker")[-1] == host.compose("exec -T orchestrator footfall doctor")


def test_doctor_asks_for_each_of_the_five_containers_and_the_health_page(host: Host) -> None:
    host.install_previous()
    host.run("doctor")
    inspected = [line.split()[-1] for line in host.lines("docker") if " inspect " in line]
    assert inspected == [
        "footfall-caddy",
        "footfall-web",
        "footfall-orchestrator",
        "footfall-runner",
        "footfall-proxy",
    ]
    assert f"--max-time 10 https://{DOMAIN}/health" in host.log()
    assert (
        "findmnt --noheadings --output FSTYPE,SIZE,AVAIL --mountpoint /var/lib/footfall-runs"
        in (host.log())
    )


def test_doctor_exits_1_when_the_proxy_has_no_memory_limit_and_still_runs_the_rest(
    host: Host,
) -> None:
    host.install_previous()
    result = host.run("doctor", env={"FAKE_NO_MEMORY_LIMIT": "footfall-proxy"})
    assert result.returncode == 1
    assert result.stdout.splitlines() == [
        HOST_LINES[0],
        HOST_LINES[1],
        "FAIL  Every service has a memory limit: no memory limit on: footfall-proxy",
        HOST_LINES[3],
        SANDBOX_LINE,
    ]


@pytest.mark.parametrize(
    ("env", "line"),
    [
        ({"FAKE_NO_MOUNT": "1"}, 0),
        ({"FAKE_FSTYPE": "xfs"}, 0),
        ({"FAKE_FREE_KIB": "5242879"}, 1),
        ({"FAKE_CERTIFICATE_BAD": "1"}, 3),
    ],
)
def test_doctor_fails_each_host_check_on_its_own(
    host: Host, env: dict[str, str], line: int
) -> None:
    host.install_previous()
    result = host.run("doctor", env=env)
    lines = result.stdout.splitlines()
    assert result.returncode == 1
    assert lines[line].startswith("FAIL  ")
    assert [x for x in lines if x.startswith("FAIL")] == [lines[line]]


def test_doctor_passes_exactly_five_gib_free(host: Host) -> None:
    host.install_previous()
    assert host.run("doctor", env={"FAKE_FREE_KIB": "5242880"}).returncode == 0


def test_doctor_exits_1_when_the_sandbox_checks_fail(host: Host) -> None:
    host.install_previous()
    result = host.run("doctor", env={"FAKE_SANDBOX_FAILS": "1"})
    assert result.returncode == 1
    assert result.stdout.splitlines()[:4] == HOST_LINES


def test_doctor_refuses_without_root_and_touches_nothing(host: Host) -> None:
    host.install_previous()
    result = host.run("doctor", uid=1000)
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "footfall doctor: Run this as root, for example with sudo.\n"
    assert host.lines("docker") == []
    assert host.lines("curl") == []


def test_doctor_needs_the_domain_that_setup_writes(host: Host) -> None:
    host.install_previous(env=False)
    result = host.run("doctor")
    assert result.returncode == 1
    assert "sudo footfall setup" in result.stderr
    assert host.lines("docker") == []


def test_no_command_prints_the_usage(host: Host) -> None:
    result = host.run()
    assert result.returncode == 2
    assert "Usage: footfall <command>" in result.stderr
    assert "setup" in result.stderr
    usage = result.stderr.splitlines()
    plain = "  update                   Install the latest release from GitHub (root)"
    assert plain in usage
    assert usage.index(plain) + 1 == next(
        i for i, line in enumerate(usage) if line.startswith("  update --build ")
    )
    assert "setup-code" in result.stderr
    assert host.log() == ""


def test_the_script_has_no_dashes_for_prose() -> None:
    text = SCRIPT.read_text()
    assert chr(0x2014) not in text
    assert chr(0x2013) not in text


def test_setup_says_so_when_the_domain_is_the_droplets_host_name(host: Host) -> None:
    host.install_previous(env=False)
    result = host.run(
        "setup",
        stdin="footfall.example\n",
        dns_v4=["127.0.1.1"],
        dns_v6=[],
        env={"FAKE_HOSTNAME": "mine"},
    )
    assert result.returncode == 1
    assert "/etc/hosts" in result.stderr
    assert "host name, mine," in result.stderr
    assert "Remove footfall.example from that line" in result.stderr
    assert "another name" in result.stderr
    assert "127.0.1.1" not in result.stderr
    assert "A record" not in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()


def test_setup_says_so_when_the_domain_resolves_to_ipv6_loopback(host: Host) -> None:
    host.install_previous(env=False)
    result = host.run("setup", stdin="footfall.example\n", dns_v4=[], dns_v6=["::1"])
    assert result.returncode == 1
    assert "/etc/hosts" in result.stderr
    assert "AAAA record" not in result.stderr


def test_a_refused_metadata_body_reaches_standard_error_without_escapes(host: Host) -> None:
    host.install_previous(env=False)
    (host.tmp / "literals").write_text("")
    result = host.run(
        "setup", stdin="footfall.example\n", meta_v6="zz\x1b]0;owned\x07\x1b[31mred", v6=None
    )
    assert result.returncode == 1
    assert "metadata service" in result.stderr
    assert "\x1b" not in result.stderr
    assert "\x07" not in result.stderr
    assert "red" in result.stderr


def test_update_recreates_caddy_when_the_caddyfile_changed(host: Host) -> None:
    host.install_previous()
    result = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    assert result.returncode == 0, result.stderr
    log = host.log()
    up = host.compose("up -d --remove-orphans")
    again = host.compose("up -d --force-recreate caddy")
    assert again in log
    assert log.index(up) < log.index(again)


def test_update_leaves_caddy_alone_when_the_caddyfile_is_the_same(host: Host) -> None:
    host.install_previous()
    host.path("Caddyfile").write_bytes((ROOT / "deploy" / "Caddyfile").read_bytes())
    result = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    assert result.returncode == 0, result.stderr
    assert host.compose("up -d --remove-orphans") in host.log()
    assert "--force-recreate" not in host.log()


def test_update_recreates_nothing_before_setup_has_made_footfall_env(host: Host) -> None:
    host.install_previous(env=False)
    result = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    assert result.returncode == 0, result.stderr
    assert "--force-recreate" not in host.log()
    assert "up -d" not in host.log()


def test_version_refuses_without_root_and_touches_nothing(host: Host) -> None:
    host.install_previous()
    result = host.run("version", uid=1000)
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == "footfall version: Run this as root, for example with sudo.\n"
    assert host.lines("docker") == []


def test_a_caddy_recreate_that_failed_happens_on_the_next_update(host: Host) -> None:
    host.install_previous()
    env = {"FOOTFALL_REF": "main"}
    failed = host.run("update", "--build", env={**env, "FAKE_UP_FAILS": "1"})
    assert failed.returncode != 0
    assert "--force-recreate" not in host.log()
    assert (host.home / ".caddy-changed").exists()
    mark = len(host.log())
    again = host.run("update", "--build", env=env)
    assert again.returncode == 0, again.stderr
    log = host.log()[mark:]
    up = host.compose("up -d --remove-orphans")
    recreate = host.compose("up -d --force-recreate caddy")
    assert log.index(up) < log.index(recreate)
    assert not (host.home / ".caddy-changed").exists()


def test_setup_recreates_caddy_and_clears_the_marker(host: Host) -> None:
    host.install_previous(env=False)
    (host.home / ".caddy-changed").write_text("")
    result = host.setup()
    assert result.returncode == 0, result.stderr
    log = host.log()
    up = host.compose("up -d --remove-orphans")
    recreate = host.compose("up -d --force-recreate caddy")
    assert log.index(up) < log.index(recreate)
    assert not (host.home / ".caddy-changed").exists()


def test_setup_without_the_marker_leaves_caddy_alone(host: Host) -> None:
    host.install_previous(env=False)
    result = host.setup()
    assert result.returncode == 0, result.stderr
    assert "--force-recreate" not in host.log()


# Releases. A release is a folder that scripts/release_files.sh writes, and FAKE_LATEST is
# where GitHub's latest-release address redirects.


def pulls(host: Host) -> list[str]:
    return [line for line in host.lines("docker") if line.startswith("docker pull ")]


def downloads(host: Host) -> list[str]:
    return [line for line in host.lines("curl") if "/releases/download/" in line]


def leftovers(host: Host) -> list[Path]:
    return [
        *host.home.glob("*.new"),
        *host.bin.glob("*.new"),
        *host.home.glob("release.new"),
        *host.home.glob("src"),
    ]


def test_update_installs_the_latest_release(host: Host) -> None:
    host.publish()
    host.install_previous()
    result = host.run("update")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "Footfall 0.3.0 is installed.\n"
    assert host.path("version.env").read_text() == (
        "FOOTFALL_VERSION=0.3.0\n"
        f"FOOTFALL_IMAGE_PIN=@{DIGESTS['footfall']}\n"
        f"FOOTFALL_BROWSERS_PIN=@{DIGESTS['footfall-browsers']}\n"
        f"FOOTFALL_PYTHON_PIN=@{DIGESTS['footfall-python3.13']}\n"
        f"FOOTFALL_NODE_PIN=@{DIGESTS['footfall-node26']}\n"
    )
    for name in ("compose.yaml", "Caddyfile"):
        assert host.path(name).read_bytes() == (ROOT / "deploy" / name).read_bytes()
    assert (host.bin / "footfall").read_bytes() == SCRIPT.read_bytes()
    assert pulls(host) == [
        f"docker pull --quiet {REGISTRY}/{name}:0.3.0@{DIGESTS[name]}" for name in IMAGES
    ]
    first = host.lines("curl")[0]
    assert " --head " in first
    assert " --location " in first
    assert " --write-out %{url_effective} " in first
    assert first.endswith(" https://github.com/Negroni-Venture-Studios/footfall/releases/latest")
    fetched = downloads(host)
    assert len(fetched) == len(ASSETS)
    for name in ASSETS:
        assert sum(line.endswith(f" {RELEASES}/download/v0.3.0/{name}") for line in fetched) == 1
    assert host.lines("git") == []
    assert not [line for line in host.lines("docker") if line.startswith("docker build")]
    assert leftovers(host) == []
    log = host.log()
    assert log.index(pulls(host)[-1]) < log.index(host.compose("up -d --remove-orphans"))
    assert stat.S_IMODE(host.path("version.env").stat().st_mode) == 0o644


def test_update_checks_each_file_it_installs_against_the_checksums(host: Host) -> None:
    host.publish()
    host.install_previous()
    result = host.run("update")
    assert result.returncode == 0, result.stderr
    summed = " ".join(host.lines("sha256sum"))
    for name in ("compose.yaml", "Caddyfile", "footfall"):
        assert f"/{name}" in summed, name


@pytest.mark.parametrize(
    "latest",
    [
        None,
        RELEASES,
        "https://github.com/someone/footfall/releases/tag/v0.3.0",
        f"{RELEASES}/tag/v0.3.0/../v9.9.9",
        f"{RELEASES}/tag/",
        "",
    ],
)
def test_update_never_falls_back_to_main(host: Host, latest: str | None) -> None:
    host.publish()
    host.install_previous()
    before = host.snapshot()
    if latest is None:
        result = host.run("update", env={"FAKE_LATEST_FAILS": "1"})
    else:
        result = host.run("update", latest=latest)
    assert result.returncode == 1
    assert (
        "footfall update: Could not find Footfall's latest release on GitHub. "
        "Nothing was changed.\n"
    ) in result.stderr
    assert host.snapshot() == before
    assert host.lines("git") == []
    assert host.lines("docker") == []
    assert downloads(host) == []


@pytest.mark.parametrize(
    "tag", ["v0.3.0-rc.1", "0.3.0", "v0.3", "v0.3.0.1", "v01.3.0", "v0.3.0;x", "v1.2.3" + "4" * 9]
)
def test_update_refuses_a_tag_that_is_not_a_release(host: Host, tag: str) -> None:
    host.publish()
    host.install_previous()
    before = host.snapshot()
    result = host.run("update", latest=f"{RELEASES}/tag/{tag}")
    assert result.returncode == 1
    assert (
        f"footfall update: GitHub's latest release is {tag}, which is not a version that "
        "update installs. Nothing was changed.\n"
    ) in result.stderr
    assert host.snapshot() == before
    assert host.lines("docker") == []
    assert downloads(host) == []


def test_a_tag_is_shown_cut_short_and_without_escapes(host: Host) -> None:
    host.install_previous()
    tag = "v0.3.0\x1b[31m" + "x" * 100
    result = host.run("update", latest=f"{RELEASES}/tag/{tag}")
    assert result.returncode == 1
    assert "\x1b" not in result.stderr
    shown = ("v0.3.0[31m" + "x" * 100)[:64]
    assert f"latest release is {shown}, which" in result.stderr


@pytest.mark.parametrize(
    ("installed", "latest", "installs"),
    [
        ("0.3.9", "0.3.10", True),
        ("0.10.0", "0.9.0", False),
        ("1.0.0", "0.99.99", False),
        ("0.3.0", "0.3.0", True),
        ("0.3.0", "0.3.1", True),
        ("2.0.0", "10.0.0", True),
        ("build", "0.3.0", True),
        (None, "0.3.0", True),
    ],
)
def test_update_compares_versions_as_numbers(
    host: Host, installed: str | None, latest: str, installs: bool
) -> None:
    host.publish(f"v{latest}", NEWER_DIGESTS)
    if installed == "build":
        host.install_previous()
    elif installed is not None:
        host.install_previous(release=installed)
    before = host.snapshot()
    result = host.run("update", latest=f"{RELEASES}/tag/v{latest}")
    if installs:
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"Footfall {latest} is installed.\n"
        assert host.path("version.env").read_text() == release_env(latest, NEWER_DIGESTS)
        assert pulls(host) == [
            f"docker pull --quiet {REGISTRY}/{name}:{latest}@{NEWER_DIGESTS[name]}"
            for name in IMAGES
        ]
        return
    assert result.returncode == 1
    assert result.stderr.endswith(
        f"footfall update: The latest release, {latest}, is older than the installed "
        f"{installed}. Nothing was changed. To go back to it, build it: "
        f"sudo env FOOTFALL_REF=v{latest} footfall update --build\n"
    )
    assert downloads(host) == []
    assert host.lines("docker") == []
    assert host.snapshot() == before


def changes_nothing(host: Host, before: dict[str, tuple[bytes, int]]) -> None:
    assert host.snapshot() == before
    assert pulls(host) == []
    assert "docker compose" not in host.log()
    assert not host.path("release.new").exists()


@pytest.mark.parametrize("asset", ASSETS)
def test_a_release_whose_files_are_not_there_yet_changes_nothing(host: Host, asset: str) -> None:
    (host.publish() / asset).unlink()
    host.install_previous()
    before = host.snapshot()
    result = host.run("update")
    assert result.returncode == 1
    assert (
        f"footfall update: Could not download {asset} from release v0.3.0. Its files may "
        "still be on their way, so try again in a few minutes. Nothing was changed.\n"
    ) in result.stderr
    changes_nothing(host, before)


@pytest.mark.parametrize("name", ["compose.yaml", "Caddyfile", "footfall"])
def test_a_file_that_does_not_match_its_checksum_changes_nothing(host: Host, name: str) -> None:
    with (host.publish() / name).open("ab") as changed:
        changed.write(b"#")
    host.install_previous()
    before = host.snapshot()
    result = host.run("update")
    assert result.returncode == 1
    assert (
        f"footfall update: {name} does not match the checksum published with v0.3.0. "
        "Nothing was changed.\n"
    ) in result.stderr
    changes_nothing(host, before)


def test_a_file_missing_from_the_checksums_changes_nothing(host: Host) -> None:
    sums = host.publish() / "deploy.sha256"
    sums.write_text(
        "".join(x for x in sums.read_text().splitlines(True) if "  footfall\n" not in x)
    )
    host.install_previous()
    before = host.snapshot()
    result = host.run("update")
    assert result.returncode == 1
    assert (
        "footfall update: footfall does not match the checksum published with v0.3.0. "
        "Nothing was changed.\n"
    ) in result.stderr
    changes_nothing(host, before)


@pytest.mark.parametrize(
    "digest",
    [
        "sha256:" + "A" * 64,
        "sha256:" + "a" * 63,
        "a" * 64,
        "sha256:" + "a" * 64 + "\nsha256:" + "b" * 64,
        "",
    ],
)
def test_a_published_digest_that_is_not_one_changes_nothing(host: Host, digest: str) -> None:
    (host.publish() / "footfall-browsers.digest").write_text(digest + "\n")
    host.install_previous()
    before = host.snapshot()
    result = host.run("update")
    assert result.returncode == 1
    assert (
        "footfall update: What v0.3.0 publishes as the digest of footfall-browsers is not a "
        "digest. Nothing was changed.\n"
    ) in result.stderr
    changes_nothing(host, before)


def test_a_failed_pull_changes_nothing(host: Host) -> None:
    host.publish()
    host.install_previous()
    before = host.snapshot()
    result = host.run("update", env={"FAKE_FAILING_PULL": "footfall-node26"})
    assert result.returncode == 1
    assert (
        "footfall update: Could not pull footfall-node26 for v0.3.0. Nothing was changed.\n"
    ) in result.stderr
    assert host.snapshot() == before
    assert "docker compose" not in host.log()
    assert not host.path("release.new").exists()


def test_the_first_update_installs_a_release_without_starting_the_stack(host: Host) -> None:
    host.publish()
    assert not host.home.exists()
    result = host.run("update")
    assert result.returncode == 0, result.stderr
    assert stat.S_IMODE(host.home.stat().st_mode) == 0o755
    assert host.path("version.env").read_text() == release_env()
    assert len(pulls(host)) == 4
    assert "docker compose" not in host.log()
    assert host.lines("install") == []
    assert (host.bin / "footfall").read_bytes() == SCRIPT.read_bytes()


def test_a_release_replaces_a_builds_files_and_a_build_drops_the_pins(host: Host) -> None:
    host.publish()
    host.install_previous()
    released = host.run("update")
    assert released.returncode == 0, released.stderr
    text = host.path("version.env").read_text()
    assert "FOOTFALL_REF" not in text
    assert "FOOTFALL_COMMIT" not in text
    assert not (host.home / "src").exists()
    built = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    assert built.returncode == 0, built.stderr
    assert host.path("version.env").read_text() == (
        f"FOOTFALL_VERSION={TAG}\nFOOTFALL_REF=main\nFOOTFALL_COMMIT={COMMIT}\n"
    )


def test_a_release_over_a_build_says_it_replaces_the_build(host: Host) -> None:
    host.publish()
    host.install_previous()
    result = host.run("update")
    assert result.returncode == 0, result.stderr
    assert (
        f"footfall update: Replacing the build of main at {OLD_COMMIT} with release 0.3.0.\n"
        in result.stderr
    )
    log = result.stderr
    assert log.index("Replacing the build") < log.index("Downloading the files")


@pytest.mark.parametrize("installed", [VERSION, None])
def test_a_release_over_a_release_or_nothing_says_nothing_of_a_build(
    host: Host, installed: str | None
) -> None:
    host.publish()
    if installed:
        host.install_previous(release=installed)
    result = host.run("update")
    assert result.returncode == 0, result.stderr
    assert "Replacing" not in result.stderr


def test_a_release_downloads_into_a_folder_only_root_can_read(host: Host) -> None:
    host.publish()
    host.install_previous()
    # What an update that stopped while it downloaded left behind.
    stale = host.path("release.new")
    stale.mkdir(mode=0o755)
    (stale / "compose.yaml").write_text("from an update that stopped\n")
    result = host.run("update")
    assert result.returncode == 0, result.stderr
    assert host.lines("folder") == ["folder drwx------"] * len(ASSETS)
    assert host.path("compose.yaml").read_bytes() == (ROOT / "deploy" / "compose.yaml").read_bytes()
    assert not stale.exists()


# Replacing the files as a set. update stages each new file beside the old as .new, then writes
# the marker .switching, then moves them in. A marker means a whole set is waiting.


def stage_interrupted_switch(host: Host, marker: bool) -> None:
    """What an update left when it stopped between two moves: compose.yaml.new, footfall.new,
    and version.env.new are waiting. Caddyfile.new has already been moved in.
    """
    host.install_previous()
    host.path("compose.yaml.new").write_text("new compose\n")
    (host.bin / "footfall.new").write_text("#!/bin/sh\necho new\n")
    (host.bin / "footfall.new").chmod(0o755)
    host.path("version.env.new").write_text(release_env())
    if marker:
        host.path(".switching").write_text("")


def run_after_interruption(host: Host, command: str) -> subprocess.CompletedProcess[str]:
    """Runs COMMAND, which stops after it has dealt with the interrupted switch: a build whose
    clone fails, or a plain update that finds no release."""
    if command == "setup":
        return host.run("setup", stdin=DOMAIN + "\n")
    if command == "release":
        return host.run("update", latest=RELEASES)
    return host.run("update", "--build", env={"FOOTFALL_REF": "main"}, clone_fails=True)


def said_by(command: str) -> str:
    return "setup" if command == "setup" else "update"


# What an update that stops says once it has finished an interrupted switch: the files changed,
# and the stack still runs the old ones.
FINISHED = (
    "The update that was interrupted is finished, but Footfall has not restarted with it. "
    "Run sudo footfall setup to restart it."
)


def new_files(host: Host) -> list[Path]:
    return [*host.home.glob("*.new"), *host.bin.glob("*.new")]


@pytest.mark.parametrize("command", ["build", "release", "setup"])
def test_an_interrupted_switch_is_finished_first(host: Host, command: str) -> None:
    stage_interrupted_switch(host, marker=True)
    result = run_after_interruption(host, command)
    assert (
        f"footfall {said_by(command)}: Finishing the update that was interrupted.\n"
        in result.stderr
    )
    assert host.path("compose.yaml").read_text() == "new compose\n"
    assert (host.bin / "footfall").read_text() == "#!/bin/sh\necho new\n"
    assert host.path("version.env").read_text() == release_env()
    assert host.path("Caddyfile").read_text() == "old caddyfile\n"
    assert not host.path(".switching").exists()
    assert new_files(host) == []
    if command == "build":
        assert result.returncode == 1
        assert result.stderr.endswith(f"footfall update: The build failed. {FINISHED}\n")
    elif command == "release":
        assert result.returncode == 1
        assert result.stderr.endswith(
            f"footfall update: Could not find Footfall's latest release on GitHub. {FINISHED}\n"
        )
    else:
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("stop", ["missing file", "older", "pull"])
def test_a_release_refused_after_finishing_a_switch_says_the_switch_finished(
    host: Host, stop: str
) -> None:
    stage_interrupted_switch(host, marker=True)
    if stop == "older":
        host.publish("v0.2.0")
        result = host.run("update", latest=f"{RELEASES}/tag/v0.2.0")
        said = (
            f"The latest release, 0.2.0, is older than the installed 0.3.0. {FINISHED} "
            "To go back to it, build it: sudo env FOOTFALL_REF=v0.2.0 footfall update --build"
        )
    elif stop == "pull":
        host.publish()
        result = host.run("update", env={"FAKE_FAILING_PULL": "footfall-node26"})
        said = f"Could not pull footfall-node26 for v0.3.0. {FINISHED}"
    else:
        (host.publish() / "Caddyfile").unlink()
        result = host.run("update")
        said = (
            "Could not download Caddyfile from release v0.3.0. Its files may still be on their "
            f"way, so try again in a few minutes. {FINISHED}"
        )
    assert result.returncode == 1
    assert result.stderr.endswith(f"footfall update: {said}\n")
    assert "Nothing was changed" not in result.stderr
    assert host.path("compose.yaml").read_text() == "new compose\n"
    assert "docker compose" not in host.log()


def test_a_stop_with_no_interrupted_switch_still_says_nothing_changed(host: Host) -> None:
    host.install_previous()
    result = host.run("update", latest=RELEASES)
    assert result.stderr.endswith(
        "footfall update: Could not find Footfall's latest release on GitHub. "
        "Nothing was changed.\n"
    )


def test_the_switch_is_finished_before_anything_else(host: Host) -> None:
    stage_interrupted_switch(host, marker=True)
    result = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    assert result.returncode == 0, result.stderr
    # The build's files replace the finished set, and nothing is left over.
    assert host.path("compose.yaml").read_bytes() == (ROOT / "deploy" / "compose.yaml").read_bytes()
    assert not host.path(".switching").exists()
    assert new_files(host) == []


@pytest.mark.parametrize("command", ["build", "release", "setup"])
def test_staged_files_without_the_marker_are_thrown_away(host: Host, command: str) -> None:
    stage_interrupted_switch(host, marker=False)
    host.path("release.new").mkdir()
    (host.path("release.new") / "compose.yaml").write_text("half downloaded\n")
    host.path("src.new").mkdir()
    result = run_after_interruption(host, command)
    assert "Finishing" not in result.stderr
    assert host.path("compose.yaml").read_text() == "old compose\n"
    assert (host.bin / "footfall").read_text() == "#!/bin/sh\necho old\n"
    assert host.path("version.env").read_text() == BUILD_ENV
    assert new_files(host) == []
    assert not host.path("release.new").exists()
    assert not host.path("src.new").exists()


@pytest.mark.parametrize("path", ["release", "build"])
def test_a_failure_while_staging_leaves_the_old_set(host: Host, path: str) -> None:
    host.publish()
    host.install_previous()
    env = {"FAKE_CHOWN_FAILS": "1"}
    if path == "build":
        result = host.run("update", "--build", env={**env, "FOOTFALL_REF": "main"})
    else:
        result = host.run("update", env=env)
    assert result.returncode != 0
    assert host.path("compose.yaml").read_text() == "old compose\n"
    assert host.path("Caddyfile").read_text() == "old caddyfile\n"
    assert host.path("version.env").read_text() == BUILD_ENV
    assert (host.bin / "footfall").read_text() == "#!/bin/sh\necho old\n"
    assert not host.path(".switching").exists()
    assert "docker compose" not in host.log()


@pytest.mark.parametrize("path", ["release", "build"])
def test_the_marker_is_written_after_the_last_new_file_and_removed_after_the_moves(
    host: Host, path: str
) -> None:
    host.publish()
    host.install_previous()
    # Fakes that record, at each call, whether the marker is there.
    marked = (
        'if [ -e "$FOOTFALL_HOME/.switching" ]; then echo "marked ${0##*/} $*" >> "$FAKE_LOG"; fi\n'
    )
    (host.fakes / "chown").write_text(PRELUDE + marked)
    (host.fakes / "mv").write_text(PRELUDE + marked + 'exec /bin/mv "$@"\n')
    (host.fakes / "mv").chmod(0o755)
    if path == "build":
        result = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    else:
        result = host.run("update")
    assert result.returncode == 0, result.stderr
    # No file is staged once the marker is there, and every one of the set moves under it.
    assert [line for line in host.lines("marked") if line.startswith("marked chown ")] == []
    moved = [line for line in host.lines("marked") if line.startswith("marked mv ")]
    assert sorted(moved) == sorted(
        [
            *(
                f"marked mv {host.home}/{name}.new {host.home}/{name}"
                for name in ("compose.yaml", "Caddyfile", "version.env")
            ),
            f"marked mv {host.bin}/footfall.new {host.bin}/footfall",
        ]
    )
    assert not host.path(".switching").exists()


@pytest.mark.parametrize("path", ["release", "build"])
def test_the_staged_files_and_the_marker_reach_the_disk_before_any_move(
    host: Host, path: str
) -> None:
    """A power cut can keep a marker whose files were never written. A sync before the marker
    and another after it mean a marker on the disk always has a whole set beside it."""
    host.publish()
    host.install_previous()
    state = (
        'if [ -e "$FOOTFALL_HOME/.switching" ]; then m=marked; else m=unmarked; fi\n'
        'echo "$m ${0##*/} $*" >> "$FAKE_LOG"\n'
    )
    (host.fakes / "sync").write_text(PRELUDE + state)
    (host.fakes / "mv").write_text(PRELUDE + state + 'exec /bin/mv "$@"\n')
    (host.fakes / "mv").chmod(0o755)
    if path == "build":
        result = host.run("update", "--build", env={"FOOTFALL_REF": "main"})
    else:
        result = host.run("update")
    assert result.returncode == 0, result.stderr
    lines = host.log().splitlines()
    syncs = [line for line in lines if line.endswith(" sync ")]
    assert syncs == ["unmarked sync ", "marked sync "]
    last_staged = max(
        i for i, line in enumerate(lines) if line.startswith("chown ") and "footfall.new" in line
    )
    first_move = min(i for i, line in enumerate(lines) if line.startswith("marked mv "))
    assert last_staged < lines.index("unmarked sync ") < lines.index("marked sync ") < first_move


# Waiting for the web process (issue #96). The update says it is done only once Footfall
# answers at /health.


def update_by(host: Host, path: str, **env: str) -> subprocess.CompletedProcess[str]:
    host.publish()
    if path == "build":
        return host.run("update", "--build", env={"FOOTFALL_REF": "main", **env})
    return host.run("update", env=env)


def installed(path: str) -> str:
    return f"Footfall main at {COMMIT}" if path == "build" else "Footfall 0.3.0"


def health_lines(host: Host) -> list[str]:
    return [line for line in host.lines("curl") if line.endswith(f"https://{DOMAIN}/health")]


@pytest.mark.parametrize("path", ["release", "build"])
def test_update_says_it_is_installed_only_once_the_health_page_answers(
    host: Host, path: str
) -> None:
    host.install_previous()
    result = update_by(host, path, FAKE_HEALTH_LATE="3")
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{installed(path)} is installed.\n"
    asked = health_lines(host)
    assert len(asked) == 4
    assert all(" --max-time 5 " in line for line in asked)
    assert host.lines("sleep") == ["sleep 2"] * 3
    log = host.log()
    first = log.index(asked[0])
    assert log.index(host.compose("up -d --remove-orphans")) < first
    assert log.index(host.compose("up -d --force-recreate caddy")) < first


@pytest.mark.parametrize("path", ["release", "build"])
def test_update_gives_up_on_the_health_page_after_60_tries(host: Host, path: str) -> None:
    host.install_previous()
    result = update_by(host, path, FAKE_HEALTH_LATE="1000")
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr.endswith(
        f"footfall update: {installed(path)} is installed, but https://{DOMAIN}/health did not "
        "answer within 60 tries, 2 seconds apart. Run sudo footfall doctor to see why.\n"
    )
    assert len(health_lines(host)) == 60
    assert host.lines("sleep") == ["sleep 2"] * 59
    expected = (
        release_env()
        if path == "release"
        else (f"FOOTFALL_VERSION={TAG}\nFOOTFALL_REF=main\nFOOTFALL_COMMIT={COMMIT}\n")
    )
    assert host.path("version.env").read_text() == expected


@pytest.mark.parametrize("path", ["release", "build"])
def test_the_first_update_waits_for_nothing(host: Host, path: str) -> None:
    result = update_by(host, path)
    assert result.returncode == 0, result.stderr
    assert result.stdout == f"{installed(path)} is installed.\n"
    assert health_lines(host) == []
    assert host.lines("sleep") == []


def test_doctor_still_gives_the_health_page_10_seconds(host: Host) -> None:
    host.install_previous()
    result = host.run("doctor")
    assert result.returncode == 0, result.stderr
    assert [" --max-time 10 " in line for line in health_lines(host)] == [True]


# footfall version for a release: the version and each image's pin.


def test_version_prints_the_release_and_each_pinned_digest(host: Host) -> None:
    host.publish()
    host.install_previous()
    assert host.run("update").returncode == 0
    result = host.run("version")
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Footfall 0.3.0",
        *(f"{name}  {DIGESTS[name]}" for name in IMAGES),
    ]
    inspected = [line for line in host.lines("docker") if " image inspect " in line]
    assert inspected[-4:] == [
        f"docker image inspect --format {{{{.Id}}}} {REGISTRY}/{name}:0.3.0@{DIGESTS[name]}"
        for name in IMAGES
    ]


def test_version_says_missing_for_a_pinned_image_docker_lacks(host: Host) -> None:
    host.install_previous(release=VERSION)
    result = host.run("version", env={"FAKE_MISSING_IMAGE": "footfall-browsers"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "Footfall 0.3.0",
        f"footfall  {DIGESTS['footfall']}",
        "footfall-browsers  missing",
        f"footfall-python3.13  {DIGESTS['footfall-python3.13']}",
        f"footfall-node26  {DIGESTS['footfall-node26']}",
    ]


def test_version_of_a_build_says_missing_for_an_image_docker_lacks(host: Host) -> None:
    host.install_previous()
    result = host.run("version", env={"FAKE_MISSING_IMAGE": "footfall-node26"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[0] == f"Footfall main at {OLD_COMMIT}"
    assert result.stdout.splitlines()[-1] == "footfall-node26  missing"
