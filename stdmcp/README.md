# stdmcp

`stdmcp` answers Model Context Protocol (MCP) requests for a Python server. It uses only the standard library and adds no dependencies. It needs Python 3.12 or later. Footfall's MCP endpoint uses it.

The host is the program that serves HTTP. It passes `stdmcp` each request's headers and parsed JSON body. `answer` returns the status, the headers, and the body to send back.

## What it does

- **Revisions.** It answers 2026-07-28 and the handshake revisions 2025-11-25, 2025-06-18, and 2025-03-26. It negotiates the version, checks the headers against the body, and answers with plain JSON.
- **Tools.** Each `Tool` has a name, a title, a description, a schema for its arguments, a handler, and its `Hints`. The hints say whether it is read-only, destructive, idempotent, and open-world. `Hints()` means read-only, idempotent, and closed-world.
- **Arguments.** It checks each call's arguments against the tool's schema. A property is a string, an integer, a boolean, or an array of strings. The schema may use `enum`, `pattern`, `minLength`, `maxLength`, `minimum`, `maximum`, `minItems`, `maxItems`, and `uniqueItems`. A `pattern` is a Python regular expression with ASCII classes, matched against the whole value. A tool whose schema uses any other keyword raises `ValueError` when it is made. Arguments that break the schema become a message the agent can read and correct. A missing argument takes its property's `default`. `stdmcp` doesn't check that default against the schema.
- **Results.** A handler returns a mapping. `stdmcp` sends it as structured content and as JSON text. A handler may instead return a `Result` that holds structured content, images, or both. An image is PNG, JPEG, GIF, or WebP, given as `bytes`. A `ToolError` becomes a message the agent can read. `stdmcp` logs any other exception and tells the agent only that the server couldn't answer.
- **Bearer tokens.** `BearerAuth` takes the address of the resource's metadata and an `authorise` function. That function turns a token into a caller, or returns `None` to refuse it. With `BearerAuth` a request without an accepted token gets `401` with the metadata's address, as in [RFC 9728](https://www.rfc-editor.org/rfc/rfc9728). A handler then takes the caller as its first argument. Without `BearerAuth` a handler takes its arguments alone.
- **The caller.** `authorise` must return an equal, hashable value for each request from the same person. The limiter counts requests by that value. An exception from `authorise` reaches the host. The host should answer it with `500`. A `401` would send the client to sign in again.
- **Questions.** A tool can ask the person up to four questions at a time in the middle of its call. It can ask for up to nine rounds. The client shows them as a form. `stdmcp` seals the state of the call with HMAC-SHA256 and checks each answer against its question.
- **Tasks.** A tool can answer with a task that the host keeps. `stdmcp` answers `tasks/get`, `tasks/update`, and `tasks/cancel` from the host's store.
- **Skills.** `stdmcp` serves a directory of skills through the skills extension. Each file is also a resource.
- **Limits.** With a `Limiter` it counts requests for each caller and for all callers together. A request over a limit gets `429` with `Retry-After`. Requests without a caller count by the client's address, outside the overall limit. `answer` needs that address whenever the `App` has a limiter. Behind a proxy that is the address the proxy forwards. `authorise` runs before the address is counted. A real caller is then never refused because of other traffic from its address. Every request with a token reaches `authorise`, however many come from one address. Tokens must therefore be long and random. Without `BearerAuth` each request counts by the client's address and in the overall limit.

Questions, tasks, and skills follow revision 2026-07-28 and its extensions. A client that speaks an older revision sees only the tools.

It leaves out HTTP itself, streams, and sessions. It leaves out questions in URL mode, sampling, roots, and prompts. Of the Tasks extension it leaves out `tasks/result`, `tasks/list`, task notifications, and subscriptions. Of the skills extension it leaves out reading a skill's directory. Every list comes back in one page.

## Using it

```python
from stdmcp import App, BearerAuth, Hints, Limiter, Tool, ToolError, answer

RUNS = {"r_7": "finished"}
TOKENS = {"tok-42": "person-583231"}


def run_state(caller, run):
    if run not in RUNS:
        raise ToolError(f"There is no run called {run}.")
    return {"run": run, "state": RUNS[run]}


app = App(
    name="runs",
    version="1.0.0",
    title="Runs",
    description="Says how runs are going.",
    instructions="Ask about a run by its name.",
    url="https://runs.example/mcp",
    tools=(
        Tool(
            name="run_state",
            title="Run state",
            description="Says whether a run has finished.",
            input_schema={
                "type": "object",
                "properties": {"run": {"type": "string", "maxLength": 40}},
                "required": ["run"],
            },
            handler=run_state,
            hints=Hints(),
        ),
    ),
    auth=BearerAuth("https://runs.example/.well-known/oauth-protected-resource/mcp", TOKENS.get),
    limiter=Limiter(per_client=(60, 10), overall=(600, 100)),
)

reply = answer(app, headers, message, address=client_address)
```

Here `headers` holds the request's headers and `message` its parsed JSON body. `client_address` is the client's IP address. The host sends back `reply.status` and `reply.headers`, and `reply.body` as JSON. A `202` or a `401` has no body.

This `Limiter` lets each caller make 60 requests a minute, in bursts of up to 10. All callers together may make 600 a minute, in bursts of up to 100.

An `App` with no `auth` and no `limiter` can call `dispatch` instead. `dispatch` returns only the status and the body.

### Questions in the middle of a call

A tool with `asks=True` can ask the person questions before it answers. Its handler takes a `Call` before its arguments. With `BearerAuth` the caller comes first. `call.can_ask` says whether the client can show a form. When it can, the handler returns `Questions` and `stdmcp` answers `input_required`. The client asks the person and calls the tool again with the answers. The handler then finds them in `call.answers`. What it kept is in `call.kept`.

```python
from stdmcp import Question, Questions, ToolError

APPROVE = Question(
    "approve",
    "This run costs about $4. Start it?",
    {
        "type": "object",
        "properties": {"approve": {"type": "boolean", "title": "Start the run"}},
        "required": ["approve"],
    },
)


def start_run(caller, call, run):
    if not call.can_ask:
        return {"run": run, "state": "awaiting approval"}
    approve = call.answers.get("approve")
    if approve is None:
        return Questions((APPROVE,), keep={"estimate": 4})
    if approve.action == "accept" and approve.content["approve"]:
        return {"run": run, "state": "queued", "estimate": call.kept["estimate"]}
    raise ToolError("The person declined the run.")
```

The `Tool` for `start_run` sets `asks=True`. The `App` needs a `seal_key` of at least 32 random bytes. `stdmcp` signs each `requestState` with HMAC-SHA256 under that key. The state holds the tool, digests of the arguments and the caller, an expiry, the questions, and what the handler kept. `stdmcp` accepts a state when its seal holds, it has not expired, and its caller, tool, and arguments match the call. The state is signed, and the client can read it. `keep` must hold only what the client may see. `question_seconds` sets how long a state lasts. It is 600 seconds by default. The client can send the same state and answers again until the state expires. A handler whose yes must count once has to enforce that itself, for example with an id in `keep` that it marks as used.

`stdmcp` compares callers by the digest of their `repr`. A caller's `repr` must be stable and must tell callers apart. Every process behind one endpoint must give a caller the same `repr`. A frozen dataclass of strings and integers does. Callers with the same `repr` can use each other's states. A field that identifies the caller must therefore never set `repr=False`.

A question's schema is a flat object. Its properties are booleans, strings with `minLength`, `maxLength`, and `enum`, or integers with `minimum` and `maximum`. A property's `default` must be an answer its schema takes. An accepted answer holds only what the person sent, and never a default. A round holds 1 to 4 questions. `stdmcp` checks each answer against its question and passes on only the valid answers. A handler that finds an answer missing asks again. A call that reaches a tenth round of questions ends with an error.

### Tasks

A tool with `tasks=True` can answer with a task that the host keeps. Its handler takes a `Call`, as the handler of a tool that asks does. When `call.can_task` is true, the handler starts the work and stores a task for it. It then returns `Started` with the task's id. `stdmcp` reads the task back from the store and answers with it. The client follows the task with `tasks/get`, answers its questions with `tasks/update`, and stops it with `tasks/cancel`.

The `App` takes the host's store as `tasks`. The store has three methods: `get`, `answer`, and `cancel`. Each takes the caller and acts only on that caller's tasks. Another caller's task looks like one that does not exist. An exception from the store in a task method reaches the host, as one from `authorise` does.

`get` returns a `TaskState`:

```python
TaskState("r_7", "working", created, updated, message="Queued", ttl_ms=3_600_000, poll_ms=15_000)
```

Its status is `working`, `input_required`, `completed`, `failed`, or `cancelled`. A task in `input_required` holds the questions for the person. Each question's key must be new over the whole life of the task. `tasks/update` refuses an answer that does not fit its question. It drops answers to questions the task never asked. A `completed` task holds its `Result`, or an `error` when the work itself failed. The client sees that error as the tool's own error. Under the Tasks extension, `failed` is for an error of the protocol. `created_at` and `updated_at` need a time zone.

### Skills

`Skills.load` reads a directory of skills when the host starts. An `App` with `skills=Skills.load(Path("skills"))` serves them through the skills extension. Each file is also a resource.

```text
skills/
  testing/
    SKILL.md
    references/checklist.md
  triage/
    SKILL.md
```

Each skill is a directory with a `SKILL.md`. Its frontmatter is lines of `key: value` between two lines of `---`. A value may be in single or double quotes. A value must be in quotes when YAML would read it as anything but text. `false`, `1.0`, a date, and text with ` #` in it all need quotes. The frontmatter needs a `name` of 1 to 64 lowercase letters, digits, and hyphens. A hyphen goes only between two letters or digits. The name is also the directory's name. The frontmatter also needs a `description` of 1 to 1,024 characters. A skill holds at most 512 files and 16 MiB. Each part of a file's path uses only letters, digits, dots, hyphens, and underscores. `Skills.load` skips files and directories whose names start with a dot. It raises `ValueError` for a missing directory, a symbolic link, or any other fault. The error says which file is at fault.

`stdmcp` serves each file from the bytes it read, with their size and SHA-256 digest. A change on disk needs a restart.

## Running its tests alone

From the top of Footfall's repository:

```bash
uv build --package stdmcp --out-dir /tmp/stdmcp-dist
uv venv /tmp/stdmcp-alone
uv pip install --python /tmp/stdmcp-alone --no-index --find-links /tmp/stdmcp-dist stdmcp
cd stdmcp && /tmp/stdmcp-alone/bin/python -m unittest discover -s tests -v
```

CI runs the same commands. `uv run pytest stdmcp/tests` runs the same tests with Footfall installed.

## Origin and licence

`stdmcp` began as a copy of [Floodwatch's `stdmcp`](https://github.com/aallan/floodwatch/tree/090e452512c31c8c3b3260f0bc37040fc47bdb8d/stdmcp) at commit `090e452`. Floodwatch is a flood monitoring dashboard for the River Taw, with an MCP endpoint. `stdmcp` is under the [MIT licence](LICENSE).
