# `stdmcp`'s extensions implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `stdmcp` asks the person questions in the middle of a tool call, answers a tool call with a task that the host keeps, and serves a directory of skills. All three follow revision 2026-07-28.

**Architecture:** Three new modules each hold one extension. `asking.py` holds the questions, the answers, and the sealed state. `tasks.py` holds a task's state, the host's store, and the answers to the task methods. `skills.py` loads a directory of skills and answers for it. `protocol.py` sends the new methods to them under 2026-07-28 only. A tool says whether it asks or answers with a task. Its handler then takes a `Call` after the caller. The `Call` says what the client can do and holds the answers. Nothing in Footfall uses these yet. The endpoint does that in pull request 6.

**Tech stack:** Python 3.12, the standard library only (`hmac`, `hashlib`, `base64`, `json`, `pathlib`), and `unittest` for `stdmcp`'s own tests.

**Spec:** [docs/specs/2026-12-10-phase-4-agents-design.md](../specs/2026-12-10-phase-4-agents-design.md), the sections "Constraints", "The `stdmcp` package", "Confirming a costly run", "Tasks", and "Skills and the plugin", and pull request 3 under "The pull requests".

## Global constraints

- `stdmcp` imports nothing but the Python standard library and itself. `stdmcp/tests/test_independent.py` already checks that.
- The wire names are those of the 2026-07-28 schema and its extensions, spelled exactly:
  - results: `resultType` with the values `complete`, `input_required`, and `task`;
  - questions: `inputRequests`, `inputResponses`, `requestState`, `elicitation/create`, `mode: "form"`, and `requestedSchema`;
  - capabilities: `_meta["io.modelcontextprotocol/clientCapabilities"]` with `elicitation` and `extensions`;
  - extensions: `io.modelcontextprotocol/tasks` and `io.modelcontextprotocol/skills`;
  - tasks: `taskId`, `status`, `statusMessage`, `createdAt`, `lastUpdatedAt`, `ttlMs`, and `pollIntervalMs`;
  - skills: `uri`, `frontmatter`, `resources`, `digest`, and `size`.
- A digest is `sha256:` followed by 64 lowercase hexadecimal characters.
- At most nine rounds of questions in a tool call and four questions in a round, as Claude's documentation asks.
- The state is sealed with HMAC-SHA256 under a key the host supplies. It holds the tool, its arguments, the caller, and an expiry.
- Errors:
  - `-32602` for bad state, an unknown task, an unknown skill, and an unknown resource, with HTTP status 200 as `tools/call`'s other invalid params have now;
  - `-32021` with HTTP status 400 for a task method from a client that did not declare Tasks;
  - `-32601` for a method the `App` does not serve, with HTTP status 404 under 2026-07-28 and 200 under the handshake revisions, as now.
  The only code from `-32000` to `-32019` that `stdmcp` sends is its rate limit's `-32000`.
- The status of a task is one of `working`, `input_required`, `completed`, `failed`, and `cancelled`.
- `stdmcp` never logs a bearer token or a `requestState`.
- mypy's strict mode, the coverage floor of 90%, and Ruff at a line length of 100 all apply to `stdmcp`.
- The dependencies stay as they are. `uv.lock` does not change.
- Run everything with `uv run`. Run the focused tests locally. CI runs the full suite.
- Documentation, the changelog, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`. On the laptop that is `V="/Users/aa/Library/Application Support/Claude/local-agent-mode-sessions/d0dfd490-3dba-4c54-b00a-b01802103e40/dafeee61-cf56-45c5-996b-e343dd24d30c/rpm/plugin_01VDnNEwZhrcKWYBYxNdJqzh/skills/writing-voice/scripts/voice_audit.py"`.
- `stdmcp`'s test modules do not import each other, as pull request 2's ruling 2 says. Each new test module has its own helper that builds a 2026-07-28 request, as `modern()` in `test_protocol.py` does, with a `capabilities` argument for `io.modelcontextprotocol/clientCapabilities`. Each defines the `QUESTION` it uses.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **A tool opts in.** `Tool` gains `asks: bool = False` and `tasks: bool = False`. The handler of a tool with either takes a `Call` as its first argument after the caller, or as its first argument without authorisation. Other handlers are called as they are now. Wrong, a handler that only wants to know what the client can do must set a flag.
2. **A handler asks by returning `Questions` and starts a task by returning `Started`.** `stdmcp` does the rest. A handler that returns `Questions` when `call.can_ask` is false, or `Started` when `call.can_task` is false, has a fault. `stdmcp` logs it and answers with its message for a crash.
3. **The state is signed and not encrypted.** The client can read it. It holds the tool's name, the SHA-256 of the arguments as canonical JSON, the SHA-256 of the caller's `repr`, the expiry, the round, that round's questions, and what the handler asked to keep. The digests stand for the arguments and the caller that the spec says the state holds. A handler must keep nothing secret in it. Wrong, a host that keeps a secret there shows it to the client.
4. **The caller is compared by the digest of its `repr`.** Every process behind one endpoint must agree on it. A frozen dataclass of strings and integers has the same `repr` in every process. A caller whose `repr` differs between processes, such as an object with the default `repr`, has its answers refused. It is never taken for another caller. Wrong, a host with such callers cannot ask questions until it changes them.
5. **A state lasts 10 minutes,** `App.question_seconds = 600`. A person in claude.ai has about 90 seconds. Claude Code in a terminal waits longer. Wrong, a person who answers after ten minutes gets an error and the agent calls again.
6. **A bad state is the JSON-RPC error `-32602`.** That covers a broken seal, an expired state, another caller, another tool or other arguments, a state sent to a tool that never asks, and answers without a state. The specification names no code. An expired state is refused because taking it as a fresh call would make Footfall start a second run.
7. **`stdmcp` checks the answers against the questions.** An accepted answer whose content fails its question's schema is dropped. So is an answer to a key that was not asked, and one with an unknown action. The handler sees only valid answers and asks again for what is missing, as the specification asks. Rounds count. A handler that asks a tenth time gets the tool error "No answers came back after nine rounds of questions." in place of a tenth round.
8. **A question's schema is a flat object.** Its properties are `boolean`, `string` with `minLength`, `maxLength`, and `enum`, or `integer` with `minimum` and `maximum`. Each may have `title`, `description`, and `default`. A question is refused when it is made, as a tool's schema is. `stdmcp`'s `validate` then checks the answers. Wrong, a host that wants a date or a multiple choice adds it here first.
9. **The handler starts the task and the store reads it back.** The spec's task store creates, reads, answers, and cancels tasks. Creating one is the handler's own work, such as starting a run. `Started(task_id)` names it. `stdmcp` reads it from the store before it answers. `tasks/get` then finds it before the client learns of it. A store that cannot find what the handler started has a fault. The answer is then the message for a crash. The spec's words stand, because the handler works through the host's store.
10. **A failed run is `completed`, with an error result.** The Tasks extension says that `failed` must not be used for errors that are not JSON-RPC errors. A tool's own failure goes in a completed task's result with `isError: true`. The spec's table maps a failed run to `failed`. `TaskState` can say either. Task 6 changes the spec's table so that pull request 6 maps a failed run to `completed` with the reason as an error result. Wrong, a client that expects `failed` for a failed run shows it as a finished call that went wrong.
11. **The extensions answer 2026-07-28 only.** Questions mid-call, Tasks, and skills are defined against 2026-07-28. Under the handshake revisions `call.can_ask` and `call.can_task` are false. The new methods are not found there. Wrong, an older client sees only the tools.
12. **Skills load once, into memory.** `Skills.load(directory)` reads every file when the host starts. It computes each size and digest from those bytes and serves the same bytes. A change on disk needs a restart. The image's files never change. Loading refuses:
    - a skill with no `SKILL.md`;
    - a frontmatter `name` that differs from the skill's directory;
    - a symbolic link;
    - a path with a part outside `[A-Za-z0-9._-]`;
    - more than 512 files or more than 16 MiB in one skill, the extension's limits.
    It leaves out files with a part of their path that starts with a dot. Wrong, a skill with a space in a file's name must be renamed.
13. **The frontmatter is read by a small parser.** `stdmcp` has no YAML. It reads lines of `key: value` between two `---` lines. A value may be in double or single quotes. Anything else is refused when the skills load. The name has 1 to 64 lowercase letters, digits, and hyphens. The description has 1 to 1,024 characters. Wrong, a skill copied from elsewhere with a folded description must be rewritten.
14. **`resources/list` lists the skills' files.** The resources specification requires an answer from a server that declares resources. The skills extension makes each file a resource. Listing them lets a client that knows resources and not skills find them.
15. **Text or blob by a fixed table of types.** `.md` is `text/markdown`, `.txt` is `text/plain`, `.json` is `application/json`, `.py` is `text/x-python`, `.toml` is `application/toml`, `.png` is `image/png`, and `.svg` is `image/svg+xml`. Any other file is `text/plain` when it is UTF-8 and `application/octet-stream` when it is not. A `.png` always goes as a base64 `blob`. Any other file goes as `text` when it is UTF-8 and as a `blob` when it is not. The table is fixed because `mimetypes` reads files that differ between the laptop and the image.
16. **Skills answer with the cache hint `stdmcp` already uses:** `ttlMs` of an hour and `cacheScope: "public"`. Task results never carry it. A task's `ttlMs` is the task's own lifetime.
17. **No paging.** `skills/list` and `resources/list` answer in one page. A `cursor` that `stdmcp` never issued is refused with `-32602`.
18. **The tests against the official SDK come with the endpoint,** as in pull request 2. The SDK's client speaks HTTP and `stdmcp` has none. The SDK has no Tasks. Its support for skills is not released. Pull request 6 tests questions mid-call through it.
19. **Native execution.** Tasks 2 to 5 all change `protocol.py` and build on Task 1's types. One implementer keeps them consistent, with a fresh review of the branch at the end.

## Review focus

1. **A state copied to another call.** The same state with another tool, other arguments, or another caller must never reach the handler. Task 3 pins each.
2. **A client that never answers.** Missing answers make the handler ask again. The tenth round must end the call with a tool error and never loop. Task 3 pins it.
3. **A task that belongs to someone else.** A store that hides another caller's task makes `tasks/get`, `tasks/update`, and `tasks/cancel` answer as they do for an unknown task, with the same message. A caller then cannot learn which ids exist. Task 4 pins it.
4. **A skill file that is not UTF-8,** such as an image. It goes as a base64 blob. Its digest covers the raw bytes. Task 5 pins it.
5. **An address that climbs out of a skill,** such as `skill://testing/../../etc/passwd`, or one with percent-encoding. `stdmcp` finds a file by an exact match against the addresses it loaded and never joins a path. Task 5 pins it.

---

### Task 1: Questions, answers, and the seal

**Files:**
- Create: `stdmcp/src/stdmcp/asking.py`
- Modify: `stdmcp/src/stdmcp/__init__.py`
- Test: `stdmcp/tests/test_asking.py`

**Interfaces:**
- Produces, in `stdmcp.asking`:
  - `Question(key: str, message: str, schema: Schema)`, frozen. The key is 1 to 64 of `[A-Za-z0-9_-]`. `request() -> dict[str, object]` returns `{"method": "elicitation/create", "params": {"mode": "form", "message": ..., "requestedSchema": ...}}`.
  - `Questions(questions: tuple[Question, ...], keep: Mapping[str, object] = <empty>)`, frozen, with 1 to 4 questions of distinct keys. `keep` must survive `json.dumps`.
  - `Answer(action: Literal["accept", "decline", "cancel"], content: Mapping[str, str | int | bool] = <empty>)`, frozen.
  - `Call(can_ask: bool, can_task: bool, round: int = 0, answers: Mapping[str, Answer] = <empty>, kept: Mapping[str, object] = <empty>)`, frozen. Use `types.MappingProxyType({})` for the empty defaults.
  - `answers_from(wire: object, questions: Sequence[Question]) -> dict[str, Answer]`. It returns the valid answers in an `inputResponses` object, keyed by question, and drops the rest.
  - `issue(key: bytes, *, tool: str, arguments: Mapping[str, object], caller: Hashable, expires: int, round: int, questions: Questions) -> str`.
  - `reopen(key: bytes, state: object, *, tool: str, arguments: Mapping[str, object], caller: Hashable, now: float) -> Reopened`, which raises `StateRefused(reason)`.
  - `Reopened(round: int, questions: tuple[Question, ...], kept: Mapping[str, object])`, frozen.
  - `class StateRefused(Exception)`. Its `str` is one of the four reasons in Step 3.
- `stdmcp` exports `Answer`, `Call`, `Question`, and `Questions`.

- [ ] **Step 1: Write the failing tests** in `stdmcp/tests/test_asking.py`, with `QUESTION = Question("approve", "Start the run?", {"type": "object", "properties": {"approve": {"type": "boolean", "title": "Start the run"}}, "required": ["approve"]})`:
  - `test_a_question_asks_with_a_form` asserts `QUESTION.request() == {"method": "elicitation/create", "params": {"mode": "form", "message": "Start the run?", "requestedSchema": QUESTION.schema}}`.
  - `test_a_question_schema_is_flat_and_checked_when_made`: a `ValueError` for a property of type `array`, a nested `object`, a string's `pattern` or `format`, `additionalProperties`, a schema with no `properties`, and a key of `"run id"` or of 65 characters.
  - `test_a_round_holds_one_to_four_questions_with_distinct_keys`: 0 and 5 questions refused, two keys of `approve` refused, and `keep={"run": object()}` refused.
  - `test_answers_keep_only_valid_answers_to_the_questions_asked`. `answers_from(wire, [QUESTION])` with `{"approve": {"action": "accept", "content": {"approve": True}}, "other": {"action": "accept"}}` gives `{"approve": Answer("accept", {"approve": True})}`. Each of these gives `{}`: content `{"approve": "yes"}`, an action of `"maybe"`, an answer that is a list, and a `wire` of `None`. `{"approve": {"action": "decline", "content": {"approve": True}}}` gives `{"approve": Answer("decline")}`.
  - `test_a_state_opens_with_the_key_that_sealed_it`: `issue` then `reopen` with `now` one second before `expires` returns the round, the questions, and `keep`.
  - `test_arguments_compare_as_canonical_json`: a state issued for `{"a": 1, "b": "é"}` opens for `{"b": "é", "a": 1}`.
  - `test_a_state_with_any_byte_changed_is_refused`: one character changed in the payload, one in the signature, and a second key of 32 bytes each raise `StateRefused("requestState is not one this server issued")`.
  - `test_text_that_is_no_state_is_refused` gives the same reason for `None`, `3`, `""`, `"abc"`, `"a.b.c"`, 16,385 characters, and a correct signature over a payload that is not JSON.
  - `test_a_state_is_refused_after_it_expires`: `now = expires` gives `StateRefused("requestState has expired; call the tool again")`.
  - `test_a_state_is_refused_for_another_caller` gives `"requestState belongs to another caller"`. `test_a_state_is_refused_for_another_tool_or_other_arguments` gives `"requestState belongs to another tool call"`.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_asking.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'stdmcp.asking'`.

- [ ] **Step 3: Write `asking.py`.**
  - `_check_form(key: str, schema: object) -> None` checks a question's schema. It refuses any top-level keyword but `type`, `properties`, and `required`, a `type` other than `object`, and an empty or missing `properties`. It refuses a property whose `type` is not `boolean`, `string`, or `integer`, and one with `pattern`. It then calls `tools._check_property(f"question {key}", name, sub)` on each property, which refuses `format` and every other keyword `stdmcp` does not check. It also checks that each name in `required` is a property.
  - `answers_from` reuses `tools.validate` on each accepted answer's content.
  - The state is `<payload>.<signature>`. Each part is base64url without padding. The payload is the JSON of `{"v": 1, "tool", "arguments", "caller", "expires", "round", "questions", "kept"}`. Its `arguments` and `caller` are hexadecimal SHA-256 digests. The arguments are dumped with `sort_keys=True`, `separators=(",", ":")`, and `ensure_ascii=False`. The signature is HMAC-SHA256 of the payload's base64 text. `reopen` first refuses a state over 16,384 characters. It then compares the signature with `hmac.compare_digest` before it decodes anything.
  - The four reasons, in the order `reopen` checks them:
    - `requestState is not one this server issued`
    - `requestState has expired; call the tool again`
    - `requestState belongs to another caller`
    - `requestState belongs to another tool call`

- [ ] **Step 4: Run them again**

Run: `uv run pytest stdmcp/tests/test_asking.py -q && uv run mypy`
Expected: all pass.

- [ ] **Step 5: Commit**: "Seal the questions a tool asks in the state of the call"

---

### Task 2: The call, and what the client can do

**Files:**
- Modify: `stdmcp/src/stdmcp/tools.py` (`Tool.asks`, `Tool.tasks`), `stdmcp/src/stdmcp/protocol.py` (`_capabilities`, `_call_tool`)
- Test: `stdmcp/tests/test_call.py`

**Interfaces:**
- Consumes: `Call` from Task 1.
- Produces:
  - `Tool` gains two last fields, `asks: bool = False` and `tasks: bool = False`. The type of `Tool.handler` widens to return `Questions` as well, imported under `TYPE_CHECKING` so that the modules do not import each other. Task 4 adds `Started` the same way.
  - `protocol._capabilities(meta: object) -> tuple[bool, bool]` takes the request's `_meta` object. It returns whether the client can answer forms and whether it declared Tasks.
  - `_call_tool(app, params, caller, *, can_ask: bool = False, can_task: bool = False)`. `_modern` passes what `_capabilities` reads. `_legacy` passes neither.

- [ ] **Step 1: Write the failing tests** in `stdmcp/tests/test_call.py`. A tool with `asks=True` records the `Call` it gets.
  - `test_a_client_answers_forms_when_its_capabilities_say_elicitation`: `{"elicitation": {}}` and `{"elicitation": {"form": {}, "url": {}}}` give `can_ask` true. `{"elicitation": {"url": {}}}`, no capabilities, and `{"elicitation": "yes"}` give false.
  - `test_a_client_declares_tasks_among_its_extensions`: `{"extensions": {"io.modelcontextprotocol/tasks": {}}}` gives `can_task` true. `{"extensions": {"io.modelcontextprotocol/tasks": true}}` and `{"extensions": []}` give false.
  - `test_a_handshake_request_can_neither_ask_nor_task`: a 2025-11-25 call with the same capabilities in its `_meta` gives both false.
  - `test_the_call_comes_after_the_caller`: with `BearerAuth` the handler is called as `handler(caller, call, **arguments)`.
  - `test_a_tool_that_neither_asks_nor_tasks_gets_no_call`: its handler takes only its arguments, as now.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_call.py -q`
Expected: FAIL, because `Tool` takes no `asks`.

- [ ] **Step 3: Add the fields and pass the call.** The capabilities are read from `params["_meta"]["io.modelcontextprotocol/clientCapabilities"]`. Anything that is not an object there counts as nothing declared.

- [ ] **Step 4: Run every `stdmcp` test**

Run: `uv run pytest stdmcp/tests -q && uv run mypy`
Expected: all pass.

- [ ] **Step 5: Commit**: "Tell a tool's handler what the client can do"

---

### Task 3: Questions in the middle of a tool call

**Files:**
- Modify: `stdmcp/src/stdmcp/protocol.py` (`App`, `_call_tool`)
- Test: `stdmcp/tests/test_asking.py`

**Interfaces:**
- Consumes: Task 1's `issue`, `reopen`, `answers_from`, and `Questions`. Task 2's `_call_tool`.
- Produces: `App` gains `seal_key: bytes | None = None`, `question_seconds: int = 600`, and `clock: Callable[[], float] = time.time`, and a `__post_init__`. An `App` with a tool that asks and no `seal_key`, or a key under 32 bytes, raises `ValueError("a tool that asks needs a seal_key of at least 32 bytes")`.

- [ ] **Step 1: Write the failing tests** in `stdmcp/tests/test_asking.py`. Each sends 2026-07-28 requests whose capabilities include forms, to a tool `start` whose handler returns `Questions((QUESTION,), keep={"run": "r-7"})` until `call.answers` holds `approve`. It then returns `{"approved": call.answers["approve"].content["approve"], "run": call.kept["run"]}`.
  - `test_an_app_with_a_tool_that_asks_needs_a_seal_key`: no key, and a key of 31 bytes, raise the `ValueError` above.
  - `test_a_tool_that_asks_answers_input_required`: status 200. The result is `resultType: "input_required"` with `inputRequests == {"approve": QUESTION.request()}`, a string `requestState`, and the server's `_meta`. It has no `isError` and no `content`.
  - `test_the_answers_reach_the_handler_with_what_it_kept`: the same call again with `inputResponses` and the state gives `structuredContent == {"approved": True, "run": "r-7"}`. The handler saw `round == 1`.
  - `test_a_state_must_belong_to_the_call`: changed arguments, another tool that asks, another caller under `BearerAuth`, and a clock moved on 600 seconds. Each answers `-32602` with status 200 and `Invalid params: ` before the reason from Task 1. The handler is never called again.
  - `test_a_state_sent_to_a_tool_that_never_asks_is_refused` answers `-32602` with `Invalid params: requestState belongs to another tool call`. `test_answers_without_a_state_are_refused` answers `-32602` with `Invalid params: inputResponses need the requestState they answer`.
  - `test_a_missing_answer_makes_the_handler_ask_again`: `inputResponses` of `{}` gives a new `input_required`, and the handler saw `round == 1` and no answers.
  - `test_the_tenth_round_ends_the_call`: a handler that always asks gives `input_required` nine times. The tenth answer is `isError: true` with the text `No answers came back after nine rounds of questions.`
  - `test_questions_to_a_client_that_cannot_answer_are_a_fault`: without forms in the capabilities a handler that returns `Questions` gives `isError: true` with the message for a crash, and one log record.
  - `test_a_state_is_never_logged`: under `BearerAuth`, a handler that asks and then raises on its second round makes one crash record. The captured log holds neither the state nor the bearer token.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_asking.py -q`
Expected: the new tests FAIL. `App` takes no `seal_key`.

- [ ] **Step 3: Answer with questions and take the answers back.**
  - In `_call_tool`, after the arguments are validated, a `requestState` is reopened for the tool, the validated arguments, and the caller. A refusal is `_Reject(200, INVALID_PARAMS, f"Invalid params: {reason}")`.
  - The answers come from `answers_from(params.get("inputResponses"), reopened.questions)`.
  - When the handler returns `Questions`, the round is one more than the state's, or 1 on a first call. A round of 10 gives the tool error.
  - The state expires at `int(app.clock()) + app.question_seconds`.
  - `_modern` already lets a result's own `resultType` win over `complete`.

- [ ] **Step 4: Run every `stdmcp` test**

Run: `uv run pytest stdmcp/tests -q && uv run mypy && uv run ruff check stdmcp`
Expected: all pass.

- [ ] **Step 5: Commit**: "Ask the person questions in the middle of a tool call"

---

### Task 4: Tasks

**Files:**
- Create: `stdmcp/src/stdmcp/tasks.py`
- Modify: `stdmcp/src/stdmcp/protocol.py` (`App`, `_modern`, `_check_modern_headers`, `_call_tool`), `__init__.py`
- Test: `stdmcp/tests/test_tasks.py`

**Interfaces:**
- Consumes: `Question`, `Answer`, and `answers_from` from Task 1. `Result` from `tools.py`.
- Produces: `Tool.handler`'s type widens to return `Started` as well, imported under `TYPE_CHECKING`. The code that writes a tool's result moves out of `_call_tool` into `_result_of(app: App, name: str, result: Result) -> dict[str, object]`, which a completed task's `result` also uses.
- Produces, in `stdmcp.tasks`:
  - `Started(task_id: str)`, frozen.
  - `TaskState(task_id: str, status: Status, created_at: datetime, updated_at: datetime, message: str | None = None, questions: tuple[Question, ...] = (), result: Result | None = None, error: str | None = None, ttl_ms: int | None = None, poll_ms: int | None = None)`, frozen.
    - `Status = Literal["working", "input_required", "completed", "failed", "cancelled"]`.
    - `__post_init__` refuses a naive datetime.
    - `input_required` needs 1 to 4 questions.
    - `completed` needs a `result` or an `error` but not both.
    - `failed` needs an `error`.
    - Any other status has none of `questions`, `result`, and `error`.
  - `class TaskStore(Protocol)` with three methods. Each returns `None` or `False` for a task the caller has not got:
    - `get(caller: Hashable, task_id: str) -> TaskState | None`
    - `answer(caller: Hashable, task_id: str, answers: Mapping[str, Answer]) -> bool`
    - `cancel(caller: Hashable, task_id: str) -> bool`
  - `App` gains `tasks: TaskStore | None = None`. An `App` with a tool that answers with tasks and no store raises `ValueError("a tool that answers with tasks needs a task store")`.
- `stdmcp` exports `Started`, `TaskState`, and `TaskStore`.

- [ ] **Step 1: Write the failing tests** in `stdmcp/tests/test_tasks.py`, with an in-memory store. `CREATED = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)`. `UPDATED` is a minute later. Each request declares Tasks unless the test says otherwise.
  - `test_discover_declares_the_tasks_extension`: `capabilities["extensions"] == {"io.modelcontextprotocol/tasks": {}}` with a store, and no `extensions` key without one.
  - `test_a_tool_call_answers_with_the_task_its_handler_started`. The result is exactly `{"resultType": "task", "taskId": "r-7", "status": "working", "statusMessage": "Queued", "createdAt": "2026-12-10T09:30:00Z", "lastUpdatedAt": "2026-12-10T09:31:00Z", "ttlMs": 1209600000, "pollIntervalMs": 15000, "_meta": {"io.modelcontextprotocol/serverInfo": APP.server_info()}}`.
  - `test_a_task_must_be_stored_before_the_client_hears_of_it`: `Started("r-404")`, which the store lacks, gives `isError: true` with the message for a crash.
  - `test_a_handler_may_answer_at_once_when_tasks_are_on`: a `Result` gives a `complete` result.
  - `test_starting_a_task_for_a_client_without_tasks_is_a_fault`: `Started` when `call.can_task` is false gives the message for a crash.
  - `test_tasks_get_reports_each_status`. Each has `resultType: "complete"`.
    - `working` and `cancelled` add nothing.
    - `input_required` adds `inputRequests` with `QUESTION.request()`.
    - `completed` with a `Result` adds `result` with `content`, `structuredContent`, and `isError: false`.
    - `completed` with an error adds `result: {"content": [{"type": "text", "text": "The run failed: the app never started."}], "isError": true}`.
    - `failed` adds `error: {"code": -32603, "message": "..."}`.
  - `tasks/get` and `tasks/cancel` take `params.taskId`. `tasks/update` takes `params.taskId` and `params.inputResponses`. It calls the store's `get` first, and its `answer` only when valid answers remain.
  - `test_another_callers_task_is_not_found`. A store whose `get` answers `None` and whose `cancel` answers `False` makes `tasks/get`, `tasks/update`, and `tasks/cancel` each answer `-32602` with status 200 and `Invalid params: no such task`. A store whose `get` finds a task in `input_required` but whose `answer` gives `False` makes `tasks/update` answer the same.
  - `test_tasks_update_gives_the_store_only_valid_answers`. For a task in `input_required`, `{"approve": accept true, "stray": accept}` reaches `answer` as `{"approve": Answer("accept", {"approve": True})}`. The result is `{"resultType": "complete"}` and the server's `_meta`. For a task in `working`, the store's `answer` is never called and the result is the same.
  - `test_tasks_cancel_asks_the_store`: the store's `cancel` is called once with the caller and the id.
  - `test_task_methods_need_the_tasks_extension`: without the declaration, status 400 with code `-32021`, `Missing required client capability`, and `data == {"requiredCapabilities": {"extensions": {"io.modelcontextprotocol/tasks": {}}}}`.
  - `test_mcp_name_must_be_the_task_id`: an `Mcp-Name` of another id gives status 400 with `-32020`.
  - `test_task_methods_answer_2026_07_28_only`: under 2025-11-25, `tasks/get` answers `-32601` with status 200. Under 2026-07-28 an `App` without a store answers `-32601` with status 404.
  - `test_a_task_state_is_checked_when_made` covers each refusal under Interfaces.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_tasks.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'stdmcp.tasks'`.

- [ ] **Step 3: Write `tasks.py` and route the methods.**
  - Times are written as `%Y-%m-%dT%H:%M:%SZ` in UTC.
  - `ttlMs` is always present and is `null` when `ttl_ms` is `None`. `statusMessage` and `pollIntervalMs` appear only when set.
  - A completed task's `result` comes from `_result_of`.
  - `_check_modern_headers` compares `Mcp-Name` with `params.taskId` for `tasks/get`, `tasks/update`, and `tasks/cancel`.

- [ ] **Step 4: Run every `stdmcp` test**

Run: `uv run pytest stdmcp/tests -q && uv run mypy && uv run ruff check stdmcp`
Expected: all pass.

- [ ] **Step 5: Commit**: "Answer a tool call with a task that the host keeps"

---

### Task 5: Skills and resources

**Files:**
- Create: `stdmcp/src/stdmcp/skills.py`
- Modify: `stdmcp/src/stdmcp/protocol.py` (`App`, `_modern`, `_check_modern_headers`), `__init__.py`
- Test: `stdmcp/tests/test_skills.py`

**Interfaces:**
- Produces, in `stdmcp.skills`:
  - `SkillFile(uri: str, data: bytes, mime_type: str)`, frozen. It has `digest` (`"sha256:" + hexdigest`), and `contents() -> dict[str, object]`, which gives `uri`, `mimeType`, and `text` or `blob`.
  - `Skill(name: str, frontmatter: Mapping[str, str], files: tuple[SkillFile, ...])`, frozen. `SKILL.md` comes first and the rest follow by path. `entry() -> dict[str, object]` gives `uri`, `frontmatter`, and `resources` with each file's `uri`, `digest`, and `size`.
  - `Skills(skills: tuple[Skill, ...])`, frozen, sorted by name. It has:
    - `Skills.load(directory: Path) -> Skills`, which raises `ValueError` naming the file at fault;
    - `skill(uri: str) -> Skill | None`, for the address of a `SKILL.md`;
    - `file(uri: str) -> SkillFile | None`.
  - `App` gains `skills: Skills | None = None`.
- `stdmcp` exports `Skills`.

- [ ] **Step 1: Write the failing tests** in `stdmcp/tests/test_skills.py`. Each builds its skills in a `tempfile.TemporaryDirectory()`. The skill `testing` has `SKILL.md`, `references/checklist.md`, and `images/wall.png` of eight bytes that are not UTF-8.
  - `test_skills_list_gives_each_skill_its_frontmatter_and_files`. The result has `resultType: "complete"`, `ttlMs: 3600000`, and `cacheScope: "public"`. `skills` holds one entry with `uri: "skill://testing/SKILL.md"` and the frontmatter. Its `resources` list `SKILL.md` first. Each digest is `"sha256:" + hashlib.sha256(data).hexdigest()` and each size is `len(data)`.
  - `test_skills_get_takes_the_address_of_a_skill_md`: `params.uri` of `skill://testing/SKILL.md` gives `resultType: "complete"`, `skill` with the same entry as `skills/list` gives, `ttlMs: 3600000`, `cacheScope: "public"`, and the server's `_meta`. The address of `references/checklist.md` gives `-32602` with `Invalid params: no such skill`.
  - `test_resources_read_serves_the_bytes_it_digested`. `SKILL.md` comes as `text` with `mimeType: "text/markdown"`. `images/wall.png` comes as `blob`, the base64 of its bytes, with `mimeType: "image/png"`.
  - `test_resources_list_lists_every_file`: each entry has `uri`, `name` as `testing/<path>`, `mimeType`, and `size`.
  - `test_a_skill_address_is_matched_exactly`. Each of these gives `-32602` with `Invalid params: no such resource`:
    - `skill://testing/../testing/SKILL.md`
    - `skill://testing/SKILL.md/`
    - `skill://Testing/SKILL.md`
    - `skill://testing/%53KILL.md`
    - `file:///etc/passwd`
  - `test_the_frontmatter_must_be_plain_lines` refuses:
    - a folded description (`description: >`);
    - no closing `---`;
    - a key given twice;
    - no `name` or no `description`;
    - a `name` of `Testing`;
    - a `name` that differs from the directory;
    - a description of 1,025 characters.
    It accepts a value in single or double quotes, without the quotes.
  - `test_a_skill_is_refused_for_what_it_holds`: a symbolic link, a file called `my notes.md`, 513 files, and 16 MiB and one byte in all.
  - `test_hidden_files_are_left_out`: the loaded skill has no file from `.cache/` and no `.DS_Store`.
  - `test_discover_declares_resources_and_skills`: `capabilities` has `resources: {}` and `extensions["io.modelcontextprotocol/skills"] == {}` with skills. Without skills it has neither.
  - `test_a_cursor_stdmcp_never_issued_is_refused` for `skills/list` and `resources/list`, with `Invalid params: unknown cursor`.
  - `test_mcp_name_must_be_the_resource_address`: an `Mcp-Name` of another address gives status 400 with `-32020`.
  - `test_skills_answer_2026_07_28_only`: under 2025-11-25, `resources/read` is method not found.

- [ ] **Step 2: Run them**

Run: `uv run pytest stdmcp/tests/test_skills.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'stdmcp.skills'`.

- [ ] **Step 3: Write `skills.py` and route the four methods.** `Skills.load` walks the directory with `Path.rglob("*")` and checks `is_symlink()` before anything is read. It keys every file by its address for an exact lookup. `_check_modern_headers` compares `Mcp-Name` with `params.uri` for `resources/read`. `server/discover` gains the capabilities. When both tasks and skills are on, `extensions` holds both.

- [ ] **Step 4: Run every `stdmcp` test**

Run: `uv run pytest stdmcp/tests -q && uv run mypy && uv run ruff check stdmcp && uv run ruff format --check stdmcp`
Expected: all pass.

- [ ] **Step 5: Commit**: "Serve a directory of skills through the skills extension"

---

### Task 6: The README, the changelog, and the spec's table

**Files:**
- Modify: `stdmcp/README.md`, `CHANGELOG.md`, `docs/specs/2026-12-10-phase-4-agents-design.md` (the table under "Tasks")

- [ ] **Step 1: Write the README's sections.** "Using it" gains three parts:
  - **Questions in the middle of a call:** `asks`, `Call`, `Questions`, and the seal key, with a short example of one yes or no question. It says that the state is signed and readable, so `keep` holds nothing secret. It says that a caller needs a stable `repr`.
  - **Tasks:** `tasks`, `Started`, `TaskState`, and the store, with the statuses and when to use `completed` with an error.
  - **Skills:** the directory's layout, the frontmatter it reads, and the limits.
  "What it does" lists the three. The sentence that says they are still to come goes. The part on what it leaves out lists:
  - questions in URL mode, sampling, roots, and prompts;
  - `tasks/result`, `tasks/list`, task notifications, and subscriptions;
  - reading a skill's directory and paging.

- [ ] **Step 2: Add the changelog's line.** Under "Added": "`stdmcp` asks the person questions in the middle of a tool call, answers with tasks, and serves skills."

- [ ] **Step 3: Change the spec's table.** The row for a failed run reads `completed`, with the reason as an error result. A sentence under the table says that the Tasks extension keeps `failed` for errors of the protocol.

- [ ] **Step 4: Check the writing**

Run: `python3 -I "$V" --register docs stdmcp/README.md` and `python3 -I "$V" --register docs docs/specs/2026-12-10-phase-4-agents-design.md`, where `$V` is the writing-voice skill's `scripts/voice_audit.py`.
Expected: no errors. Read each warning back and fix each that is real.

- [ ] **Step 5: Run the whole check**

Run: `uv run pre-commit run --all-files`
Expected: all pass.

- [ ] **Step 6: Commit**: "Document stdmcp's extensions and map a failed run to an error result"
