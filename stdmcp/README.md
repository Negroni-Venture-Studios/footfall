# stdmcp

`stdmcp` answers Model Context Protocol requests for a Python server. It uses only the standard library. Footfall's MCP endpoint uses it. A host passes it the headers and the parsed body of each request, and gets back the status, the headers, and the answer to send. The host handles HTTP itself.

It began as a copy of [Floodwatch's `stdmcp`](https://github.com/aallan/floodwatch/tree/090e452512c31c8c3b3260f0bc37040fc47bdb8d/stdmcp) at commit `090e452`.

## What it does

- **Revisions.** It answers 2026-07-28 and the handshake revisions 2025-11-25, 2025-06-18, and 2025-03-26. It negotiates the version, checks the headers against the body, and answers with plain JSON.
- **Tools.** Each `Tool` has a name, a title, a description, a schema for its arguments, and a handler. Its `Hints` say whether it is read-only, destructive, idempotent, and open-world. A tool is read-only, idempotent, and closed-world unless its hints say otherwise.
- **Arguments.** It checks each call's arguments against the tool's schema. A property is a string, an integer, a boolean, or an array of strings. The schema may use `enum`, `pattern`, `minLength`, `maxLength`, `minimum`, `maximum`, `minItems`, `maxItems`, and `uniqueItems`. A tool whose schema uses any other keyword fails when it is made.
- **Results.** A handler returns a mapping. `stdmcp` sends it as structured content and as JSON text. A handler may instead return a `Result` that holds structured content, images, or both. An image is PNG, JPEG, GIF, or WebP. A `ToolError` becomes a message the agent can read. `stdmcp` logs any other exception and tells the agent only that the server couldn't answer.
- **Bearer tokens.** With `BearerAuth` each request needs a bearer token that the host's `authorise` function accepts. A request without one gets `401` with the address of the resource's metadata, as RFC 9728 describes. Each handler then takes the caller before its arguments.
- **Limits.** With a `Limiter` it counts each caller's requests and every caller's together. Requests without a caller count by the client's address.

It leaves out HTTP itself, streams, sessions, sampling, and prompts. It does not yet ask questions mid-call, run Tasks, or serve skills.

## Using it

```python
from stdmcp import App, BearerAuth, Limiter, Tool, ToolError, answer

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
        ),
    ),
    auth=BearerAuth("https://runs.example/.well-known/oauth-protected-resource/mcp", TOKENS.get),
    limiter=Limiter(per_client=(60, 10), overall=(600, 100)),
)

reply = answer(app, headers, message, address=client_address)
```

The host sends back `reply.status` and `reply.headers`. It sends `reply.body` as JSON unless it is `None`. A `Limiter` takes each bucket's rate a minute and its burst. An `App` without `auth` or a limiter can use `dispatch` instead. It returns the status and the body.

## Running its tests alone

From the top of Footfall's repository:

```bash
uv build --package stdmcp --out-dir /tmp/stdmcp-dist
uv venv /tmp/stdmcp-alone
uv pip install --python /tmp/stdmcp-alone --no-index --find-links /tmp/stdmcp-dist stdmcp
cd stdmcp && /tmp/stdmcp-alone/bin/python -m unittest discover -s tests -v
```

CI runs the same commands. `uv run pytest stdmcp/tests` runs them with Footfall installed.

## Licence

The [MIT licence](LICENSE) covers `stdmcp`.
