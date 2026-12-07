# Phase 3, pull request 2: on the droplet implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Footfall runs on a droplet behind Caddy, from the production compose file, the `cloud-init` file, and the host's `footfall` command, with its disk and memory limits. Its web process serves a health check and a first-run page that accepts the setup code.

**Architecture:** Five services run from one compose file in `deploy/`. Caddy takes ports 80 and 443 and passes requests to the web process, a Django application under Uvicorn. The web process runs as 10002 and shares group 10003 with the orchestrator. That group owns the run database, the results, and the orchestrator's socket. The orchestrator issues the setup code and keeps only its hash in the run database. The first-run page checks the code there. A POSIX shell script, `deploy/footfall`, installed as `/usr/local/bin/footfall`, writes `footfall.env`, builds a branch's images on the droplet, reports the installed version, and runs `doctor`. Every other command goes to the orchestrator's container. `doctor` asks the orchestrator to start a probe through the runner with the settings every run gets.

**Tech Stack:** Python 3.14, Django 6.1, Uvicorn, Caddy 2, Docker Compose, cloud-init, POSIX `sh`.

**Spec:** [docs/specs/2026-12-07-phase-3-droplet-design.md](../specs/2026-12-07-phase-3-droplet-design.md), sections "The services", "Setting up an instance", "The footfall command", and "Before Footfall listens on the internet". This is the second of the seven pull requests listed under "The pull requests".

## Global Constraints

- The five services and their users, from the spec: Caddy as a user of its own, the web process as 10002 with a group of its own, the orchestrator as 10001, the runner as root in group 10001, and the egress proxy as 10004. Only the orchestrator runs as 10001. Only the orchestrator and the runner are in group 10001. Group 10003 owns the run database, the results, and the orchestrator's socket. The orchestrator and the web process are both in it.
- Caddy's user is 10005, with a group of its own, 10005. The spec leaves the number open; this plan fixes it.
- `/opt/footfall/footfall.env` holds the domain, the server's public addresses, and Django's secret key. It belongs to root with mode 0600. Compose passes each service only what it needs from that file. The web process gets the domain and the secret key. The egress proxy gets the domain and the addresses. Caddy gets the domain.
- The setup code has 12 characters from an alphabet without look-alike characters. It works once within 24 hours and stops working after 10 wrong tries. Footfall keeps only its SHA-256 hash. `footfall setup` prints a new code whenever it runs before the App exists. In this pull request the App never exists.
- Memory limits: 1 GiB for the orchestrator, 512 MiB for the web process, and 256 MiB each for the runner, the proxy, and Caddy. A test fails if a service has no limit.
- The disk limit: `cloud-init` makes a 32 GiB file, formats it as ext4, and mounts it at `/var/lib/footfall-runs` at every boot.
- DigitalOcean's metadata service gives the `cloud-init` file to anything on the droplet, so the file holds no secrets.
- `update` never falls back to `main`. With `FOOTFALL_REF` set to a branch and `--build`, it fetches that branch's source and builds its images on the droplet. Installing a release is pull request 7's.
- Any command the host script does not know goes to `docker compose exec orchestrator footfall …`.
- AGENTS.md's security requirements hold. This pull request changes no container setting in `runner/spec.py`. The host's `footfall` command runs `docker` as root on the host, as the spec designs it. No Footfall service gains the Docker socket.
- `WEB_OPERATIONS` stays `{"status", "results", "cancel", "runs"}`. The new operations, `setup_code` and `doctor`, are the orchestrator's own user's alone.
- One new runtime dependency, `uvicorn`, approved on 7 December 2026, without its `standard` extra. `uv.lock` is written with uv 0.13.10, the version `images/footfall/Dockerfile` copies in, through `uvx uv@0.13.10 lock`. Fetching that uv is a download. Ask before running it. `cryptography` arrives in pull request 3.
- This pull request does not change AGENTS.md. Pull request 6 brings the count in its ninth rule up to date, as the spec says.
- The setup code, Django's secret key, and the Anthropic key are never logged. The setup code appears only on the standard output of `footfall setup-code` and `footfall setup`.
- Tests reach nothing but loopback. The host script's tests put fake commands first on `PATH`. In tests the domain is `footfall.example`. The droplet's addresses are `192.0.2.10` and `2001:db8::10`.
- Messages and documents use British English and sentence case, with no em or en dashes. Each task that changes what an operator sees adds its line under `[Unreleased]` in CHANGELOG.md.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.
- Run everything with `uv run`.

## Review Focus

1. A setup code typed in lower case, with spaces, or without its hyphens is the same code. One with a character outside the alphabet counts as a wrong try. (Task 3, `test_a_code_typed_in_lower_case_with_spaces_is_accepted` and `test_a_character_outside_the_alphabet_is_a_wrong_try`)
2. The tenth wrong try closes the code. The right code after it gets the same refusal as an expired one. (Task 3, `test_the_right_code_after_ten_wrong_tries_is_refused`)
3. A domain can resolve to the droplet and to a registrar's parking address as well. Setup then stops before it writes `footfall.env` and says which address is not the droplet's. (Task 8, `test_setup_refuses_a_domain_with_an_address_that_is_not_the_droplets`)
4. Running `sudo footfall setup` again keeps Django's secret key and leaves one line for each setting. (Task 8, `test_running_setup_again_keeps_the_secret_key`)
5. A `FOOTFALL_REF` that could be read as an option or a path, or a branch whose build fails, leaves the installed files and the running stack as they were. (Task 8, `test_update_refuses_a_ref_that_could_be_an_option` and `test_a_failed_build_replaces_nothing`)

---

### Task 1: The shared group and the orchestrator's socket

**Files:**
- Modify: `images/footfall/Dockerfile` (users, groups, and the two folders below)
- Modify: `footfall/peers.py`, `footfall/orchestrator/server.py` (`_bind`, `listening`, `serve`, `run_service`), `footfall/__main__.py` (`run_orchestrator`), `footfall/db.py` (`setup`)
- Modify: `docs/security.md` ("The orchestrator's socket", "What each container holds"), `images/README.md`, `CHANGELOG.md`
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_images.py`, `tests/test_compose.py` (`test_the_image_makes_the_socket_folders`), `tests/test_async_database.py`

**Interfaces:**
- Produces:
  - `footfall.peers.SHARED_GID: Final = 10003`.
  - `footfall.peers.shared_group() -> int | None`: `SHARED_GID` when the process is in that group, from `os.getgroups()`, else `None`.
  - `listening(orchestrator, socket_path, *, callers=None, group: int | None = None)`, `serve(..., group=None)`, and `run_service(..., socket_group: int | None = None)`. With a group, the socket is mode 0660 and belongs to that group, and a socket folder that has to be made is mode 0750 with that group. Without one, nothing changes: mode 0600 and a folder of 0700.
  - `footfall.db.setup(database)` makes the database file with mode 0660 when it is missing and sets 0660 on it when it is not. SQLite gives the `-wal` and `-shm` files the database file's mode when it makes them, so the orchestrator never changes their modes itself. It could not change one that the web process made.

The image makes these, with `footfall` gaining `footfall-shared` as a supplementary group:

```
groupadd --system --gid 10002 footfall-web
groupadd --system --gid 10003 footfall-shared
useradd --system --uid 10001 --gid footfall --groups footfall-shared --home-dir /var/lib/footfall --shell /usr/sbin/nologin footfall
useradd --system --uid 10002 --gid footfall-web --groups footfall-shared --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin footfall-web
install --directory --owner footfall --group footfall-shared --mode 0750 /var/lib/footfall
install --directory --owner footfall --group footfall-shared --mode 0750 /run/footfall-orchestrator
```

The proxy's user stays outside both groups, so it still cannot enter `/var/lib/footfall` and keeps `working_dir: /`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_orchestrator_protocol.py`, with a group the test process is in other than its own, so that the default cannot pass:

```python
async def test_a_socket_with_a_group_is_shared_with_that_group(tmp_path: Path) -> None:
    others = [g for g in os.getgroups() if g != os.getegid()]
    if not others:
        pytest.skip("the test process is in no group but its own")
    path = tmp_path / "orchestrator" / "orchestrator.sock"
    async with listening(_orchestrator(), path, group=others[0]):
        assert stat.S_IMODE(path.stat().st_mode) == 0o660
        assert path.stat().st_gid == others[0]
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o750
        assert path.parent.stat().st_gid == others[0]

async def test_a_socket_without_a_group_stays_the_orchestrators_alone(tmp_path: Path) -> None:
    path = tmp_path / "orchestrator" / "orchestrator.sock"
    async with listening(_orchestrator(), path):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700

def test_shared_group_is_10003_only_for_a_member(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "getgroups", lambda: [10001, 10003])
    assert shared_group() == 10003
    monkeypatch.setattr(os, "getgroups", lambda: [10001])
    assert shared_group() is None
```

Use the file's own helper for an orchestrator in place of `_orchestrator()`.

In `tests/test_async_database.py`, with the test's umask at 0o022 so that the old behaviour gives 0o644:

```python
def test_the_database_is_shared_with_the_group(tmp_path: Path) -> None:
    database = tmp_path / "footfall.sqlite3"
    db.setup(database)
    for path in tmp_path.glob("footfall.sqlite3*"):
        assert stat.S_IMODE(path.stat().st_mode) == 0o660, path.name
```

In `tests/test_images.py`, pin both `useradd` lines and both `groupadd` lines above exactly, so that dropping `--groups footfall-shared` or adding `footfall` to the web user's groups fails. Pin the two `install --directory` lines. In `tests/test_compose.py`, change `test_the_image_makes_the_socket_folders` to expect the orchestrator's folder above.

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_async_database.py tests/test_images.py tests/test_compose.py -q`
Expected: FAIL. `listening` takes no `group`, `shared_group` does not exist, the database is 0o644, and the image has no web user.

- [ ] **Step 3: Implement**

`_bind` takes the group. It sets the mode with the umask from the moment the socket exists, as it does now, then `os.chown(path, -1, group)` and `chmod`. `db.setup` makes the database file with mode 0660 before Django opens it. `run_orchestrator` passes `socket_group=shared_group()`.

- [ ] **Step 4: Run the tests and the files they touch**

Run: `uv run pytest tests/test_orchestrator_protocol.py tests/test_async_database.py tests/test_images.py tests/test_compose.py tests/test_cli.py -q`
Expected: PASS.

- [ ] **Step 5: Update the documents and commit**

`docs/security.md` says the orchestrator's socket is shared with group 10003, which only the orchestrator and the web process are in, and that the web process may ask for the four operations. `images/README.md` lists the web user and the shared group. CHANGELOG under `### Security`: "The orchestrator's socket and the run database are shared with group 10003, which holds the orchestrator and the web process."

```bash
git add -A && git commit -m "Share the orchestrator's socket and the database with group 10003"
```

---

### Task 2: The runner's images from its environment

**Files:**
- Modify: `footfall/__main__.py` (`_DEFAULTS`, `Settings`, `run_runner`, the docstring's table)
- Modify: `CHANGELOG.md`
- Test: `tests/test_cli.py`

**Interfaces:**
- Produces: `Settings.browsers_image`, `Settings.python_image`, and `Settings.node_image`, all `str`, from `FOOTFALL_BROWSERS_IMAGE`, `FOOTFALL_PYTHON_IMAGE`, and `FOOTFALL_NODE_IMAGE`. The defaults are today's tags: `footfall-browsers:dev`, `footfall-python3.13:dev`, and `footfall-node26:dev`. `run_runner` passes `images={"python3.13": settings.python_image, "node26": settings.node_image}` and `browsers_image=settings.browsers_image`. `RUNTIME_IMAGES` and `BROWSERS_IMAGE` remain as the defaults' source.

The production compose file names the images by version. The runner takes those names from its environment.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_runner_takes_its_images_from_the_environment() -> None:
    settings = Settings.from_env({
        "FOOTFALL_BROWSERS_IMAGE": "ghcr.io/negroni-venture-studios/footfall-browsers:build-0123456789ab",
        "FOOTFALL_PYTHON_IMAGE": "ghcr.io/negroni-venture-studios/footfall-python3.13:build-0123456789ab",
        "FOOTFALL_NODE_IMAGE": "ghcr.io/negroni-venture-studios/footfall-node26@sha256:" + "a" * 64,
    })
    assert settings.browsers_image == "ghcr.io/negroni-venture-studios/footfall-browsers:build-0123456789ab"
    assert settings.python_image.endswith("footfall-python3.13:build-0123456789ab")
    assert settings.node_image.endswith("@sha256:" + "a" * 64)

def test_the_images_default_to_the_development_tags() -> None:
    settings = Settings.from_env({})
    assert (settings.browsers_image, settings.python_image, settings.node_image) == (
        "footfall-browsers:dev", "footfall-python3.13:dev", "footfall-node26:dev")

@pytest.mark.parametrize("value", ["Footfall:dev", "--privileged", "img;rm -rf /", " ", "img@sha256:abc", "img:"])
def test_an_image_that_is_not_a_reference_is_refused(value: str) -> None:
    with pytest.raises(SettingsError, match="FOOTFALL_PYTHON_IMAGE"):
        Settings.from_env({"FOOTFALL_PYTHON_IMAGE": value})
```

Add a test that `run_runner` hands the three settings to `RunnerService`, patching `RunnerService` as the file's existing runner tests do.

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_cli.py -q -k image`
Expected: FAIL with `AttributeError` on `browsers_image`.

- [ ] **Step 3: Implement**

An image is lower-case path components of letters, digits, `.`, `_`, and `-`, separated by `/`, then an optional `:tag` of up to 128 of `[A-Za-z0-9_.-]` that does not start with `.` or `-`, then an optional `@sha256:` and 64 lower-case hex digits. A value set but empty is an error, as for the limits.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_cli.py tests/test_runner_service.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

CHANGELOG under `### Added`: "`FOOTFALL_BROWSERS_IMAGE`, `FOOTFALL_PYTHON_IMAGE`, and `FOOTFALL_NODE_IMAGE` name the images the runner starts."

```bash
git add -A && git commit -m "Name the runner's images in its environment"
```

---

### Task 3: The setup code

**Files:**
- Create: `footfall/setup_code.py`, `footfall/runs/migrations/0002_setupcode.py` (with `makemigrations`)
- Modify: `footfall/runs/models.py` (`SetupCode`), `footfall/orchestrator/server.py` (`_OPS`, `Orchestrator.answer`), `footfall/orchestrator/client.py`, `footfall/commands.py`, `footfall/__main__.py` (the `setup-code` command and the docstring)
- Modify: `docs/architecture.md` ("The commands"), `CHANGELOG.md`
- Test: `tests/test_setup_code.py` (new), `tests/test_orchestrator_protocol.py`, `tests/test_cli.py`

**Interfaces:**
- Produces:
  - `footfall.setup_code.ALPHABET: Final = "23456789ABCDEFGHJKMNPQRSTVWXYZ"`, `LENGTH: Final = 12`, `LIFETIME: Final = timedelta(hours=24)`, and `MOST_WRONG: Final = 10`.
  - `class Outcome(Enum)` with `ACCEPTED`, `WRONG`, and `CLOSED`.
  - `issue(now: datetime) -> str`: deletes any earlier code, stores the SHA-256 hex digest of the 12 characters, and returns them in three groups of four joined by hyphens, such as `ABCD-EFGH-JKMN`. Characters come from `secrets.choice`.
  - `check(typed: str, now: datetime) -> Outcome`: one transaction, which the database's `IMMEDIATE` mode makes a writer from its start. It upper-cases what was typed and removes whitespace and hyphens. With no code, a used one, one issued `LIFETIME` or more before `now`, or one with `MOST_WRONG` wrong tries, it returns `CLOSED` and changes nothing. Otherwise it compares digests with `hmac.compare_digest`. A match sets `used_at` and returns `ACCEPTED`. Anything else adds a wrong try and returns `WRONG`.
  - `footfall.runs.models.SetupCode` with `code_hash = CharField(max_length=64)`, `created_at = DateTimeField()`, `wrong_tries = PositiveSmallIntegerField(default=0)`, and `used_at = DateTimeField(null=True)`.
  - The orchestrator's operation `setup_code`, with no fields, in `OPERATIONS` and not in `WEB_OPERATIONS`. It answers `{"code": "ABCD-EFGH-JKMN"}`.
  - `OrchestratorClient.setup_code() -> str`.
  - `footfall setup-code`, which prints the code alone on standard output and exits 0. It fails as the other commands do when the orchestrator cannot be reached.

The orchestrator issues the code because it owns the run database's schema and runs as the user the host script reaches through `docker compose exec`. The web process checks the code in the same database, so the check needs no new operation for the web process.

- [ ] **Step 1: Write the failing tests**

In `tests/test_setup_code.py`, with the test database fixture the run models' tests use and `NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)`:

```python
def test_a_code_is_twelve_characters_from_the_alphabet() -> None:
    code = issue(NOW)
    assert re.fullmatch(r"[2-9A-Z]{4}-[2-9A-Z]{4}-[2-9A-Z]{4}", code)
    assert set(code.replace("-", "")) <= set(ALPHABET)

def test_the_alphabet_has_no_look_alikes() -> None:
    assert not set("01ILOU") & set(ALPHABET)
    assert len(set(ALPHABET)) == len(ALPHABET) == 30

def test_only_the_hash_is_kept() -> None:
    code = issue(NOW)
    row = SetupCode.objects.get()
    assert row.code_hash == hashlib.sha256(code.replace("-", "").encode()).hexdigest()
    assert code.replace("-", "") not in repr(model_to_dict(row))

def test_a_code_typed_in_lower_case_with_spaces_is_accepted() -> None:
    code = issue(NOW)
    assert check(" " + code.replace("-", " ").lower() + "\n", NOW + timedelta(minutes=1)) is Outcome.ACCEPTED

def test_the_code_works_once() -> None:
    code = issue(NOW)
    assert check(code, NOW) is Outcome.ACCEPTED
    assert check(code, NOW) is Outcome.CLOSED

def test_the_code_stops_working_after_24_hours() -> None:
    code = issue(NOW)
    assert check(code, NOW + LIFETIME) is Outcome.CLOSED
    code = issue(NOW)
    assert check(code, NOW + LIFETIME - timedelta(seconds=1)) is Outcome.ACCEPTED

def test_the_right_code_after_ten_wrong_tries_is_refused() -> None:
    code = issue(NOW)
    for _ in range(MOST_WRONG):
        assert check("2222-2222-2222", NOW) is Outcome.WRONG
    assert check(code, NOW) is Outcome.CLOSED
    assert SetupCode.objects.get().wrong_tries == MOST_WRONG

def test_the_right_code_after_nine_wrong_tries_is_accepted() -> None:
    code = issue(NOW)
    for _ in range(MOST_WRONG - 1):
        check("2222-2222-2222", NOW)
    assert check(code, NOW) is Outcome.ACCEPTED

def test_a_character_outside_the_alphabet_is_a_wrong_try() -> None:
    issue(NOW)
    assert check("OOOO-OOOO-OOOO", NOW) is Outcome.WRONG
    assert SetupCode.objects.get().wrong_tries == 1

def test_a_new_code_replaces_the_old_one() -> None:
    old, new = issue(NOW), issue(NOW)
    assert SetupCode.objects.count() == 1
    assert check(old, NOW) is Outcome.WRONG
    assert check(new, NOW) is Outcome.ACCEPTED

def test_with_no_code_issued_every_try_is_closed() -> None:
    assert check("ABCD-EFGH-JKMN", NOW) is Outcome.CLOSED
```

The chance that `2222-2222-2222` is the issued code is 1 in 30 to the power 12.

In `tests/test_orchestrator_protocol.py`: the orchestrator's own user gets a code that `check` then accepts; user 10002 asking for `setup_code` is refused with the file's refusal for an operation outside its set; and no log record holds the code (`caplog`).

In `tests/test_cli.py`: `footfall setup-code` against the file's fake orchestrator prints the code and a newline and nothing else.

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_setup_code.py tests/test_orchestrator_protocol.py tests/test_cli.py -q`
Expected: FAIL with `ModuleNotFoundError: footfall.setup_code`.

- [ ] **Step 3: Implement**

Make the migration with `uv run python -m django makemigrations runs` under `footfall.settings`. The orchestrator calls `issue` through `sync_to_async`, as it calls the other models.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_setup_code.py tests/test_orchestrator_protocol.py tests/test_cli.py tests/test_runs_models.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

CHANGELOG under `### Added`: "`footfall setup-code` prints a one-time setup code for the first-run page. Footfall keeps only its hash."

```bash
git add -A && git commit -m "Issue a one-time setup code and keep only its hash"
```

---

### Task 4: The web process and its health check

**Files:**
- Modify: `pyproject.toml` and `uv.lock` (add `uvicorn`; ask before fetching uv 0.13.10), `THIRD_PARTY_LICENCES.md` if `scripts/check_licences.py` asks for it
- Modify: `footfall/settings.py` (the web's settings, and the docstring that says there is no secret key)
- Create: `footfall/web/__init__.py`, `footfall/web/apps.py`, `footfall/web/urls.py`, `footfall/web/views.py`, `footfall/web/asgi.py`, `footfall/web/server.py`
- Modify: `footfall/__main__.py` (the `web` command and the docstring), `docs/architecture.md`, `CHANGELOG.md`
- Test: `tests/test_web.py` (new), `tests/test_cli.py`, `tests/test_package.py` if it counts the dependencies

**Interfaces:**
- Consumes: `footfall.db` for the database, as every other process does.
- Produces:
  - `footfall.web.server.WEB_PORT: Final = 8000`.
  - `footfall.web.server.web_config(*, host: str = "0.0.0.0", port: int = WEB_PORT) -> uvicorn.Config`: the application `footfall.web.asgi:application`, `proxy_headers=True`, `forwarded_allow_ips="*"`, `server_header=False`, `lifespan="off"`, `ws="none"`, `http="h11"`, `log_config=None`, and `access_log=True`. Only Caddy can reach the web process. Every forwarded header therefore comes from Caddy.
  - `footfall web`: refuses to start, exiting 2, unless `FOOTFALL_DOMAIN` is set and `FOOTFALL_SECRET_KEY` has at least 50 characters. It says which variable is wrong and never prints the key. It then serves `web_config()` until stopped.
  - `GET /health` and `HEAD /health`: 200, `text/plain`, body `ok\n`, `Cache-Control: no-store`, when a read of the `django_migrations` table succeeds. Otherwise 503 with `the database is not ready\n`. Other methods get 405.
  - The web process never makes or migrates the database. Django's SQLite backend opens every name as a URI. `footfall/web/asgi.py` sets the database's name to `file:<FOOTFALL_DATABASE>?mode=rw` before Django sets up. Until the orchestrator has made the file, every request that reads the database fails and `/health` answers 503. A file the web process made would be its own, with its umask's mode, and the orchestrator could not write to it.
- The web's settings in `footfall/settings.py`, which the orchestrator ignores:
  - `SECRET_KEY` from `FOOTFALL_SECRET_KEY`, empty when unset. Only the web process reads it.
  - `ALLOWED_HOSTS` is `[FOOTFALL_DOMAIN]` and `CSRF_TRUSTED_ORIGINS` is `["https://" + FOOTFALL_DOMAIN]`. Both are empty when the domain is unset.
  - `INSTALLED_APPS` adds `footfall.web`. `ROOT_URLCONF = "footfall.web.urls"`. `DEBUG = False`.
  - `MIDDLEWARE`: `SecurityMiddleware`, `ContentSecurityPolicyMiddleware`, `CommonMiddleware`, `CsrfViewMiddleware`, `XFrameOptionsMiddleware`.
  - `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")`, `SECURE_HSTS_SECONDS = 31536000`, `SECURE_REFERRER_POLICY = "same-origin"`, `X_FRAME_OPTIONS = "DENY"`, `CSRF_COOKIE_SECURE = True`, `CSRF_COOKIE_HTTPONLY = True`, and `SESSION_COOKIE_SECURE = True`.
  - `SECURE_CSP` gives exactly `default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`.
  - `TEMPLATES` with `APP_DIRS = True`.

The settings stay in one module because the tests and the orchestrator configure Django once per process. The secret key stays out of `Settings`, whose `repr` would print it.

- [ ] **Step 1: Write the failing tests**

In `tests/test_web.py`, with `override_settings(ALLOWED_HOSTS=["footfall.example"], CSRF_TRUSTED_ORIGINS=["https://footfall.example"])`, a client sending `HTTP_HOST="footfall.example"` and `HTTP_X_FORWARDED_PROTO="https"`, and the test database fixture:

```python
def test_the_health_check_answers_ok(client: Client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.content == b"ok\n"
    assert response["Content-Type"].startswith("text/plain")
    assert response["Cache-Control"] == "no-store"

def test_the_web_process_never_makes_the_database(client: Client, tmp_path: Path) -> None:
    missing = tmp_path / "footfall.sqlite3"
    # Close this thread's connection and give it the name asgi.py gives, for the missing file.
    use_database(f"file:{missing}?mode=rw")
    response = client.get("/health")
    assert response.status_code == 503
    assert response.content == b"the database is not ready\n"
    assert not missing.exists()

def test_the_health_check_takes_no_post(client: Client) -> None:
    assert client.post("/health").status_code == 405

def test_a_request_for_another_host_is_refused(client: Client) -> None:
    assert client.get("/health", HTTP_HOST="192.0.2.10").status_code == 400

def test_an_unknown_path_is_not_found(client: Client) -> None:
    assert client.get("/admin/").status_code == 404

async def test_the_web_process_answers_on_its_socket() -> None:
    # Serve web_config() on a socket bound to 127.0.0.1 port 0, ask it for /health with the
    # Host header footfall.example and X-Forwarded-Proto https, and expect 200 and b"ok\n".
    ...

def test_the_web_process_is_configured_for_caddy() -> None:
    config = web_config()
    assert (config.host, config.port) == ("0.0.0.0", 8000)
    assert config.proxy_headers and config.forwarded_allow_ips == "*"
    assert config.server_header is False
```

In `tests/test_cli.py`: `footfall web` with no domain exits 2 naming `FOOTFALL_DOMAIN`; with a 49-character key exits 2 naming `FOOTFALL_SECRET_KEY`, and the key is in neither output stream.

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_web.py tests/test_cli.py -q`
Expected: FAIL with `ModuleNotFoundError: footfall.web`.

- [ ] **Step 3: Add the dependency**

Ask before fetching uv 0.13.10. Add `"uvicorn>=X.Y,<Z"` to `dependencies`, with X.Y the latest release and Z the next major version, as the file pins its others. Then `uvx uv@0.13.10 lock` and `uv sync`. Run `uv run python scripts/check_licences.py`. Uvicorn is BSD-3-Clause, and its dependencies `click` and `h11` are BSD-3-Clause and MIT.

- [ ] **Step 4: Implement**

The views are synchronous Django views, which Django's ASGI handler runs in a thread.

- [ ] **Step 5: Run the tests**

Run: `uv run pytest tests/test_web.py tests/test_cli.py tests/test_package.py -q && uv run mypy`
Expected: PASS.

- [ ] **Step 6: Commit**

CHANGELOG under `### Added`: "`footfall web` serves the web process under Uvicorn, with a health check at `/health`."

```bash
git add -A && git commit -m "Serve the web process under Uvicorn with a health check"
```

---

### Task 5: The first-run page

**Files:**
- Modify: `footfall/web/urls.py`, `footfall/web/views.py`
- Create: `footfall/web/templates/footfall/base.html`, `setup.html`, `accepted.html`, `closed.html`, `csrf.html`; `footfall/web/static/footfall.css`
- Modify: `footfall/settings.py` (`CSRF_FAILURE_VIEW`), `CHANGELOG.md`
- Test: `tests/test_web.py`

**Interfaces:**
- Consumes: `footfall.setup_code.check` and `Outcome` (Task 3).
- Produces:
  - `GET /` redirects with 302 to `/setup`.
  - `GET /setup`: 200 with the form.
  - `POST /setup`, field `code`:
    - empty after trimming: 400, the form again with "Type the setup code." No try is counted.
    - `WRONG`: 400, the form again with "That code is wrong."
    - `CLOSED`: 403, the closed page.
    - `ACCEPTED`: 200, the accepted page.
  - `GET /static/footfall.css`: 200, `text/css`, `Cache-Control: public, max-age=3600`. The stylesheet is read once from the package.
  - `footfall.web.views.csrf_failure`, named by `CSRF_FAILURE_VIEW`: 403 with the CSRF page.

The page copy, exactly:

| Page | Heading | Text |
|---|---|---|
| Form | Set up Footfall | Type the setup code that `sudo footfall setup` printed on your server. The field's label is "Setup code" and the button's is "Continue". |
| Accepted | Setup code accepted | none |
| Closed | This setup code no longer works | Run `sudo footfall setup` on your server for a new one. |
| CSRF | Your browser did not send this page's cookie | Allow cookies for this site and try again. |

The closed page is the same for a used code, an expired one, a closed one, and none at all, so that it says nothing about which. Pull request 3 replaces the accepted page with the step that creates the GitHub App.

Each page extends `base.html`, which has `<html lang="en-GB">`, the stylesheet, and a bar across the top with the word "Footfall". No page has a script or a `style` attribute. The input has `autocomplete="off"`, `autocapitalize="characters"`, `spellcheck="false"`, and `maxlength="32"`.

The stylesheet uses the Negroni palette from the `negroni-brand-guidelines` skill: its red for the bar and the primary button, neutral surfaces elsewhere. Every colour is a `light-dark()` token, and `:root` sets `color-scheme: dark`, the design's default. It uses the system font stack. Geist and the theme toggle come with the pages that need them.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_form_asks_for_the_setup_code(client: Client) -> None:
    response = client.get("/setup")
    assert response.status_code == 200
    body = response.content.decode()
    assert "Set up Footfall" in body and 'name="code"' in body and "csrfmiddlewaretoken" in body

def test_the_right_code_is_accepted(client: Client) -> None:
    code = issue(timezone.now())
    response = client.post("/setup", {"code": code})
    assert response.status_code == 200
    assert "Setup code accepted" in response.content.decode()
    assert SetupCode.objects.get().used_at is not None

def test_a_wrong_code_shows_the_form_again(client: Client) -> None:
    issue(timezone.now())
    response = client.post("/setup", {"code": "2222-2222-2222"})
    assert response.status_code == 400
    assert "That code is wrong." in response.content.decode()
    assert SetupCode.objects.get().wrong_tries == 1

def test_an_empty_code_is_not_a_try(client: Client) -> None:
    issue(timezone.now())
    response = client.post("/setup", {"code": "  "})
    assert response.status_code == 400
    assert "Type the setup code." in response.content.decode()
    assert SetupCode.objects.get().wrong_tries == 0

def test_a_closed_code_sends_the_deployer_back_to_setup(client: Client) -> None:
    response = client.post("/setup", {"code": "2222-2222-2222"})
    assert response.status_code == 403
    assert "sudo footfall setup" in response.content.decode()

def test_a_post_without_the_cookie_explains_itself() -> None:
    client = Client(enforce_csrf_checks=True, HTTP_HOST="footfall.example", HTTP_X_FORWARDED_PROTO="https")
    response = client.post("/setup", {"code": "2222-2222-2222"})
    assert response.status_code == 403
    assert "did not send this page" in response.content.decode()

def test_the_pages_carry_the_security_headers(client: Client) -> None:
    response = client.get("/setup")
    assert response["Content-Security-Policy"] == (
        "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; "
        "base-uri 'none'; frame-ancestors 'none'")
    assert response["Strict-Transport-Security"] == "max-age=31536000"
    assert response["X-Frame-Options"] == "DENY"
    assert response["Referrer-Policy"] == "same-origin"
    assert response["X-Content-Type-Options"] == "nosniff"
    cookie = response.cookies["csrftoken"]
    assert cookie["secure"] and cookie["httponly"] and cookie["samesite"] == "Lax"

def test_no_page_has_a_script_or_an_inline_style(client: Client) -> None:
    # The form, the accepted page, the closed page, and the CSRF page, each reached as above.
    for body in every_page(client):
        assert "<script" not in body and " style=" not in body

def test_the_setup_code_is_never_logged(client: Client, caplog: pytest.LogCaptureFixture) -> None:
    code = issue(timezone.now())
    client.post("/setup", {"code": code})
    assert code.replace("-", "") not in caplog.text.replace("-", "")

@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize(("text", "background"), [("--text", "--surface"), ("--text-muted", "--surface"), ("--on-accent", "--accent")])
def test_text_is_readable_in_both_themes(scheme: str, text: str, background: str) -> None:
    # Read each token's light-dark() pair from footfall.css and compute WCAG 2 contrast.
    assert contrast(colour(text, scheme), colour(background, scheme)) >= 4.5
```

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_web.py -q`
Expected: FAIL with 404 for `/setup`.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_web.py tests/test_setup_code.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

CHANGELOG under `### Added`: "The first-run page at `/setup` accepts the setup code."

```bash
git add -A && git commit -m "Accept the setup code on the first-run page"
```

---

### Task 6: The production compose file and Caddy

**Files:**
- Create: `deploy/compose.yaml`, `deploy/Caddyfile`, `tests/compose_text.py` (the block reader `tests/test_compose.py` has now, moved so that both files use it), `tests/test_deploy_compose.py`
- Modify: `tests/test_compose.py` (import the reader), `.github/workflows/ci.yml` (the `images` job checks the file with `docker compose config`), `.github/dependabot.yml` (the `docker-compose` ecosystem for `/deploy`)
- Modify: `docs/architecture.md` ("Three containers" becomes the five services), `docs/diagrams/overview.svg` and its build with `python3 docs/diagrams/build.py`, `docs/security.md` ("What each container holds"), `CHANGELOG.md`

**Interfaces:**
- Consumes: the users and groups of Task 1, the image settings of Task 2, and `footfall web` on port 8000 from Task 4.
- Produces, for Task 8's script: a project named `footfall`, run as `docker compose --project-name footfall --project-directory /opt/footfall --env-file /opt/footfall/footfall.env --env-file /opt/footfall/version.env -f /opt/footfall/compose.yaml`. `footfall.env` sets `FOOTFALL_DOMAIN`, `FOOTFALL_SERVER_ADDRESSES`, and `FOOTFALL_SECRET_KEY`. `version.env` sets `FOOTFALL_VERSION`, `FOOTFALL_REF`, and `FOOTFALL_COMMIT`. Each is required in the file with `${NAME:?}` where it is used.

The services, in this order:

| Service | Image | User | Groups added | Network | Memory | Environment from the files |
|---|---|---|---|---|---|---|
| `caddy` | `caddy:<latest 2.x>-alpine@sha256:<digest>` | `10005:10005` | none | `edge` and `front` | `256m` | `FOOTFALL_DOMAIN` |
| `web` | `ghcr.io/negroni-venture-studios/footfall:${FOOTFALL_VERSION:?}` | `10002:10002` | `10003` | `front` | `512m` | `FOOTFALL_DOMAIN`, `FOOTFALL_SECRET_KEY` |
| `orchestrator` | as `web` | `10001:10001` | `10003` | `bridge` | `1g` | none |
| `runner` | as `web` | `0:10001` | none | `none` | `256m` | none |
| `proxy` | as `web` | `10004:10004` | none | `bridge` | `256m` | `FOOTFALL_DOMAIN`, `FOOTFALL_SERVER_ADDRESSES` |

- Each service has `container_name: footfall-<service>`, `restart: unless-stopped`, `read_only: true`, `tmpfs: [/tmp]`, `cap_drop: [ALL]`, `no-new-privileges:true`, `init: true`, the logging block of the development file, and a `memswap_limit` equal to its `mem_limit`, so that the 2 GiB of swap does not stretch a limit.
- Only Caddy publishes ports: `80:80`, `443:443`, and `443:443/udp`. It binds them as 10005 through `sysctls: {net.ipv4.ip_unprivileged_port_start: 0}`, with no capability added. Its volumes are `./Caddyfile:/etc/caddy/Caddyfile:ro`, `/var/lib/footfall-caddy/data:/data`, and `/var/lib/footfall-caddy/config:/config`.
- `web`: `command: ["web"]`; volumes `/var/lib/footfall/data:/var/lib/footfall/data`, `/var/lib/footfall/results:/var/lib/footfall/results:ro`, and `orchestrator-socket:/run/footfall-orchestrator`; `FOOTFALL_DATABASE=/var/lib/footfall/data/footfall.sqlite3`. It needs GitHub only from pull request 3, so for now it is on `front` alone.
- `orchestrator`: as in the development file, except volumes `/var/lib/footfall/data`, `/var/lib/footfall/results`, `/var/lib/footfall/workspaces`, `runner-socket:/run/footfall`, and `orchestrator-socket:/run/footfall-orchestrator`, `FOOTFALL_DATABASE=/var/lib/footfall/data/footfall.sqlite3`, and no `ANTHROPIC_API_KEY` and no repository mount. The key reaches the orchestrator through Settings in pull request 4.
- `runner`: as in the development file, plus `FOOTFALL_BROWSERS_IMAGE: ghcr.io/negroni-venture-studios/footfall-browsers:${FOOTFALL_VERSION:?}`, `FOOTFALL_PYTHON_IMAGE: ghcr.io/negroni-venture-studios/footfall-python3.13:${FOOTFALL_VERSION:?}`, and `FOOTFALL_NODE_IMAGE: ghcr.io/negroni-venture-studios/footfall-node26:${FOOTFALL_VERSION:?}`.
- `proxy`: as in the development file, plus its two settings. This carries out pull request 1's promise that the production file passes them.
- No service sets `FOOTFALL_RUNTIME`, so every run uses gVisor. No service uses `env_file`.
- `networks`: `edge: {}` and `front: {internal: true}`. `volumes`: `runner-socket`, `proxy-control`, and `orchestrator-socket`.

The `Caddyfile`, after a header comment:

```
{
	admin off
}

{$FOOTFALL_DOMAIN} {
	reverse_proxy web:8000
}
```

The web process sets the security headers, so its tests check them. Caddy answers no other host name.

- [ ] **Step 1: Write the failing tests**

Move `services()` and `listed()` into `tests/compose_text.py`, taking the file's text, and have `tests/test_compose.py` use them unchanged. In `tests/test_deploy_compose.py`:

```python
SERVICES = ("caddy", "web", "orchestrator", "runner", "proxy")
LIMITS = {"caddy": "256m", "web": "512m", "orchestrator": "1g", "runner": "256m", "proxy": "256m"}

def test_five_services_in_order() -> None:
    assert tuple(BLOCKS) == SERVICES

def test_every_service_has_a_memory_limit() -> None:
    for name, block in BLOCKS.items():  # a service added later fails here too
        assert f"    mem_limit: {LIMITS.get(name, 'missing')}" in block, name
        assert f"    memswap_limit: {LIMITS[name]}" in block, name

@pytest.mark.parametrize("name", SERVICES)
def test_every_service_is_hardened(name: str) -> None: ...  # as tests/test_compose.py

def test_only_caddy_publishes_ports() -> None:
    assert listed(BLOCKS["caddy"], "ports") == ["80:80", "443:443", "443:443/udp"]
    assert all("ports:" not in BLOCKS[name] for name in SERVICES if name != "caddy")

def test_each_service_runs_as_its_own_user() -> None:
    users = {"caddy": "10005:10005", "web": "10002:10002", "orchestrator": "10001:10001", "runner": "0:10001", "proxy": "10004:10004"}
    for name, user in users.items():
        assert f'    user: "{user}"' in BLOCKS[name], name
    assert listed(BLOCKS["web"], "group_add") == ['"10003"']
    assert listed(BLOCKS["orchestrator"], "group_add") == ['"10003"']
    assert all("group_add" not in BLOCKS[name] for name in ("caddy", "runner", "proxy"))

def test_only_the_orchestrator_and_the_runner_mount_the_runners_socket() -> None: ...  # by the volume's source
def test_only_the_orchestrator_and_the_web_process_mount_the_orchestrators_socket() -> None: ...
def test_only_the_runner_holds_the_docker_socket() -> None: ...
def test_each_service_mounts_exactly_what_it_needs() -> None: ...  # the lists above, exactly

def test_each_service_gets_only_its_own_settings() -> None:
    assert [n for n in SERVICES if "FOOTFALL_SECRET_KEY" in BLOCKS[n]] == ["web"]
    assert [n for n in SERVICES if "FOOTFALL_SERVER_ADDRESSES" in BLOCKS[n]] == ["proxy"]
    assert [n for n in SERVICES if "FOOTFALL_DOMAIN" in BLOCKS[n]] == ["caddy", "web", "proxy"]
    for text in ("ANTHROPIC_API_KEY", "FOOTFALL_RUNTIME", "env_file"):
        assert text not in COMPOSE

def test_every_image_is_a_release_or_pinned_by_digest() -> None: ...
def test_the_web_process_is_on_the_internal_network_alone() -> None: ...
def test_caddy_has_no_admin_endpoint_and_proxies_to_the_web_process() -> None: ...
```

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_deploy_compose.py tests/test_compose.py -q`
Expected: FAIL with `FileNotFoundError` for `deploy/compose.yaml`.

- [ ] **Step 3: Implement**

Pin Caddy's latest released 2.x Alpine image by its multi-platform digest, read with `docker buildx imagetools inspect`. Ask before pulling anything. In the CI `images` job, write a scratch `footfall.env` and `version.env` in `$RUNNER_TEMP` with made-up values, and run `docker compose -f deploy/compose.yaml --env-file … --env-file … config --quiet`. Make the secret key in the step from `/dev/urandom` rather than committing a string shaped like one.

- [ ] **Step 4: Run the tests and rebuild the diagrams**

Run: `uv run pytest tests/test_deploy_compose.py tests/test_compose.py tests/test_diagrams.py tests/test_workflows.py -q`
Expected: PASS.

- [ ] **Step 5: Commit**

CHANGELOG under `### Added`: "`deploy/compose.yaml` runs Caddy, the web process, the orchestrator, the runner, and the egress proxy, each with a memory limit."

```bash
git add -A && git commit -m "Add the production compose file with Caddy and memory limits"
```

---

### Task 7: cloud-init and the disk limit

**Files:**
- Create: `deploy/cloud-init.yaml`, `tests/test_cloud_init.py`
- Modify: `.github/workflows/ci.yml` (the `lint` job installs Ubuntu's `cloud-init` package and runs `cloud-init schema --config-file deploy/cloud-init.yaml`), `CHANGELOG.md`

**Interfaces:**
- Produces, for Tasks 8 and 11: a droplet with Docker and its compose plugin, `runsc` registered with Docker, the firewall, swap, SSH by key only, and the ext4 file mounted at `/var/lib/footfall-runs`, owned by root with mode 0700.

The file, in this order:

- `#cloud-config` on the first line, then a comment that it holds no secrets and that DigitalOcean serves it to anything on the droplet.
- `package_update: true`, `package_upgrade: true`, and `packages: [ca-certificates, curl, ufw, unattended-upgrades]`.
- `ssh_pwauth: false`, and `write_files` with `/etc/ssh/sshd_config.d/10-footfall.conf` holding `PasswordAuthentication no` and `KbdInteractiveAuthentication no`. The file name starts with `10-` because `sshd` keeps the first value it reads, and DigitalOcean's image has `50-cloud-init.conf`.
- `write_files` with `/etc/apt/apt.conf.d/20auto-upgrades` turning on the daily list update and unattended upgrades.
- `swap: {filename: /swapfile, size: 2147483648, maxsize: 2147483648}`.
- `runcmd`, each step safe to run twice:
  1. Docker from Docker's apt repository, with the key and the steps from Docker's install page for Ubuntu: `docker-ce`, `docker-ce-cli`, `containerd.io`, `docker-buildx-plugin`, and `docker-compose-plugin`.
  2. gVisor from its apt repository at `https://storage.googleapis.com/gvisor/releases`, with the key and steps from gVisor's install page, then `runsc install` and a restart of Docker.
  3. The disk limit: unless it exists, `fallocate -l 32G /var/lib/footfall-runs.ext4`, `chmod 0600` it, and `mkfs.ext4 -q -F` it. Make `/var/lib/footfall-runs`, add `/var/lib/footfall-runs.ext4 /var/lib/footfall-runs ext4 loop,nodev,nosuid 0 2` to `/etc/fstab` unless it is there, mount it, and set the mounted folder to root and 0700. The mount has no `noexec` because the apps run their own executables from it.
  4. The firewall: `ufw default deny incoming`, `ufw default allow outgoing`, `ufw allow 22/tcp`, `ufw allow 80/tcp`, `ufw allow 443`, and `ufw --force enable`.
  5. `systemctl try-reload-or-restart ssh`.

Installing the `footfall` command from the latest release and running `footfall update` join the end of `runcmd` in pull request 7, with the release they need. Until then the `footfall` command is installed by hand, as Task 11 describes. Docker's published ports bypass `ufw`, and only Caddy publishes any, so ports 22, 80, and 443 are still the only ones open.

- [ ] **Step 1: Write the failing tests**

In `tests/test_cloud_init.py`, reading the file as text:

```python
def test_it_is_cloud_config() -> None:
    assert TEXT.startswith("#cloud-config\n")

def test_it_makes_the_32_gib_disk_limit_for_runs() -> None:
    assert "fallocate -l 32G /var/lib/footfall-runs.ext4" in TEXT
    assert "mkfs.ext4 -q -F /var/lib/footfall-runs.ext4" in TEXT
    assert "/var/lib/footfall-runs.ext4 /var/lib/footfall-runs ext4 loop,nodev,nosuid 0 2" in TEXT
    assert "noexec" not in TEXT

def test_it_adds_2_gib_of_swap() -> None:
    assert "size: 2147483648" in TEXT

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

def test_it_turns_on_unattended_upgrades() -> None: ...

def test_it_holds_no_secret() -> None:
    lines = [l for l in TEXT.splitlines() if "PasswordAuthentication" not in l]
    assert not re.search(r"(?i)(api[_-]?key|token|secret|password)\s*[:=]", "\n".join(lines))
```

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_cloud_init.py -q`
Expected: FAIL with `FileNotFoundError`.

- [ ] **Step 3: Implement**

Take each repository's key and lines from its project's install page on the day, and quote both pages in the task's report.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_cloud_init.py tests/test_workflows.py -q`
Expected: PASS. The schema check runs in CI and on the droplet in Task 11.

- [ ] **Step 5: Commit**

CHANGELOG under `### Added`: "`deploy/cloud-init.yaml` prepares an Ubuntu 24.04 droplet, with a 32 GiB disk limit for runs."

```bash
git add -A && git commit -m "Add the cloud-init file with the disk limit for runs"
```

---

### Task 8: The footfall command

**Files:**
- Create: `deploy/footfall` (POSIX `sh`, mode 0755), `tests/test_footfall_command.py`
- Modify: `.github/workflows/ci.yml` (the `lint` job runs `shellcheck --shell=sh deploy/footfall`), `docs/architecture.md`, `CHANGELOG.md`

**Interfaces:**
- Consumes: the compose invocation of Task 6, `footfall setup-code` (Task 3), the folders of the table below, and the droplet of Task 7.
- Produces: `footfall setup`, `footfall update --build`, `footfall version`, and the pass-through, for Tasks 9 and 11. `doctor` is Task 9's.

The script starts `set -eu`. `FOOTFALL_HOME` defaults to `/opt/footfall` and `FOOTFALL_BIN` to `/usr/local/bin`; the tests set both. It holds `REPOSITORY=https://github.com/Negroni-Venture-Studios/footfall.git`, `REGISTRY=ghcr.io/negroni-venture-studios`, and `METADATA=http://169.254.169.254/metadata/v1`. `setup` and `update` refuse to run unless `id -u` is 0, and take an exclusive `flock -n` on `$FOOTFALL_HOME/.lock`.

**`setup`:**

1. Refuse, exiting 1, unless `version.env` exists: "Footfall is not installed. Run sudo footfall update first."
2. Ask "Domain name for Footfall" and show the current one in brackets when there is one. Lower-case the answer and require a host name of at least two labels, each 1 to 63 letters, digits, or hyphens, not starting or ending with a hyphen.
3. Read the droplet's IPv4 address from `$METADATA/interfaces/public/0/ipv4/address`, which is required, and its IPv6 address from `$METADATA/interfaces/public/0/ipv6/address`, which may answer 404.
4. Look the domain up with `getent ahostsv4` and `getent ahostsv6`. The IPv4 answers must be exactly the droplet's IPv4 address. When the droplet has an IPv6 address, the IPv6 answers must be exactly that address. Without one, there must be no IPv6 answers. Otherwise exit 1, write nothing, and name the address that is missing or does not belong.
5. Write `footfall.env` through a temporary file in the same folder, with umask 077, then `chmod 0600`, `chown root:root`, and `mv`. It has one line each of `FOOTFALL_DOMAIN`, `FOOTFALL_SERVER_ADDRESSES` (IPv4, then IPv6 if any, joined by a comma), and `FOOTFALL_SECRET_KEY`. An existing key is kept. A new one is 64 hex digits from 32 bytes of `/dev/urandom`.
6. Prepare the folders below, then `compose up -d --remove-orphans`.
7. Wait up to 60 seconds for `compose exec -T orchestrator footfall runs` to succeed, then print:

   ```
   Open https://<domain>/setup and type this setup code. It works once, within 24 hours.

       <the code from compose exec -T orchestrator footfall setup-code>
   ```

**The folders**, made with `install -d` by `setup` and by `update` when `footfall.env` exists:

| Folder | Owner | Mode |
|---|---|---|
| `/var/lib/footfall` | `root:root` | 0755 |
| `/var/lib/footfall/workspaces` | `10001:10001` | 0750 |
| `/var/lib/footfall/data` | `10001:10003` | 2770 |
| `/var/lib/footfall/results` | `10001:10003` | 2750 |
| `/var/lib/footfall-caddy`, and `data` and `config` in it | `10005:10005` | 0700 |

**`update`:**

1. Without both `--build` and a non-empty `FOOTFALL_REF`, exit 2: "Set FOOTFALL_REF to a branch and add --build."
2. Refuse, exiting 2 before anything else runs, a ref longer than 200 characters, one with a character outside `A-Za-z0-9._/-`, or one that starts with `-` or `/`, ends with `/` or `.lock`, or holds `..` or `//`.
3. `git clone --quiet --depth 1 --branch "$FOOTFALL_REF" -- "$REPOSITORY" "$FOOTFALL_HOME/src.new"` after removing any earlier `src.new`. Read the commit with `git -C … rev-parse HEAD`. The tag is `build-` and the commit's first 12 characters.
4. Build the four images from `src.new` with `docker build --tag "$REGISTRY/<name>:<tag>" --file images/<folder>/Dockerfile src.new`: `footfall` from `images/footfall`, `footfall-browsers` from `images/browsers`, `footfall-python3.13` from `images/python`, and `footfall-node26` from `images/node`. If any step fails, remove `src.new`, say "The build failed. Nothing was changed.", and exit 1.
5. Only then replace the files as a set. Copy `deploy/compose.yaml`, `deploy/Caddyfile`, and a new `version.env` into temporary names in `$FOOTFALL_HOME`, and `deploy/footfall` into `$FOOTFALL_BIN/footfall.new`, then `mv` each into place. `src.new` becomes `src`.
6. When `footfall.env` exists, prepare the folders and run `compose up -d --remove-orphans`. Print "Footfall <ref> at <commit> is installed."

**`version`:** print "Footfall <ref> at <commit>" from `version.env`, then one line for each of the four images with its name and the `.Id` that `docker image inspect` gives. Without `version.env`, exit 1 with "Footfall is not installed."

**Any other command:** `compose exec orchestrator footfall "$@"`, with `-T` when standard input is not a terminal. With no command, print the usage and exit 2.

- [ ] **Step 1: Write the failing tests**

A fixture writes fake `id`, `docker`, `curl`, `getent`, `git`, `install`, `chown`, and `flock` into a folder first on `PATH`. Each appends its arguments to a log. Environment variables the test sets decide its answers: the metadata addresses, the DNS answers, and which `docker build` fails. The script runs under `sh` with `FOOTFALL_HOME` and `FOOTFALL_BIN` in `tmp_path`, and its standard input is a pipe.

```python
def test_setup_writes_the_domain_the_addresses_and_a_key(host: Host) -> None:
    result = host.run("setup", stdin="footfall.example\n", v4="192.0.2.10", v6="2001:db8::10",
                      dns_v4=["192.0.2.10"], dns_v6=["2001:db8::10"])
    assert result.returncode == 0, result.stderr
    env = host.env_file()
    assert env["FOOTFALL_DOMAIN"] == "footfall.example"
    assert env["FOOTFALL_SERVER_ADDRESSES"] == "192.0.2.10,2001:db8::10"
    assert re.fullmatch(r"[0-9a-f]{64}", env["FOOTFALL_SECRET_KEY"])
    assert stat.S_IMODE(host.path("footfall.env").stat().st_mode) == 0o600
    assert "https://footfall.example/setup" in result.stdout
    assert host.code_printed in result.stdout

def test_setup_refuses_a_domain_with_an_address_that_is_not_the_droplets(host: Host) -> None:
    result = host.run("setup", stdin="footfall.example\n", v4="192.0.2.10", v6=None,
                      dns_v4=["192.0.2.10", "198.51.100.7"], dns_v6=[])
    assert result.returncode == 1
    assert "198.51.100.7" in result.stderr
    assert not host.path("footfall.env").exists()
    assert "compose" not in host.log()

def test_setup_needs_an_aaaa_record_when_the_droplet_has_ipv6(host: Host) -> None: ...
def test_setup_refuses_an_aaaa_record_for_a_droplet_without_ipv6(host: Host) -> None: ...
def test_setup_names_the_droplets_address_when_the_domain_does_not_resolve(host: Host) -> None: ...

def test_running_setup_again_keeps_the_secret_key(host: Host) -> None:
    host.run("setup", stdin="footfall.example\n", ...)
    first = host.env_file()["FOOTFALL_SECRET_KEY"]
    host.run("setup", stdin="other.example\n", ...)  # DNS for other.example points at the droplet
    lines = host.path("footfall.env").read_text().splitlines()
    assert sorted(l.split("=")[0] for l in lines) == ["FOOTFALL_DOMAIN", "FOOTFALL_SECRET_KEY", "FOOTFALL_SERVER_ADDRESSES"]
    assert host.env_file()["FOOTFALL_SECRET_KEY"] == first
    assert host.env_file()["FOOTFALL_DOMAIN"] == "other.example"

@pytest.mark.parametrize("answer", ["x", "-x.example", "x-.example", "x..example", "http://x.example", "x.example/setup", "x example"])
def test_setup_refuses_a_domain_that_is_not_a_host_name(host: Host, answer: str) -> None: ...

def test_setup_and_update_refuse_to_run_without_root(host: Host) -> None: ...
def test_setup_makes_the_folders_with_their_owners_and_modes(host: Host) -> None: ...  # the table, exactly

def test_update_needs_a_ref_and_build(host: Host) -> None: ...

@pytest.mark.parametrize("ref", ["-x", "--upload-pack=touch", "a b", "a..b", "a;b", "/a", "a/", "a.lock", "a//b", "a" * 201])
def test_update_refuses_a_ref_that_could_be_an_option(host: Host, ref: str) -> None:
    result = host.run("update", "--build", env={"FOOTFALL_REF": ref})
    assert result.returncode == 2
    assert "git" not in host.log()

def test_a_failed_build_replaces_nothing(host: Host) -> None:
    host.install_previous()  # compose.yaml, Caddyfile, version.env, footfall.env and the script, as a set
    before = host.snapshot()
    result = host.run("update", "--build", env={"FOOTFALL_REF": "phase-3-droplet"}, failing_build="footfall-browsers")
    assert result.returncode == 1
    assert "Nothing was changed." in result.stderr
    assert host.snapshot() == before
    assert "up -d" not in host.log()
    assert not host.path("src.new").exists()

def test_update_builds_the_four_images_and_installs_the_files(host: Host) -> None: ...  # tags build-<12>, version.env, up -d only with footfall.env
def test_version_prints_the_branch_the_commit_and_each_image(host: Host) -> None: ...
def test_any_other_command_goes_to_the_orchestrator(host: Host) -> None:
    host.install_previous()
    host.run("runs")
    assert "compose --project-name footfall" in host.log()
    assert "exec -T orchestrator footfall runs" in host.log()
def test_no_command_prints_the_usage(host: Host) -> None: ...
```

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_footfall_command.py -q`
Expected: FAIL, since `deploy/footfall` does not exist.

- [ ] **Step 3: Implement**

POSIX `sh` only, so that `dash` on the droplet and the tests' `sh` agree. Quote every expansion. Messages go to standard error with the prefix `footfall <command>: `.

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_footfall_command.py -q`
Expected: PASS. Run `shellcheck --shell=sh deploy/footfall` too if it is installed. CI runs it.

- [ ] **Step 5: Commit**

CHANGELOG under `### Added`: "The `footfall` command on the host runs `setup`, `update --build`, and `version`, and passes every other command to the orchestrator."

```bash
git add -A && git commit -m "Add the footfall command for the host"
```

---

### Task 9: footfall doctor

**Files:**
- Create: `footfall/orchestrator/doctor.py`, `footfall/data/doctor_probe.py`, `tests/test_doctor.py`, `tests/isolation/test_doctor.py`
- Modify: `footfall/orchestrator/server.py` (`_OPS`, `Orchestrator.answer`), `footfall/orchestrator/client.py`, `footfall/commands.py`, `footfall/__main__.py`, `deploy/footfall` (`doctor`), `tests/test_orchestrator_protocol.py`, `tests/test_footfall_command.py`
- Modify: `docs/architecture.md`, `docs/security.md`, `CHANGELOG.md`

**Interfaces:**
- Consumes: the runner's `prepare`, `start_app`, `start_browsers`, and `stop`, through the orchestrator's runner client; `footfall.browsers.connect_run_server`; `footfall.runs.models.new_run_id`.
- Produces:
  - `footfall.orchestrator.doctor.Check`, a frozen dataclass of `name: str`, `passed: bool`, and `detail: str`.
  - `async def sandbox_checks(runner: Runner, workspaces: Path, *, connect=connect_run_server) -> list[Check]`.
  - The orchestrator's operation `doctor`, with no fields, in `OPERATIONS` and not in `WEB_OPERATIONS`. While a run is running it refuses: "a run is under way. Run footfall doctor when it ends."
  - `OrchestratorClient.doctor() -> list[Check]`.
  - `footfall doctor` in the container prints a line for each check, `ok    <name>` or `FAIL  <name>: <detail>`, and exits 0 when every check passed and 1 otherwise.

`sandbox_checks` starts a check run through the runner, as any run starts:

1. Write `doctor_probe.py` into a new workspace folder named for a new run id.
2. `prepare(run_id, workspace, runtime="python3.13", install=None, seed=None, egress=["example.com"], env={})`.
3. `start_app(run_id, copy="probe", start="python3 doctor_probe.py 8000", port=8000, egress=["example.com"])`.
4. `start_browsers(run_id, assets=[], personas=1)`, connect, and open the probe's page the way `footfall/orchestrator/run.py` opens an app copy's. The page is the probe's JSON.
5. In a `finally`, `stop(run_id)` and remove the workspace folder, whatever failed.

The probe uses the standard library alone. Before it listens, it records four results, each `"reached"` or `"refused"`, with a timeout of 5 seconds each: a direct connection to `1.1.1.1:443`, a direct connection to `169.254.169.254:80`, a `CONNECT example.com:443` through `HTTPS_PROXY`, and a `CONNECT 169.254.169.254:80` through `HTTPS_PROXY`. It then serves them as JSON on `0.0.0.0` at the port in its argument. A sound sandbox never reaches `1.1.1.1`, so the isolation test reaches only `example.com`, through the proxy, as AGENTS.md's eighth rule allows.

The checks, by these exact names, host first:

| Where | Name | Passes when |
|---|---|---|
| host | The disk limit for runs is mounted | `findmnt` shows ext4 at `/var/lib/footfall-runs`. The detail gives its size and the space left. |
| host | The server's disk has room | `/` has at least 5 GiB free. |
| host | Every service has a memory limit | `docker inspect` gives a `HostConfig.Memory` above 0 for each of the five containers. The detail lists them. |
| host | Footfall answers with a valid certificate | `curl --fail --max-time 10 https://<domain>/health` prints `ok`. |
| sandbox | gVisor runs the test containers | `prepare` returned `runsc` and the probe answered. |
| sandbox | A test container cannot reach the internet | The direct connection was refused. |
| sandbox | A test container cannot reach the metadata address | The direct connection to `169.254.169.254` was refused. |
| sandbox | The egress proxy lets a run reach its listed hosts | The `CONNECT` to `example.com` was reached. |
| sandbox | The egress proxy refuses the metadata address | The `CONNECT` to `169.254.169.254` was refused. |
| sandbox | The browsers start and load a page | The browser opened the probe's page. |

A step that fails marks its own check and every later sandbox check as failed, with the step's error as the detail. The host script's `doctor` prints its four lines in the same format, then runs `compose exec -T orchestrator footfall doctor` and exits 1 if anything failed.

- [ ] **Step 1: Write the failing tests**

In `tests/test_doctor.py`, with the fake runner from `tests/orchestrator_fakes.py` and a fake `connect` whose page returns JSON the test chooses:

```python
async def test_a_sound_sandbox_passes_every_check(...) -> None:
    checks = await sandbox_checks(runner, workspaces, connect=page_with(SOUND))
    assert [c.name for c in checks] == SANDBOX_NAMES
    assert all(c.passed for c in checks)

async def test_runc_fails_the_gvisor_check(...) -> None: ...  # prepare returns "runc"

@pytest.mark.parametrize(("key", "name"), [("direct", "A test container cannot reach the internet"), ...])
async def test_each_reached_address_fails_its_own_check(...) -> None: ...

async def test_the_check_run_starts_with_the_settings_every_run_gets(...) -> None:
    # The fake runner records prepare's and start_app's arguments: python3.13, egress
    # ["example.com"], no install and no seed, one persona.
    ...

async def test_the_check_run_is_stopped_and_its_workspace_removed_when_a_step_fails(...) -> None: ...
async def test_a_failed_step_fails_the_checks_after_it(...) -> None: ...
```

In `tests/test_orchestrator_protocol.py`: user 10002 is refused `doctor`; the orchestrator's own user is refused while a run is running, with the message above.

In `tests/test_footfall_command.py`: the host's `doctor` prints its four lines, then the orchestrator's output, and exits 1 when `docker inspect` gives `0` for the proxy's memory.

In `tests/isolation/test_doctor.py`, marked `isolation`: `footfall doctor` in the orchestrator's container exits 0 and every sandbox check passes under gVisor. Only this test reaches `example.com`, through the proxy.

- [ ] **Step 2: Run them to confirm they fail**

Run: `uv run pytest tests/test_doctor.py tests/test_orchestrator_protocol.py tests/test_footfall_command.py -q`
Expected: FAIL with `ModuleNotFoundError: footfall.orchestrator.doctor`.

- [ ] **Step 3: Implement**

- [ ] **Step 4: Run the tests**

Run: `uv run pytest tests/test_doctor.py tests/test_orchestrator_protocol.py tests/test_footfall_command.py tests/test_cli.py -q`
Expected: PASS. The isolation test runs in `.github/workflows/isolation.yml` on the pull request.

- [ ] **Step 5: Commit**

CHANGELOG under `### Added`: "`footfall doctor` checks the disk and memory limits, the certificate, and the sandbox, through a test run that starts like any other."

```bash
git add -A && git commit -m "Add footfall doctor"
```

---

### Task 10: The whole pull request

- [ ] **Step 1: Run every check**

Run: `uv run pre-commit run --all-files && uv run pytest --cov -q`
Expected: PASS, with coverage above the floor.

- [ ] **Step 2: Read the documents again**

`docs/architecture.md`, `docs/security.md`, `images/README.md`, the docstring of `footfall/__main__.py`, the header comments of the four files in `deploy/`, and CHANGELOG.md describe what this branch does, in the writing rules above.

- [ ] **Step 3: Open the pull request**

Push the branch and open a pull request into `main` that lists what it adds and the calls made during the build. CI and the isolation workflow must pass.

---

### Task 11: The droplet from this branch

This task changes Footfall's own droplet, and I take part in it. A rebuild wipes the droplet's disk. I confirm each rebuild first.

DigitalOcean's rebuild keeps the user data the droplet was created with. This droplet was created without any. The rebuild therefore cannot take `deploy/cloud-init.yaml`, and step 4 applies it afterwards.

- [ ] **Step 1: I confirm the rebuild.**
- [ ] **Step 2: I open ports 80 and 443.** I allow them in the droplet's DigitalOcean firewall. I turn on IPv6 for the droplet if it is off and add an AAAA record for `footfall.negroniventurestudios.com` beside its A record.
- [ ] **Step 3: Rebuild from Ubuntu 24.04.** The droplet keeps its address. Remove its old host key from `~/.ssh/known_hosts` with `ssh-keygen -R` for its name and its address.
- [ ] **Step 4: Apply the branch's `cloud-init` file.** Copy it to `/etc/cloud/cloud.cfg.d/99-footfall.cfg`, check it with `cloud-init schema --config-file`, then run `cloud-init clean --logs --reboot`. After the reboot, `cloud-init status --long` says `done`, `findmnt /var/lib/footfall-runs` shows ext4, `swapon --show` shows 2 GiB, `ufw status` allows 22, 80, and 443, `docker info` lists `runsc`, and `sshd -T` shows `passwordauthentication no`.
- [ ] **Step 5: Install the branch's command.** Fetch `deploy/footfall` from the branch on `raw.githubusercontent.com` to `/usr/local/bin/footfall` with mode 0755, then run `FOOTFALL_REF=<branch> footfall update --build`.
- [ ] **Step 6: I run `footfall setup`** in DigitalOcean's console with the domain `footfall.negroniventurestudios.com`. I open the address it prints and type the code. The page says the code is accepted.
- [ ] **Step 7: Check it.** `footfall doctor` passes every check, `https://footfall.negroniventurestudios.com/health` answers `ok`, and `footfall version` names the branch and its commit. The pull request's description gets the output of `doctor` and `version`.
- [ ] **Step 8: Fix what the droplet finds** in commits on the branch, with tests where a test can show it, and run `footfall update --build` again.
