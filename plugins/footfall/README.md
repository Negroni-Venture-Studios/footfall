# Footfall's plugin for Claude Code

This plugin gives a coding agent Footfall's three skills. They tell the agent when to test a web app with Footfall, how to add Footfall to a repository, and what to do with what the testers found. The agent starts runs through its connection to a Footfall server.

| Skill | What it is for |
|---|---|
| `footfall:testing` | Starting a run after a change and waiting for it to end |
| `footfall:manifest` | Writing a repository's `footfall.toml` and its first brief |
| `footfall:triage` | Working through a run's findings and fixing the ones that hold up |

Footfall's server sends the same skills to the clients that load skills over MCP. The plugin brings them to the rest.

Install it in a terminal with two commands.

```bash
claude plugin marketplace add Negroni-Venture-Studios/footfall
claude plugin install footfall@footfall
```

The plugin follows Footfall's `main` branch. `claude plugin marketplace update footfall` fetches the latest skills.
