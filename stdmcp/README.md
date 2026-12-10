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
- **Limits.** With a `Limiter` it counts requests for each caller and for all callers together. A request over a limit gets `429` with `Retry-After`. Requests without a caller count by the client's address, outside the overall limit. `answer` needs that address whenever the `App` has a limiter. Behind a proxy that is the address the proxy forwards. `authorise` runs before the address is counted. A real caller is then never refused because of other traffic from its address. Every request with a token reaches `authorise`, however many come from one address. Tokens must therefore be long and random. Without `BearerAuth` each request counts by the client's address and in the overall limit.

It leaves out HTTP itself, streams, sessions, sampling, and prompts. Questions mid-call, the Tasks extension, and skills are still to come.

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
