# Phase 3, pull request 4: the GitHub App's webhook

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** GitHub tells Footfall about a change within seconds. A repository that leaves the installation leaves each person's list about 10 seconds later, not at the next hourly check ([issue #70](https://github.com/Negroni-Venture-Studios/footfall/issues/70)).

**Architecture:** The manifest gives the App a webhook at `https://<domain>/github/webhook`. The orchestrator keeps the webhook secret in a key file beside the private key and the client secret. Caddy passes a delivery to the web process, which holds no secret. The web process reads at most 40 KiB of the body and passes it, in base64, with three headers to a new socket operation, `deliver`. The orchestrator checks the signature, skips a delivery it has seen, answers at once, and then acts. A revoked authorisation refuses its sender. Every other event raises a flag on one loop that runs every access check, the hourly one included.

**Tech Stack:** Python 3.12+, Django 6.1 (an asynchronous, CSRF-exempt view), asyncio, `hmac`, `hashlib`, and `base64` from the standard library, pytest with an injected clock and an injected wait, and the fake GitHub in `tests/github_fake.py`.

**Spec:** [docs/specs/2026-12-07-phase-3-droplet-design.md](../specs/2026-12-07-phase-3-droplet-design.md), sections "Changes on GitHub", "The GitHub App" (`hook_attributes` and `default_events`), the webhook lines under "Constraints" and "Approaches considered", pull request 4 under "The pull requests", and "Calls made in this design".

### Smaller calls in this plan

- The socket operation is `deliver`. The web route is `POST /github/webhook`, an `async def` view, so a slow orchestrator holds up no other page.
- The web process waits 5 seconds for the orchestrator (`ORCHESTRATOR_WAIT`), then answers 503. GitHub waits 10.
- A missing or malformed `X-GitHub-Event` or `X-GitHub-Delivery` gets 400. A missing or malformed `X-Hub-Signature-256` gets 401. Neither asks the orchestrator. Any method but POST gets 405.
- The orchestrator answers `{"taken": true}` or `{"taken": false}`. The web process answers 202 or 401 from it. A refusal from the orchestrator gets 503, since the web process has checked every header's shape already.
- A delivery id is remembered only once its signature matches. GitHub sends a `ping` as it creates the App, which can arrive before the orchestrator has the secret. That ping gets 401. Redelivered from the App's page it keeps its id, and is then taken.
- An empty secret matches no signature.
- The loop's rule, one formula for every check: the next check is due at `max(min(hourly_due, latest_delivery + 10 s, first_delivery + 300 s), last_check_began + 300 s)`. A check is fresh (it drops the kept installation token) when the flag is up as it begins. It lowers the flag only when 10 seconds have passed since the latest delivery. A stream waits at most 5 minutes from its first unanswered delivery and costs a check every 5 minutes. A fresh check that fails, by raising or by returning False, runs again 300 s after it began. The hourly check still runs on time, and a delivery that came just before a check gets a check of its own after it. A check that begins once `hourly_due` has come counts as the hourly one, and the next hourly check is due an hour after it ends, as now.
- A revocation refuses only a person who is allowed. Their reason is `"{login} revoked the GitHub App's authorisation."` It records `access_lost`, as a check does. There is no new audit event and no migration.
- A `github_app_authorization` delivery whose body has no usable `action` or `sender.id` asks for a check, as any other event does.
- Caddy logs a request that fails with its headers. Its log filter deletes `X-Hub-Signature-256` too.
- Django's ASGI handler reads a whole body before any view runs. It keeps up to `FILE_UPLOAD_MAX_MEMORY_SIZE` (2.5 MiB) in memory and the rest in a temporary file. The view checks `Content-Length` first and then reads 40 KiB and one byte through `request.read`, never `request.body`. The web container's `/tmp` is a tmpfs inside its 512 MiB, so a large body to any address could exhaust it. Caddy's `request_body` therefore caps every request's body at 1 MB, far above anything Footfall's pages or GitHub's deliveries need now.
- `footfall setup-code` gets the domain from `FOOTFALL_DOMAIN`, which the web container has. It prints the settings address on its first line, as now, then the App's four addresses on this domain, the webhook's among them.

### Not in this pull request

- A command that adds a webhook to an App made before this change. That App is deleted and made again.
- The guide that sends the deployer to the App's settings page to watch deliveries arrive. That is `docs/deploy-digitalocean.md` in pull request 8.

## Global Constraints

- Run everything with `uv run`. mypy is strict over `footfall`, `tests`, and `scripts`. pytest treats warnings as errors. The coverage floor is 90%.
- Write each test first and see it fail for the reason you expect (AGENTS.md, "Test first").
- The laptop is shared. Run each task's own test files while you build. Run the whole suite and `pre-commit` once, in Task 8, after announcing it to the other sessions 15 minutes ahead.
- AGENTS.md rule 7: never log a key, a token, or a secret. In this pull request that also covers the webhook secret, a delivery's signature, and a delivery's body. The orchestrator logs a delivery's event and id, and nothing else of it.
- AGENTS.md rule 8: no test reaches the internet. Tests make their own deliveries.
- AGENTS.md rule 9: no new dependency.
- The manifest: `hook_attributes` is `{"url": "https://<domain>/github/webhook", "active": true}`. `default_events` is `["repository"]` for a personal account and `["member", "membership", "organization", "repository", "team"]` for an organisation.
- The webhook secret's key file is `github-webhook-secret`, mode 0600, beside `github-app.pem` and `github-client-secret`, written through `footfall/keyfiles.py`. A null secret writes nothing.
- A delivery's body is at most 40 KiB, 40,960 bytes. In base64 that is at most 54,616 characters. The socket's limit, `MAX_REQUEST`, stays 64 KiB.
- The signature is `sha256=` and the lower-case hex HMAC-SHA256 of the body, keyed with the secret, compared with `hmac.compare_digest`.
- The orchestrator remembers the last 1,000 delivery ids, in memory.
- The loop: the first check 60 seconds after the start, then an hour after each hourly check ends. A delivery's check 10 seconds after the latest delivery. No check sooner than 300 seconds after the last one began.
- The web process answers 202, 400, 401, 405, 413, or 503, as `text/plain; charset=utf-8` with `Cache-Control: no-store`. It never logs a body or a signature.
- Interface and documentation text, the web process's answers and the doctor's details included: British English, sentence case, no em or en dashes.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`. Work on the branch `github-webhooks`, never on `main`.

## Review Focus

1. **GitHub's first ping arrives before the orchestrator has the secret.** The ping gets 401. The deployer redelivers it from the App's page with the same id, and it must then be taken. Tests: Task 5 `test_a_refused_delivery_is_not_remembered`; Task 8 says so in the docs.
2. **A burst or a stream of deliveries.** Someone leaving an organisation sends `organization`, `membership`, and `member` at once. A bulk change sends dozens. A burst costs one check. A stream costs one every 5 minutes, and the hourly check keeps its hour. Tests: Task 4 `test_a_burst_of_deliveries_costs_one_check`, `test_a_stream_of_deliveries_costs_a_check_every_five_minutes`.
3. **A delivery while the web process restarts.** Caddy answers 502 and logs the request with its headers, the signature among them. Test: Task 6 `test_caddys_log_drops_the_code_the_state_and_the_signature`.
4. **A body of 40,961 or 40,962 bytes.** It encodes to the same 54,616 characters as 40,960 bytes, so the socket must check the decoded length too. Test: Task 5 `test_a_body_over_40_kib_is_refused_at_the_socket`.
5. **A revocation that races a check.** A check that began before the revocation must not give the person their access back. Test: Task 3 `test_a_check_that_began_before_a_revocation_does_not_undo_it`.

---

## Files

| File | What changes |
|---|---|
| `footfall/webhook.py` (new) | What both processes share about a delivery: the limits, the headers' shapes, the signature, the remembered ids, and what an event asks for. Standard library only |
| `footfall/github.py` | `NewApp.webhook_secret` |
| `footfall/keyfiles.py` | `KeyFileMissing` |
| `footfall/accounts.py` | The secret's key file, `webhook_secret`, `webhook_state`, `revoke`, and `check_open_sessions(fresh=)` |
| `footfall/orchestrator/checks.py` (new) | `CheckLoop`, the one loop that runs every access check, and `Deliveries`, which takes a delivery |
| `footfall/orchestrator/server.py`, `client.py` | The `deliver` operation, the doctor's webhook line, and the loop in place of `_check_hourly` |
| `footfall/web/webhook.py` (new), `footfall/web/urls.py`, `footfall/web/orchestrator.py` | The view at `/github/webhook` |
| `footfall/web/app.py` | The manifest's webhook and events, and the App's addresses |
| `footfall/commands.py` | `setup-code` names the App's addresses |
| `deploy/Caddyfile` | The log drops the signature |
| `tests/test_webhook.py` (new), `tests/test_orchestrator_checks.py` (new) | Their tests, and the changes to the existing test files each task names |
| Docs | `docs/architecture.md`, `docs/security.md`, `docs/design.md`, `CHANGELOG.md` |

---

### Task 1: What both processes share about a delivery

**Files:**
- Create: `footfall/webhook.py`
- Modify: `tests/github_fake.py` (add `signature_for`)
- Test: `tests/test_webhook.py`

**Interfaces:**
- Produces, in `footfall/webhook.py`:
  - `BODY_MOST: Final = 40 * 1024`, `ENCODED_MOST: Final = 54_616` (`4 * ceil(BODY_MOST / 3)`), `REMEMBERED: Final = 1000`.
  - `EVENT: Final = re.compile(r"[a-z_]{1,64}")`, `DELIVERY: Final = re.compile(r"[A-Za-z0-9-]{1,64}")`, `SIGNATURE: Final = re.compile(r"sha256=[0-9a-f]{64}")`. Callers use `fullmatch`.
  - `signed(secret: str, body: bytes, signature: str) -> bool`.
  - `class RecentDeliveries: __init__(self, most: int = REMEMBERED)`, `first(self, delivery: str) -> bool`. `first` gives true the first time it sees an id and remembers it. Past `most` ids it forgets the one it first saw longest ago. Seeing an id again does not refresh it.
  - `@dataclass(frozen=True) class Revoke: person_id: int`.
  - `PING: Final = "ping"`, `CHECK: Final = "check"`.
  - `action_of(event: str, body: bytes) -> Revoke | Literal["ping", "check"]`.
- Produces, in `tests/github_fake.py`: `signature_for(secret: str, body: bytes) -> str`, the header GitHub would send, for the other tasks' tests.

- [ ] **Step 1: Write the failing tests**

```python
def test_the_signature_matches_githubs_own_example() -> None:
    # From GitHub's page on validating deliveries; checked with openssl on 8 December 2026
    assert signed("It's a Secret to Everybody", b"Hello, World!",
        "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17")

@pytest.mark.parametrize("secret, body, signature", [
    ("another secret", b"Hello, World!", EXAMPLE),                 # another secret
    (SECRET, b"Hello, World?", EXAMPLE),                            # another body
    (SECRET, b"Hello, World!", EXAMPLE.removeprefix("sha256=")),    # no prefix
    (SECRET, b"Hello, World!", EXAMPLE.upper()),                    # not GitHub's case
    (SECRET, b"Hello, World!", ""),
])
def test_any_other_signature_does_not_match(secret: str, body: bytes, signature: str) -> None: ...

def test_an_empty_secret_matches_nothing() -> None:
    assert not signed("", b"{}", signature_for("", b"{}"))

def test_a_delivery_is_new_once() -> None:
    recent = RecentDeliveries()
    assert recent.first("72d3162e") and not recent.first("72d3162e")

def test_the_oldest_of_a_thousand_and_one_is_forgotten() -> None:
    recent = RecentDeliveries()
    assert all(recent.first(f"d{n}") for n in range(1001))
    assert not recent.first("d1") and not recent.first("d1000")
    assert recent.first("d0")

def test_a_ping_asks_for_nothing() -> None:
    assert action_of("ping", b'{"zen": "Keep it logically awesome."}') == "ping"

def test_a_revoked_authorisation_names_its_sender() -> None:
    body = json.dumps({"action": "revoked", "sender": {"id": 583231, "login": "octocat"}}).encode()
    assert action_of("github_app_authorization", body) == Revoke(583231)

@pytest.mark.parametrize("body", [
    b'{"action": "granted", "sender": {"id": 583231}}',
    b'{"action": "revoked", "sender": {"id": true}}',
    b'{"action": "revoked", "sender": {"id": "583231"}}',
    b'{"action": "revoked", "sender": {"id": 0}}',
    b'{"action": "revoked"}',
    b"not json", b"\xff\xfe", b"[" * 40_000,
])
def test_an_authorisation_delivery_without_a_revoked_sender_asks_for_a_check(body: bytes) -> None:
    assert action_of("github_app_authorization", body) == "check"

@pytest.mark.parametrize("event", ["installation", "installation_repositories", "repository",
                                   "member", "membership", "organization", "team"])
def test_every_other_event_asks_for_a_check(event: str) -> None: ...

def test_the_largest_body_fits_the_encoded_limit() -> None:
    assert len(base64.b64encode(bytes(BODY_MOST))) == ENCODED_MOST
```

- [ ] **Step 2: Run them.** `uv run pytest tests/test_webhook.py -v`. Expected: FAIL with an import error for `footfall.webhook`.

- [ ] **Step 3: Implement `footfall/webhook.py`.** `signed` gives false for an empty secret, and otherwise compares `("sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()).encode()` with `signature.encode()` through `hmac.compare_digest`. `RecentDeliveries` keeps a `collections.OrderedDict` or a `deque` with a `set`. `action_of` catches `ValueError`, `RecursionError`, `KeyError`, `TypeError`, and `AttributeError` from the parse and gives `"check"`. A `sender.id` counts only as an `int` that is not a `bool` and is 1 or more.

- [ ] **Step 4: Run them.** Expected: PASS. Then `uv run mypy` and `uv run ruff check .`.

- [ ] **Step 5: Commit**

```bash
git add footfall/webhook.py tests/github_fake.py tests/test_webhook.py
git commit -m "Check a webhook delivery's signature and remember its id"
```

---

### Task 2: The App gets a webhook and the orchestrator keeps its secret

**Files:**
- Modify: `footfall/github.py` (`NewApp`, `convert_manifest`), `footfall/keyfiles.py`, `footfall/accounts.py` (module docstring, `create_app` and its docstring), `footfall/web/app.py` (`manifest`), `footfall/__main__.py` (the docstring at lines 83 to 84 and the comment at line 207 name the webhook secret)
- Test: `tests/test_github.py`, `tests/test_keyfiles.py` (its docstring too), `tests/test_accounts.py`, `tests/test_web_app.py`

**Interfaces:**
- Produces: `NewApp.webhook_secret: str | None = field(repr=False)`, placed after `pem`. A null, missing, or empty `webhook_secret` gives `None`. Any other type is the JSON not expected, so `GitHubUnavailable`.
- Produces: `class KeyFileMissing(KeyFileError)` in `footfall/keyfiles.py`, raised by `read_key` when the file is not there.
- Produces, in `footfall/accounts.py`: `WEBHOOK_SECRET: Final = "github-webhook-secret"`; `async Accounts.webhook_secret() -> str | None`. It gives `None` for a missing file without a log line, and `None` for a file it cannot use, with an ERROR line holding the `KeyFileError`'s message. That message names the file and why, never what it holds.
- Produces, in `footfall/web/app.py`: `WEBHOOK_PATH: Final = "/github/webhook"`; `webhook_url(domain: str) -> str`; `ORGANISATION_EVENTS: Final = ("member", "membership", "organization", "repository", "team")`; `PERSONAL_EVENTS: Final = ("repository",)`.
- Changes: `create_app` writes the webhook secret after the client secret and before the row, when it is not `None`. A failed write is the same `AccountsError` as for the other two files.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_github.py: extend test_a_manifest_code_becomes_the_apps_credentials
    assert app.webhook_secret == "hook-c0de" and "hook-c0de" not in repr(app)

@pytest.mark.parametrize("value", [None, ""])
def test_an_app_without_a_webhook_has_no_secret(value: str | None) -> None: ...   # and with the key absent
def test_a_webhook_secret_that_is_not_text_is_unavailable() -> None: ...         # 123 gives GitHubUnavailable

# tests/test_keyfiles.py
def test_a_missing_key_file_is_missing(tmp_path: Path) -> None:
    # write_key(...) one file, then read_key of another raises KeyFileMissing, which is a KeyFileError

# tests/test_accounts.py: extend test_creating_the_app_keeps_its_secrets_in_key_files_...
    assert read_key(tmp_path / "keys", WEBHOOK_SECRET) == "hook-c0de"
async def test_the_webhook_secret_is_read_from_its_file(tmp_path: Path) -> None:
    # after create_app("c0de"): await subject.webhook_secret() == "hook-c0de"
async def test_an_app_without_a_webhook_secret_writes_no_file(tmp_path: Path) -> None:
    # fake.apps["c0de"] = {**new_app("c0de", organisation=True), "webhook_secret": None}:
    # no github-webhook-secret file, webhook_secret() is None, the other two files are written
async def test_an_unusable_webhook_secret_is_no_secret_and_is_logged(tmp_path, caplog) -> None:
    # chmod 0644: webhook_secret() is None; an ERROR names the file and "mode 0600"; "hook-c0de" is not in caplog.text
# extend test_creating_the_app_logs_no_secret: "hook-c0de" appears in no record

# tests/test_web_app.py: the two manifest tests keep their dicts, with
    "hook_attributes": {"url": "https://footfall.example/github/webhook", "active": True},
    "default_events": ["member", "membership", "organization", "repository", "team"],  # organisation
    "default_events": ["repository"],                                                  # personal account
```

- [ ] **Step 2: Run them.** `uv run pytest tests/test_github.py tests/test_keyfiles.py tests/test_accounts.py tests/test_web_app.py -v`. Expected: FAIL, on `webhook_secret`, `KeyFileMissing`, `WEBHOOK_SECRET`, and the manifest's two keys.

- [ ] **Step 3: Implement.** In `read_key`, raise `KeyFileMissing` from the `FileNotFoundError` branch with the message it has now. `manifest` gives `list(ORGANISATION_EVENTS)` or `list(PERSONAL_EVENTS)`.

- [ ] **Step 4: Run them.** Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add footfall tests
git commit -m "Give the GitHub App a webhook and keep its secret"
```

---

### Task 3: A revoked authorisation, and a check that drops the kept token

**Files:**
- Modify: `footfall/accounts.py`, `footfall/access.py` (the comment at line 91 says "a check's calls", not "an hourly check's")
- Test: `tests/test_accounts.py`

**Interfaces:**
- Consumes: `members_signed_in`, `installed`, `REPOS` in `tests/test_accounts.py`.
- Produces: `async Accounts.revoke(person_id: int) -> bool`. True when it ended an allowed person's access. In one transaction it sets `allowed` false, `session_until` `None`, `reason` `f"{login} revoked the GitHub App's authorisation."`, and `checked_at` the clock's now. It deletes the person's `Readable` rows and records `ACCESS_LOST` with the reason as its detail. It logs the login. A person not in the database, or one already refused, gives false and changes nothing. It makes no call to GitHub.
- Produces: `async Accounts.check_open_sessions(*, fresh: bool = False) -> None`. With `fresh` it first calls `_drop_token()`.
- Changes: the warning `"the hourly access check stopped ..."` becomes `"the access check stopped ..."`, since a delivery's check can stop too. The docstring says "the next check tries again", not "the next hour".

- [ ] **Step 1: Write the failing tests**

```python
async def test_a_revoked_authorisation_ends_the_persons_access(tmp_path: Path) -> None:
    with github_fake() as fake:
        subject, clock = await members_signed_in(
            fake, tmp_path, (1001, "mona", "member"), (2002, "hubot", "member"))
        before = len(fake.requests)
        clock[0] = NOW + timedelta(minutes=20)
        assert await subject.revoke(1001) is True
        assert len(fake.requests) == before                      # no call to GitHub
    mona = await Person.objects.aget(github_id=1001)
    reason = "mona revoked the GitHub App's authorisation."
    assert (mona.allowed, mona.session_until, mona.checked_at, mona.reason) == (False, None, clock[0], reason)
    assert not await Readable.objects.filter(person=mona).aexists()
    lost = [e async for e in AuditEvent.objects.filter(action="access_lost")]
    assert [(e.person_id, e.login, e.detail) for e in lost] == [(1001, "mona", reason)]
    assert (await Person.objects.aget(github_id=2002)).allowed is True

async def test_revoking_someone_footfall_has_never_seen_does_nothing(tmp_path: Path) -> None:
    # revoke(424242) is False; the audit log and the people are as they were
async def test_revoking_someone_already_refused_records_nothing_more(tmp_path: Path) -> None:
    # revoke(1001) twice: True, then False; one access_lost event
async def test_a_revoked_person_can_sign_in_again(tmp_path: Path) -> None:
    # revoke, then sign_in under the same login: allowed, with a new session_until
async def test_a_check_that_began_before_a_revocation_does_not_undo_it(tmp_path: Path) -> None:
    # revoke at NOW + 1 hour, then
    # await sync_to_async(accounts_module._save_check)(1001, "mona", Verdict(True, False, "", REPOS), NOW + timedelta(minutes=30))
    # mona is still refused, with no Readable rows
async def test_a_fresh_check_asks_for_a_new_installation_token(tmp_path: Path) -> None:
    # count POSTs to TOKENS: check_open_sessions() adds none (the kept token is good);
    # check_open_sessions(fresh=True) adds one
```

- [ ] **Step 2: Run them.** `uv run pytest tests/test_accounts.py -v`. Expected: FAIL, since `revoke` and `fresh` do not exist.

- [ ] **Step 3: Implement** `revoke` with a module function `_revoke(person_id: int, now: datetime) -> str | None` under `@transaction.atomic`, which gives the login when it ended access, after the shape of `_save_check`.

- [ ] **Step 4: Run them.** Expected: PASS, with every existing test in the file.

- [ ] **Step 5: Commit**

```bash
git add footfall/accounts.py footfall/access.py tests/test_accounts.py
git commit -m "End a person's access when they revoke the GitHub App"
```

---

### Task 4: One loop runs every access check

**Files:**
- Create: `footfall/orchestrator/checks.py`
- Modify: `footfall/orchestrator/server.py` (remove `FIRST_CHECK`, `CHECK_EVERY`, and `_check_hourly`; `run_service` and its docstring)
- Test: `tests/test_orchestrator_checks.py`, `tests/test_orchestrator_protocol.py` (the service's check tests)

**Interfaces:**
- Consumes: `Accounts.check_open_sessions(*, fresh: bool)` (Task 3).
- Produces, in `footfall/orchestrator/checks.py`:
  - `FIRST_CHECK: Final = 60.0`, `CHECK_EVERY: Final = 3600.0`, `SETTLE: Final = 10.0`, `GAP: Final = 300.0`, all seconds.
  - `type Wait = Callable[[asyncio.Event, float], Awaitable[None]]`.
  - `async def wait_or_wake(woken: asyncio.Event, seconds: float) -> None`: returns after `seconds`, or sooner when `woken` is set.
  - `class CheckLoop: __init__(self, check: Callable[[bool], Awaitable[None]], *, clock: Callable[[], float] = time.monotonic, wait: Wait = wait_or_wake)`. `check(fresh)` runs one check. The first hourly check is due `FIRST_CHECK` after the clock's time at `__init__`.
  - `CheckLoop.ask() -> None`: a delivery. It records the clock's time as the latest delivery. If the flag was down, it also records that time as the first delivery still unanswered. It raises the flag and sets the wake event.
  - `async CheckLoop.run() -> None`: never returns. Cancelled, it stops.
- Changes: `run_service` builds `checks = CheckLoop(lambda fresh: accounts.check_open_sessions(fresh=fresh))`, with `CheckLoop` imported into `server`'s namespace so that a test can replace it, and runs `checks.run()` where `_check_hourly(accounts)` ran.

`run` repeats:
1. Clear the wake event, then read the clock as `now`. Clearing first means a delivery between the two still wakes the wait.
2. `due = max(min(hourly_due, asked_due), last_began + GAP)`. While the flag is up, `asked_due` is `min(latest + SETTLE, first + GAP)`, where `latest` is the latest delivery and `first` the first one still unanswered. It is infinity otherwise. `last_began` starts at minus infinity. The cap on `asked_due` stops a stream of deliveries from putting off its check for more than 5 minutes.
3. If `due > now`, `await wait(woken, due - now)` and start again.
4. Otherwise begin a check: `fresh` is whether the flag is up. Lower the flag if `now >= latest + SETTLE`. Otherwise it stays up, and `first` becomes `now`. Set `last_began = now`. Note whether `now >= hourly_due`.
5. `await check(fresh)`. Log any `Exception` as `_check_hourly` does now: `"the access check failed (%s); the next one tries again\n%s"`, its class and its frames, never its message. A fresh check that raises, or returns False, raises the flag again with `first` set to `now`, so that it runs again `GAP` seconds after it began. An hourly check that returns False changes nothing.
6. If the check began once `hourly_due` had come, `hourly_due` becomes the clock's time after the check plus `CHECK_EVERY`.

- [ ] **Step 1: Write the failing tests** (in `tests/test_orchestrator_checks.py`, with a script that owns the clock and plays deliveries):

```python
@dataclass
class Script:
    """A clock that moves only when the loop waits or a check takes time, and deliveries at
    set times. The wait stops at the next delivery, as the real one wakes for it."""
    deliveries: list[float] = field(default_factory=list)
    takes: float = 0.0                 # seconds each check takes
    stop_after: int = 3                # checks, then CancelledError
    asks_during_check: bool = False    # a delivery arrives during each fresh check
    now: float = 0.0
    waits: list[float] = field(default_factory=list)
    checks: list[tuple[float, bool]] = field(default_factory=list)
    loop: CheckLoop = field(init=False)

    def __post_init__(self) -> None:
        self.loop = CheckLoop(self.check, clock=lambda: self.now, wait=self.wait)

    async def wait(self, woken: asyncio.Event, seconds: float) -> None:
        self.waits.append(seconds)
        end = self.now + seconds
        upcoming = [t for t in self.deliveries if self.now < t <= end]
        self.now = upcoming[0] if upcoming else end
        if upcoming:
            self.loop.ask()

    async def check(self, fresh: bool) -> None:
        self.checks.append((self.now, fresh))
        if fresh and self.asks_during_check:
            self.loop.ask()
        self.now += self.takes
        if len(self.checks) == self.stop_after:
            raise asyncio.CancelledError

async def played(script: Script) -> Script:
    with pytest.raises(asyncio.CancelledError):
        await script.loop.run()
    return script

async def test_the_first_check_comes_a_minute_after_the_start_and_then_every_hour() -> None:
    script = await played(Script(takes=1.0))
    assert script.checks == [(60.0, False), (3661.0, False), (7262.0, False)]
    assert script.waits == [60.0, 3600.0, 3600.0]

async def test_the_first_change_after_a_quiet_spell_is_checked_ten_seconds_later() -> None:
    script = await played(Script(deliveries=[1000.0], stop_after=2))
    assert script.checks == [(60.0, False), (1010.0, True)]

async def test_a_delivery_soon_after_a_check_waits_five_minutes_from_its_start() -> None:
    script = await played(Script(deliveries=[100.0], stop_after=2))
    assert script.checks == [(60.0, False), (360.0, True)]

async def test_a_burst_of_deliveries_costs_one_check() -> None:
    script = await played(Script(deliveries=[1000.0, 1001.0, 1002.0]))
    assert script.checks == [(60.0, False), (1012.0, True), (3660.0, False)]

async def test_a_stream_of_deliveries_costs_a_check_every_five_minutes() -> None:
    script = await played(Script(deliveries=[float(t) for t in range(5, 405, 5)], stop_after=4))
    assert script.checks == [(60.0, True), (360.0, True), (660.0, True), (3660.0, False)]

async def test_a_stream_after_a_quiet_spell_is_checked_five_minutes_after_its_first_delivery() -> None:
    script = await played(Script(deliveries=[float(t) for t in range(1000, 1405, 5)]))
    assert script.checks == [(60.0, False), (1300.0, True), (1600.0, True)]

async def test_a_delivery_during_a_check_asks_for_another() -> None:
    script = await played(Script(deliveries=[1000.0], asks_during_check=True))
    assert script.checks == [(60.0, False), (1010.0, True), (1310.0, True)]

async def test_a_check_that_fails_is_logged_and_the_next_one_runs(caplog) -> None:
    # the first check raises PermissionError(13, "denied at /var/lib/secret-" + "path-marker"):
    # a second check still runs; caplog has "the access check failed (PermissionError)" and
    # "checks.py" (the frames); "secret-path-marker" is not in caplog.text

async def test_waiting_ends_when_a_delivery_wakes_it() -> None:
    woken = asyncio.Event()
    task = asyncio.create_task(wait_or_wake(woken, 3600.0))
    woken.set()
    async with asyncio.timeout(1):
        await task

async def test_waiting_ends_after_its_seconds() -> None:
    async with asyncio.timeout(1):
        await wait_or_wake(asyncio.Event(), 0.0)
```

In `tests/test_orchestrator_protocol.py`, `CountingAccounts.check_open_sessions` takes `*, fresh: bool = False` and records it. Replace `test_the_access_check_runs_every_hour`, `test_the_first_access_check_comes_soon_after_the_start`, and `test_a_failing_access_check_is_logged_and_tried_again`, whose timing `tests/test_orchestrator_checks.py` now covers, with one test:

```python
async def test_the_service_runs_one_check_loop_on_the_accounts_check(...) -> None:
    # monkeypatch server.Accounts with CountingAccounts and server.CheckLoop with a recorder
    # that keeps the check it was given, counts each ask() in `asked`, and whose run() sets an
    # event and waits forever; within the service the recorder is running, and
    # await recorder.check(True) gives accounts.fresh == [True]
```

Keep `test_the_access_checks_threads_stop_with_the_service`.

- [ ] **Step 2: Run them.** `uv run pytest tests/test_orchestrator_checks.py tests/test_orchestrator_protocol.py -v`. Expected: FAIL with an import error for `footfall.orchestrator.checks`.
- [ ] **Step 3: Implement** `checks.py`, then wire `run_service`.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall/orchestrator tests/test_orchestrator_checks.py tests/test_orchestrator_protocol.py
git commit -m "Run every access check from one loop"
```

---

### Task 5: The orchestrator takes deliveries

**Files:**
- Modify: `footfall/orchestrator/checks.py`, `footfall/orchestrator/server.py` (the module docstring's list of requests, `_OPS`, `WEB_OPERATIONS`, `default_callers`' docstring, which says eleven, `Orchestrator`, `run_service`), `footfall/orchestrator/client.py`, `tests/orchestrator_fakes.py` (`serving` takes `deliveries`)
- Test: `tests/test_orchestrator_checks.py`, `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Consumes: `footfall.webhook` (Task 1); `Accounts.webhook_secret` (Task 2); `Accounts.revoke` (Task 3); `CheckLoop.ask` (Task 4).
- Produces, in `footfall/orchestrator/checks.py`: `class Deliveries: __init__(self, *, secret: Callable[[], Awaitable[str | None]], revoke: Callable[[int], Awaitable[bool]], ask: Callable[[], None], remembered: int = REMEMBERED)`; `async take(self, event: str, delivery: str, signature: str, body: bytes) -> bool`; `async finish(self) -> None`, which waits for the revocations still under way.
- Produces, in `server.py`: operation `deliver` with fields `{"event": _EVENT, "delivery": _DELIVERY, "signature": _SIGNATURE, "body": _BODY}`, in `WEB_OPERATIONS`. Its result is `{"taken": bool}`. `Orchestrator.__init__` takes `deliveries: Deliveries | None = None`. Without one, `deliver` is refused with "this orchestrator has no GitHub settings". The refusals, exactly:
  - `event must be a GitHub event's name, up to 64 lower-case letters and _`
  - `delivery must be a delivery's id, up to 64 letters, digits and -`
  - `signature must be sha256= and 64 lower-case hexadecimal digits`
  - `body must be a delivery's body in base64, of at most 40 KiB`. `_is_body` takes a string of at most `ENCODED_MOST` characters that `base64.b64decode(value, validate=True)` decodes to at most `BODY_MOST` bytes.
- Produces, in `client.py`: `OrchestratorClient.deliver(event: str, delivery: str, signature: str, body: bytes) -> bool`. It sends `base64.b64encode(body).decode("ascii")` and reads `taken`.
- Changes: `run_service` builds `deliveries = Deliveries(secret=accounts.webhook_secret, revoke=accounts.revoke, ask=checks.ask)`, passes it to `Orchestrator`, and awaits `deliveries.finish()` as it stops, before `accounts.close()`.

`take`, in order:
1. No secret: log a WARNING `"refused delivery %s (%s): the orchestrator has no webhook secret"` with the id and the event, and give false.
2. `signed` is false: a WARNING `"refused delivery %s (%s): its signature does not match"`, and false. The id is not remembered.
3. `RecentDeliveries.first` is false: an INFO `"skipped delivery %s (%s): taken already"`, and true.
4. An INFO `"took delivery %s (%s)"`. Then by `action_of`: `"ping"` does nothing; `"check"` calls `ask()`; `Revoke` starts a task that awaits `revoke(person_id)`, kept in a set until it ends. A task that fails logs `"the revocation failed (%s)"` with the class and frames, never the message.
5. Give true, without waiting for the task.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_orchestrator_checks.py, with SECRET = "hook-c0de" and a Fake holding secret, revoked, asked
async def test_a_signed_delivery_is_taken_and_asks_for_a_check() -> None:
    body = b'{"action": "removed"}'
    assert await deliveries.take("installation_repositories", ID, signature_for(SECRET, body), body)
    assert fake.asked == 1
async def test_a_refused_delivery_is_not_remembered() -> None:
    # signed with "another" first: False, fake.asked == 0; the same id signed with SECRET: True, asked == 1
async def test_every_delivery_is_refused_without_a_secret() -> None: ...   # secret None gives False
async def test_a_delivery_seen_already_is_taken_and_does_nothing_more() -> None:
    # take twice with one id: True and True; fake.asked == 1
async def test_a_ping_is_taken_and_asks_for_nothing() -> None: ...
async def test_a_revoked_authorisation_revokes_its_sender_and_asks_for_no_check() -> None:
    # take(...) then await deliveries.finish(): fake.revoked == [583231], fake.asked == 0
async def test_take_answers_before_the_revocation_ends() -> None:
    # fake.revoke waits on an Event: take() gives True while fake.revoked == []; set it, finish()
async def test_a_revocation_that_fails_is_logged_by_its_class(caplog) -> None:
    # fake.revoke raises DatabaseError("secret-row-marker"): "the revocation failed (DatabaseError)"
    # in caplog.text, and "secret-row-marker" is not
async def test_a_delivery_is_logged_by_its_event_and_id_and_never_its_body_or_signature(caplog) -> None:
    # at DEBUG, one taken and one refused: the id and the event appear; the body's marker and
    # the signature's 64 digits do not

# tests/test_orchestrator_protocol.py
# extend the OPERATIONS and WEB_OPERATIONS sets at :756 to :782 with "deliver"
async def test_the_largest_delivery_fits_on_the_socket(workspaces: Path) -> None:
    body = bytes(range(256)) * 160                      # 40,960 bytes
    fields = {"event": "e" * 64, "delivery": "d" * 64, "signature": signature_for(SECRET, body),
              "body": base64.b64encode(body).decode()}
    assert len(json.dumps({"op": "deliver", **fields}).encode()) + 1 <= MAX_REQUEST
    # served with Deliveries(secret=SECRET's coroutine, ...) as the web user:
    # reply == {"ok": True, "result": {"taken": True}}
@pytest.mark.parametrize("size", [40_961, 40_962, 40_963])
async def test_a_body_over_40_kib_is_refused_at_the_socket(live: Live, size: int) -> None:
    # body base64 of bytes(size): {"ok": False, "error": "body must be a delivery's body in base64, of at most 40 KiB"}
@pytest.mark.parametrize("field, value", [("event", "Ping"), ("event", "a-b"), ("event", "e" * 65),
    ("delivery", "a/b"), ("delivery", "d" * 65), ("signature", "sha1=" + "a" * 40),
    ("signature", "sha256=" + "A" * 64), ("signature", "sha256=" + "a" * 63), ("body", "@@@@"), ("body", 7)])
async def test_a_delivery_of_the_wrong_shape_is_refused(live: Live, field: str, value: object) -> None: ...
async def test_deliver_needs_the_github_settings(live: Live) -> None: ...
async def test_a_delivery_goes_through_the_client(workspaces: Path) -> None:
    # client.deliver(...) gives True for SECRET's signature and False for another's
async def test_a_delivery_to_the_service_asks_the_loop_for_a_check(...) -> None:
    # CountingAccounts gains webhook_secret() -> "hook-c0de" and revoke(); server.CheckLoop is
    # the Task 4 recorder; a signed installation_repositories delivery through the client is
    # taken and the recorder's asked == 1
```

- [ ] **Step 2: Run them.** `uv run pytest tests/test_orchestrator_checks.py tests/test_orchestrator_protocol.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement** `Deliveries`, then the operation, the client's method, and the wiring.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall/orchestrator tests
git commit -m "Take the GitHub App's webhook deliveries in the orchestrator"
```

---

### Task 6: The web process passes deliveries on

**Files:**
- Create: `footfall/web/webhook.py`
- Modify: `footfall/web/urls.py`, `footfall/web/orchestrator.py`, `tests/web_fakes.py` (its docstring counts seven calls), `deploy/Caddyfile` (and its header comment)
- Test: `tests/test_web.py`, `tests/test_deploy_compose.py`

**Interfaces:**
- Consumes: `BODY_MOST`, `EVENT`, `DELIVERY`, `SIGNATURE` (Task 1); `OrchestratorClient.deliver` (Task 5).
- Produces: `async def deliver(self, event: str, delivery: str, signature: str, body: bytes) -> bool` on the `Orchestrator` protocol in `footfall/web/orchestrator.py`.
- Produces, in `footfall/web/webhook.py`: `ORCHESTRATOR_WAIT = 5.0` (seconds, read when used); `receive`, an `async def` view under `@csrf_exempt` and `@require_http_methods(["POST"])`, at `path("github/webhook", webhook.receive)`.
- Produces, in `tests/web_fakes.py`: `FakeOrchestrator.taken: bool = True`, `FakeOrchestrator.stalls: bool = False`, and `deliver`, which records `("deliver", {"event", "delivery", "signature", "body"})`, with the body as bytes, and waits forever when `stalls`.

`receive`, in order, each answer `text/plain; charset=utf-8` with `Cache-Control: no-store`:

| Condition | Status | Body |
|---|---|---|
| `X-GitHub-Event` or `X-GitHub-Delivery` missing or not its shape | 400 | `A delivery needs the X-GitHub-Event and X-GitHub-Delivery headers.\n` |
| `X-Hub-Signature-256` missing or not its shape | 401 | `The signature does not match.\n` |
| `Content-Length` is digits and over `BODY_MOST`, or `request.read(BODY_MOST + 1)` gives more than `BODY_MOST` | 413 | `The body is larger than 40 KiB. Footfall's hourly check will catch up.\n` |
| `deliver` under `asyncio.timeout(ORCHESTRATOR_WAIT)` raises `OrchestratorRefused` | 400 | `The orchestrator refused the delivery.\n` |
| It raises any other `OrchestratorError`, or `TimeoutError` | 503 | `Footfall's orchestrator did not answer. Its hourly check will catch up.\n` |
| It gives false | 401 | `The signature does not match.\n` |
| It gives true | 202 | `Taken.\n` |

The view never touches `request.session`, so it sets no cookie. It logs nothing.

- [ ] **Step 1: Write the failing tests**

```python
ID = "72d3162e-cc78-11e3-81ab-4c9367dc0958"
BODY = b'{"zen": "Design for failure."}'
SIGNATURE = "sha256=" + "ab" * 32
HEADERS = {"X-GitHub-Event": "ping", "X-GitHub-Delivery": ID, "X-Hub-Signature-256": SIGNATURE}

def deliver(client: Client, body: bytes = BODY, **headers: str) -> HttpResponse:
    return client.post("/github/webhook", data=body, content_type="application/json",
                       headers={**HEADERS, **headers})

def test_a_delivery_is_passed_to_the_orchestrator_and_taken(client, orchestrator) -> None:
    response = deliver(client)
    assert (response.status_code, response.content) == (202, b"Taken.\n")
    assert response["Content-Type"] == "text/plain; charset=utf-8" and response["Cache-Control"] == "no-store"
    assert orchestrator.calls[-1] == ("deliver", {"event": "ping", "delivery": ID, "signature": SIGNATURE, "body": BODY})

def test_a_delivery_needs_no_csrf_token_and_makes_no_session(web_database, orchestrator) -> None:
    checking = Client(enforce_csrf_checks=True, HTTP_HOST=DOMAIN, HTTP_X_FORWARDED_PROTO="https")
    response = deliver(checking)
    assert response.status_code == 202 and not response.cookies
    assert PersonSession.objects.count() == 0

def test_a_delivery_the_orchestrator_does_not_take_is_401(client, orchestrator) -> None: ...  # taken False
@pytest.mark.parametrize("signature", ["", "sha1=" + "a" * 40, "sha256=" + "A" * 64])
def test_a_missing_or_malformed_signature_is_401_without_asking(client, orchestrator, signature) -> None: ...
@pytest.mark.parametrize("header, value", [("X-GitHub-Event", ""), ("X-GitHub-Event", "Ping"),
                                           ("X-GitHub-Delivery", ""), ("X-GitHub-Delivery", "a/b")])
def test_a_missing_event_or_delivery_is_400_without_asking(client, orchestrator, header, value) -> None: ...
def test_a_body_of_40_kib_is_passed_on(client, orchestrator) -> None: ...         # b"x" * 40960 gives 202
def test_a_body_over_40_kib_is_413_without_asking(client, orchestrator) -> None:  # b"x" * 40961
    # 413, and no ("deliver", ...) in orchestrator.calls
def test_an_orchestrator_that_is_down_is_503_in_plain_text(client, orchestrator) -> None:
    # down=True: 503, text/plain, and not the HTML unavailable page
def test_an_orchestrator_that_does_not_answer_in_time_is_503(client, orchestrator, monkeypatch) -> None:
    # stalls=True, ORCHESTRATOR_WAIT 0.01
def test_a_delivery_the_orchestrator_refuses_is_400(client, orchestrator) -> None: ...
def test_the_webhook_takes_only_post(client) -> None: ...                         # GET gives 405
def test_a_delivery_logs_no_body_or_signature(client, orchestrator, caplog) -> None:
    # at DEBUG, for a 202 and a 401: "Design for failure" and "abab" are not in caplog.text

async def test_a_chunked_body_over_40_kib_is_413(serving: int) -> None:
    # raw POST /github/webhook with HEADERS, Transfer-Encoding: chunked, and no Content-Length,
    # 50 chunks of 1,024 bytes: the answer starts b"HTTP/1.1 413"

# tests/test_deploy_compose.py: rename and extend the Caddy log test
def test_caddys_log_drops_the_code_the_state_and_the_signature() -> None:
    # the expected block gains "\t\t\t\trequest>headers>X-Hub-Signature-256 delete\n" after the Referer line
def test_caddy_caps_every_request_body_at_one_mib() -> None:
    # the site block for {$FOOTFALL_DOMAIN} holds "request_body {\n\t\tmax_size 1MB\n\t}" before its reverse_proxy
```

- [ ] **Step 2: Run them.** `uv run pytest tests/test_web.py tests/test_deploy_compose.py -v`. Expected: FAIL, with 404 for `/github/webhook` and the Caddy block missing its line.
- [ ] **Step 3: Implement** the view, its route, the protocol's method, the fake's method, and the Caddyfile's two changes: the log line and the `request_body` cap. The header comment says the log also drops the webhook's signature, and that Caddy refuses a body over 1 MB with 413.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall/web deploy/Caddyfile tests/web_fakes.py tests/test_web.py tests/test_deploy_compose.py
git commit -m "Pass GitHub's webhook deliveries from the web to the orchestrator"
```

---

### Task 7: `footfall doctor` and `footfall setup` show the webhook

**Files:**
- Modify: `footfall/accounts.py`, `footfall/orchestrator/server.py` (`Orchestrator.doctor`), `footfall/web/app.py`, `footfall/commands.py` (`RunSettings`, `_setup_code`)
- Test: `tests/test_orchestrator_protocol.py`, `tests/test_web_app.py`, `tests/test_cli.py`, `tests/test_footfall_command.py`

**Interfaces:**
- Consumes: `WEBHOOK_SECRET`, `KeyFileMissing` (Task 2); `webhook_url` (Task 2).
- Produces: `async Accounts.webhook_state() -> tuple[bool, str] | None`. `None` before the App exists. Otherwise whether the orchestrator has the secret, and the detail:
  - it has it: `"GitHub's deliveries are checked against it"`
  - no file: `"there is none, so Footfall refuses GitHub's deliveries and sees a change on GitHub only at the hourly check. An App made before Footfall had a webhook has none"`
  - a file it cannot use: the `KeyFileError`'s message.
- Produces, in `server.py`: `WEBHOOK_CHECK: Final = "The orchestrator has the GitHub App's webhook secret"`. `Orchestrator.doctor` appends `Check(WEBHOOK_CHECK, passed, detail)` after the sandbox's checks when it has accounts and `webhook_state()` is not `None`.
- Produces, in `footfall/web/app.py`: `app_addresses(domain: str) -> list[tuple[str, str]]`, giving `("Homepage URL", "https://{domain}")`, `("Callback URL", callback_url(domain))`, `("Setup URL", "https://{domain}/setup/installed")`, and `("Webhook URL", webhook_url(domain))`, in that order. The labels are GitHub's own on the App's page.
- Produces: `RunSettings.domain: str | None`, which `footfall.__main__.Settings` already has. `setup-code`, once the App exists, prints its line as now. With a domain it then prints `The App's addresses on {domain} are:` and a line `  {label}: {address}` for each address, each through `_line`. Without a domain it prints the first line alone. The exit status stays 3. `deploy/footfall` prints what `setup-code` printed, as now, so it needs no change.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_orchestrator_protocol.py, served with fake_doctor and Accounts on a fake GitHub
async def test_the_doctor_says_the_orchestrator_has_the_webhook_secret(...) -> None:
    # after create_app("c0de"): the reply is DOCTOR_CHECKS' two lines, then
    # {"name": "The orchestrator has the GitHub App's webhook secret", "passed": True,
    #  "detail": "GitHub's deliveries are checked against it"}
async def test_the_doctor_fails_without_a_webhook_secret(...) -> None:
    # an App made with "webhook_secret": None: passed False, and the detail starts "there is none"
async def test_the_doctor_names_a_webhook_secret_it_cannot_use(...) -> None:
    # chmod 0644: passed False, "mode 0600" in the detail, "hook-c0de" not in it
async def test_the_doctor_says_nothing_of_the_webhook_before_the_app_exists(...) -> None:
    # Accounts with no App: the checks are DOCTOR_CHECKS alone

# tests/test_web_app.py
def test_the_addresses_to_change_are_the_manifests() -> None:
    made = manifest("footfall.example", organisation=True)
    assert app_addresses("footfall.example") == [
        ("Homepage URL", made["url"]), ("Callback URL", made["callback_urls"][0]),
        ("Setup URL", made["setup_url"]), ("Webhook URL", made["hook_attributes"]["url"])]

# tests/test_cli.py: test_setup_code_gives_no_code_once_the_app_exists sets FOOTFALL_DOMAIN to
# footfall.example and expects
    "The GitHub App exists, so there is no setup code. If the domain has changed, change the "
    "App's addresses on GitHub at https://github.com/organizations/Negroni-Venture-Studios/settings/apps/footfall-test\n"
    "The App's addresses on footfall.example are:\n"
    "  Homepage URL: https://footfall.example\n"
    "  Callback URL: https://footfall.example/signin/callback\n"
    "  Setup URL: https://footfall.example/setup/installed\n"
    "  Webhook URL: https://footfall.example/github/webhook\n"
# test_setup_code_prints_the_apps_address_as_one_clean_line becomes
# test_setup_code_prints_the_apps_addresses_as_clean_lines: with FOOTFALL_DOMAIN unset, the one
# cleaned line it expects now; with it set, the forged newline still makes no line of its own
def test_setup_code_names_the_webhook_only_with_a_domain(...) -> None: ...

# tests/test_footfall_command.py: FAKE_APP_EXISTS holds the six lines above
def test_setup_says_where_to_change_the_apps_addresses_once_the_app_exists(host: Host) -> None:
    # each of the six lines is in result.stdout, "Webhook URL: https://" among them
```

- [ ] **Step 2: Run them.** `uv run pytest tests/test_orchestrator_protocol.py tests/test_web_app.py tests/test_cli.py tests/test_footfall_command.py -v`. Expected: FAIL.
- [ ] **Step 3: Implement.** `webhook_state` reads the file through `asyncio.to_thread(read_key, ...)` and maps `KeyFileMissing` before `KeyFileError`.
- [ ] **Step 4: Run them.** Expected: PASS.
- [ ] **Step 5: Commit**

```bash
git add footfall tests
git commit -m "Show the GitHub App's webhook in footfall doctor and footfall setup"
```

---

### Task 8: The documents

**Files:**
- Modify: `docs/architecture.md`, `docs/security.md`, `docs/design.md`, `CHANGELOG.md`
- Test: `tests/test_doc_links.py`, then the whole suite

Write with the writing-voice skill, in the docs register, and run its checker on each changed file.

- [ ] **Step 1: `docs/architecture.md`.**
  - Line 11, the orchestrator's bullet: it keeps the App's private key, client secret, and webhook secret in files in the folder `FOOTFALL_KEYS` names.
  - Line 48, the `footfall setup` row: once the App exists it prints where to change the App's addresses on GitHub, and the four addresses, the webhook's among them.
  - Line 226, step 4: the conversion also gives the webhook secret, and the orchestrator writes three files.
  - Line 248: "Each sign-in and each check updates the login", not "each hourly check".
  - Line 250: the orchestrator checks each person with an open session a minute after it starts, every hour from then, and after a change on GitHub. It points to the new section.
  - Add a section "Changes on GitHub" after "Signing in". It covers the webhook's address and events; the path from Caddy through the web process to `deliver`; the 40 KiB body and the four statuses; the signature and the 1,000 ids; what each event does; the loop's 10 seconds and 5 minutes, and that a delivery's check drops the kept token; that GitHub does not retry a failed delivery and the hourly check catches up; that GitHub's first ping can arrive before the orchestrator has the secret, gets 401, and can be sent again from the App's page; and `footfall doctor`'s line.
  - Line 256, the secrets table: "The App's private key, client secret, and webhook secret" live in three files.
  - The paragraph on Caddy (line 9 or the web process's section): Caddy refuses a request body over 1 MB with 413.
  - Line 262, the paragraph on logs: the orchestrator logs each delivery's event and id, and never its body or its signature. Caddy's log drops the signature.
  - Line 287, `FOOTFALL_KEYS`' row names the webhook secret.
- [ ] **Step 2: `docs/security.md`.** It has no threat table, so the webhook gets a section of its own.
  - Line 59: "each sign-in and each check updates", not "each hourly check". "The check also updates the login of the account that owns the App."
  - Line 73: the web process's eleven operations, `deliver` added. "No operation answers with a token, a key, or a secret."
  - Line 77: "the eleven operations in `WEB_OPERATIONS`".
  - Line 98, the orchestrator's row: the private key, the client secret, and the webhook secret.
  - Add a section "GitHub's webhook" after "The orchestrator's socket". Anyone on the internet can post to `/github/webhook`. The web process holds no secret and passes at most 40 KiB on. The orchestrator checks the signature in constant time and takes only a signed delivery. A delivery can end one person's sessions or start a check. It cannot give anyone access, because a check asks GitHub. Someone who learned the secret could do the same, and nothing more.
  - Under "What Footfall cannot protect against": someone with the webhook secret can end a person's sessions and start checks, each check costing one call to GitHub for each person on each repository, at most 12 an hour beyond the hourly one. Deleting the App and making it again replaces the secret.
- [ ] **Step 3: `docs/design.md`.** Line 102, the orchestrator holds the webhook secret too. Line 284: "They are checked again every hour, and after each change on GitHub that the App's webhook reports, for open sessions and for tokens in use." Line 304: the orchestrator keeps the private key, the client secret, and the webhook secret in files of its own. Lines 474 and 482 stay.
- [ ] **Step 4: `CHANGELOG.md`**, under `[Unreleased]`, `### Added`:
  - "The GitHub App has a webhook. A change on GitHub, such as a repository leaving the installation, reaches Footfall within about 10 seconds. The hourly check stays and catches any delivery that fails."
  - "`footfall doctor` says whether the orchestrator has the webhook secret."
  - "`footfall setup` lists the App's addresses on your domain, the webhook's among them, once the App exists."
  - Under `### Changed` (add the heading if there is none): "Caddy refuses a request body over 1 MB."
- [ ] **Step 5: The places checked and left as they are.** `README.md` says nothing of the hourly check or a webhook. The overview diagram's "Agents and people reach Footfall through Caddy" stays true. The code comments that named two key files or the hourly check alone changed in Tasks 2 to 5: `footfall/accounts.py`, `footfall/keyfiles.py`, `footfall/__main__.py`, `footfall/access.py`, `footfall/orchestrator/server.py`, `tests/test_keyfiles.py`, and `tests/web_fakes.py`. Run `grep -rn -i -E "hourly|client secret|webhook" footfall docs README.md CHANGELOG.md` and fix any line still saying the App has no webhook or that changes are seen only hourly.
- [ ] **Step 6: Run** `uv run pytest tests/test_doc_links.py -v`. Then, once announced to the other sessions, `uv run pytest --cov` and `uv run pre-commit run --all-files`. Expected: PASS, at 90% coverage or more.
- [ ] **Step 7: Commit**

```bash
git add docs CHANGELOG.md
git commit -m "Document the GitHub App's webhook"
```

---

## After the tasks

1. Push the branch and open the pull request. Its body is in my voice, written with the writing-voice skill, and closes #70. Turn on Auto-fix. Merge with a merge commit once every required check passes and the state is clean.
2. Try it on the droplet once CI passes. The trial App from pull request 3 has no webhook, and Footfall makes one App per run database. I delete that App on GitHub, clear the droplet's Footfall state, run `FOOTFALL_REF=github-webhooks footfall update --build` and `footfall setup`, and create the App again. Then I redeliver the first ping from the App's page, remove a repository from the installation, and watch it leave the home page within about 10 seconds. `footfall doctor` passes the webhook's line.
