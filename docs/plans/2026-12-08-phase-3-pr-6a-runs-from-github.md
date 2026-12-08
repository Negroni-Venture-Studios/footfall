# Runs from GitHub, the orchestrator side: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The orchestrator starts a run of a repository on GitHub at a branch, a tag, or a commit for a signed-in person, and downloads that commit's files into the run's workspace when the run leaves the queue.

**Architecture:** A new socket operation, `start_from_github`, checks the person, resolves the ref with the App's installation token, reads `footfall.toml` and the brief through the contents API, runs the checks a local run gets plus the day's and the person's spend, and queues a `Run` with its repository, ref, commit, and person. No workspace exists while it waits. When `execute` takes it from the queue, a new `fetch` step mints a fresh installation token, streams the commit's tarball from codeload.github.com, and extracts it with `tarfile`'s `data` filter within the disk budget. The pages that call the operation come in the next pull request.

**Tech stack:** Python 3.12, Django models and migrations, asyncio, `urllib`, `tarfile`. No new dependency.

**Spec:** `docs/specs/2026-12-07-phase-3-droplet-design.md`, section "Running a repository from GitHub" and item 6 of "The pull requests" (this is the first of its two pull requests).

## Global constraints

- Only the runner talks to Docker. This pull request adds no Docker call.
- No secret enters a container. The installation token never goes into a workspace, a run row, a log line, an error message, or a reason.
- Never log API keys or tokens. Log GitHub failures by the error's class, as `footfall/accounts.py` does.
- No test reaches the internet. Tests use `tests/github_fake.py`'s `FakeGitHub` on 127.0.0.1.
- No new dependency. Footfall has six runtime dependencies.
- Footfall refuses `refs/pull/` refs outright. A commit given by its SHA runs only when one of the repository's own branches or tags reaches it.
- Extraction uses the `data` filter of Python's `tarfile`. The download and the extracted files each stay within `FOOTFALL_DISK_BUDGET_MIB` MiB (8192 unless set).
- The tarball holds the files at the commit: no history, no submodules, no Git LFS content.
- Interface text and documents use British English and sentence case, with no em or en dashes. Every refusal and reason below is exact copy.
- Test first, with inputs that cannot coincide with a default. Run only focused test files: `uv run pytest -q -p no:cacheprovider <files>`. Always `uv run`.
- Commit messages are imperative with a first line under 72 characters, and end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

### The copy

`{sha7}` is the commit's first seven characters.

| Name | Text |
|---|---|
| `NOT_INSTALLED` | `Footfall's GitHub App is not installed on {repository}.` |
| `CANNOT_READ` | `You cannot read {repository} on GitHub.` |
| `PULL_REF` | `Footfall does not run pull request refs. Give a branch, a tag, or a commit of {repository}.` |
| `NOT_A_REF` | `That is not the name of a branch, a tag, or a commit.` |
| `NO_SUCH_REF` | `{repository} has no branch, tag, or commit called {ref}.` |
| `UNREACHED` | `No branch or tag of {repository} reaches {sha7}. Footfall runs only commits on the repository's own branches and tags.` |
| `NO_MANIFEST` | `{repository} has no footfall.toml at {sha7}.` |
| `NO_BRIEF` | `{repository} has no brief called {name} at {sha7}.` |
| `TOO_LARGE` | `{path} at {sha7} is larger than {kib} KiB.` |
| `NOT_TEXT` | `{path} at {sha7} is not UTF-8 text.` |
| `GITHUB_DOWN` | `GitHub did not answer. Try again in a minute.` |
| `OVER_BUDGET` | `The files at {sha7} need more than the disk budget of {mib} MiB.` |
| `TOO_MANY` | `The files at {sha7} have more than {most:,} entries.` |
| `UNSAFE_PATH` | `The files at {sha7} include a path that would land outside the run's folder.` |
| `UNREADABLE` | `GitHub sent files at {sha7} that Footfall could not unpack.` |
| `NOT_SENT` | `GitHub did not send the files at {sha7}.` |
| `GONE` | `Footfall's GitHub App is no longer installed on {repository}.` |

## Review focus

1. A tarball member that would land outside the workspace (an absolute path, `..`, a symlink or a hard link leading out, a device) is refused, and nothing it held is left on disk. Task 2.
2. A SHA that exists only in a fork is served by the parent's API. It is refused, the same SHA on a branch is accepted, and `refs/pull/1/head` is refused. Task 3.
3. A branch whose name is also hex, such as `deadbeef1`, resolves as that branch and not as a commit. Task 3.
4. A run that waits in the queue for more than an hour downloads with a token minted when it leaves the queue, and not the token from when it was started. Task 5.
5. GitHub fails or slows during the download, or the files pass the budget part-way. The run fails with its reason and leaves no workspace behind. Tasks 2 and 5.

---

### Task 1: GitHub calls for refs, files, and tarballs

**Files:**
- Modify: `footfall/github.py`, `tests/github_fake.py`
- Test: `tests/test_github.py`

**Interfaces:**
- Produces, on `GitHub` (all synchronous, each taking an installation token):
  - `default_branch(token: str, repository: str) -> str | None`: `GET /repos/{owner}/{name}`, its `default_branch`; `None` on 404.
  - `commit(token: str, repository: str, ref: str) -> str | None`: `GET /repos/{owner}/{name}/commits/{ref}`, its 40-hex `sha`; `None` on 404 or 422. `ref` is quoted with `safe=""`; GitHub accepts `refs%2Fheads%2Ffeature%2Fx`.
  - `branches(token, repository) -> list[tuple[str, str]]` and `tags(token, repository) -> list[tuple[str, str]]`: `(name, commit sha)`, 100 a page, at most `MOST_PAGES` pages, as `repositories` pages.
  - `reaches(token, repository, base: str, head: str) -> bool`: `GET /repos/{owner}/{name}/compare/{base}...{head}?per_page=1`, true only when `status` is `behind` or `identical`. False on 404 and on an answer over `_MAX_ANSWER`: an answer that large has commits `base` lacks.
  - `file(token, repository, path: str, ref: str) -> bytes | None`: `GET /repos/{owner}/{name}/contents/{path}?ref={ref}`, the base64 `content` decoded; `None` on 404 and when `type` is not `file`.
  - `open_tarball(token, repository, commit) -> contextlib.AbstractContextManager[BinaryIO]`: `GET /repos/{owner}/{name}/tarball/{commit}` with the token. It expects a 302 whose `Location` starts with `self._codeload + "/"`, follows it once with no `Authorization` header, and yields the 200 response as a stream. Any other answer raises `GitHubRefused` or `GitHubUnavailable`. Each read waits at most `TARBALL_READ_TIMEOUT = 30.0` seconds. A read after `TARBALL_DEADLINE = 300.0` seconds from the first request raises `GitHubUnavailable`.
  - `GitHub(..., codeload: str = CODELOAD)` with `CODELOAD = "https://codeload.github.com"`.
  - `AnswerTooLarge(GitHubUnavailable)`, raised where `_send` refuses an answer over `_MAX_ANSWER` today.
- Produces, on `FakeGitHub`: `default_branches: dict[str, str]`, `refs: dict[tuple[str, str], str]` (`(repository, ref)` to sha, keyed by the ref as given, such as `refs/heads/main` or a short SHA), `branch_list` and `tag_list: dict[str, list[tuple[str, str]]]`, `reachable: set[tuple[str, str, str]]` (`(repository, base, head)` that reaches), `files: dict[tuple[str, str, str], bytes | str]` (`(repository, ref, path)`; a `str` value is a non-file `type` such as `"dir"` or `"symlink"`), and `tarballs: dict[tuple[str, str], bytes]`. A tarball answers 302 to `{fake}/codeload/{repository}/legacy.tar.gz/{commit}`, which serves the bytes. `_Handler` learns to send bytes and a `Location` header.

- [ ] **Step 1: Write the failing tests** in `tests/test_github.py`:
  - `test_commit_resolves_a_full_ref_with_slashes`: `refs[("o/r", "refs/heads/feature/x")] = SHA_A`; `commit(token, "o/r", "refs/heads/feature/x") == SHA_A`, and the request path ends `/commits/refs%2Fheads%2Ffeature%2Fx`.
  - `test_commit_is_none_for_an_unknown_ref_and_for_a_422`.
  - `test_default_branch_is_none_where_the_app_cannot_see_the_repository`.
  - `test_branches_and_tags_page_through_every_page`: 150 branches come back as two requests and 150 pairs.
  - `test_reaches_only_when_the_head_is_behind_or_identical`: true for both; false for `ahead`, `diverged`, a 404, and an answer over `_MAX_ANSWER`.
  - `test_file_decodes_the_content_at_the_ref_and_quotes_the_path`: `files[("o/r", SHA_A, "footfall/briefs/default.md")] = b"# Brief\n"`; the path in the request is `footfall%2Fbriefs%2Fdefault.md` and the query has `ref=` the SHA.
  - `test_file_is_none_for_a_directory_a_symlink_and_a_404`.
  - `test_open_tarball_follows_one_redirect_without_the_token`: the bytes come back whole; the codeload request has no `Authorization` header.
  - `test_open_tarball_refuses_a_redirect_to_another_host`: a `Location` of `https://example.com/x` raises `GitHubRefused`, and nothing requests it.
  - `test_a_tarball_read_after_the_deadline_raises`: monkeypatch `TARBALL_DEADLINE` to 0.2 and let the fake drip; `GitHubUnavailable`.
- [ ] **Step 2: Run** `uv run pytest -q -p no:cacheprovider tests/test_github.py`. Expected: the new tests fail with `AttributeError` on the missing methods.
- [ ] **Step 3: Implement** the methods and the fake's additions. Build the routes through `_call` where the answer is JSON. `open_tarball` uses its own opener with `_NoRedirects`, so that it sees the 302 and drops the token itself.
- [ ] **Step 4: Run** the same command. Expected: all pass. Then `uv run mypy` and `uv run ruff check .`.
- [ ] **Step 5: Commit** "Ask GitHub for refs, files, and a commit's tarball".

### Task 2: Extract a tarball safely within a budget

**Files:**
- Create: `footfall/tarball.py`
- Test: `tests/test_tarball.py`

**Interfaces:**
- Produces: `MOST_ENTRIES = 100_000`; `class TarballError(Exception)` with `.reason: str`; `extract(stream: BinaryIO, destination: Path, *, commit: str, budget: int, most_entries: int = MOST_ENTRIES) -> None`. `budget` is in bytes. `destination` must not exist: `FileExistsError` if it does. `extract` makes it with `mkdir(mode=0o750)`.

The algorithm, which the signature does not settle:

1. Wrap `stream` in a reader that counts bytes and raises `TarballError(OVER_BUDGET)` once more than `budget` have been read.
2. Open it with `tarfile.open(fileobj=counted, mode="r|gz")` and call `extractall(destination, filter=check)`.
3. `check(member, path)` takes the first path component of the first member as the top folder, the `owner-repo-sha7` folder GitHub adds. It skips the top folder's own entry by returning `None`. Any member outside the top folder raises `TarballError(UNSAFE_PATH)`. It strips the top folder from `member.name`, and from `linkname` for a hard link. It adds each regular file's size to a running total. A total over `budget` raises `TarballError(OVER_BUDGET)`, and the count of members passing `most_entries` raises `TarballError(TOO_MANY)`. It returns `tarfile.data_filter(stripped, path)`. A `tarfile.FilterError` becomes `TarballError(UNSAFE_PATH)`.
4. `tarfile.ReadError`, `EOFError`, `zlib.error`, and `gzip.BadGzipFile` become `TarballError(UNREADABLE)`.
5. On any exception, of any type, delete `destination` with `shutil.rmtree(..., ignore_errors=True)`, then raise again.

`OVER_BUDGET` gives `budget // 2**20` as `{mib}`.

- [ ] **Step 1: Write the failing tests.** Build each tarball in memory with `tarfile` and `gzip` under a top folder `o-r-abc1234/`. Use `commit="abc1234" + "0" * 33`.
  - `test_extract_strips_the_top_folder`: `o-r-abc1234/app/x.txt` lands at `destination/app/x.txt` with its bytes, and an executable file keeps its owner execute bit.
  - `test_an_absolute_path_is_refused_and_nothing_is_left`: reason `UNSAFE_PATH`; `destination` does not exist afterwards.
  - Refusals with `UNSAFE_PATH` and no `destination` left: `test_a_dotdot_path_is_refused`, `test_a_symlink_leading_out_is_refused` (`o-r-abc1234/a` to `../../etc`), `test_a_hard_link_leading_out_is_refused`, `test_a_device_is_refused`, and `test_a_member_beside_the_top_folder_is_refused`.
  - `test_files_over_the_budget_are_refused`: budget 1000, a file of 1001 bytes; `OVER_BUDGET` with `{mib}` 0.
  - `test_a_download_over_the_budget_is_refused_even_when_it_unpacks_smaller`: 900 random bytes, so the gzip stream passes 1000 and the file does not; budget 1000.
  - `test_more_entries_than_the_most_are_refused`: `most_entries=3`, four files; `TOO_MANY` with `{most:,}` 3.
  - `test_a_corrupt_stream_is_refused`: `UNREADABLE`.
  - `test_a_destination_that_exists_is_left_alone`: `FileExistsError`, and the folder and its file are untouched.
  - `test_an_error_from_the_stream_deletes_what_was_extracted`: the stream raises `OSError` after the first member; `OSError` propagates and `destination` is gone.
- [ ] **Step 2: Run** `uv run pytest -q -p no:cacheprovider tests/test_tarball.py`. Expected: fails on the import.
- [ ] **Step 3: Implement** `footfall/tarball.py` as above.
- [ ] **Step 4: Run** it again, with `uv run mypy` and `uv run ruff check .`. Expected: pass.
- [ ] **Step 5: Commit** "Extract a commit's tarball with the data filter and a budget".

### Task 3: Resolve a ref and read the manifest and brief from GitHub

**Files:**
- Modify: `footfall/manifest.py`
- Create: `footfall/orchestrator/from_github.py`
- Test: `tests/test_manifest.py`, `tests/test_from_github.py`

**Interfaces:**
- Consumes: Task 1's `GitHub` methods and `FakeGitHub` fields.
- Produces, in `footfall/manifest.py`: `brief_path(manifest: Manifest, name: str) -> PurePosixPath`, which raises `ManifestError` for a name `_BRIEF_NAME` refuses; and `parse_brief(text: str, manifest: Manifest, name: str) -> Brief`, the tail of today's `load_brief`. `load_brief` keeps its signature and messages and calls both.
- Produces, in `footfall/orchestrator/from_github.py`:
  - `class SourceRefused(Exception)` with `.message: str`.
  - `@dataclass(frozen=True) class Resolved: ref: str; commit: str`. `ref` is the branch or tag name, or `""` for a SHA.
  - `MOST_COMPARES = 25`.
  - `resolve(github: GitHub, token: str, repository: str, ref: str) -> Resolved`.
  - `read_source(github: GitHub, token: str, repository: str, commit: str, brief: str) -> tuple[Manifest, Brief]`.

`resolve`, in this order:

1. Strip `ref`. If it is empty, use `default_branch`. `None` gives `NOT_INSTALLED`. Treat the result as a branch name.
2. `refs/pull/` gives `PULL_REF`. `refs/heads/X` and `refs/tags/X` give a branch or a tag called X. Any other `refs/` gives `NOT_A_REF`.
3. A name must be 1 to 255 characters, with no control character, space, `..`, or `~^:?*[\`, and must not start with `/` or `-`. Otherwise `NOT_A_REF`.
4. A known kind resolves through `commit(token, repository, "refs/heads/X")` or `"refs/tags/X"`. `None` gives `NO_SUCH_REF`.
5. A bare name tries `refs/heads/` first, then `refs/tags/`. The first that resolves wins.
6. If neither resolves and the name is 7 to 40 hex characters in any case, it is a SHA. `commit(token, repository, name)` gives the full SHA, and `None` gives `NO_SUCH_REF`. A branch or tag reaches the SHA when:
   - the SHA is the head of a branch in `branches`, or of a tag in `tags`; or
   - `reaches(token, repository, base, sha)` is true for the default branch first, then the other branches, then the tags, in listed order, with at most `MOST_COMPARES` calls.

   No match gives `UNREACHED`. `Resolved("", sha)`.
7. Anything else gives `NO_SUCH_REF`.

`read_source` reads `footfall.toml` at `commit`, then the brief at `brief_path(manifest, brief)`. The rules for each:

- `None` gives `NO_MANIFEST` or `NO_BRIEF`.
- More than `MAX_MANIFEST_BYTES` or `MAX_BRIEF_BYTES` gives `TOO_LARGE`, with the file's path and the limit in KiB.
- Bytes that `utf-8-sig` cannot decode give `NOT_TEXT`.
- The text goes to `parse_manifest` and `parse_brief`, whose `ManifestError` propagates.

- [ ] **Step 1: Write the failing tests.** In `tests/test_manifest.py`, `test_parse_brief_reads_front_matter_as_load_brief_does` takes one brief text through `load_brief` from a folder and `parse_brief` from text and gets equal `Brief`s. In `tests/test_from_github.py`, with `FakeGitHub` and `client_for`:
  - `test_no_ref_runs_the_default_branch`: `Resolved("trunk", SHA_A)`, with `trunk` as the default so that it cannot pass as `main`.
  - `test_a_branch_with_a_slash_and_a_tag_resolve_by_name_and_by_full_ref`.
  - `test_a_branch_named_like_a_sha_is_the_branch`: a branch `deadbeef1` at SHA_B, while `deadbeef1` would also resolve as a commit, gives `Resolved("deadbeef1", SHA_B)`.
  - `test_pull_request_refs_and_other_refs_are_refused`: `refs/pull/1/head` gives `PULL_REF`; `refs/remotes/x` and `a..b` give `NOT_A_REF`.
  - `test_a_sha_at_a_branch_head_needs_no_compare`: no compare request is made.
  - `test_a_sha_the_default_branch_reaches_is_accepted_and_its_short_form_resolves`.
  - `test_a_sha_from_a_fork_is_refused`: the SHA resolves, but nothing reaches it; `UNREACHED`.
  - `test_compares_stop_at_the_most`: 30 branches, none reaching; exactly 25 compare requests, then `UNREACHED`.
  - `test_an_unknown_name_is_refused`: `NO_SUCH_REF`.
  - `test_read_source_reads_both_files_at_the_commit`: every contents request carries `ref=` the full SHA.
  - `test_read_source_refusals`: a missing manifest, a missing brief, a manifest of `MAX_MANIFEST_BYTES + 1` bytes, a non-UTF-8 brief, and a `footfall.toml` that is a symlink (`NO_MANIFEST`), each with its exact message.
- [ ] **Step 2: Run** `uv run pytest -q -p no:cacheprovider tests/test_manifest.py tests/test_from_github.py`. Expected: fails on the imports.
- [ ] **Step 3: Implement** both modules.
- [ ] **Step 4: Run** it again, with `uv run mypy` and `uv run ruff check .`. Expected: pass.
- [ ] **Step 5: Commit** "Resolve a ref and read the manifest and brief from GitHub".

### Task 4: Start a run from GitHub

**Files:**
- Modify: `footfall/runs/models.py`, `footfall/accounts.py`, `footfall/orchestrator/server.py`, `footfall/orchestrator/client.py`
- Create: `footfall/runs/migrations/0006_*.py`, made with `FOOTFALL_DATABASE=$(mktemp) uv run django-admin makemigrations runs --name run_from_github --settings footfall.settings`. Give it a one-line docstring in place of the generated comment, as `0005_month_spend.py` has.
- Test: `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Consumes: Task 3's `resolve`, `read_source`, `SourceRefused`, and `Resolved`; `GitHub.default_branch` and `GitHub.permission`.
- Produces:
  - `Run.repository = CharField(max_length=140, blank=True, default="")` (`owner/name`); `Run.ref = CharField(max_length=255, blank=True, default="")`; `Run.commit = CharField(max_length=40, blank=True, default="")`. `source` stays `""` for these runs.
  - `AuditEvent.Action.RUN_STARTED = "run_started"`.
  - `Accounts.with_installation_token[T](self, ask: Callable[[str], Awaitable[T]]) -> T`, the public face of `_with_token`.
  - `PersonSpends.of_person(self, person_id: int) -> DaySpend`; `of` uses it.
  - The operation `start_from_github` in `_OPS` and in `WEB_OPERATIONS`:
    - `by`: an integer above 0;
    - `repository`: `owner/name`, matching `[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}`;
    - `ref`: text of at most 255 characters, which may be empty;
    - `mode`: `full` or `quick`;
    - `brief`: the brief-name pattern;
    - `focus`: `_OPTIONAL_TEXT`.

    It answers `{"run_id", "place"}`.
  - `OrchestratorClient.start_from_github(*, by: int, repository: str, ref: str, mode: str, brief: str, focus: str | None) -> Started`.

`Orchestrator.start_from_github(fields)` works in this order, and each failure is `Refused` with the copy named:

1. `_apply_settings()`.
2. The `Person` with `github_id=by` must exist and be allowed. Otherwise `CANNOT_READ`.
3. Through `accounts.with_installation_token`, in a thread:
   - `default_branch` is `None`: `NOT_INSTALLED`.
   - `permission(token, repository, person.login)` is `"none"`: `CANNOT_READ`. Check this before resolving, so nobody learns about refs in a repository they cannot read.
   - `resolve`, then `read_source`.

   `SourceRefused` gives its message. `ManifestError` is refused as `start` refuses it. `GitHubUnavailable` gives `GITHUB_DOWN`, and `InstallationGone` gives `NOT_INSTALLED`.
4. Build the fields `start` would have:
   - `run_id=new_run_id()`;
   - `personas=list(manifest.test.personas)`;
   - `model=None` and `cost_ceiling_usd=None`;
   - `source=""`;
   - `mode`, `brief`, and `focus` from the request.

   Pass them through `_filled`. Then `_check(fields, found=(manifest, brief))`: a new keyword which, when given, takes the manifest and brief in place of reading the workspace. The workspace check is skipped only then.
5. For a full run only: if `self._day.reached()`, refuse with `self._day.reason_before_start`. If the person's `of_person(by)` is reached, refuse with its `reason_before_start`.
6. `_make` gains keyword arguments `started_by`, `repository`, `ref`, and `commit`, which default to what a local run has.
7. Submit to the queue as `start` does, including `_unmake` on `QueueFull` or `ValueError`.
8. `record(RUN_STARTED, at=now, person_id=by, login=person.login, detail=f"{repository} at {commit[:7]}")`, adding `f" ({ref})"` when the ref is not empty.

- [ ] **Step 1: Write the failing tests** in `tests/test_orchestrator_protocol.py`. Use the fake GitHub through `Accounts` as `tests/test_accounts.py` does. Each test asserts the exact copy:
  - `test_a_person_starts_a_run_from_github`: the row has `repository`, `ref`, the full `commit`, `started_by`, `app_name` from the manifest, and `persona_ids` from the manifest's list; `place` is 1; no workspace exists; the audit log has one `run_started` entry with the person and the detail.
  - `test_the_web_process_may_start_a_run_from_github`: `start_from_github` is in `WEB_OPERATIONS`, and `start` is still not.
  - `test_a_refused_person_and_a_repository_they_cannot_read_are_refused` (`CANNOT_READ` for both), and `test_a_repository_without_the_app_is_refused` (`NOT_INSTALLED`).
  - `test_a_ref_refusal_reaches_the_caller`: `refs/pull/1/head` gives `PULL_REF`, and no row is made.
  - `test_github_not_answering_is_refused`: `GITHUB_DOWN`.
  - `test_a_full_run_is_refused_once_the_day_or_the_person_has_reached_a_ceiling_and_a_quick_run_is_not`.
  - `test_a_full_queue_leaves_no_row`.
  - `test_the_client_starts_a_run_from_github`: a round trip through `OrchestratorClient`.
- [ ] **Step 2: Run** `uv run pytest -q -p no:cacheprovider tests/test_orchestrator_protocol.py -k github`. Expected: the new tests fail.
- [ ] **Step 3: Implement** as above, and make the migration.
- [ ] **Step 4: Run** `uv run pytest -q -p no:cacheprovider tests/test_orchestrator_protocol.py tests/test_runs_models.py tests/test_audit.py`, `uv run mypy`, and `uv run ruff check .`. Expected: pass.
- [ ] **Step 5: Commit** "Start a run of a repository on GitHub".

### Task 5: Download the commit when the run leaves the queue

**Files:**
- Modify: `footfall/orchestrator/run.py`, `footfall/orchestrator/server.py` (and wherever `run_service` builds the `Orchestrator`), `docs/architecture.md`, `docs/manifest.md`, `docs/security.md`, `CHANGELOG.md`, `AGENTS.md`
- Test: `tests/test_orchestrator_run.py`, `tests/test_orchestrator_protocol.py`

**Interfaces:**
- Consumes: Task 1's `open_tarball`, Task 2's `extract` and `TarballError`, Task 4's row fields and `with_installation_token`.
- Produces:
  - `class FetchFailed(Exception)` with `.reason`, in `run.py`.
  - `execute(..., fetch: Callable[[str, Path], Awaitable[None]] | None = None)`.
  - `Orchestrator(..., disk_budget: int)` in bytes, which `run_service` passes from `Settings.disk_budget`.

The steps:

- In `execute`, after the row is set to `PREPARING` and before `_load`, a row with a `repository` awaits `fetch(run_id, workspace)`.
- `FetchFailed` fails the run with its reason, as other failures there are recorded, and the workspace is removed.
- A row with no `repository` never calls `fetch`.
- `Orchestrator._fetch(run_id, workspace)` reads the row's `repository` and `commit`. Through `accounts.with_installation_token` it runs `open_tarball` and `extract(stream, workspace, commit=commit, budget=disk_budget)` in a thread.
- `TarballError` gives `FetchFailed(error.reason)`. `GitHubUnavailable` and `GitHubRefused` give `NOT_SENT`, and `InstallationGone` gives `GONE`.

- [ ] **Step 1: Write the failing tests:**
  - `test_a_run_from_github_is_unpacked_before_it_prepares` (`tests/test_orchestrator_run.py`, with a fake `fetch` that writes `footfall.toml` and the brief): the runner's `prepare` sees the workspace with those files.
  - `test_a_failed_fetch_fails_the_run_with_its_reason_and_leaves_no_workspace`.
  - `test_a_local_run_never_fetches`.
  - `test_the_download_uses_a_token_minted_when_the_run_leaves_the_queue` (`tests/test_orchestrator_protocol.py`, with the fake GitHub): start a run, let the fake's first token expire by moving the clock past `expires_at`, then let the queue take the run. The tarball request carries the second token the fake issued.
  - `test_files_over_the_disk_budget_fail_the_run`: `disk_budget=1024`, and a tarball whose file has 2048 bytes; the reason is `OVER_BUDGET`, and no workspace is left.
  - `test_github_failing_mid_download_fails_the_run`: the reason is `NOT_SENT`.
- [ ] **Step 2: Run** `uv run pytest -q -p no:cacheprovider tests/test_orchestrator_run.py tests/test_orchestrator_protocol.py -k "fetch or github"`. Expected: the new tests fail.
- [ ] **Step 3: Implement** as above.
- [ ] **Step 4: Update the documents:**
  - `docs/architecture.md` gains a short section, "Runs from GitHub". It covers the operation, the ref rules, the checks before the queue, and the download when the run leaves the queue.
  - `docs/manifest.md` says that a run from GitHub gets the repository's files at the commit, with no history, submodules, or Git LFS content.
  - `docs/security.md` says that the download follows one redirect to codeload.github.com without the token, that extraction uses the `data` filter within the disk budget, and the rule for commits given by SHA.
  - The table of `FOOTFALL_` settings says that the orchestrator reads `FOOTFALL_DISK_BUDGET_MIB` as well as the runner.
  - `CHANGELOG.md` gets this line under Added: "The orchestrator starts a run of a repository on GitHub at a branch, a tag, or a commit, and downloads the commit's files when the run leaves the queue."
  - `AGENTS.md`'s line on where phase 3 stands says that the orchestrator's half of runs from GitHub is merged as well. That is a factual fix.

  Use the writing-voice skill and `voice_audit.py --register docs` on each paragraph added.
- [ ] **Step 5: Run** step 2's tests and `tests/test_cli.py`, then `uv run mypy`, `uv run ruff check .`, `uv run ruff format --check .`, and `uv run python scripts/check_licences.py`. Expected: pass.
- [ ] **Step 6: Commit** "Download a run's commit from GitHub when it leaves the queue".
