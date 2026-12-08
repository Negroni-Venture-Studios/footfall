# Phase 3, pull request 3: the GitHub App and sign-in

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A deployer creates and installs the instance's own GitHub App from the first-run page, and people sign in with GitHub. The orchestrator checks at sign-in and every hour who may sign in, who is an admin, and which repositories each person can read. An append-only audit log records each of these events.

**Architecture:** The orchestrator makes every call to GitHub. It holds the App's private key and client secret in files of its own, mode 0600. It signs the App's tokens with `cryptography` and keeps each check's result in the run database. The web process stays on its internal network and holds no GitHub secret. It passes each code GitHub sends back to the orchestrator over the socket. It keeps Django sessions in its own database, in a session table that records whose session each one is. Then every session of a person who fails a check can end at once.

**Tech Stack:** Python 3.12+, Django 6.1 (sessions on a custom model, `csp_override`), asyncio, `urllib.request` from the standard library for GitHub's REST API, `cryptography` for RS256, SQLite triggers, pytest with a fake GitHub on 127.0.0.1.

**Spec:** [docs/specs/2026-12-07-phase-3-droplet-design.md](../specs/2026-12-07-phase-3-droplet-design.md), sections "The GitHub App", "Signing in and access", and "Settings and the audit log". Two rulings from 7 December 2026 change it. Task 11 writes them into the spec.

1. **The orchestrator makes every call to GitHub.** The web process passes the manifest code, the installation id, and the sign-in code over the socket. The orchestrator keeps the client secret beside the private key. The web process never sees either, and stays off the internet, as pull request 2 left it.
2. **An unanswered check keeps the last result.** A check that GitHub does not answer (no connection, a timeout, a server error, or a rate limit) leaves each person's access as the last answered check found it. The orchestrator tries again the next hour. A check that GitHub answers with a no ends every session of that person at once.

### Smaller calls in this plan

- A session lasts 12 hours from sign-in and is not extended. The hourly check ends it sooner for anyone who loses access.
- Sign-in uses PKCE (`S256`) as well as the state.
- A sign-in's check has 60 seconds. The orchestrator asks for at most 8 permissions at once.
- The sign-in callback is an asynchronous view, so that a slow sign-in holds up no other page.
- The web process asks the orchestrator for the person's access on each signed-in page. The orchestrator answers from the run database, so the question costs no call to GitHub.
- The install step needs no session. GitHub warns that anyone can send a spoofed `installation_id` to the setup address. The orchestrator asks GitHub with the App's own token, which finds only this App's installations, and refuses any installation not on the owner's account. A private App can be installed only on that account, so the one installation it accepts is the real one.
- `Instance.team` holds the team. Pull request 4's Settings page sets it. Until then the check honours it, but nothing outside the tests writes it.
- The audit log gains its Settings events in pull request 4 and its run events in pull request 5. Each event arrives with the feature that knows who acted.
- When GitHub says the installation no longer exists, the orchestrator forgets it, and the first-run page offers the install link again. A suspended installation ends everyone's access but stays recorded.
- The secrets live in files under `FOOTFALL_KEYS`, which defaults to `/var/lib/footfall/data/keys`, on the orchestrator's own volume.
- The App's suggested name is `Footfall` and the domain, cut to GitHub's limit of 34 characters.

### Not in this pull request

The Settings page and its team field, and the audit log's page, come in pull request 4. Showing only readable repositories on the runs list, a run's page, and the start form comes in pull request 5.

## Global Constraints

- Run everything with `uv run`. mypy is strict over `footfall`, `tests`, and `scripts`. pytest treats warnings as errors. The coverage floor is 90%.
- Write each test first and see it fail for the reason you expect (AGENTS.md, "Test first").
- AGENTS.md rule 7: never log API keys, tokens, or the throwaway passwords. In this pull request that covers the App's private key, its client secret, every JWT, installation token and user token, every code GitHub sends back, and the PKCE verifier. Errors name a route template such as `POST /app-manifests/{code}/conversions`, never the path with its values.
- AGENTS.md rule 8: no test reaches the internet. Every GitHub address comes from the `GitHub` client's `api` and `web` arguments. The tests point both at a fake on 127.0.0.1.
- One new runtime dependency, `cryptography`, approved on 7 December 2026. No JWT library: the orchestrator writes the token's JSON itself.
- The App's token: RS256; `iat` 60 seconds in the past; `exp` 540 seconds ahead, so it lasts 600 seconds in all; `iss` is the App's client id.
- An installation token lasts an hour. The orchestrator uses one until 5 minutes before its `expires_at`.
- Every REST call sends `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2026-03-10`, and `User-Agent: Footfall`.
- The manifest: `public` false; `default_permissions` contents read and metadata read, plus members read for an organisation; `hook_attributes` with `active` false.
- The session cookie is `__Host-footfall-session`: `Secure`, `HttpOnly`, `SameSite=Lax`, path `/`. A session lasts 12 hours from sign-in (`SESSION_COOKIE_AGE = 43200`) and is not extended.
- The audit log keeps each entry for a year. Triggers refuse every update and every delete of an entry younger than 365 days.
- People are identified by GitHub's numeric id. A login is a label, updated at each check.
- Interface and documentation text: British English, sentence case, no em or en dashes.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`. Work on the branch `phase-3-github-app`, never on `main`.

## Review Focus

1. **A name with `/`, `..`, `?`, `#`, or `%` on its way into a GitHub address.** The organisation typed on the first-run page, a login, a team, or a repository becomes one escaped path segment. A code or installation id that is not the expected shape is refused at the socket. Tests: Task 2 `test_each_path_segment_is_escaped`, Task 4 `test_a_code_with_a_slash_is_refused_at_the_socket`, Task 8 `test_an_organisation_name_with_a_slash_is_refused`.
2. **A callback loaded twice.** Someone reloads `/setup/app` or `/signin/callback`, or replays an old link. The state is used once, and the second load gets a page that says to start again, never a 500. Tests: Task 8 `test_the_manifest_callback_works_once`, Task 9 `test_the_sign_in_callback_works_once`.
3. **An installation with more than 100 repositories.** Every page of `GET /installation/repositories` is read. Tests: Task 2 `test_the_repositories_come_from_every_page`, Task 5 `test_a_person_sees_the_hundred_and_first_repository`.
4. **A secret in a log line or an error's text.** Tests: Task 2 `test_a_refusal_names_the_route_and_never_a_token_or_code`, Task 4 `test_creating_the_app_logs_no_secret`, Task 5 `test_a_sign_in_logs_no_secret`.
5. **The App uninstalled or suspended on GitHub.** Everyone's access ends at the next hourly check, and the sign-in page says the App is not installed. Test: Task 6 `test_an_installation_that_is_gone_ends_everyones_access`.

---

## Files

| File | What it does |
|---|---|
| `footfall/github.py` (new) | The App's token, and the REST client for every call the orchestrator makes |
| `footfall/keyfiles.py` (new) | Writes and reads a secret file with mode 0600. Pull request 4 keeps the Anthropic key with it |
| `footfall/audit.py` (new) | Adds an entry to the audit log, and deletes entries older than a year |
| `footfall/access.py` (new) | Decides from GitHub's answers whether a person may sign in, whether they are an admin, and which repositories they can read |
| `footfall/accounts.py` (new) | The orchestrator's side of the App, sign-in, and the hourly check |
| `footfall/runs/models.py`, `footfall/runs/migrations/0002_*.py`, `0003_audit_log_append_only.py` | `Instance`, `Person`, `Readable`, `AuditEvent`, and the triggers |
| `footfall/orchestrator/server.py`, `client.py` | The new operations and their results |
| `footfall/web/models.py`, `footfall/web/sessions.py`, `footfall/web/migrations/0002_*.py` | Sessions that record whose they are |
| `footfall/web/orchestrator.py` (new) | How the web process reaches the orchestrator |
| `footfall/web/middleware.py` (new) | A page that says the orchestrator is not answering |
| `footfall/web/app.py` (new) | The manifest and the GitHub addresses the web process sends a browser to |
| `footfall/web/views.py`, `footfall/web/signin.py` (new), `urls.py`, templates | The first-run page's new steps, sign-in, sign-out, and the home page |
| `footfall/settings.py`, `footfall/peers.py`, `footfall/__main__.py`, `footfall/commands.py` | Session settings, the socket's default path, `FOOTFALL_KEYS`, and `setup-code` |
| `deploy/compose.yaml`, `deploy/footfall` | `FOOTFALL_KEYS` for the orchestrator, and `footfall setup` once the App exists |
| `tests/github_fake.py` (new), `tests/web_fakes.py` (new) | A fake GitHub, and a fake orchestrator for the web tests |
| Docs | `docs/design.md`, `docs/architecture.md`, `docs/security.md`, the spec, a sign-in diagram, `CHANGELOG.md`, AGENTS.md rule 9 |

---

### Task 1: The App's token

**Files:**
- Modify: `pyproject.toml` (add `"cryptography>=51.0.1,<52"` to `dependencies`), `uv.lock`, `AGENTS.md` rule 9
- Create: `footfall/github.py`
- Test: `tests/test_github.py`

**Interfaces:**
- Produces: `app_token(client_id: str, private_key: str, now: float) -> str` in `footfall/github.py`. `private_key` is the PEM text GitHub gave. `now` is seconds since the epoch.
- Produces: `tests/github_fake.py::test_key() -> str`, a 2048-bit RSA private key in PEM, made once per test session (`functools.cache`). Task 2 extends this module.

- [ ] **Step 1: Add the dependency.** `cryptography` 51.0.1 was the current release on 7 December 2026. It needs `cffi` 2.0 or later, which needs `pycparser`. Re-lock with the uv version that `images/footfall/Dockerfile` copies in (0.13.13 on 7 December 2026), through `uvx uv@0.13.13 lock`. Fetching that uv and the wheels is a download: ask me first. The `cryptography` wheel is about 4 MB for the laptop and 5 MB for Linux. Run `uv run python scripts/check_licences.py`. Expected: it passes, with `cryptography` under Apache-2.0 or BSD-3-Clause, `cffi` under MIT, and `pycparser` under BSD-3-Clause.

- [ ] **Step 2: Update AGENTS.md rule 9**, only once I have approved this wording in the plan's review: "Footfall has six runtime dependencies: `anthropic`, `playwright`, `django`, `asgiref`, `uvicorn`, and `cryptography`."

- [ ] **Step 3: Write the failing tests**

```python
NOW = 1_796_660_000.7  # not a whole second, so that the claims show they are rounded down

def _parts(token: str) -> tuple[dict[str, Any], dict[str, Any], bytes, bytes]:
    header, claims, signature = token.split(".")
    pad = lambda s: base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    return json.loads(pad(header)), json.loads(pad(claims)), pad(signature), f"{header}.{claims}".encode()

def test_the_apps_token_is_signed_with_rs256_by_its_key() -> None:
    header, _, signature, signed = _parts(app_token("Iv23liClient", test_key(), NOW))
    assert header == {"alg": "RS256", "typ": "JWT"}
    key = serialization.load_pem_private_key(test_key().encode(), None)
    key.public_key().verify(signature, signed, padding.PKCS1v15(), hashes.SHA256())

def test_the_apps_token_starts_a_minute_ago_and_lasts_ten_minutes() -> None:
    _, claims, _, _ = _parts(app_token("Iv23liClient", test_key(), NOW))
    assert claims == {"iat": 1_796_659_940, "exp": 1_796_660_540, "iss": "Iv23liClient"}

def test_the_apps_token_has_no_padding_and_no_spaces() -> None:
    token = app_token("Iv23liClient", test_key(), NOW)
    assert "=" not in token and " " not in token
```

- [ ] **Step 4: Run them.** `uv run pytest tests/test_github.py -v`. Expected: FAIL with an import error for `app_token`.

- [ ] **Step 5: Implement `app_token`.** Write the header and claims with `json.dumps(..., separators=(",", ":"))`, encode each part as base64url without padding, and sign `header.claims` with `PKCS1v15` and `SHA256`. `iat = int(now) - 60`, `exp = int(now) + 540`. Raise `ValueError` for a key that is not an RSA private key, without quoting the key.

- [ ] **Step 6: Run them.** Expected: PASS. Then `uv run mypy` and `uv run ruff check .`.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml uv.lock AGENTS.md footfall/github.py tests/github_fake.py tests/test_github.py
git commit -m "Sign the GitHub App's tokens with RS256"
```

---

### Task 2: The GitHub client and its fake

**Files:**
- Modify: `footfall/github.py`
- Modify: `tests/github_fake.py`
- Test: `tests/test_github.py`

**Interfaces:**
- Consumes: `app_token` (Task 1).
- Produces, in `footfall/github.py`:
  - `API: Final = "https://api.github.com"`, `WEB: Final = "https://github.com"`, `API_VERSION: Final = "2026-03-10"`, `TIMEOUT: Final = 10.0`, `MOST_PAGES: Final = 100`.
  - `class GitHubError(Exception)`. `class GitHubUnavailable(GitHubError)`: no answer, a timeout, a 5xx, a 429, a 403 with `x-ratelimit-remaining: 0` or a `retry-after` header, or an answer that is not the JSON expected. `class GitHubRefused(GitHubError)` with `status: int`: any other answer outside 2xx. An answer of 200 with an `error` field from the sign-in exchange is a `GitHubRefused` with status 400.
  - `@dataclass(frozen=True) class NewApp: id: int; slug: str; client_id: str; client_secret: str = field(repr=False); pem: str = field(repr=False); owner_id: int; owner_login: str; organisation: bool; html_url: str`. `organisation` is `owner.type == "Organization"`.
  - `@dataclass(frozen=True) class Installation: id: int; app_id: int; account_id: int; account_login: str`.
  - `@dataclass(frozen=True) class Membership: state: str; role: str`.
  - `class GitHub: __init__(self, api: str = API, web: str = WEB, *, timeout: float = TIMEOUT)` with these methods, all synchronous:

| Method | Request | Answer |
|---|---|---|
| `convert_manifest(code: str) -> NewApp` | `POST {api}/app-manifests/{code}/conversions`, no authorisation | 201 |
| `user_token(client_id: str, client_secret: str, code: str, verifier: str, redirect_uri: str) -> str` | `POST {web}/login/oauth/access_token`, a form body with `client_id`, `client_secret`, `code`, `code_verifier`, `redirect_uri`, and `Accept: application/json` | `access_token` |
| `user(token: str) -> tuple[int, str]` | `GET {api}/user` | `id`, `login` |
| `installation(app_jwt: str, installation_id: int) -> Installation` | `GET {api}/app/installations/{id}` | 200 |
| `installation_token(app_jwt: str, installation_id: int) -> tuple[str, datetime]` | `POST {api}/app/installations/{id}/access_tokens` | 201, `token`, `expires_at` |
| `membership(token: str, org: str, login: str) -> Membership \| None` | `GET {api}/orgs/{org}/memberships/{login}` | 404 gives `None` |
| `on_team(token: str, org: str, team: str, login: str) -> bool` | `GET {api}/orgs/{org}/teams/{team}/memberships/{login}` | true only for 200 with `state` `active`; 404 gives false |
| `repositories(token: str) -> list[str]` | `GET {api}/installation/repositories?per_page=100&page=N`, from page 1 until a page has fewer than 100 or `MOST_PAGES` is reached | each `full_name` |
| `permission(token: str, repository: str, login: str) -> str` | `GET {api}/repos/{owner}/{name}/collaborators/{login}/permission` | `permission`; 404 gives `"none"` |

- Produces, in `tests/github_fake.py`:
  - `@dataclass class FakeGitHub` with `url: str` (the base address for both `api` and `web`), and these fields a test fills in: `apps: dict[str, dict[str, Any]]` (manifest code to the conversion's JSON), `users: dict[str, tuple[int, str]]` (sign-in code to id and login), `installations: dict[int, dict[str, Any]]`, `members: dict[tuple[str, str], dict[str, str]]` (organisation and login to `state` and `role`), `teams: dict[tuple[str, str, str], str]` (organisation, team, and login to `state`), `repositories: list[str]`, `permissions: dict[tuple[str, str], str]`, `fail: dict[str, tuple[int, dict[str, str]]]` (path to a status and headers it answers instead), and `delay: float`. It records each request as `Request(method, path, query, headers, body)` in `requests`.
  - The fake checks the JWT on `/app/...` routes against `test_key()`'s public key and answers 401 to any other. It numbers the installation tokens it hands out from `ghs_fake_1` up. Each has `expires_at` an hour ahead. The installation's routes accept only those tokens. It hands out user tokens `ghu_fake_<code>`.
  - `github_fake() -> Iterator[FakeGitHub]`, a context manager around a `ThreadingHTTPServer` on `127.0.0.1:0`, after the pattern of `tests/app_server.py`.
  - `client_for(fake: FakeGitHub, timeout: float = 2.0) -> GitHub`.
  - `new_app(code: str, *, organisation: bool) -> dict[str, Any]`, a conversion answer with app id 4242, slug `footfall-test`, client id `Iv23liClient`, client secret `s3cret-client`, `pem` from `test_key()`, and an owner that is the organisation `Negroni-Venture-Studios` (id 9001) or the user `octocat` (id 583231).

- [ ] **Step 1: Write the failing tests** (in `tests/test_github.py`; each starts a fake with `github_fake()`):

```python
def test_a_manifest_code_becomes_the_apps_credentials() -> None:
    # fake.apps["c0de"] = new_app("c0de", organisation=True)
    app = client_for(fake).convert_manifest("c0de")
    assert (app.id, app.slug, app.client_id, app.owner_id, app.owner_login, app.organisation) == (
        4242, "footfall-test", "Iv23liClient", 9001, "Negroni-Venture-Studios", True)
    assert app.pem == test_key() and app.client_secret == "s3cret-client"
    assert "s3cret" not in repr(app) and "PRIVATE KEY" not in repr(app)
    request = fake.requests[-1]
    assert (request.method, request.path) == ("POST", "/app-manifests/c0de/conversions")
    assert "authorization" not in {name.lower() for name in request.headers}

def test_every_request_names_the_api_version_and_footfall() -> None:
    # headers: Accept == "application/vnd.github+json", X-GitHub-Api-Version == "2026-03-10",
    # User-Agent == "Footfall"

def test_the_sign_in_exchange_sends_its_secrets_in_the_body_only() -> None:
    # fake.users["abc123"] = (583231, "octocat")
    token = client_for(fake).user_token("Iv23liClient", "s3cret-client", "abc123", VERIFIER,
                                        "https://footfall.example/signin/callback")
    assert token == "ghu_fake_abc123"
    request = fake.requests[-1]
    assert request.path == "/login/oauth/access_token" and request.query == ""
    assert parse_qs(request.body) == {"client_id": ["Iv23liClient"], "client_secret": ["s3cret-client"],
        "code": ["abc123"], "code_verifier": [VERIFIER],
        "redirect_uri": ["https://footfall.example/signin/callback"]}

def test_a_sign_in_code_github_does_not_accept_is_refused() -> None:
    # the fake answers 200 {"error": "bad_verification_code"} for an unknown code
    with pytest.raises(GitHubRefused) as refused:
        client_for(fake).user_token("Iv23liClient", "s3cret-client", "nope", VERIFIER, CALLBACK)
    assert refused.value.status == 400

def test_each_path_segment_is_escaped() -> None:
    client_for(fake).membership("ghs_fake_1", "a/../b", "c?d#e%")
    assert fake.requests[-1].path == "/orgs/a%2F..%2Fb/memberships/c%3Fd%23e%25"

def test_a_non_member_has_no_membership() -> None: ...          # 404 gives None
def test_a_pending_member_has_their_state() -> None: ...         # Membership("pending", "member")
def test_someone_off_the_team_is_not_on_it() -> None: ...        # 404 gives False; "pending" gives False
def test_no_permission_on_a_repository_is_none() -> None: ...    # 404 gives "none"

def test_the_repositories_come_from_every_page() -> None:
    fake.repositories = [f"Negroni-Venture-Studios/r{n}" for n in range(101)]
    assert client_for(fake).repositories("ghs_fake_1") == fake.repositories
    assert [r.query for r in fake.requests] == ["per_page=100&page=1", "per_page=100&page=2"]

def test_an_installation_token_has_its_expiry() -> None:
    # installation_token(app_token(...), 77) returns ("ghs_fake_1", an aware datetime an hour ahead)

@pytest.mark.parametrize("status, headers", [(502, {}), (429, {}),
    (403, {"x-ratelimit-remaining": "0"}), (403, {"retry-after": "60"})])
def test_a_server_error_or_a_rate_limit_is_unavailable(status: int, headers: dict[str, str]) -> None: ...

def test_an_answer_that_is_not_json_is_unavailable() -> None: ...
def test_a_slow_answer_is_unavailable() -> None: ...             # fake.delay = 1.0, timeout 0.2
def test_an_address_that_does_not_answer_is_unavailable() -> None: ...  # a closed port on 127.0.0.1

def test_a_refusal_names_the_route_and_never_a_token_or_code() -> None:
    fake.fail["/app-manifests/c0de-secret/conversions"] = (404, {})
    with pytest.raises(GitHubRefused) as refused:
        client_for(fake).convert_manifest("c0de-secret")
    assert refused.value.status == 404
    assert "c0de-secret" not in str(refused.value)
    assert str(refused.value) == "GitHub answered 404 to POST /app-manifests/{code}/conversions"
```

- [ ] **Step 2: Run them.** `uv run pytest tests/test_github.py -v`. Expected: FAIL, since `GitHub` is not defined.

- [ ] **Step 3: Implement the client.** Build one opener, `urllib.request.build_opener(urllib.request.ProxyHandler({}))`, so that no proxy setting in the environment can reroute a call that carries a token. Give each method its route template for errors. Escape each path segment with `urllib.parse.quote(segment, safe="")`, and split `repository` at its one `/` first. Refuse to read an answer over 4 MiB. Read `expires_at` with `datetime.fromisoformat`. Raise each error `from None`, so that no traceback carries a request's headers.

- [ ] **Step 4: Run them.** Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add footfall/github.py tests/github_fake.py tests/test_github.py
git commit -m "Add the GitHub client and a fake GitHub for the tests"
```

---

### Task 3: People and the audit log in the run database

**Files:**
- Modify: `footfall/runs/models.py`
- Create: `footfall/runs/migrations/0002_*.py` (generated with `makemigrations runs`, as `CONTRIBUTING.md` says), `footfall/runs/migrations/0003_audit_log_append_only.py` (written by hand)
- Create: `footfall/audit.py`
- Modify: `footfall/orchestrator/server.py` (`_sweep_once`)
- Test: `tests/test_runs_models.py`, `tests/test_audit.py`

**Interfaces:**
- Produces, in `footfall/runs/models.py`:
  - `Instance`, the GitHub side of this instance, one row at most: `id = PositiveSmallIntegerField(primary_key=True, default=1)` with a `CheckConstraint` that it is 1; `app_id = BigIntegerField()`; `slug = CharField(max_length=100)`; `client_id = CharField(max_length=100)`; `owner_id = BigIntegerField()`; `owner_login = CharField(max_length=39)`; `organisation = BooleanField()`; `created_at = DateTimeField()`; `installation_id = BigIntegerField(null=True)`; `installed_at = DateTimeField(null=True)`; `team = CharField(max_length=100, blank=True, default="")`. Pull request 4's Settings page writes `team`. Until then only a test does.
  - `Person`: `github_id = BigIntegerField(primary_key=True)`; `login = CharField(max_length=39)`; `allowed = BooleanField(default=False)`; `admin = BooleanField(default=False)`; `reason = CharField(max_length=200, blank=True)`; `checked_at = DateTimeField()`; `session_until = DateTimeField(null=True)`.
  - `Readable`: `person = ForeignKey(Person, on_delete=CASCADE, related_name="readable")`; `repository = CharField(max_length=140)`; a `UniqueConstraint` on both.
  - `AuditEvent`: `at = DateTimeField(db_index=True)`; `action = CharField(max_length=32, choices=AuditEvent.Action)`; `person_id = BigIntegerField(null=True)`; `login = CharField(max_length=39, blank=True)`; `detail = CharField(max_length=200, blank=True)`. `class Action(models.TextChoices)`: `SETUP_CODE_USED = "setup_code_used"`, `SETUP_CODE_WRONG = "setup_code_wrong"`, `APP_CREATED = "app_created"`, `APP_INSTALLED = "app_installed"`, `APP_UNINSTALLED = "app_uninstalled"`, `SIGNED_IN = "signed_in"`, `SIGN_IN_REFUSED = "sign_in_refused"`, `ACCESS_LOST = "access_lost"`, `ROLE_CHANGED = "role_changed"`. Pull requests 4 and 5 add the events for Settings and for runs.
- Produces, in `footfall/audit.py`: `KEEP: Final = timedelta(days=366)`; `record(action: AuditEvent.Action, *, at: datetime, person_id: int | None = None, login: str = "", detail: str = "") -> None`, which cuts `detail` to 200 characters; `prune(now: datetime) -> int`, which deletes the entries older than `now - KEEP` and returns how many it deleted. Both are synchronous.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_audit.py, with the database fixture
def test_an_audit_entry_cannot_be_changed() -> None:
    record(AuditEvent.Action.SIGNED_IN, at=timezone.now(), person_id=583231, login="octocat")
    with pytest.raises(IntegrityError, match="append-only"):
        AuditEvent.objects.update(detail="edited")

def test_an_audit_entry_younger_than_a_year_cannot_be_deleted() -> None:
    record(AuditEvent.Action.SIGNED_IN, at=timezone.now() - timedelta(days=364))
    with pytest.raises(IntegrityError, match="for a year"):
        AuditEvent.objects.all().delete()

def test_the_prune_deletes_only_entries_older_than_a_year() -> None:
    now = timezone.now()
    record(AuditEvent.Action.SIGNED_IN, at=now - timedelta(days=367), login="old")
    record(AuditEvent.Action.SIGNED_IN, at=now - timedelta(days=200), login="kept")
    assert prune(now) == 1
    assert list(AuditEvent.objects.values_list("login", flat=True)) == ["kept"]

def test_a_long_detail_is_cut_to_200_characters() -> None: ...
def test_there_is_at_most_one_instance() -> None: ...   # Instance(id=2, ...).save() raises IntegrityError
```

Add to `tests/test_orchestrator_protocol.py`: `test_the_sweep_prunes_the_audit_log`. It records an entry 367 days old, runs `server._sweep_once`, and checks that the entry has gone.

- [ ] **Step 2: Run them.** Expected: FAIL on imports.

- [ ] **Step 3: Add the models and generate `0002`.** Then write `0003_audit_log_append_only.py` with one `migrations.RunSQL` that has `reverse_sql` dropping both triggers:

```sql
CREATE TRIGGER runs_auditevent_append_only BEFORE UPDATE ON runs_auditevent
BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
CREATE TRIGGER runs_auditevent_kept_a_year BEFORE DELETE ON runs_auditevent
WHEN OLD.at > datetime('now', '-365 days')
BEGIN SELECT RAISE(ABORT, 'the audit log keeps each entry for a year'); END;
```

The comparison works as text because Django keeps an SQLite datetime as `YYYY-MM-DD HH:MM:SS.ffffff` in UTC. `prune` keeps a day's margin (`KEEP` is 366 days), so a prune never meets the trigger.

- [ ] **Step 4: Implement `record` and `prune`, and call `prune` in `_sweep_once`** through `sync_to_async`, after the runs' sweep, under the same `DatabaseError` handling. Log the count when it is more than 0.

- [ ] **Step 5: Run the tests**, with `tests/test_runs_models.py::test_the_migrations_match_the_models`. Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add footfall/runs footfall/audit.py footfall/orchestrator/server.py tests/test_audit.py tests/test_runs_models.py tests/test_orchestrator_protocol.py
git commit -m "Keep people, their repositories, and an append-only audit log"
```

---

### Task 4: Creating and installing the App in the orchestrator

**Files:**
- Create: `footfall/keyfiles.py`, `footfall/accounts.py`
- Modify: `footfall/orchestrator/server.py`, `footfall/orchestrator/client.py`, `footfall/__main__.py` (`Settings.keys`, `_DEFAULTS`, the docstring's table, `run_orchestrator`), `deploy/compose.yaml`
- Modify: `tests/orchestrator_fakes.py` (`serving` takes `accounts`)
- Test: `tests/test_keyfiles.py`, `tests/test_accounts.py`, `tests/test_orchestrator_protocol.py`, `tests/test_cli.py`, `tests/test_deploy_compose.py`

**Interfaces:**
- Consumes: `GitHub`, `NewApp`, `Installation`, `app_token` (Tasks 1 and 2); `Instance`, `audit.record` (Task 3).
- Produces, in `footfall/keyfiles.py`: `class KeyFileError(Exception)`; `write_key(folder: Path, name: str, text: str) -> None`; `read_key(folder: Path, name: str) -> str`.
- Produces, in `footfall/accounts.py`:
  - `APP_KEY: Final = "github-app.pem"`, `CLIENT_SECRET: Final = "github-client-secret"`, `TOKEN_MARGIN: Final = timedelta(minutes=5)`.
  - `class AccountsError(Exception)`: a request about the App or a person that the orchestrator will not carry out. Its message is for the person on the page.
  - `class Accounts: __init__(self, github: GitHub, keys: Path, *, clock: Callable[[], datetime] = _now)` with `async state() -> dict[str, Any]`, `async create_app(code: str) -> dict[str, Any]`, `async install(installation_id: int) -> dict[str, Any]`, and `async installation_token() -> str`.
  - The state's JSON: `{"created": bool, "installed": bool, "slug": str | None, "client_id": str | None, "owner": str | None, "organisation": bool, "settings_url": str | None}`. `settings_url` is `https://github.com/organizations/{owner}/settings/apps/{slug}` for an organisation and `https://github.com/settings/apps/{slug}` for a personal account.
- Produces, in `footfall/orchestrator/server.py`: operations `github` `{}`, `create_app` `{"code": _CODE}`, and `install` `{"installation_id": _ID}`. `_CODE` accepts a string matching `[A-Za-z0-9_-]{1,100}`. `_ID` accepts an `int` that is not a `bool`, from 1 to 2**63 - 1. All three join `WEB_OPERATIONS`. `Orchestrator.__init__` takes `accounts: Accounts | None = None`, and without one these operations are refused with "this orchestrator has no GitHub settings". `_reply` turns `AccountsError` into a failure carrying its message.
- Produces, in `footfall/orchestrator/client.py`: `@dataclass(frozen=True) class App` with the state's seven fields; `OrchestratorClient.github() -> App`, `.create_app(code: str) -> App`, and `.install(installation_id: int) -> App`.
- Produces: `Settings.keys: Path` from `FOOTFALL_KEYS`, default `/var/lib/footfall/data/keys`. `run_service` takes `keys: Path` and `github: GitHub | None = None`, and builds `Accounts(github or GitHub(), keys)`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_keyfiles.py
def test_a_key_file_is_written_with_mode_0600_in_a_folder_with_mode_0700(tmp_path: Path) -> None:
    write_key(tmp_path / "keys", "github-app.pem", "PEM TEXT")
    assert stat.S_IMODE((tmp_path / "keys").stat().st_mode) == 0o700
    assert stat.S_IMODE((tmp_path / "keys" / "github-app.pem").stat().st_mode) == 0o600
    assert read_key(tmp_path / "keys", "github-app.pem") == "PEM TEXT"

def test_writing_a_key_again_replaces_it(tmp_path: Path) -> None: ...
def test_a_key_file_others_can_read_is_refused(tmp_path: Path) -> None: ...   # chmod 0644 then read_key raises KeyFileError
def test_a_link_in_place_of_a_key_file_is_refused(tmp_path: Path) -> None: ... # symlink then read_key and write_key raise KeyFileError
def test_a_missing_key_file_is_an_error_that_names_it(tmp_path: Path) -> None: ...

# tests/test_accounts.py, with async_database and a fake GitHub; NOW is a fixed aware datetime
async def test_creating_the_app_keeps_its_secrets_in_key_files_and_the_rest_in_the_database(tmp_path: Path) -> None:
    fake.apps["c0de"] = new_app("c0de", organisation=True)
    state = await Accounts(client_for(fake), tmp_path / "keys", clock=lambda: NOW).create_app("c0de")
    assert state == {"created": True, "installed": False, "slug": "footfall-test",
        "client_id": "Iv23liClient", "owner": "Negroni-Venture-Studios", "organisation": True,
        "settings_url": "https://github.com/organizations/Negroni-Venture-Studios/settings/apps/footfall-test"}
    assert read_key(tmp_path / "keys", APP_KEY) == test_key()
    assert read_key(tmp_path / "keys", CLIENT_SECRET) == "s3cret-client"
    event = await AuditEvent.objects.aget()
    assert (event.action, event.detail) == ("app_created", "footfall-test, owned by Negroni-Venture-Studios")

async def test_a_second_app_is_refused() -> None: ...           # AccountsError("The GitHub App exists already.")
async def test_a_code_github_refuses_leaves_nothing_behind() -> None:
    # AccountsError("GitHub did not accept the code. Start again from the setup page."); no key files, no Instance
async def test_creating_the_app_logs_no_secret(caplog: pytest.LogCaptureFixture) -> None:
    # at DEBUG: "c0de", "s3cret-client" and "PRIVATE KEY" appear in no record

async def test_the_installation_is_recorded_when_it_is_on_the_owners_account() -> None:
    # fake.installations[77] = {"id": 77, "app_id": 4242, "account": {"id": 9001, "login": "Negroni-Venture-Studios"}}
    # install(77) gives installed True; Instance.installation_id == 77; audit "app_installed" with
    # detail "on Negroni-Venture-Studios"
async def test_an_installation_on_another_account_is_refused() -> None:
    # account id 1234: AccountsError("That installation is not on Negroni-Venture-Studios's account."); nothing recorded
async def test_an_installation_of_another_app_is_refused() -> None: ...   # app_id 999
async def test_a_second_installation_is_refused() -> None: ...            # AccountsError("The GitHub App is installed already.")
async def test_installing_before_the_app_exists_is_refused() -> None: ... # AccountsError("There is no GitHub App yet.")

async def test_an_installation_token_is_used_until_five_minutes_before_it_expires() -> None:
    # two calls at NOW give one POST to access_tokens; at NOW + 56 minutes a second POST

# tests/test_orchestrator_protocol.py
async def test_a_code_with_a_slash_is_refused_at_the_socket(live: Live) -> None:
    reply = await request(live.socket, "create_app", code="a/../b")
    assert reply == {"ok": False, "error": "code must be letters, digits, - and _, up to 100 of them"}
async def test_an_installation_id_that_is_true_is_refused(live: Live) -> None: ...
async def test_the_github_operations_need_accounts(live: Live) -> None: ...
async def test_the_web_may_create_and_install_the_app() -> None: ...   # extends the WEB_OPERATIONS test at :749
```

In `tests/test_cli.py` and `tests/test_deploy_compose.py`: `FOOTFALL_KEYS` defaults to `/var/lib/footfall/data/keys`, and compose gives the orchestrator exactly that, with no other service getting it.

- [ ] **Step 2: Run them.** Expected: FAIL on imports.

- [ ] **Step 3: Implement `keyfiles`.** Make the folder with `os.makedirs(mode=0o700, exist_ok=True)` and refuse one owned by another user or open to group or others. Write through a temporary file in the same folder, opened with `O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW` and mode 0600, then `fsync` and `os.replace`. Read with `O_RDONLY | O_NOFOLLOW`, then `fstat` and refuse anything but a regular file of this user's with mode 0600.

- [ ] **Step 4: Implement `Accounts`' App methods.** GitHub's calls run in `asyncio.to_thread`, and the database's through `sync_to_async`. `create_app` checks that no `Instance` exists before it calls GitHub, writes both key files, and then creates the row, which says the App exists. `install` makes the App's token from the client id and the key file and reads the installation. It refuses an `app_id` other than the App's, or an `account.id` other than the owner's. Map `GitHubUnavailable` to `AccountsError("GitHub did not answer. Try again in a minute.")`. Cache the installation token with its expiry, under an `asyncio.Lock`.

- [ ] **Step 5: Wire it.** The three operations go into `_OPS`, `WEB_OPERATIONS`, and `answer`. Make `"runs"` a case of its own, and make `case _` raise `AssertionError(op)`, so that an operation added without a case fails loudly instead of listing runs. Update `default_callers`' docstring, which counts the web process's operations. Task 11 updates the list in `docs/security.md`. Add `FOOTFALL_KEYS=/var/lib/footfall/data/keys` to the orchestrator in `deploy/compose.yaml`.

- [ ] **Step 6: Run the tests.** `uv run pytest tests/test_keyfiles.py tests/test_accounts.py tests/test_orchestrator_protocol.py tests/test_cli.py tests/test_deploy_compose.py -v`. Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add footfall tests deploy/compose.yaml
git commit -m "Create and install the GitHub App through the orchestrator"
```

---

### Task 5: The access check and sign-in

**Files:**
- Create: `footfall/access.py`
- Modify: `footfall/accounts.py`, `footfall/orchestrator/server.py`, `footfall/orchestrator/client.py`
- Test: `tests/test_access.py`, `tests/test_accounts.py`, `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Consumes: `GitHub` (Task 2); `Instance`, `Person`, `Readable`, `audit.record` (Task 3); `Accounts.installation_token`, `AccountsError` (Task 4).
- Produces, in `footfall/access.py`:
  - `AT_ONCE: Final = 8`, the permission checks in flight at once.
  - `@dataclass(frozen=True) class Verdict: allowed: bool; admin: bool; reason: str; repositories: tuple[str, ...]`.
  - `async check(github: GitHub, token: str, instance: Instance, person_id: int, login: str) -> Verdict`. It raises `GitHubUnavailable` and lets it go up.
  - The reasons, exactly:
    - not a member, or a role other than `admin` or `member`: `"{login} is not a member of {owner}."`
    - a member whose `state` is `pending`: `"{login} has not accepted the invitation to {owner}."`
    - a team is named and the person is not on it: `"Only the owners of {owner} and the members of its team {team} may sign in."`
    - a personal instance and not its owner: `"Only {owner} may sign in to this instance."`
- Produces, in `footfall/accounts.py`: `SIGN_IN_DEADLINE = 60.0` (seconds, read when used); `async Accounts.sign_in(code: str, verifier: str, redirect_uri: str) -> dict[str, Any]`, which gives `{"id": int, "login": str, "allowed": bool, "admin": bool, "reason": str}`; `async Accounts.person(person_id: int) -> dict[str, Any]`, which gives `{"id", "login", "allowed", "admin", "checked_at" (ISO 8601), "repositories": [str, ...]}` and raises `AccountsError("There is no person {id}.")` for an unknown id.
- Produces: operations `sign_in` `{"code": _CODE, "verifier": _VERIFIER, "redirect_uri": _CALLBACK}` and `person` `{"id": _ID}`, both in `WEB_OPERATIONS`. `_VERIFIER` accepts `[A-Za-z0-9._~-]{43,128}` (RFC 7636). `_CALLBACK` accepts a string under 2,000 characters that starts with `https://` and holds no whitespace. GitHub checks it against the App's callback address.
- Produces, in `client.py`: `@dataclass(frozen=True) class SignIn: id: int; login: str; allowed: bool; admin: bool; reason: str`; `@dataclass(frozen=True) class PersonAccess: id: int; login: str; allowed: bool; admin: bool; checked_at: str; repositories: list[str]`; `OrchestratorClient.sign_in(code, verifier, redirect_uri) -> SignIn`, and `.person(person_id: int) -> PersonAccess`.

The check, in order:
1. On an organisation's instance, read the membership. A missing membership, or a role other than `admin` or `member`, is refused. So is `state` `pending`. Role `admin` makes an admin. A member with a team named in `Instance.team` must be on it with `state` `active`.
2. On a personal instance, only `person_id == instance.owner_id` is allowed, as an admin.
3. For an allowed person only, list the installation's repositories and ask for the person's permission on each, `AT_ONCE` at a time. Anything but `"none"` makes the repository readable. The check asks for an admin's permissions too, as for anyone else.

`sign_in`, in order:
1. Refuse unless the App is installed: `AccountsError("Footfall's GitHub App is not installed yet.")`.
2. Exchange the code for a user token. Read `GET /user`. Drop the token: no attribute, row, or log line keeps it.
3. Make the check within `SIGN_IN_DEADLINE`.
4. In one transaction, update or create the `Person` row with the login, the verdict, `checked_at`, and `session_until`, and replace its `Readable` rows. `session_until` is now plus `settings.SESSION_COOKIE_AGE` when allowed, and `None` when refused.
5. Record `signed_in`, or `sign_in_refused` with the reason as its detail, and `role_changed` when `admin` differs from the row's earlier value.

Map the failures: `GitHubRefused` from the exchange gives `AccountsError("GitHub did not accept the sign-in. Try again.")`. `GitHubUnavailable` gives `AccountsError("GitHub did not answer. Try again in a minute.")`. The deadline gives `AccountsError("GitHub took too long to answer. Try again in a minute.")`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_access.py: a fake GitHub, an Instance built in memory (never saved)
@pytest.mark.parametrize("membership, team, on_team, expected", [
    ({"state": "active", "role": "admin"}, "", False, Verdict(True, True, "", READABLE)),
    ({"state": "active", "role": "member"}, "", False, Verdict(True, False, "", READABLE)),
    ({"state": "pending", "role": "member"}, "", False,
     Verdict(False, False, "mona has not accepted the invitation to Negroni-Venture-Studios.", ())),
    (None, "", False, Verdict(False, False, "mona is not a member of Negroni-Venture-Studios.", ())),
    ({"state": "active", "role": "billing_manager"}, "", False,
     Verdict(False, False, "mona is not a member of Negroni-Venture-Studios.", ())),
    ({"state": "active", "role": "member"}, "testers", True, Verdict(True, False, "", READABLE)),
    ({"state": "active", "role": "member"}, "testers", False, Verdict(False, False,
     "Only the owners of Negroni-Venture-Studios and the members of its team testers may sign in.", ())),
    ({"state": "active", "role": "admin"}, "testers", False, Verdict(True, True, "", READABLE)),
])
async def test_an_organisations_instance(...) -> None: ...

async def test_a_personal_instance_lets_in_its_owner_alone() -> None: ...
async def test_only_repositories_with_a_permission_are_readable() -> None:
    # permissions read, write, admin, none, and a 404: the first three are readable
async def test_a_refused_person_costs_no_repository_calls() -> None: ...
async def test_a_person_sees_the_hundred_and_first_repository() -> None: ...

# tests/test_accounts.py
async def test_signing_in_records_the_person_and_their_repositories() -> None:
    # Person(583231, "octocat", allowed, admin), Readable rows, session_until == NOW + 12 hours,
    # one "signed_in" event; the fake saw POST /login/oauth/access_token and GET /user once each
async def test_a_refused_sign_in_records_the_reason_and_no_session() -> None: ...
async def test_a_renamed_login_updates_the_same_person() -> None: ...
async def test_a_new_role_found_at_sign_in_is_recorded() -> None: ...
async def test_signing_in_before_the_app_is_installed_is_refused() -> None: ...
async def test_a_sign_in_github_does_not_answer_is_refused_and_changes_nothing() -> None: ...
async def test_a_sign_in_that_takes_too_long_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # SIGN_IN_DEADLINE 0.2, fake.delay 0.5
async def test_a_sign_in_logs_no_secret(caplog: pytest.LogCaptureFixture) -> None:
    # neither the code, the verifier, "ghu_fake_", "ghs_fake_", "s3cret-client", nor "PRIVATE KEY"
async def test_a_persons_access_is_read_from_the_last_check() -> None: ...
async def test_an_unknown_person_is_refused() -> None: ...

# tests/test_orchestrator_protocol.py
async def test_a_verifier_too_short_for_pkce_is_refused(live: Live) -> None: ...
async def test_a_callback_that_is_not_https_is_refused(live: Live) -> None: ...
async def test_sign_in_and_person_go_through_the_client() -> None: ...   # served with fake accounts
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement `check`, then `sign_in` and `person`, then the operations and the client's methods.** Use `asyncio.timeout(SIGN_IN_DEADLINE)` around steps 2 and 3.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall tests
git commit -m "Check who may sign in and which repositories they can read"
```

---

### Task 6: The hourly check

**Files:**
- Modify: `footfall/access.py`, `footfall/accounts.py`, `footfall/orchestrator/server.py`
- Test: `tests/test_accounts.py`, `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Consumes: `check`, `Verdict` (Task 5); `Accounts.installation_token` (Task 4).
- Produces: `class InstallationGone(Exception)` in `footfall/access.py`, with `reason: str` and `deleted: bool`. `Accounts.installation_token` raises it when the token request gets a 404 (`deleted` true, reason `"Footfall's GitHub App is no longer installed."`) or a 403 that is not a rate limit (`deleted` false, reason `"Footfall's GitHub App is suspended on GitHub."`). `async Accounts.check_open_sessions() -> None`. `CHECK_EVERY = 3600.0` in `server.py`, read when used. `_check_hourly(accounts: Accounts) -> None`, started in `run_service` beside `_sweep_hourly` and cancelled with it.
- Changes: `Accounts.sign_in` turns `InstallationGone` into `AccountsError` with its reason. A deleted installation is also forgotten there, as below.

`check_open_sessions` checks each `Person` with `session_until` after now, one at a time.
- If GitHub does not answer, it logs a warning naming the error's class and keeps every row as it was.
- If the installation is gone, it ends access for every one of them. Each row gets `allowed` false, `session_until` `None`, no readable repositories, and the error's reason. Each gets an `access_lost` event. A deleted installation is also forgotten: `Instance.installation_id` and `installed_at` become `None`, with one `app_uninstalled` event. The first-run page then offers the install link again (Task 8's table), and the installation callback accepts a new installation on the owner's account.
- Otherwise it saves the verdict.
  - A person who was allowed and is now refused loses `session_until` and gets an `access_lost` event, with the reason as its detail.
  - A change of `admin` gets a `role_changed` event, with detail `"now an admin"` or `"no longer an admin"`.
  - `session_until` stays as it was for a person still allowed.

- [ ] **Step 1: Write the failing tests**

```python
async def test_someone_removed_from_the_organisation_loses_access_at_the_next_check() -> None:
    # sign in as a member, delete fake.members[...], check_open_sessions():
    # allowed False, session_until None, no Readable rows, one "access_lost" event with the reason
async def test_a_check_github_does_not_answer_keeps_the_last_result(caplog) -> None:
    # fake.fail["/installation/repositories"] = (502, {}); the row and its Readable rows are unchanged;
    # a WARNING names GitHubUnavailable
async def test_an_installation_that_is_gone_ends_everyones_access() -> None:
    # two people signed in; fake.fail["/app/installations/77/access_tokens"] = (404, {}):
    # both refused with "Footfall's GitHub App is no longer installed.", Instance.installation_id
    # is None, and one "app_uninstalled" event
async def test_a_suspended_installation_ends_access_and_stays_recorded() -> None: ...   # 403
async def test_signing_in_after_the_app_is_uninstalled_says_so() -> None:
    # AccountsError("Footfall's GitHub App is no longer installed.")
async def test_a_person_whose_session_has_ended_is_not_checked() -> None:
    # session_until in the past: the fake sees no request for their login
async def test_a_role_change_is_recorded_once() -> None: ...
async def test_a_repository_removed_from_the_installation_disappears_from_the_list() -> None: ...

# tests/test_orchestrator_protocol.py, after the pattern of the sweep's tests at :1049 and :1085
async def test_the_access_check_runs_every_hour(monkeypatch) -> None: ...      # CHECK_EVERY 0.05
async def test_a_failing_access_check_is_logged_and_tried_again(monkeypatch, caplog) -> None: ...
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, with `_check_hourly` following `_sweep_hourly`'s shape: sleep, then check. Log an exception of any kind by its class and frames, never its message.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall tests
git commit -m "Check every hour the people with an open session"
```

---

### Task 7: Sessions in the web process, and the web process's events

**Files:**
- Modify: `footfall/web/models.py`, `footfall/settings.py`, `footfall/peers.py`, `footfall/__main__.py` (`_DEFAULTS` takes the socket's default from `peers`), `footfall/web/views.py` (`setup` records its events)
- Create: `footfall/web/sessions.py`, `footfall/web/orchestrator.py`, `footfall/web/middleware.py`, `footfall/web/migrations/0002_*.py` (generated), `footfall/web/templates/footfall/unavailable.html`, `tests/web_fakes.py`
- Modify: `footfall/orchestrator/server.py`, `footfall/orchestrator/client.py`, `footfall/accounts.py`
- Test: `tests/test_web.py`, `tests/test_orchestrator_protocol.py`, `tests/test_accounts.py`

**Interfaces:**
- Produces, in `footfall/web/models.py`: `class PersonSession(AbstractBaseSession)` with `person = BigIntegerField(null=True, db_index=True)`, and `get_session_store_class()` returning `footfall.web.sessions.SessionStore`.
- Produces, in `footfall/web/sessions.py`: `PERSON: Final = "person"`; `class SessionStore(django.contrib.sessions.backends.db.SessionStore)` whose `get_model_class()` returns `PersonSession` and whose `create_model_instance(data)` sets `person` from `data.get(PERSON)`; `end_sessions_of(person_id: int) -> int`, which deletes every session of that person and returns how many. `django.contrib.sessions` is not added to `INSTALLED_APPS`: the session table belongs to the `web` app and is migrated with it into the web database alone. Confirm that Django 6.1 accepts this. If it does not, stop and report rather than migrating `sessions` into either database.
- Produces, in `footfall/settings.py`: `DOMAIN` (the existing `_DOMAIN`, renamed, which the views read to build addresses); `SESSION_ENGINE = "footfall.web.sessions"`, `SESSION_COOKIE_NAME = "__Host-footfall-session"`, `SESSION_COOKIE_AGE = 12 * 60 * 60`, `SESSION_COOKIE_HTTPONLY = True`, `SESSION_COOKIE_SAMESITE = "Lax"`; `ORCHESTRATOR_SOCKET` from `FOOTFALL_ORCHESTRATOR_SOCKET` or `peers.ORCHESTRATOR_SOCKET_DEFAULT` (`"/run/footfall-orchestrator/orchestrator.sock"`, moved out of `_DEFAULTS`). `MIDDLEWARE` becomes Security, CSP, `django.contrib.sessions.middleware.SessionMiddleware`, Common, Csrf, XFrameOptions, `footfall.web.middleware.OrchestratorDown`.
- Produces, in `footfall/web/orchestrator.py`: `class Orchestrator(Protocol)` with the async methods `github`, `create_app`, `install`, `sign_in`, `person`, and `audit`, typed as on `OrchestratorClient`; `connect() -> Orchestrator`, which gives `OrchestratorClient(Path(settings.ORCHESTRATOR_SOCKET))`. Synchronous views call it through `asgiref.sync.async_to_sync`.
- Produces, in `footfall/web/middleware.py`: `OrchestratorDown`, whose `process_exception` answers `OrchestratorUnreachable` with `unavailable.html`, status 503, and `Cache-Control: no-store`. The page says "Footfall is starting or stopping. Try again in a minute." and nothing about the error.
- Produces: operation `audit` `{"action": _WEB_ACTION, "detail": _DETAIL}`, in `WEB_OPERATIONS`. `WEB_ACTIONS: Final = frozenset({"setup_code_used", "setup_code_wrong"})`. `_DETAIL` accepts a string of at most 200 characters. `Accounts.audit(action: str, detail: str) -> None` records it with no person. `OrchestratorClient.audit(action: str, detail: str = "") -> None`.
- Produces, in `tests/web_fakes.py`: `class FakeOrchestrator`, with the six async methods, state a test sets (`app: App`, `people: dict[int, PersonAccess]`, `sign_ins: dict[str, SignIn]`, `refusals: dict[str, str]` from operation to message, `down: bool`), and `calls: list[tuple[str, dict[str, Any]]]`. A fixture `orchestrator` in `tests/test_web.py` patches `footfall.web.orchestrator.connect` to return it. It is `autouse`, since the setup page now asks the orchestrator. Its default `app` has no App created.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_session_settings() -> None:
    assert (settings.SESSION_COOKIE_NAME, settings.SESSION_COOKIE_SECURE, settings.SESSION_COOKIE_HTTPONLY,
            settings.SESSION_COOKIE_SAMESITE, settings.SESSION_COOKIE_AGE) == (
        "__Host-footfall-session", True, True, "Lax", 43200)
def test_ending_a_persons_sessions_deletes_every_one_of_theirs() -> None:
    # three PersonSession rows, two for 583231: end_sessions_of(583231) == 2, one row left
def test_a_session_records_whose_it_is() -> None: ...
def test_a_page_when_the_orchestrator_is_down_is_503_and_says_so(client, orchestrator) -> None: ...
def test_a_used_setup_code_is_recorded(client, orchestrator) -> None:
    # ("audit", {"action": "setup_code_used", "detail": ""}) in orchestrator.calls
def test_a_wrong_setup_code_is_recorded(client, orchestrator) -> None: ...
def test_a_blank_setup_code_is_not_recorded(client, orchestrator) -> None: ...

# tests/test_orchestrator_protocol.py
async def test_the_web_may_add_only_its_own_events(live: Live) -> None:
    # action "signed_in" refused: "action must be one of setup_code_used, setup_code_wrong"
async def test_an_event_with_a_long_detail_is_refused(live: Live) -> None: ...
```

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement**, and generate `web/migrations/0002_*.py` with `makemigrations web`. The `setup` view records `setup_code_used` or `setup_code_wrong` after `check` answers, and records nothing for a blank code or a closed one.
- [ ] **Step 4: Run them,** with all of `tests/test_web.py`. Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall tests
git commit -m "Keep sessions that record whose they are, and reach the orchestrator from the web"
```

---

### Task 8: The first-run page creates and installs the App

**Files:**
- Create: `footfall/web/app.py`; templates `setup_owner.html`, `setup_create.html`, `setup_install.html`, `setup_failed.html`
- Modify: `footfall/web/views.py`, `footfall/web/urls.py`; delete `accepted.html`, which `setup_owner.html` replaces
- Test: `tests/test_web_app.py`, `tests/test_web.py`

**Interfaces:**
- Consumes: `connect`, `FakeOrchestrator`, `OrchestratorDown` (Task 7); `App` (Task 4).
- Produces, in `footfall/web/app.py`:
  - `GITHUB: Final = "https://github.com"`, `MOST_NAME: Final = 34`.
  - `suggested_name(domain: str) -> str` gives `f"Footfall {domain}"`, cut to 34 characters and stripped of a trailing `.` or `-`.
  - `manifest(domain: str, *, organisation: bool) -> dict[str, Any]`.
  - `manifest_action(organisation: str | None, state: str) -> str` gives `{GITHUB}/organizations/{org}/settings/apps/new?state={state}`, or `{GITHUB}/settings/apps/new?state={state}` for `None`.
  - `install_url(slug: str) -> str` gives `{GITHUB}/apps/{slug}/installations/new`.
  - `is_organisation_name(text: str) -> bool` accepts GitHub's rule for an organisation's login: 1 to 39 letters, digits, and single hyphens, neither first nor last.
- Produces, in `views.py`: session keys `SETUP: Final = "setup"` (when the code was accepted, ISO 8601) and `MANIFEST_STATE: Final = "manifest_state"`. `SETUP_LENGTH: Final = timedelta(hours=1)`, GitHub's hour for the manifest flow.
- Produces, in `urls.py`: `setup/owner` (POST), `setup/app` (GET), `setup/installed` (GET).

The manifest, exactly (for `organisation=False`, `default_permissions` has no `members`):

```python
{
    "name": suggested_name(domain),
    "url": f"https://{domain}",
    "redirect_url": f"https://{domain}/setup/app",
    "callback_urls": [f"https://{domain}/signin/callback"],
    "setup_url": f"https://{domain}/setup/installed",
    "public": False,
    "default_permissions": {"contents": "read", "metadata": "read", "members": "read"},
    "hook_attributes": {"url": f"https://{domain}/", "active": False},
    "request_oauth_on_install": False,
    "setup_on_update": False,
}
```

The page, by the App's state:

| State | `GET /setup` | `POST /setup` | `POST /setup/owner` | `GET /setup/app` | `GET /setup/installed` |
|---|---|---|---|---|---|
| No App, no accepted code in the session | The code form | Checks the code. Accepted: cycle the session key, set `SETUP`, and 303 to `/setup` | 403, `closed.html` | 400, `setup_failed.html` | 404 |
| No App, code accepted within the hour | The owner form | As above | Makes a state (`secrets.token_urlsafe(32)`), keeps it in the session, and renders `setup_create.html` | Checks and drops the state, then `create_app(code)` and a 302 to `install_url(slug)` | 404 |
| App created, not installed | `setup_install.html`, with a link to `install_url(slug)`, for any visitor | 404 | 404 | 404 | `install(installation_id)`, then a 302 to `/` |
| Installed | 404 | 404 | 404 | 404 | 404 |

The install step needs no session. Only the owner can install a private App, and the orchestrator checks the installation against the owner. A deployer who loses the session after creating the App can then still finish. `footfall setup` gives no new code once the App exists (Task 10).

`setup_create.html` holds one form: `method="post"`, `action` from `manifest_action`, and a hidden field `manifest` holding `json.dumps(manifest(...))`. The deployer presses "Create the App on GitHub". The view carries `csp_override` with the strict policy, except that `form-action` is `'self' https://github.com`. Every other page keeps the strict policy.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_web_app.py
def test_the_manifest_for_an_organisation() -> None:
    assert manifest("footfall.example", organisation=True) == { ...the dict above, domain filled in... }
def test_the_manifest_for_a_personal_account_asks_for_no_members() -> None: ...
def test_the_suggested_name_is_footfall_and_the_domain() -> None:
    assert suggested_name("footfall.example") == "Footfall footfall.example"
def test_a_long_suggested_name_is_cut_to_34_characters() -> None:
    assert suggested_name("footfall.negroniventurestudios.com") == "Footfall footfall.negroniventurest"
@pytest.mark.parametrize("name", ["a", "Negroni-Venture-Studios", "a" * 39])
def test_an_organisation_name_github_allows(name: str) -> None: ...
@pytest.mark.parametrize("name", ["", "-a", "a-", "a--b", "a" * 40, "a/b", "a.b", "a b"])
def test_an_organisation_name_github_refuses(name: str) -> None: ...

# tests/test_web.py
def test_an_accepted_code_leads_to_the_owner_form(client, orchestrator) -> None: ...
def test_the_session_cookie_is_secure_http_only_lax_and_host_only(client, orchestrator) -> None:
    # after an accepted code, Set-Cookie for __Host-footfall-session has Secure, HttpOnly,
    # SameSite=Lax and Path=/, and no Domain
def test_the_owner_form_needs_an_accepted_code(client, orchestrator) -> None: ...
def test_an_organisations_app_is_created_on_the_organisations_page(client, orchestrator) -> None:
    # POST /setup/owner {"owner": "organisation", "organisation": "Negroni-Venture-Studios"}:
    # the form's action is https://github.com/organizations/Negroni-Venture-Studios/settings/apps/new?state=<the session's>,
    # its manifest field parses to manifest(DOMAIN, organisation=True), and the response's
    # Content-Security-Policy has "form-action 'self' https://github.com"
def test_a_personal_app_is_created_on_the_accounts_page(client, orchestrator) -> None: ...
def test_an_organisation_name_with_a_slash_is_refused(client, orchestrator) -> None:
    # 400, "Type the organisation's name as it is on GitHub.", and no state in the session
def test_the_manifest_callback_with_another_state_is_refused(client, orchestrator) -> None:
    # 400 setup_failed.html; create_app was not called
def test_the_manifest_callback_works_once(client, orchestrator) -> None:
    # the first load: create_app("c0de") and 302 to https://github.com/apps/footfall-test/installations/new;
    # a reload: 400 setup_failed.html with "Start again from the setup page."
def test_a_code_github_refused_says_why(client, orchestrator) -> None: ...   # the orchestrator's message on the page
def test_the_install_page_is_shown_to_anyone_once_the_app_exists(client, orchestrator) -> None: ...
def test_the_installation_callback_records_the_installation(client, orchestrator) -> None:
    # GET /setup/installed?installation_id=77&setup_action=install: install(77), 302 to /
@pytest.mark.parametrize("value", ["", "x", "-1", "0", "1e3", "99999999999999999999"])
def test_an_installation_id_that_is_not_a_number_is_refused(client, orchestrator, value: str) -> None: ...
def test_every_setup_address_is_not_found_once_the_app_is_installed(client, orchestrator) -> None: ...
def test_the_setup_session_lasts_an_hour(client, orchestrator) -> None: ...  # SETUP an hour and a second old: the code form again
```

Extend `every_page` to reach the owner form, the create page, the install page, and the failed page. Update its count. `test_no_page_has_a_script_or_an_inline_style` then covers them.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** Pages that the orchestrator refuses show its message as text in `setup_failed.html`, with status 400.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall/web tests
git commit -m "Create and install the GitHub App from the first-run page"
```

---

### Task 9: Sign-in, sign-out, and the home page

**Files:**
- Create: `footfall/web/signin.py`; templates `signin.html`, `refused.html`, `home.html`
- Modify: `footfall/web/app.py`, `footfall/web/views.py` (`root`), `footfall/web/urls.py`
- Test: `tests/test_web_app.py`, `tests/test_web.py`

**Interfaces:**
- Consumes: `PERSON`, `end_sessions_of`, `connect` (Task 7); `SignIn`, `PersonAccess` (Task 5).
- Produces, in `footfall/web/app.py`: `callback_url(domain: str) -> str` gives `https://{domain}/signin/callback`; `challenge(verifier: str) -> str` gives base64url of SHA-256 without padding; `authorize_url(client_id: str, domain: str, state: str, challenge: str) -> str` gives `https://github.com/login/oauth/authorize?` with `client_id`, `redirect_uri`, `state`, `code_challenge`, `code_challenge_method=S256`, and `allow_signup=false`, in that order, through `urlencode`.
- Produces, in `footfall/web/signin.py`: session keys `SIGN_IN_STATE: Final = "sign_in_state"` and `SIGN_IN_VERIFIER: Final = "sign_in_verifier"`; `current_person(request: HttpRequest) -> PersonAccess | None`; views `signin` (GET `/signin`), `signin_github` (GET `/signin/github`), `signin_callback` (GET `/signin/callback`, **an `async def` view**), and `signout` (POST `/signout`). `root` (GET `/`) is in `views.py`.

`signin_callback` is asynchronous because a sign-in waits on GitHub for up to a minute. Django runs every synchronous view in the one thread they share, so a synchronous callback would hold up every other page meanwhile. It uses the session's async methods (`apop`, `acycle_key`, `aset`, `aset_expiry`) and awaits the orchestrator directly. `end_sessions_of` goes through `sync_to_async`.

The behaviour:
- `root`: no App installed gives a 302 to `/setup`. A signed-in person gets `home.html`. Anyone else gets a 302 to `/signin`.
- `signin`: before installation, a 302 to `/setup`. Otherwise a page with a link to `/signin/github`.
- `signin_github`: makes the state (`secrets.token_urlsafe(32)`) and the verifier (`secrets.token_urlsafe(48)`), keeps both in the session, and sends a 302 to `authorize_url`.
- `signin_callback`, in order:
  1. Pop the state and the verifier. With no state, or a different one, give 400 `signin.html` with "Sign in again." and make no call.
  2. An `error` parameter gives `signin.html` with "GitHub did not sign you in."
  3. Call `sign_in(code, verifier, callback_url(domain))`. A refusal from the orchestrator gives 400 `signin.html` with its message.
  4. An allowed person: `acycle_key`, then set `PERSON`, and `aset_expiry` to an aware datetime `SESSION_COOKIE_AGE` from now, so that the session does not slide. Then a 302 to `/`.
  5. A refused person: `end_sessions_of(id)`, then 403 `refused.html` with the reason.
- `current_person`: the session's `PERSON` and `person(id)` from the orchestrator. An unknown person, or one no longer allowed, gets `end_sessions_of(id)` and `flush()`, and the function gives `None`.
- `home.html` says "Signed in as {login}", "You're an admin." or nothing, and lists the readable repositories ("You can't read any of the repositories Footfall's App is installed on." when there are none). It ends with a sign-out form. Pull request 5 replaces this page with the Runs page.
- `signout`: `flush()`, then a 302 to `/`. A GET gets 405.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_pkce_challenge_is_rfc_7636s_example() -> None:
    assert challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk") == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
def test_the_authorize_address() -> None:
    assert authorize_url("Iv23liClient", "footfall.example", "st4te", "ch4llenge") == (
        "https://github.com/login/oauth/authorize?client_id=Iv23liClient"
        "&redirect_uri=https%3A%2F%2Ffootfall.example%2Fsignin%2Fcallback&state=st4te"
        "&code_challenge=ch4llenge&code_challenge_method=S256&allow_signup=false")

def test_signing_in_sends_the_browser_to_github_with_a_state_and_a_challenge(client, orchestrator) -> None: ...
def test_a_signed_in_person_sees_their_login_role_and_repositories(client, orchestrator) -> None:
    # sign_ins["abc123"] = SignIn(583231, "octocat", True, True, ""); people[583231] = PersonAccess(...,
    # repositories=["Negroni-Venture-Studios/snug"]); after the callback, GET / shows "Signed in as octocat",
    # "You're an admin." and "Negroni-Venture-Studios/snug"; the session's row has person 583231 and
    # expires 12 hours after sign-in
def test_signing_in_gives_a_new_session_key(client, orchestrator) -> None: ...
def test_the_sign_in_callback_with_another_state_is_refused(client, orchestrator) -> None: ...
def test_the_sign_in_callback_works_once(client, orchestrator) -> None: ...
def test_a_refused_person_sees_why_and_loses_every_session(client, orchestrator) -> None: ...
def test_github_saying_no_is_shown_plainly(client, orchestrator) -> None: ...      # ?error=access_denied
def test_someone_refused_by_a_later_check_is_signed_out_everywhere(client, orchestrator) -> None:
    # two signed-in clients for 583231; people[583231] = replace(people[583231], allowed=False);
    # one GET / gives 302 /signin
    # and both sessions' rows are gone
def test_signing_out_ends_the_session(client, orchestrator) -> None: ...
def test_signing_out_needs_a_post(client, orchestrator) -> None: ...
def test_sign_in_waits_for_the_app_to_be_installed(client, orchestrator) -> None: ...
def test_the_root_goes_to_setup_then_sign_in_then_home(client, orchestrator) -> None: ...  # replaces test_the_root_redirects_to_setup
```

Extend `every_page` to reach `signin.html`, `refused.html`, and `home.html`.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall/web tests
git commit -m "Sign in with GitHub, and show a signed-in person what they can read"
```

---

### Task 10: `footfall setup` once the App exists

**Files:**
- Modify: `footfall/commands.py` (`_setup_code`), `deploy/footfall` (`cmd_setup`)
- Test: `tests/test_cli.py`, `tests/test_footfall_command.py`

**Interfaces:**
- Consumes: `OrchestratorClient.github() -> App` (Task 4).
- Produces: `footfall setup-code` asks the orchestrator before it issues a code. When the App exists it prints one line to standard output and exits with status 3, issuing nothing:

  `The GitHub App exists, so there is no setup code. If the domain has changed, change the App's addresses on GitHub at {settings_url}`

  An orchestrator it cannot reach gives the existing kind of message and exit status 1, so `footfall setup` keeps waiting.
- Produces: `cmd_setup` ends its wait on status 3 and prints `setup-code`'s line in place of the code's.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_cli.py: an orchestrator served in a thread with an Accounts whose Instance exists
def test_setup_code_gives_no_code_once_the_app_exists(...) -> None:
    # exit status 3; stdout is the line above with
    # https://github.com/organizations/Negroni-Venture-Studios/settings/apps/footfall-test;
    # FOOTFALL_WEB_DATABASE names a file under tmp_path that is never made, since a test has one
    # database open at a time and the orchestrator's thread has the run database
def test_setup_code_waits_for_the_orchestrator(...) -> None: ...   # no socket: exit status 1
```

In `tests/test_footfall_command.py`, the fake `docker` answers `exec -T web footfall setup-code` with that line and status 3: `test_setup_says_where_to_change_the_apps_addresses_once_the_app_exists`.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.** In `cmd_setup`, keep `set -e` safe by capturing the status inside the `elif`'s condition, as the loop does now.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall/commands.py deploy/footfall tests
git commit -m "Give no setup code once the GitHub App exists"
```

---

### Task 11: The documents

**Files:**
- Modify: `docs/design.md`, `docs/architecture.md`, `docs/security.md`, `docs/specs/2026-12-07-phase-3-droplet-design.md`, `CHANGELOG.md`
- Create: `docs/diagrams/sign-in.svg`, then build it with `python3 docs/diagrams/build.py`
- Test: `tests/test_doc_links.py`, `tests/test_diagrams.py`

Write with the writing-voice skill, in the docs register, and run its checker on each changed file.

- [ ] **Step 1: The spec.** In the services table, the web process's "Holds" becomes "Django's secret key". Its "Reaches" loses GitHub. The orchestrator's "Holds" becomes "The Anthropic key, and the App's private key and client secret". In "The GitHub App", the web process passes the code to the orchestrator. The orchestrator exchanges it and keeps every credential. In "Signing in and access", the orchestrator exchanges the sign-in code. Add both rulings to "Calls made in this design", dated 7 December 2026.
- [ ] **Step 2: `docs/design.md`.** Under "Accounts and access" (line 275): sign-in through the App's user authorisation, with PKCE; the token used once and dropped; the checks with installation tokens at sign-in and hourly; a check GitHub does not answer keeps the last result; the owners when a team is named; sessions of 12 hours. Under "Settings" (line 294), change how the App's credentials arrive. Add the two rulings to "Decided at the start".
- [ ] **Step 3: `docs/architecture.md`.** The web process's bullet (line 11) says it still reaches no address outside the stack, and it asks the orchestrator for everything about GitHub. The orchestrator's bullet adds the key files in `FOOTFALL_KEYS`. Add a section "Signing in" after "Results and the run database". It gives the sequence of the first-run page and of a sign-in, with the diagram, and says where each secret lives. Add `FOOTFALL_KEYS` to the settings table.
- [ ] **Step 4: The diagram.** `docs/diagrams/sign-in.svg` is drawn by hand in the style of `run.svg`. It shows the browser, Caddy, the web process, the orchestrator, and GitHub, and the sign-in's steps between them. It shows that the code goes from the web process to the orchestrator and that no token comes back. Build it, and put both themes' copies in the new section with `<picture>`, as the other sections do.
- [ ] **Step 5: `docs/security.md`.**
  - Under "The orchestrator's socket" (line 67), list the web process's operations: `status`, `results`, `cancel`, `runs`, `github`, `create_app`, `install`, `sign_in`, `person`, and `audit`, with `audit` limited to the setup code's two events.
  - Under "What each container holds" (line 85), the orchestrator holds the App's key and client secret in files with mode 0600, and the web process holds no GitHub secret.
  - Under "What Footfall keeps" (line 49), people's GitHub ids and logins, their roles, the repositories they can read, the time of each check, and the audit log, kept a year.
- [ ] **Step 6: `CHANGELOG.md`**, under `[Unreleased]`, `### Added`:
  - "The first-run page creates the instance's GitHub App and has you install it."
  - "People sign in with GitHub. Footfall checks each person's access at sign-in and every hour."
  - "An append-only audit log in the run database, kept for a year."
  - Under `### Changed`: "`footfall setup` gives no setup code once the GitHub App exists."
- [ ] **Step 7: Run** `uv run pytest tests/test_doc_links.py tests/test_diagrams.py -v` and `uv run pre-commit run --all-files`. Expected: PASS.
- [ ] **Step 8: Commit**

```bash
git add docs CHANGELOG.md
git commit -m "Document the GitHub App, sign-in, and the audit log"
```

---

## After the tasks

1. Push the branch and open the pull request. Its body is in my voice, written with the writing-voice skill. Turn on Auto-fix. Merge with a merge commit once every required check passes and the state is clean.
2. Try it on the droplet once CI passes. I approve the restart. Then I run `FOOTFALL_REF=phase-3-github-app footfall update --build` and `footfall setup` for a code. I create the App on GitHub myself because it acts on my account. My own sign-in and a refused one from an account outside the owner prove the flow. I delete this trial App from GitHub before the first pass. That pass creates the App again from the guide.
3. Fold what readers need from `.superpowers/` into the docs and move the folder to the Trash.
