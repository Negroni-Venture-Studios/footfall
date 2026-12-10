"""The production compose file: what each service may hold and reach, since CI cannot run it.

The file is read as text, a block for each service, so that no YAML library is needed.
"""

import re
from pathlib import Path

import pytest

from tests.compose_text import listed, services

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = (ROOT / "deploy" / "compose.yaml").read_text()
CADDYFILE = (ROOT / "deploy" / "Caddyfile").read_text()
BLOCKS = services(COMPOSE)
SERVICES = ("caddy", "web", "orchestrator", "runner", "proxy")
LIMITS = {
    "caddy": "256m",
    "web": "512m",
    "orchestrator": "1g",
    "runner": "256m",
    "proxy": "256m",
}
REGISTRY = "ghcr.io/negroni-venture-studios"


def test_five_services_in_order() -> None:
    assert tuple(BLOCKS) == SERVICES


def test_every_service_has_a_memory_limit() -> None:
    for name, block in BLOCKS.items():  # a service added later fails here too
        limit = LIMITS.get(name, "missing")
        for key in ("mem_limit", "memswap_limit"):
            assert len(re.findall(rf"^    {key}: .*$", block, re.MULTILINE)) == 1, (name, key)
            assert re.search(rf"^    {key}: {limit}$", block, re.MULTILINE), (name, key)


@pytest.mark.parametrize("name", SERVICES)
def test_every_service_is_hardened(name: str) -> None:
    block = BLOCKS[name]
    assert "    read_only: true" in block
    assert "    tmpfs:\n      - /tmp" in block
    assert "    cap_drop:\n      - ALL" in block
    assert "    security_opt:\n      - no-new-privileges:true" in block
    assert "    logging: *logging" in block
    assert "    init: true" in block
    assert "    restart: unless-stopped" in block
    assert f"    container_name: footfall-{name}\n" in block + "\n"
    assert "    privileged:" not in block


def test_only_caddy_publishes_ports() -> None:
    assert listed(BLOCKS["caddy"], "ports") == ['"80:80"', '"443:443"', '"443:443/udp"']
    assert all("ports:" not in BLOCKS[name] for name in SERVICES if name != "caddy")


def test_caddy_binds_low_ports_by_sysctl_and_the_runner_alone_adds_others() -> None:
    assert "net.ipv4.ip_unprivileged_port_start: 0" in BLOCKS["caddy"]
    # The image's binary carries a file capability the kernel will not exec without it.
    assert listed(BLOCKS["caddy"], "cap_add") == ["NET_BIND_SERVICE"]
    assert listed(BLOCKS["runner"], "cap_add") == ["CHOWN", "DAC_OVERRIDE", "FOWNER"]
    for name in ("web", "orchestrator", "proxy"):
        assert listed(BLOCKS[name], "cap_add") == [], name


def test_each_service_runs_as_its_own_user() -> None:
    users = {
        "caddy": "10005:10005",
        "web": "10002:10002",
        "orchestrator": "10001:10001",
        "runner": "0:10001",
        "proxy": "10004:10004",
    }
    for name, user in users.items():
        assert f'    user: "{user}"' in BLOCKS[name], name
    assert listed(BLOCKS["web"], "group_add") == ['"10003"']
    assert listed(BLOCKS["orchestrator"], "group_add") == ['"10003"']
    assert all("group_add" not in BLOCKS[name] for name in ("caddy", "runner", "proxy"))


def sources(name: str) -> list[str]:
    return [mount.split(":")[0] for mount in listed(BLOCKS[name], "volumes")]


def test_only_the_orchestrator_and_the_runner_mount_the_runners_socket() -> None:
    for name in SERVICES:
        assert ("runner-socket" in sources(name)) == (name in {"orchestrator", "runner"}), name


def test_only_the_orchestrator_and_the_web_process_mount_the_orchestrators_socket() -> None:
    for name in SERVICES:
        assert ("orchestrator-socket" in sources(name)) == (name in {"orchestrator", "web"}), name


def test_only_the_runner_holds_the_docker_socket() -> None:
    assert "/var/run/docker.sock:/var/run/docker.sock" in listed(BLOCKS["runner"], "volumes")
    for name in SERVICES:
        if name != "runner":
            assert "docker.sock" not in BLOCKS[name], name
    assert "docker.sock" not in COMPOSE.replace("/var/run/docker.sock:/var/run/docker.sock", "")


def test_each_service_mounts_exactly_what_it_needs() -> None:
    assert listed(BLOCKS["caddy"], "volumes") == [
        "./Caddyfile:/etc/caddy/Caddyfile:ro",
        "/var/lib/footfall-caddy/data:/data",
        "/var/lib/footfall-caddy/config:/config",
    ]
    # The web process asks the orchestrator for a screenshot, and mounts no results.
    assert listed(BLOCKS["web"], "volumes") == [
        "/var/lib/footfall/web:/var/lib/footfall/web",
        "orchestrator-socket:/run/footfall-orchestrator",
    ]
    assert listed(BLOCKS["orchestrator"], "volumes") == [
        "/var/lib/footfall/data:/var/lib/footfall/data",
        "/var/lib/footfall/results:/var/lib/footfall/results",
        "/var/lib/footfall/workspaces:/var/lib/footfall/workspaces",
        "runner-socket:/run/footfall",
        "orchestrator-socket:/run/footfall-orchestrator",
    ]
    assert listed(BLOCKS["runner"], "volumes") == [
        "/var/run/docker.sock:/var/run/docker.sock",
        "/var/lib/footfall-runs:/var/lib/footfall-runs",
        "/var/lib/footfall/workspaces:/var/lib/footfall/workspaces:ro",
        "runner-socket:/run/footfall",
        "proxy-control:/run/footfall-proxy",
    ]
    assert listed(BLOCKS["proxy"], "volumes") == ["proxy-control:/run/footfall-proxy"]
    top = COMPOSE.split("\nvolumes:\n", 1)[1]
    assert re.findall(r"^  ([a-z-]+):", top, re.MULTILINE) == [
        "runner-socket",
        "proxy-control",
        "orchestrator-socket",
    ]


def test_each_service_gets_only_its_own_settings() -> None:
    assert [n for n in SERVICES if "FOOTFALL_SECRET_KEY" in BLOCKS[n]] == ["web"]
    assert [n for n in SERVICES if "FOOTFALL_SERVER_ADDRESSES" in BLOCKS[n]] == ["proxy"]
    assert [n for n in SERVICES if "FOOTFALL_DOMAIN" in BLOCKS[n]] == ["caddy", "web", "proxy"]
    for text in ("ANTHROPIC_API_KEY", "FOOTFALL_RUNTIME", "env_file"):
        assert text not in COMPOSE
    for setting in ("FOOTFALL_SECRET_KEY", "FOOTFALL_SERVER_ADDRESSES", "FOOTFALL_DOMAIN"):
        assert f"${{{setting}:?}}" in COMPOSE
    assert "/repo" not in COMPOSE


def test_the_runner_names_the_versioned_images() -> None:
    runner = BLOCKS["runner"]
    for variable, image, pin in (
        ("FOOTFALL_BROWSERS_IMAGE", "footfall-browsers", "FOOTFALL_BROWSERS_PIN"),
        ("FOOTFALL_PYTHON_IMAGE", "footfall-python3.13", "FOOTFALL_PYTHON_PIN"),
        ("FOOTFALL_NODE_IMAGE", "footfall-node26", "FOOTFALL_NODE_PIN"),
    ):
        line = f"      {variable}: {REGISTRY}/{image}:${{FOOTFALL_VERSION:?}}${{{pin}:-}}\n"
        assert line in runner + "\n", variable


def test_each_database_is_in_a_folder_only_its_process_mounts() -> None:
    assert listed(BLOCKS["web"], "environment") == [
        "FOOTFALL_DOMAIN=${FOOTFALL_DOMAIN:?}",
        "FOOTFALL_SECRET_KEY=${FOOTFALL_SECRET_KEY:?}",
        "FOOTFALL_WEB_DATABASE=/var/lib/footfall/web/footfall-web.sqlite3",
    ]
    assert '    command: ["web"]' in BLOCKS["web"]
    assert (
        "      - FOOTFALL_DATABASE=/var/lib/footfall/data/footfall.sqlite3"
        in BLOCKS["orchestrator"]
    )
    assert [n for n in SERVICES if "FOOTFALL_DATABASE" in BLOCKS[n]] == ["orchestrator"]
    assert [n for n in SERVICES if "FOOTFALL_WEB_DATABASE" in BLOCKS[n]] == ["web"]
    assert [n for n in SERVICES if "/var/lib/footfall/data" in BLOCKS[n]] == ["orchestrator"]
    assert [n for n in SERVICES if "/var/lib/footfall/web" in BLOCKS[n]] == ["web"]


def test_only_the_orchestrator_gets_the_key_folder() -> None:
    assert "      - FOOTFALL_KEYS=/var/lib/footfall/data/keys" in BLOCKS["orchestrator"]
    assert [n for n in SERVICES if "FOOTFALL_KEYS" in BLOCKS[n]] == ["orchestrator"]


def test_every_image_is_a_release_or_pinned_by_digest() -> None:
    images = re.findall(r"^    image: (\S+)$", COMPOSE, re.MULTILINE)
    assert len(images) == 5
    for name in ("web", "orchestrator", "runner", "proxy"):
        line = f"    image: {REGISTRY}/footfall:${{FOOTFALL_VERSION:?}}${{FOOTFALL_IMAGE_PIN:-}}\n"
        assert line in BLOCKS[name] + "\n", name
    assert re.fullmatch(r"caddy:2\.\d+\.\d+-alpine@sha256:[0-9a-f]{64}", images[0])
    assert "latest" not in COMPOSE


def test_each_image_has_its_own_pin() -> None:
    """footfall update writes each pin to version.env as @sha256: and the digest a release
    published. A build writes none, so its references stay a tag.
    """
    pins = re.findall(r"\$\{(FOOTFALL_[A-Z]+_PIN):-\}", COMPOSE)
    # The web process, the orchestrator, the runner and its three images, then the proxy.
    assert pins == ["FOOTFALL_IMAGE_PIN"] * 3 + [
        "FOOTFALL_BROWSERS_PIN",
        "FOOTFALL_PYTHON_PIN",
        "FOOTFALL_NODE_PIN",
        "FOOTFALL_IMAGE_PIN",
    ]
    for pin in set(pins):
        assert COMPOSE.count(f"${{{pin}:-}}") == COMPOSE.count(
            f"${{FOOTFALL_VERSION:?}}${{{pin}:-}}"
        ), pin


def test_the_networks_keep_the_web_process_off_the_internet() -> None:
    assert listed(BLOCKS["caddy"], "networks") == ["edge", "front"]
    assert listed(BLOCKS["web"], "networks") == ["front"]
    assert "    network_mode: none" in BLOCKS["runner"]
    for name in ("orchestrator", "proxy"):
        assert "    network_mode: bridge" in BLOCKS[name], name
    networks = COMPOSE.split("\nnetworks:\n", 1)[1].split("\nvolumes:\n", 1)[0]
    assert re.findall(r"^  edge: \{\}$", networks, re.MULTILINE)
    assert "  front:\n    internal: true" in networks


def test_caddy_has_no_admin_endpoint_and_proxies_to_the_web_process() -> None:
    assert "admin off" in CADDYFILE
    assert re.search(r"^\treverse_proxy web:8000\n\}$", CADDYFILE, re.M)
    assert CADDYFILE.count("reverse_proxy") == 1


def test_caddy_caps_every_request_body_at_one_megabyte() -> None:
    assert (
        "{$FOOTFALL_DOMAIN} {\n\trequest_body {\n\t\tmax_size 1MB\n\t}\n\treverse_proxy web:8000\n}"
    ) in CADDYFILE


def test_caddys_log_drops_the_code_the_state_and_the_signature() -> None:
    """Caddy logs a request that fails, a 502 while the web process restarts for one, with
    its address and its headers. GitHub sends the sign-in's code and state, and the setup's,
    in the query, and a Referer can carry that query on to the next request. The webhook's
    signature header is dropped too."""
    options = CADDYFILE.split("\n}\n", 1)[0]
    assert (
        "\tlog default {\n"
        "\t\tformat filter {\n"
        "\t\t\tfields {\n"
        "\t\t\t\trequest>uri query {\n"
        "\t\t\t\t\tdelete code\n"
        "\t\t\t\t\tdelete state\n"
        "\t\t\t\t}\n"
        "\t\t\t\trequest>headers>Referer replace REDACTED\n"
        "\t\t\t\trequest>headers>X-Hub-Signature-256 delete\n"
        "\t\t\t}\n"
        "\t\t}\n"
        "\t}"
    ) in options
    assert "wrap" not in CADDYFILE  # Caddy keeps the format it would use without the filter


def test_logs_are_capped_and_nothing_shares_the_hosts_namespaces() -> None:
    assert 'max-size: "10m"' in COMPOSE
    for key in ("network_mode", "pid", "ipc", "userns_mode"):
        assert not re.search(rf"^    {key}: host$", COMPOSE, re.MULTILINE), key


def test_the_block_reader_keeps_hyphenated_and_numbered_names_apart() -> None:
    text = "\nservices:\n  web:\n    a: 1\n  egress-proxy:\n    b: 2\n  app2:\n    c: 3\n"
    assert services(text) == {"web": "    a: 1", "egress-proxy": "    b: 2", "app2": "    c: 3"}
