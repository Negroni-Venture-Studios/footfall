# `stdmcp`'s protocol implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `stdmcp`, Footfall's MCP handler, is a package of its own in `stdmcp/` that builds and passes its tests without Footfall. It serves tools that change things, checks more of JSON Schema, returns images, asks for a bearer token, and limits each caller.

**Architecture:** The package starts as a copy of Floodwatch's `protocol.py`, `tools.py`, and `ratelimit.py` with their tests. It becomes a uv workspace member, and the `footfall` package depends on it. A CI job builds its wheel and runs its tests in an environment that holds nothing else. The image installs it beside Footfall. Then five tasks each add one thing the spec asks for. All five change the same modules. Each test is named after the rule it checks. Nothing in Footfall calls `stdmcp` yet. The endpoint does that in pull request 6.

**Tech stack:** Python 3.12, the standard library only, `unittest` for `stdmcp`'s own tests, uv workspaces, and `uv_build`.

**Spec:** [docs/specs/2026-12-10-phase-4-agents-design.md](../specs/2026-12-10-phase-4-agents-design.md), the sections "The `stdmcp` package", "The endpoint", "Dependencies and packaging", and pull request 2 under "The pull requests".

## Global constraints

- `stdmcp` imports nothing but the Python standard library and itself. It needs Python 3.12 or later and has no dependencies.
- The source is Floodwatch's `stdmcp/` at commit `090e452512c31c8c3b3260f0bc37040fc47bdb8d`, under the MIT licence.
- It keeps the name and the interface of Floodwatch's package: `App`, `Tool`, `ToolError`, `dispatch`, and `SUPPORTED_VERSIONS`.
- It answers 2026-07-28 and the handshake revisions 2025-11-25, 2025-06-18, and 2025-03-26. It answers with plain JSON and never a stream. This pull request leaves version negotiation and the header checks as Floodwatch wrote them.
- Without a caller it answers `401` with `WWW-Authenticate: Bearer resource_metadata="<address>"`. When a token was sent and refused, the challenge adds `, error="invalid_token"`. It never reads a cookie.
- It counts requests by caller and adds an overall limit. Footfall's numbers, 120 a minute in bursts of 30 for each caller and 600 a minute overall, belong to pull request 6. The tests here use other numbers.
- `stdmcp` never logs a bearer token.
- mypy's strict mode checks `stdmcp`. Coverage counts it with the floor of 90%. Ruff checks it at a line length of 100.
- `uv.lock` stays at lockfile revision 5. Write it with `uvx uv@0.13.13 lock` and install with `uv sync --locked`. The laptop's own uv would write revision 3.
- Run everything with `uv run`. Run the focused tests locally. CI runs the full suite and builds the images.
- Documentation, the changelog, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **A `src` layout.** `stdmcp/` holds `pyproject.toml`, `README.md`, `LICENSE`, `src/stdmcp/`, and `tests/`. The member's directory and the package it builds are then two different directories. `uv_build` finds the package without settings. Wrong, the package sits one directory deeper than it must.
2. **Its tests stay `unittest`, in `stdmcp/tests/` with no `__init__.py`.** The CI job then needs nothing but `stdmcp` to run them. Footfall's pytest collects them as well, so coverage counts them. Without an `__init__.py` their modules import as `test_tools` and never clash with Footfall's `tests.test_tools`. Wrong, two of `stdmcp`'s test modules can share code only through bare imports.
3. **`answer` is the full form of `dispatch`.** The spec says that Footfall's view calls `dispatch`. That function returns the status and the answer. A `401` and a `429` also need headers, so `answer` returns a `Reply` with status, headers, and body. `dispatch` keeps Floodwatch's signature and refuses an `App` that has authorisation or limits. Footfall's view calls `answer`. Wrong, Floodwatch's move onto Footfall's `stdmcp` needs one more name.
4. **When the `App` has authorisation, every request needs a caller.** That includes `initialize`, `server/discover`, and notifications. A client then learns on its first request that it must sign in. Wrong, a client that discovers before it signs in meets the `401` one request sooner.
5. **A header with another scheme counts as no token.** It gets the plain challenge. A `Bearer` value outside RFC 6750's token syntax is refused with `invalid_token`. The host is never asked about it. The scheme's name is matched without regard to case.
6. **An exception from the host's `authorise` reaches the host.** `stdmcp` never turns it into a `401`. A `401` would send the client to sign in again when the fault is the server's. Wrong, the host's view has to catch it, as pull request 6 does.
7. **Requests without a caller are limited by address.** The host passes the client's address. A request with no token or a refused one counts against that address, with the per-caller numbers. It stays out of the overall limit. A flood of bad tokens then cannot use up what real callers share. Wrong, people adding the connector at once from Anthropic's addresses can meet a `429` on their first request.
8. **Hints default to Floodwatch's:** read-only, not destructive, idempotent, and closed-world. A tool marked read-only and destructive is refused when it is made.
9. **Schemas say only what `stdmcp` checks.** A `Tool` refuses, when it is made, any keyword that `stdmcp` does not check. `stdmcp` refuses an argument the schema does not name, whether or not the schema says `additionalProperties: false`. The handler would otherwise get it as a keyword it does not take. Wrong, a schema that Floodwatch moves across needs its unchecked keywords removed.
10. **Images are PNG, JPEG, GIF, or WebP, at most 3,750,000 bytes each by default.** That keeps one image's base64 under 5 MB, the Claude API's limit for an image. Images do not count towards `max_result_chars`, which limits the text.
11. **The licence keeps both notices.** `stdmcp/LICENSE` is MIT with two lines of copyright. Floodwatch's is "Copyright (c) 2026 Alasdair Allan". Footfall's is "Copyright (c) 2026 Negroni Venture Studios".
12. **The tests against the official SDK come with the endpoint.** The SDK's client speaks HTTP, and `stdmcp` has none. Pull request 6 adds the SDK to the development dependencies and those tests.
13. **Native execution.** Tasks 3 to 7 all change `protocol.py` and `tools.py` and build on each other's interfaces. One implementer keeps them consistent, with a fresh review of the branch at the end.

## Review focus

1. **A notification with a refused token.** A message without an `id` gets `202` before anything else in Floodwatch's code. With authorisation it must get `401`. Task 6 pins it.
2. **A flood of bad tokens.** One address sending refused tokens must not stop a real caller. Task 7 pins it.
3. **A failure inside `authorise`.** The orchestrator may be down. The answer must never be `401`, `200`, or a tool call. Task 6 pins it.
4. **A schema keyword `stdmcp` does not check,** such as `format: "uri"`, or `minimum` on a string. It must fail when the tool is made, before any arguments reach the handler. Task 4 pins it.
5. **Lengths of strings that are not ASCII.** `maxLength` counts code points, as JSON Schema does, and never bytes. Five accented letters fit a limit of five. Task 4 pins it.

---

### Task 1: The copy, as a package of its own

**Files:**
- Create: `stdmcp/pyproject.toml`, `stdmcp/README.md`, `stdmcp/LICENSE`
- Create: `stdmcp/src/stdmcp/__init__.py`, `protocol.py`, `tools.py`, `ratelimit.py`, `py.typed`
- Create: `stdmcp/tests/test_protocol.py`, `test_tools.py`, `test_ratelimit.py`, `test_independent.py`
- Modify: `pyproject.toml` (`dependencies`, `[tool.uv.workspace]`, `[tool.uv.sources]`, `[tool.mypy] files`, `[tool.coverage.run] source`, `[tool.pytest.ini_options] testpaths`, `[tool.ruff] src` and `per-file-ignores`)
- Modify: `uv.lock`, `tests/test_package.py` (`runtime_packages`), `scripts/check_licences.py` (`SELF`)

**Interfaces:**
- Produces, as Floodwatch has them: `stdmcp.App`, `stdmcp.Tool(name, title, description, input_schema, handler)`, `stdmcp.ToolError`, `stdmcp.SUPPORTED_VERSIONS`, and `stdmcp.dispatch(app: App, headers: Mapping[str, str], message: object) -> tuple[int, dict[str, object] | None]`. Also `stdmcp.ratelimit.TokenBucket` and `stdmcp.ratelimit.Limiter(per_client: tuple[float, float], overall: tuple[float, float], max_clients: int = 10_000, clock: Callable[[], float] = time.monotonic)` with `check(client: Hashable) -> float`.

- [ ] **Step 1: Copy the files.** Read each from `gh api "repos/aallan/floodwatch/contents/stdmcp/<path>?ref=090e452512c31c8c3b3260f0bc37040fc47bdb8d" --jq .content | base64 -d`. Copy `protocol.py`, `tools.py`, `ratelimit.py`, and `tests/test_protocol.py`, `test_tools.py`, and `test_ratelimit.py`. Leave `http.py`, `discovery.py`, their tests, and `tests/fixtures/` behind.

- [ ] **Step 2: Write the failing tests**
  - `stdmcp/tests/test_independent.py`, replacing Floodwatch's: `test_stdmcp_imports_only_the_standard_library_and_itself`. It parses every module under `src/stdmcp/` with `ast`. Each absolute import's first name is in `sys.stdlib_module_names` or is `stdmcp`. None is `socket`, `ssl`, `http`, `urllib`, `subprocess`, `select`, `selectors`, or `asyncio`. `stdmcp` does no input or output. `test_the_tests_import_only_the_standard_library_and_stdmcp` checks the tests the same way, without the second list.
  - `tests/test_package.py`: `test_stdmcp_is_a_workspace_member_that_footfall_depends_on`. The root `pyproject.toml` has `"stdmcp"` in `dependencies`, `members = ["stdmcp"]`, and `stdmcp = { workspace = true }`. `stdmcp/pyproject.toml` has `license = "MIT"`, `requires-python = ">=3.12"`, and `dependencies = []`.

- [ ] **Step 3: Run them**

Run: `uv run pytest stdmcp/tests/test_independent.py tests/test_package.py -q`
Expected: FAIL, with no `stdmcp/pyproject.toml` and no `src/stdmcp/`.

- [ ] **Step 4: Make the package.** `stdmcp/pyproject.toml` names `stdmcp` at version `0.1.0`, with `license-files = ["LICENSE"]` and the same `uv_build` pin as the root. `__init__.py` exports the five names under Interfaces. `LICENSE` follows ruling 11. The README is a placeholder of three lines: what `stdmcp` is, the source commit, and that Task 8 writes the rest. The root `pyproject.toml` gains the workspace and the source. mypy's `files` gains `stdmcp/src` and `stdmcp/tests`. Coverage's `source` gains `stdmcp/src`, so that it counts the package and not its tests. pytest's `testpaths` gains `stdmcp/tests`. Ruff's `src` is `[".", "stdmcp/src"]`. `stdmcp/tests/**` gets the ignores of `tests/**`. `runtime_packages` and `SELF` count `stdmcp` as Footfall's own.

- [ ] **Step 5: Write the lock again**

Run: `uvx uv@0.13.13 lock && sed -n 2p uv.lock && uv sync --locked`
Expected: `Added stdmcp v0.1.0`, then `revision = 5`, then `stdmcp` installed from the workspace.

- [ ] **Step 6: Bring the copy to Footfall's checks.** Annotate `ratelimit.py` in full and replace plain `dict` with typed mappings for mypy's strict mode. Import `Callable` and `Mapping` from `collections.abc`. Format to 100 columns. Leave the `except Exception` in `_call_tool` as Floodwatch wrote it. Ruff accepts it because the handler logs the exception, and a `noqa` there would fail as unused. Annotate the copied tests and their helpers, such as `FakeClock`, for strict mode, and sort their imports. Behaviour does not change. Otherwise the tests change only where they named Floodwatch.

- [ ] **Step 7: Run everything on the package**

Run: `uv run pytest stdmcp/tests tests/test_package.py -q && uv run mypy && uv run ruff check . && uv run ruff format --check . && uv run python scripts/check_licences.py`
Expected: all pass, with about 45 tests from the copy.

Run: `uv build --package stdmcp --out-dir <scratchpad>/dist`
Expected: `stdmcp-0.1.0-py3-none-any.whl`.

- [ ] **Step 8: Commit**: "Copy stdmcp from Floodwatch as a package of its own"

---

### Task 2: Built alone, and in the image

**Files:**
- Modify: `.github/workflows/ci.yml` (a new job, `stdmcp`)
- Modify: `images/footfall/Dockerfile` (the build stage), `.dockerignore`
- Test: `tests/test_workflows.py`, `tests/test_images.py`

**Interfaces:**
- Consumes: the package of Task 1.

- [ ] **Step 1: Write the failing tests**
  - `tests/test_workflows.py`: `test_stdmcp_is_built_and_tested_without_footfall`. The `stdmcp` job in `ci.yml` runs `uv build --package stdmcp`. It installs the wheel with `--no-index` into an environment of its own and runs `-m unittest discover` from `stdmcp/`. It never runs `uv sync`.
  - `tests/test_workflows.py`: `test_ci_sets_up_the_uv_the_footfall_image_copies_in` counts 7 setups of uv, the new job's included.
  - `tests/test_images.py`: `test_every_copy_source_is_in_the_build_context` also asserts `("footfall", "stdmcp/src") in sources`. `test_the_image_compiles_stdmcp` asserts that the build stage's `compileall` names `/app/stdmcp/src`.

- [ ] **Step 2: Run them**

Run: `uv run pytest tests/test_workflows.py tests/test_images.py -q -k "stdmcp or copy_source"`
Expected: FAIL.

- [ ] **Step 3: Add the job.** It checks out the code, reads the uv version from the Dockerfile, and sets up uv with Python 3.12. It uses the same pinned actions as the `typecheck` job. It runs `uv build --package stdmcp --out-dir "$RUNNER_TEMP/dist"`, then `uv venv "$RUNNER_TEMP/alone"`, and then `uv pip install --python "$RUNNER_TEMP/alone" --no-index --find-links "$RUNNER_TEMP/dist" stdmcp`. It runs `"$RUNNER_TEMP/alone/bin/python" -m unittest discover -s tests -v` with `working-directory: stdmcp`.

- [ ] **Step 4: Put it in the image.** The first `COPY` also copies `stdmcp/pyproject.toml`, `stdmcp/README.md`, and `stdmcp/LICENSE` to `./stdmcp/`. The first sync takes `--no-install-workspace` in place of `--no-install-project`. It cannot build `stdmcp` yet. `COPY stdmcp/src ./stdmcp/src` comes before `COPY footfall`. `compileall` compiles `/app/stdmcp/src` as well. The comment above it says so. `.dockerignore` lets in `stdmcp/`. Its first comment names it.

- [ ] **Step 5: Run the tests again**

Run: `uv run pytest tests/test_workflows.py tests/test_images.py -q`
Expected: all pass. CI's `images` job builds the image. Do not build it on the laptop.

- [ ] **Step 6: Commit**: "Test stdmcp alone in CI and install it in the image"

---

### Task 3: Tools that change things

**Files:**
- Modify: `stdmcp/src/stdmcp/tools.py`, `__init__.py`
- Test: `stdmcp/tests/test_tools.py`

**Interfaces:**
- Produces: `stdmcp.Hints(read_only: bool = True, destructive: bool = False, idempotent: bool = True, open_world: bool = False)`, frozen. `Tool` gains a last field, `hints: Hints = Hints()`. `Tool.annotations() -> dict[str, object]` returns `title`, `readOnlyHint`, `destructiveHint`, `idempotentHint`, and `openWorldHint` from it.

- [ ] **Step 1: Write the failing tests**
  - `test_tool_annotations_default_to_read_only_idempotent_and_closed_world`: a tool made without hints lists `readOnlyHint` true, `destructiveHint` false, `idempotentHint` true, and `openWorldHint` false.
  - `test_a_tool_that_changes_things_lists_its_own_hints`: `Hints(read_only=False, destructive=True, idempotent=False, open_world=True)` lists exactly those four values and the title.
  - `test_a_read_only_tool_cannot_be_destructive`: `Hints(read_only=True, destructive=True)` raises `ValueError`.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_tools.py -q -k hints`
Expected: FAIL with `ImportError` on `Hints`.

- [ ] **Step 3: Add `Hints`** and use it in `annotations()`.

- [ ] **Step 4: Run the package's tests**

Run: `uv run pytest stdmcp/tests -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Let each stdmcp tool set its own hints"

---

### Task 4: More of JSON Schema

**Files:**
- Modify: `stdmcp/src/stdmcp/tools.py` (`TYPES`, `Tool.__post_init__`, `_check_value`, `validate`)
- Test: `stdmcp/tests/test_tools.py`

**Interfaces:**
- Produces: `TYPES = ("string", "integer", "boolean", "array")`. `validate(schema: Mapping[str, object], args: object) -> dict[str, object]`, as before.
- The keywords that `stdmcp` checks. A `Tool` accepts no others:
  - every property: `type`, `description`, `title`, `default`, `enum`;
  - `string`: `pattern`, `minLength`, `maxLength`;
  - `integer`: `minimum`, `maximum`;
  - `array`: `items`, `minItems`, `maxItems`, `uniqueItems`. Every array has `items`, a `string` schema;
  - the schema itself: `type: "object"`, `properties`, `required`, `additionalProperties: false`, `description`, `title`.

- [ ] **Step 1: Write the failing tests.** The schema for the first is `{"personas": {"type": "array", "items": {"type": "string", "pattern": "^[a-z0-9-]{1,40}$"}, "minItems": 1, "maxItems": 3, "uniqueItems": true}}`.
  - `test_an_array_of_strings_is_checked_item_by_item`: `["low-vision", "keyboard-only"]` passes. `["Low Vision"]` fails with `personas[0] does not match`. `[]` fails with `at least 1 item`. Four items fail with `at most 3 items`. `["a", "a"]` fails with `must not repeat an item`. `"low-vision"` fails with `personas must be an array`. `[1]` fails with `personas[0] must be a string`.
  - `test_string_lengths_count_code_points`: with `maxLength` 5, `"ééééé"` passes, ten bytes in UTF-8. `"123456"` fails with `at most 5 characters`. With `minLength` 2, `"a"` fails with `at least 2 characters`.
  - `test_an_optional_array_may_be_left_out`: a `Tool` made with the `personas` schema, not in `required`, accepts arguments without it. It is absent from the result, or `[]` when the schema gives that `default`.
  - `test_an_argument_the_schema_does_not_name_is_refused`: with no `additionalProperties` in the schema, `{"pesonas": []}` fails with `unknown argument: pesonas`.
  - `test_a_keyword_stdmcp_does_not_check_is_refused_when_the_tool_is_made`: each of `{"type": "string", "format": "uri"}`, `{"type": "string", "minimum": 1}`, an array without `items`, an array whose `items` is an integer schema, an array of arrays, `required` naming an argument that `properties` lacks, `additionalProperties: true`, and `maxLength: -1` raises `ValueError`. The message names the tool, the argument, and the keyword.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_tools.py -q`
Expected: the five new tests fail. The copied ones pass.

- [ ] **Step 3: Check the new keywords.** `Tool.__post_init__` checks each property's keywords against the list under Interfaces and refuses the rest. `_check_value` checks arrays item by item, naming `name[index]`. String lengths use `len()`, which counts code points.

- [ ] **Step 4: Run the package's tests**

Run: `uv run pytest stdmcp/tests -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Check arrays of strings and string lengths in stdmcp"

---

### Task 5: Images

**Files:**
- Modify: `stdmcp/src/stdmcp/tools.py`, `protocol.py` (`App`, `_call_tool`), `__init__.py`
- Test: `stdmcp/tests/test_protocol.py`

**Interfaces:**
- Produces: `stdmcp.Image(data: bytes, mime_type: str)`, frozen, which refuses any type but `image/png`, `image/jpeg`, `image/gif`, and `image/webp`. `stdmcp.Result(structured: Mapping[str, object] | None = None, images: tuple[Image, ...] = ())`, frozen, which refuses one with neither. A handler returns a mapping, as before, or a `Result`. `App` gains `max_image_bytes: int = 3_750_000`.
- Content order: the JSON text of `structured`, when there is one, then each image as `{"type": "image", "data": <base64>, "mimeType": <type>}`. `structuredContent` is present only when `structured` is.

- [ ] **Step 1: Write the failing tests.** Use the 8 bytes `b"\x89PNG\r\n\x1a\n"` as the image.
  - `test_a_tool_result_can_hold_an_image`: a handler returns `Result({"screenshot": "s_7"}, (Image(png, "image/png"),))`. On the 2026-07-28 path the content is the JSON text and then `{"type": "image", "data": "iVBORw0KGgo=", "mimeType": "image/png"}`, `structuredContent` is `{"screenshot": "s_7"}`, and `isError` is false.
  - `test_an_image_reaches_a_handshake_client_too`: the same tool over 2025-03-26 gives the same content.
  - `test_a_result_with_only_an_image_has_no_structured_content`.
  - `test_an_image_of_another_type_is_a_tool_failure`: a handler that makes `Image(b"<svg/>", "image/svg+xml")` gives `isError` true with the generic failure text. The `stdmcp` log has a record naming the tool.
  - `test_an_image_over_the_limit_is_too_large`: with `max_image_bytes=7` the PNG gives `isError` true with the text about asking for less.
  - `test_images_do_not_count_towards_the_text_limit`: with `max_result_chars=40` a result of a short mapping and the PNG passes.
  - `test_an_empty_result_is_refused`: `Result()` raises `ValueError`.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_protocol.py -q -k "image or empty_result"`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Return images.** `_call_tool` accepts a `Result`, checks each image against `max_image_bytes`, and builds the content in the order above.

- [ ] **Step 4: Run the package's tests**

Run: `uv run pytest stdmcp/tests -q`
Expected: all pass.

- [ ] **Step 5: Commit**: "Let stdmcp tools return images"

---

### Task 6: Bearer authorisation

**Files:**
- Create: `stdmcp/src/stdmcp/auth.py`
- Modify: `stdmcp/src/stdmcp/protocol.py` (`App`, `Reply`, `answer`, `dispatch`, `_call_tool`), `__init__.py`
- Test: `stdmcp/tests/test_auth.py`

**Interfaces:**
- Produces: `stdmcp.BearerAuth(resource_metadata: str, authorise: Callable[[str], Hashable | None])`, frozen. `resource_metadata` must start with `https://`, `http://localhost`, or `http://127.0.0.1`, and hold no `"`, `\`, control character, or anything outside ASCII. `authorise` turns a token into a caller, or returns `None` to refuse it.
- `App` gains `auth: BearerAuth | None = None`.
- `stdmcp.Reply(status: int, body: dict[str, object] | None, headers: Mapping[str, str])`, frozen.
- `stdmcp.answer(app: App, headers: Mapping[str, str], message: object, *, address: str = "") -> Reply`. It checks the token before it reads the message.
- `dispatch` returns `answer`'s status and body. It raises `ValueError` for an `App` with `auth`.
- With `auth`, a handler is called as `handler(caller, **arguments)`. Without it, as `handler(**arguments)`, as in Floodwatch.

- [ ] **Step 1: Write the failing tests.** The metadata address is `https://f.test/.well-known/oauth-protected-resource/mcp`. `authorise` accepts only `tok-42`, returning `("person", 583231)`, and records each token it is given.
  - `test_a_request_without_a_token_gets_401_naming_the_resource_metadata` (RFC 9728, section 5.1): `Reply(401, None, {"WWW-Authenticate": 'Bearer resource_metadata="https://f.test/.well-known/oauth-protected-resource/mcp"'})`. `authorise` is not called.
  - `test_a_refused_token_gets_401_with_invalid_token` (RFC 6750, section 3.1): `Bearer tok-41` gives the challenge with `, error="invalid_token"` after the address. `authorise` was called once, with `tok-41`.
  - `test_every_message_needs_a_caller`: `initialize`, `server/discover`, `tools/list`, `ping`, and a notification without an `id` each get `401` without a token.
  - `test_a_cookie_is_never_a_credential`: `Cookie: __Host-footfall-session=abc` and no `Authorization` gives the plain `401`.
  - `test_another_scheme_counts_as_no_token`: `Basic dXNlcjpwYXNz` gives the plain `401`. `authorise` is not called.
  - `test_a_token_outside_the_bearer_syntax_is_refused_unasked`: `Bearer a b` and `Bearer tök` give `invalid_token`. `authorise` is not called.
  - `test_the_scheme_is_matched_without_case` (RFC 9110, section 11.1): `bearer tok-42` and `BEARER tok-42` are accepted.
  - `test_the_handler_gets_the_caller_first`: a tool call with `tok-42` reaches the handler as `("person", 583231)` and then its arguments as keywords.
  - `test_a_failure_in_authorise_reaches_the_host`: an `authorise` that raises `RuntimeError` makes `answer` raise it.
  - `test_dispatch_refuses_an_app_with_authorisation`.
  - `test_the_resource_metadata_address_is_checked`: `https://f.test/"x` and `ftp://f.test/m` raise `ValueError`.
  - `test_a_token_is_never_logged`: a tool that raises, called with `tok-42`, logs to `stdmcp` with no `tok-42` in any record.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_auth.py -q`
Expected: FAIL with `ImportError`.

- [ ] **Step 3: Add `BearerAuth`, `Reply`, and `answer`.** `answer` lowers the headers' names, checks the token by the rulings above, then follows Floodwatch's `dispatch`. `dispatch` calls `answer`.

- [ ] **Step 4: Run the package's tests**

Run: `uv run pytest stdmcp/tests -q`
Expected: all pass. The copied tests use `dispatch` without authorisation and pass unchanged.

- [ ] **Step 5: Commit**: "Ask for a bearer token in stdmcp"

---

### Task 7: Rate limits for each caller

**Files:**
- Modify: `stdmcp/src/stdmcp/ratelimit.py` (`Limiter.check`), `protocol.py` (`App`, `answer`), `__init__.py`
- Test: `stdmcp/tests/test_ratelimit.py`, `stdmcp/tests/test_auth.py`

**Interfaces:**
- Consumes: `answer` and `BearerAuth` from Task 6.
- Produces: `App` gains `limiter: Limiter | None = None`. `Limiter.check(client: Hashable, *, overall: bool = True) -> float`. `stdmcp.Limiter` is exported. `dispatch` also raises `ValueError` for an `App` with a limiter.
- With a caller, `answer` checks `limiter.check(caller)`. Without one it checks `limiter.check(("address", address), overall=False)` and then answers `401`. Over the limit it answers `Reply(429, {"jsonrpc": "2.0", "id": None, "error": {"code": -32000, "message": "Rate limited"}}, {"Retry-After": <whole seconds, at least 1>})`.

- [ ] **Step 1: Write the failing tests.** Each uses a clock the test moves.
  - `test_each_caller_has_a_bucket_of_its_own`: with `Limiter((60, 2), (1000, 1000))` a caller's third request gets `429` with `Retry-After: 1`. Another caller's first gets `200`.
  - `test_all_callers_share_the_overall_limit`: with `Limiter((60, 5), (60, 3))` the fourth caller's first request gets `429`.
  - `test_refused_tokens_are_counted_by_address_and_not_overall`: with `Limiter((60, 2), (60, 3))`, ten refused tokens from `192.0.2.1` get two `401`s and then `429`s. A caller with `tok-42` then gets `200`.
  - `test_a_caller_and_an_address_never_share_a_bucket`: a caller whose value is `"192.0.2.1"` and anonymous requests from that address are counted apart.
  - `test_retry_after_is_whole_seconds_and_at_least_one`: a wait of 0.2 seconds gives `"1"`, and one of 2.5 gives `"3"`.
  - `test_the_limit_comes_before_the_message_is_read`: a limited caller's malformed message gets `429` and not `400`.
  - `test_dispatch_refuses_an_app_with_a_limiter`.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_ratelimit.py stdmcp/tests/test_auth.py -q`
Expected: the new tests fail.

- [ ] **Step 3: Count by caller.** `Limiter.check` skips the shared bucket when `overall` is false. `answer` checks the limit after the token and before the message.

- [ ] **Step 4: Run the package's tests**

Run: `uv run pytest stdmcp/tests -q && uv run mypy`
Expected: all pass.

- [ ] **Step 5: Commit**: "Limit each stdmcp caller, and everyone together"

---

### Task 8: The README, AGENTS.md, and the changelog

**Files:**
- Modify: `stdmcp/README.md`, `AGENTS.md` (the layout table and the ninth rule), `CHANGELOG.md` (`[Unreleased]`, Added)
- Modify: `docs/specs/2026-12-10-phase-4-agents-design.md` (the sentence on `dispatch` in "The `stdmcp` package")

- [ ] **Step 1: Write the README.** It says what `stdmcp` is and why it exists. It then lists what it does: the revisions it answers, tools and their hints, the schema keywords it checks, images, bearer authorisation, and limits by caller. It says what it leaves out: HTTP, streams, sessions, sampling, and prompts. Questions mid-call, Tasks, and skills come in pull request 3. A short example shows an `App` with one `Tool` and a host's call to `answer`. It says how to run its tests alone, with the CI job's commands. It says that it began as a copy of [Floodwatch's `stdmcp`](https://github.com/aallan/floodwatch/tree/090e452512c31c8c3b3260f0bc37040fc47bdb8d/stdmcp) at that commit.
- [ ] **Step 2: Correct AGENTS.md.** The layout table gains a row for `stdmcp/`: Footfall's MCP handler, a package of its own that uses only the standard library. The ninth rule adds "and its own `stdmcp`" after the six runtime dependencies.
- [ ] **Step 3: Correct the spec.** Its sentence "Footfall's Django view calls that function." becomes "Footfall's Django view calls `answer`, the form of `dispatch` that returns headers as well."
- [ ] **Step 4: Add the changelog line** under `[Unreleased]`, Added: "`stdmcp`, the MCP handler for Footfall's endpoint, is a package of its own in `stdmcp/` that uses only the standard library."
- [ ] **Step 5: Check them.** Run `voice_audit.py --register docs` on the README and the changed lines, and `uv run pytest tests/test_doc_links.py -q`.
- [ ] **Step 6: Run the quick pass.** `uv run ruff check . && uv run ruff format --check . && uv run mypy && SKIP=pytest uv run pre-commit run --all-files`.
- [ ] **Step 7: Commit**: "Say what stdmcp does and where it came from"

After the last task a fresh reviewer on the most capable model reads the whole branch, with this plan's review focus. The pull request lists the rulings above. It also asks for the new `stdmcp` check to join the branch's required checks. Only I can change those.
