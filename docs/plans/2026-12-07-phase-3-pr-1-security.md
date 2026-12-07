# Phase 3, pull request 1: security implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close issues #11, #10, and #40 and move the egress proxy to a user of its own, before anything in Footfall listens on the internet.

**Architecture:** A new module, `footfall/peers.py`, asks the kernel which user is at the other end of a Unix socket. The orchestrator accepts requests from its own user for every operation and from the web process's user for four. It refuses anyone else before it reads a request. The runner accepts requests only from the orchestrator's user. `_check` in the orchestrator refuses a full run when there is no Anthropic key, so every caller gets the same refusal. In the egress proxy `resolve_public` refuses the server's own addresses and every address of its domain. The proxy runs as user 10004.

**Tech Stack:** Python 3.14, asyncio Unix sockets, `SO_PEERCRED` on Linux and `LOCAL_PEERCRED` on macOS, Docker Compose.

**Spec:** [docs/specs/2026-12-07-phase-3-droplet-design.md](../specs/2026-12-07-phase-3-droplet-design.md), sections "The services" and "Before Footfall listens on the internet". This is the first of the seven pull requests listed under "The pull requests". Each of the others will have a plan of its own.

## Global Constraints

- AGENTS.md's security requirements hold. This pull request changes no container setting in `runner/spec.py`.
- User ids: the orchestrator 10001, the web process 10002, and the egress proxy 10004 with a group of its own, 10004. Only the orchestrator and the runner are in group 10001.
- The web process may ask the orchestrator for `status`, `results`, `cancel`, and `runs`. It may never ask for `start` because `start` takes a folder that the command line has copied onto the server's disk.
- The orchestrator and the runner refuse a caller they do not know before they read its request. A caller whose user cannot be read is unknown.
- New settings: `FOOTFALL_DOMAIN`, a host name, and `FOOTFALL_SERVER_ADDRESSES`, IP addresses separated by commas. Both are optional and empty unless set. Setup writes them in pull request 2.
- No new dependencies. Uvicorn and `cryptography` arrive in later pull requests.
- Tests reach nothing but loopback. Every lookup in a test goes through a fake resolver.
- In tests the server's own addresses must pass `is_public_address`: use `1.1.1.1`, `8.8.4.4`, and `2606:4700:4700::1111`. A refusal in such a test can then come only from the new check.
- Messages and documents use British English and sentence case, with no em or en dashes. Each task that changes what an operator sees adds its line under `[Unreleased]` in CHANGELOG.md.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.
- Run everything with `uv run`.

## Review Focus

1. The server's address in another form, such as `::ffff:1.1.1.1` or a scoped IPv6 address, is refused like the plain form. (Task 4, `test_the_mapped_form_of_the_servers_address_is_refused`)
2. A host with several addresses is refused when any one of them is the server's, not only the first. (Task 4, `test_the_servers_address_is_refused_wherever_it_comes_in_the_answer`)
3. A caller whose user the kernel cannot report is refused by the orchestrator and by the runner. (Tasks 1 and 2, the `cannot_be_read` tests)
4. A full run refused for want of a key leaves no run row and no workspace. (Task 3, `test_a_full_run_with_no_key_is_refused_and_leaves_nothing`, and the command line's test)
5. With `FOOTFALL_DOMAIN` set to a name that does not resolve, the proxy exits and its message names the setting. It never serves without the domain's addresses. (Task 4, `test_the_proxy_will_not_start_when_its_domain_does_not_resolve`)

---

### Task 1: Who calls the orchestrator

**Files:**
- Create: `footfall/peers.py`
- Modify: `footfall/proxy/control.py` (use `peer_uid`; remove `_peer_uid` and the struct constants only it used)
- Modify: `footfall/orchestrator/server.py` (`_handle`, `listening`, `serve`, `run_service`)
- Modify: `docs/security.md` ("The orchestrator's socket"), `docs/architecture.md` ("The commands"), `CHANGELOG.md`
- Test: `tests/test_peers.py` (new), `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Produces:
  - `footfall.peers.peer_uid(sock: socket.socket) -> int | None`, moved from `proxy/control.py` unchanged in behaviour.
  - `footfall.peers.ORCHESTRATOR_UID: Final = 10001` and `footfall.peers.WEB_UID: Final = 10002`.
  - `footfall.orchestrator.server.OPERATIONS: Final[frozenset[str]]`, every op in `_OPS`.
  - `footfall.orchestrator.server.WEB_OPERATIONS: Final = frozenset({"status", "results", "cancel", "runs"})`.
  - `footfall.orchestrator.server.default_callers() -> dict[int, frozenset[str]]`, which is `{os.geteuid(): OPERATIONS, WEB_UID: WEB_OPERATIONS}`.
  - `listening(orchestrator, socket_path, *, callers: Mapping[int, frozenset[str]] | None = None)` and `serve(..., *, callers=None)`. `None` means `default_callers()`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_peers.py`:

```python
def test_peer_uid_reports_the_user_at_the_other_end() -> None:
    left, right = socket.socketpair(socket.AF_UNIX)
    with left, right:
        assert peer_uid(left) == os.getuid()


def test_peer_uid_is_none_for_a_socket_that_cannot_say() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        assert peer_uid(sock) is None
```

In `tests/test_orchestrator_protocol.py`, extend the module's serving helper to take `callers` and add:

```python
async def test_a_user_it_does_not_know_is_refused_before_it_writes_anything(...) -> None:
    # callers={os.getuid() + 1: OPERATIONS}. Connect and write nothing.
    # The reply arrives within a second, well inside the 30 second read timeout.
    assert reply == {"ok": False, "error": f"this socket does not answer user {os.getuid()}"}
    # The orchestrator answered nothing.


async def test_a_caller_whose_user_cannot_be_read_is_refused(monkeypatch, ...) -> None:
    monkeypatch.setattr(server, "peer_uid", lambda sock: None)
    assert reply == {"ok": False, "error": "this socket does not answer an unknown user"}


async def test_the_web_user_may_read_runs_but_not_start_one(...) -> None:
    # callers={os.getuid(): WEB_OPERATIONS}
    assert start_reply == {"ok": False, "error": f"user {os.getuid()} may not ask for start"}
    assert runs_reply["ok"] is True


def test_the_default_callers_are_the_orchestrators_own_user_and_the_web_process() -> None:
    assert default_callers() == {os.geteuid(): OPERATIONS, 10002: WEB_OPERATIONS}
    assert OPERATIONS == {"start", "status", "results", "cancel", "runs"}
    assert "start" not in WEB_OPERATIONS
```

The test of the unknown caller also checks the log: a warning `refused a connection from user <uid>` and nothing from the request.

- [ ] **Step 2: Run the tests and see them fail**

Run: `uv run pytest tests/test_peers.py tests/test_orchestrator_protocol.py -v`
Expected: FAIL. `footfall.peers` does not exist, and `listening` takes no `callers`.

- [ ] **Step 3: Implement**

Move `_peer_uid` and its struct constants to `footfall/peers.py` as `peer_uid`. `proxy/control.py` then imports it. In the orchestrator's `_handle`, read the caller's user from `writer.get_extra_info("socket")` before `_reply`. An unknown or unreadable user gets its refusal at once and the connection closes. A known user's request is parsed. A request for an operation outside that user's set gets the refusal the test quotes. The socket's mode stays 0600 here. Pull request 2 gives it to group 10003 when the web process arrives.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_peers.py tests/test_orchestrator_protocol.py tests/test_proxy_control.py -v`
Expected: PASS, the proxy's control tests included.

- [ ] **Step 5: Update the documents and commit**

In `docs/security.md`, say that the orchestrator asks the kernel who is calling. It accepts requests from its own user, and from the web process's user for four operations. CHANGELOG: "The orchestrator checks which user is calling its socket and refuses any user it does not know."

```bash
git add footfall/peers.py footfall/proxy/control.py footfall/orchestrator/server.py tests/test_peers.py tests/test_orchestrator_protocol.py docs/security.md docs/architecture.md CHANGELOG.md
git commit -m "Check who calls the orchestrator's socket"
```

### Task 2: Who calls the runner

**Files:**
- Modify: `footfall/runner/server.py` (`_handle`, `serve`)
- Modify: `footfall/__main__.py` (`run_runner` logs the user it answers)
- Modify: `docs/security.md`, `docs/architecture.md` ("The runner"), `CHANGELOG.md`
- Test: `tests/test_runner_protocol.py`

**Interfaces:**
- Consumes: `peer_uid` and `ORCHESTRATOR_UID` from Task 1.
- Produces: `footfall.runner.server.serve(service, socket_path, *, group: int | None = None, allowed_uid: int = ORCHESTRATOR_UID) -> None`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_a_user_other_than_the_orchestrators_is_refused_before_it_writes_anything(...) -> None:
    # serve(..., allowed_uid=os.getuid() + 1). Connect and write nothing.
    assert reply == {"ok": False, "error": f"this socket answers only user {os.getuid() + 1}"}
    # The service was asked nothing.


async def test_a_caller_whose_user_cannot_be_read_is_refused_by_the_runner(monkeypatch, ...) -> None:
    monkeypatch.setattr(runner_server, "peer_uid", lambda sock: None)
    assert reply["ok"] is False


def test_the_runner_answers_the_orchestrators_user_unless_told_otherwise() -> None:
    assert inspect.signature(serve).parameters["allowed_uid"].default == 10001
```

The existing tests in the module start `serve` with `allowed_uid=os.getuid()`.

- [ ] **Step 2: Run the tests and see them fail**

Run: `uv run pytest tests/test_runner_protocol.py -v`
Expected: FAIL. `serve` takes no `allowed_uid`.

- [ ] **Step 3: Implement**

`_handle` reads the caller's user before anything else. Any user but `allowed_uid` gets the refusal at once. It logs a warning with the user, as the proxy's control socket does. Issue #10 asked the runner to record which caller started each run. Only the orchestrator's user can now call the runner, and it starts every run. I say so in the pull request's description when it closes the issue.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_runner_protocol.py tests/test_runner_service.py -v`
Expected: PASS.

- [ ] **Step 5: Update the documents and commit**

CHANGELOG: "The runner accepts requests only from the orchestrator."

```bash
git add footfall/runner/server.py footfall/__main__.py tests/test_runner_protocol.py docs/security.md docs/architecture.md CHANGELOG.md
git commit -m "Let the runner answer only the orchestrator's user"
```

### Task 3: The orchestrator checks for the key

**Files:**
- Modify: `footfall/orchestrator/server.py` (`Orchestrator.__init__`, `_check`, `run_service`)
- Modify: `footfall/commands.py` (remove `_no_key` and its two calls)
- Modify: `docs/security.md` ("Your API key and your spend"), `CHANGELOG.md`
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_cli.py`

**Interfaces:**
- Produces:
  - `Orchestrator(limits, *, workspaces, execute, has_key: Callable[[], bool] = _key_in_environment)`, where `_key_in_environment()` is `bool(os.environ.get("ANTHROPIC_API_KEY"))`. Pull request 4 gives `has_key` the key on the orchestrator's volume.
  - `footfall.orchestrator.server.NO_KEY: Final = "the orchestrator has no Anthropic API key; set ANTHROPIC_API_KEY for it, or start a quick run or one with a fake: model"`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_a_full_run_with_no_key_is_refused_and_leaves_nothing(...) -> None:
    orchestrator = Orchestrator(limits, workspaces=workspaces, execute=never, has_key=lambda: False)
    with pytest.raises(Refused, match="no Anthropic API key"):
        await orchestrator.start(start_fields(mode="full", model=DEFAULT_MODEL))
    assert not await Run.objects.filter(run_id=run_id).aexists()


async def test_with_no_key_a_quick_run_and_a_fake_model_still_start(...) -> None:
    # has_key=lambda: False. A quick run of DEFAULT_MODEL and a full run of a fake: script
    # are both queued.
```

In `tests/test_cli.py`:

```python
def test_a_full_run_with_no_key_shows_the_orchestrators_refusal(...) -> None:
    # The orchestrator's fake refuses start with NO_KEY. The command prints it after
    # "footfall run: ", exits 1, and leaves no workspace behind.


def test_the_command_line_no_longer_checks_for_the_key_itself() -> None:
    assert not hasattr(commands, "_no_key")
```

`DEFAULT_MODEL` is `footfall.tester.model.DEFAULT_MODEL`. Existing tests that start a full run of a real model pass `has_key=lambda: True`.

- [ ] **Step 2: Run the tests and see them fail**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_cli.py -v`
Expected: FAIL. `Orchestrator` takes no `has_key`, and `commands._no_key` still exists.

- [ ] **Step 3: Implement**

In `_check`, once `model_from_spec(model)` has accepted the model and before the workspace is read, raise `Refused(NO_KEY)` for a full run of a model that is not `fake:` when `has_key()` is false. `run_service` passes `has_key=lambda: bool(environ.get("ANTHROPIC_API_KEY"))`. The command line now exits 1, as for any refusal. `_no_key` exited 2.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_orchestrator_run.py tests/test_cli.py -v`
Expected: PASS.

- [ ] **Step 5: Update the documents and commit**

CHANGELOG: "The orchestrator refuses a full run when it has no Anthropic API key. `footfall run` and `footfall test` then exit 1 with the orchestrator's message."

```bash
git add footfall/orchestrator/server.py footfall/commands.py tests/test_orchestrator_protocol.py tests/test_cli.py docs/security.md CHANGELOG.md
git commit -m "Move the check for an API key into the orchestrator"
```

### Task 4: The proxy refuses the server's own addresses

**Files:**
- Modify: `footfall/hosts.py`
- Modify: `footfall/proxy/server.py` (`ProxyServer.__init__`, `_look_up`)
- Modify: `footfall/__main__.py` (`Settings`, the settings table in the docstring, `run_proxy`, the `proxy` command's error handling)
- Modify: `docs/security.md` ("What a run can reach"), `docs/architecture.md` ("The egress proxy", "Settings"), `CHANGELOG.md`
- Test: `tests/test_hosts.py`, `tests/test_proxy_server.py`, `tests/test_cli.py`

**Interfaces:**
- Produces, in `footfall/hosts.py`:
  - `type IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address`
  - `parse_addresses(text: str) -> frozenset[IPAddress]`. It splits on commas and strips spaces. Empty text gives an empty set. It stores an IPv4-mapped IPv6 address as the IPv4 address inside it. Anything else raises `HostError(f"{item!r} is not an IP address")`.
  - `resolve_public(host, port, resolver=system_resolver, *, own: frozenset[IPAddress] = frozenset()) -> str`. It raises `HostError(f"{host} resolves to {address}, which is this server's own address")` when any address of the host, with its scope removed and an IPv4-mapped address taken as its IPv4, is in `own`.
  - `async own_addresses(domain: str | None, listed: frozenset[IPAddress], resolver: Resolver = system_resolver) -> frozenset[IPAddress]`. It returns `listed` and every address `domain` resolves to on port 443. It raises `HostError(f"FOOTFALL_DOMAIN, {domain}, does not resolve")` when the domain does not resolve.
- Produces elsewhere:
  - `ProxyServer(..., own: frozenset[IPAddress] = frozenset())`, which passes `own` to `resolve_public` in its default `resolve`.
  - `Settings.domain: str | None`, checked with `validate_host_name`, and `Settings.server_addresses: frozenset[IPAddress]`, from `parse_addresses`. A bad value raises `SettingsError` naming its variable.

- [ ] **Step 1: Write the failing tests**

In `tests/test_hosts.py`, with a fake resolver that maps names to address lists:

```python
async def test_a_host_that_resolves_to_the_servers_own_address_is_refused() -> None:
    own = parse_addresses("1.1.1.1")
    with pytest.raises(HostError, match="this server's own address"):
        await resolve_public("footfall.example.com", 443, fake({"footfall.example.com": ["1.1.1.1"]}), own=own)


async def test_the_servers_address_is_refused_wherever_it_comes_in_the_answer() -> None:
    own = parse_addresses("2606:4700:4700::1111")
    answer = {"mixed.example.com": ["8.8.4.4", "2606:4700:4700::1111"]}
    with pytest.raises(HostError):
        await resolve_public("mixed.example.com", 443, fake(answer), own=own)


async def test_the_mapped_form_of_the_servers_address_is_refused() -> None:
    own = parse_addresses("1.1.1.1")
    with pytest.raises(HostError):
        await resolve_public("mapped.example.com", 443, fake({"mapped.example.com": ["::ffff:1.1.1.1"]}), own=own)


async def test_a_scoped_form_of_the_servers_address_is_refused() -> None:
    own = parse_addresses("2606:4700:4700::1111")
    with pytest.raises(HostError):
        await resolve_public("scoped.example.com", 443, fake({"scoped.example.com": ["2606:4700:4700::1111%eth0"]}), own=own)


async def test_other_public_hosts_still_resolve() -> None:
    own = parse_addresses("1.1.1.1")
    assert await resolve_public("dns.example.com", 443, fake({"dns.example.com": ["8.8.4.4"]}), own=own) == "8.8.4.4"


def test_parse_addresses() -> None:
    assert parse_addresses("") == frozenset()
    assert parse_addresses(" 1.1.1.1, 2606:4700:4700::1111 ") == {
        ipaddress.ip_address("1.1.1.1"), ipaddress.ip_address("2606:4700:4700::1111")
    }
    assert parse_addresses("::ffff:1.1.1.1") == {ipaddress.ip_address("1.1.1.1")}
    for bad in ("1.1.1", "footfall.example.com", "1.1.1.1,,8.8.4.4"):
        with pytest.raises(HostError):
            parse_addresses(bad)


async def test_own_addresses_adds_every_address_the_domain_resolves_to() -> None:
    answer = {"footfall.example.com": ["1.1.1.1", "2606:4700:4700::1111"]}
    found = await own_addresses("footfall.example.com", parse_addresses("8.8.4.4"), fake(answer))
    assert found == parse_addresses("1.1.1.1, 2606:4700:4700::1111, 8.8.4.4")


async def test_own_addresses_refuses_a_domain_that_does_not_resolve() -> None:
    with pytest.raises(HostError, match="FOOTFALL_DOMAIN"):
        await own_addresses("nowhere.example.com", frozenset(), fake({}))
```

In `tests/test_proxy_server.py`:

```python
async def test_a_manifest_that_lists_the_instances_own_domain_is_refused(...) -> None:
    # The run's allow list names footfall.example.com. pooled_resolver is patched to a fake
    # in which that name resolves to 1.1.1.1. ProxyServer(own=parse_addresses("1.1.1.1")) keeps
    # its default resolve. A CONNECT to footfall.example.com:443 gets the same answer as a
    # host that resolves to a private address, and nothing is dialled.
```

In `tests/test_cli.py`:

```python
def test_the_domain_and_the_servers_addresses_are_settings() -> None:
    settings = Settings.from_env({"FOOTFALL_DOMAIN": "Footfall.Example.com", "FOOTFALL_SERVER_ADDRESSES": "1.1.1.1"})
    assert settings.domain == "footfall.example.com"
    assert settings.server_addresses == parse_addresses("1.1.1.1")
    assert Settings.from_env({}).domain is None
    assert Settings.from_env({}).server_addresses == frozenset()
    for env in ({"FOOTFALL_DOMAIN": "1.1.1.1"}, {"FOOTFALL_SERVER_ADDRESSES": "nowhere"}):
        with pytest.raises(SettingsError, match=next(iter(env))):
            Settings.from_env(env)


def test_the_proxy_will_not_start_when_its_domain_does_not_resolve(...) -> None:
    # system_resolver is patched to raise OSError. `footfall proxy` with FOOTFALL_DOMAIN set
    # prints "footfall proxy: FOOTFALL_DOMAIN, nowhere.example.com, does not resolve" and exits 2.
```

- [ ] **Step 2: Run the tests and see them fail**

Run: `uv run pytest tests/test_hosts.py tests/test_proxy_server.py tests/test_cli.py -v`
Expected: FAIL. `parse_addresses`, `own_addresses`, and the `own` keyword do not exist.

- [ ] **Step 3: Implement**

`resolve_public` checks every address against `own` in the same loop that checks it is public. `run_proxy` calls `own_addresses(settings.domain, settings.server_addresses)` once at start and gives the result to `ProxyServer`. It logs only how many of the server's addresses the proxy refuses. The domain is resolved once at start because setup restarts the stack whenever the domain changes.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_hosts.py tests/test_proxy_server.py tests/test_proxy_policy.py tests/test_cli.py -v`
Expected: PASS.

- [ ] **Step 5: Update the documents and commit**

Add both settings to the docstring's settings table and to `docs/architecture.md`. In `docs/security.md`, say that the proxy refuses the server's own addresses. CHANGELOG: "The egress proxy refuses the addresses in `FOOTFALL_SERVER_ADDRESSES` and every address that `FOOTFALL_DOMAIN` resolves to."

```bash
git add footfall/hosts.py footfall/proxy/server.py footfall/__main__.py tests/test_hosts.py tests/test_proxy_server.py tests/test_cli.py docs/security.md docs/architecture.md CHANGELOG.md
git commit -m "Let the egress proxy refuse the server's own addresses"
```

### Task 5: The egress proxy's own user

**Files:**
- Modify: `images/footfall/Dockerfile` (the user, the group, and `/run/footfall-proxy`)
- Modify: `deploy/dev/compose.yaml` (the proxy's `user`, and the header's comment on users)
- Modify: `.github/workflows/isolation.yml` (the owner of `/var/lib/footfall/test-logs`, which only the proxy writes)
- Modify: `docs/security.md` ("What each container holds"), `docs/architecture.md` ("Three containers"), `CHANGELOG.md`
- Test: `tests/test_compose.py`

**Interfaces:**
- Consumes: nothing from earlier tasks.
- Produces: the image has a group `footfall-proxy` with gid 10004 and a user `footfall-proxy` with uid 10004 and no login shell. `/run/footfall-proxy` belongs to `footfall-proxy:footfall-proxy` with mode 0700. The runner reaches the control socket as root, as now.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_proxy_runs_as_its_own_user_outside_the_runners_group() -> None:
    assert '    user: "10004:10004"' in BLOCKS["proxy"]


def test_only_the_orchestrator_and_the_runner_mount_the_runners_socket() -> None:
    for name, block in BLOCKS.items():
        mounts = listed(block, "volumes")
        assert ("runner-socket:/run/footfall" in mounts) == (name in {"orchestrator", "runner"})
```

`test_the_image_makes_the_socket_folders` changes to expect `--owner footfall-proxy --group footfall-proxy --mode 0700 /run/footfall-proxy` and `useradd --system --uid 10004 --gid footfall-proxy`.

- [ ] **Step 2: Run the tests and see them fail**

Run: `uv run pytest tests/test_compose.py -v`
Expected: FAIL on the proxy's user and the image's folder.

- [ ] **Step 3: Implement**

Add the group and the user to the `RUN groupadd` step in the image and give them `/run/footfall-proxy`. Give the proxy `user: "10004:10004"` in the compose file with a comment saying why. In the isolation workflow, make `/var/lib/footfall/test-logs` belong to 10004, after checking that nothing but the proxy writes there.

- [ ] **Step 4: Run the tests and see them pass**

Run: `uv run pytest tests/test_compose.py tests/test_images.py -v`
Expected: PASS.

- [ ] **Step 5: Update the documents and commit**

CHANGELOG: "The egress proxy runs as a user of its own, 10004. That user cannot reach the runner's socket."

```bash
git add images/footfall/Dockerfile deploy/dev/compose.yaml .github/workflows/isolation.yml tests/test_compose.py docs/security.md docs/architecture.md CHANGELOG.md
git commit -m "Run the egress proxy as a user of its own"
```

### Task 6: The whole pull request

- [ ] **Step 1: Run every check**

Run: `uv run pre-commit run --all-files && uv run pytest --cov`
Expected: every hook passes, and coverage stays above the floor of 90%.

- [ ] **Step 2: Push, open the pull request, and watch the isolation workflow**

The isolation workflow runs the real stack with the proxy as user 10004, and it must pass. The pull request's description explains that only the orchestrator's user can now call the runner. Issue #10's request to record each run's caller then has nothing to record. The pull request closes #11, #10, and #40.
