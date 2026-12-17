# Connecting agents implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `docs/connecting-agents.md` tells a person how to connect their coding agents to their Footfall, with Claude's connector first. The setup guides end with that step, and the index, the README, and the design point at the new document.

**Architecture:** Documentation and the tests that hold it to the code. Nothing in `footfall/` changes. A new test file checks the new document against Footfall's tools, pages, plugin, and the shape of Claude Code's configuration. The existing documentation tests change where they expected this pull request.

**Tech stack:** Markdown, pytest.

**Spec:** [docs/specs/2026-12-10-phase-4-agents-design.md](../specs/2026-12-10-phase-4-agents-design.md), the section "Connecting agents" and pull request 10 under "The pull requests". [docs/design.md](../design.md) under "What agents see" and "Setup guided by an agent".

## Global constraints

- Every command, file, and label from Claude's products is as Claude's documentation gives it on 17 December 2026, with a link to the page. The pages are [custom connectors](https://support.claude.com/en/articles/11175166-about-custom-connectors-remote-mcp), [adding an unlisted connector](https://claude.com/docs/connectors/custom/add-unlisted), [MCP in Claude Code](https://code.claude.com/docs/en/mcp), and [installing plugins](https://code.claude.com/docs/en/plugins/install).
- No document holds a token, a secret, or an address but `footfall.yourcompany.com`, the address the deployment guide already uses. Examples read a token from `FOOTFALL_TOKEN`.
- Every label of Footfall's that a document quotes in bold is on one of Footfall's pages. A test checks it.
- Every tool a document names is one of the eight in `endpoint.TOOLS`.
- No new dependency and no change to `footfall/`, `stdmcp/`, or the images.
- Run everything with `uv run`. Run the focused tests locally at `nice -n 19` without xdist. CI runs the full suite.
- The documents, the changelog, and commit messages are in British English, in sentence case, and free of em and en dashes. They are written with the writing-voice skill and checked with its `voice_audit.py`, `--register docs`. On the laptop that is `V="/Users/aa/Library/Application Support/Claude/local-agent-mode-sessions/d0dfd490-3dba-4c54-b00a-b01802103e40/dafeee61-cf56-45c5-996b-e343dd24d30c/rpm/plugin_01VDnNEwZhrcKWYBYxNdJqzh/skills/writing-voice/scripts/voice_audit.py"`.
- Commits end with `Co-Authored-By: Claude <noreply@anthropic.invalid>`.

## What Claude's documentation says now

The spec's constraints date from 10 December. On 17 December Claude's documentation said four things that change this pull request:

1. Claude Code reads a person's claude.ai connectors by itself when they sign in with their Claude account. It does so in a terminal and in Claude Desktop. A terminal session then has Footfall without `claude mcp add`.
2. Claude Code signs in to a server that supports Client ID Metadata Documents with its own document, `https://claude.ai/oauth/claude-code-client-metadata`. Footfall's **Allowed clients** set to `claude.ai` should therefore admit Claude Code as well as Claude's connector. Nobody has tried it yet.
3. Skills from MCP servers load in Claude Code 2.1.331 or later in a terminal and in cloud sessions started at claude.ai/code or in Claude's apps. Claude is turning them on for the local sessions of Claude Desktop's Code tab a few accounts at a time. They do not load under `claude -p`, in GitHub Actions, or in the Agent SDK. The spec said cloud sessions did not load them.
4. Claude's documentation does not say whether an existing chat or session sees a server's new tools or skills. It says to remove and add a connector again only to change its address or its sign-in.

## Decisions the spec leaves open

These are rulings made while planning. Each says what it costs if it is wrong.

1. **The document's sections.** In order: adding Footfall to Claude as a connector; Claude Code in a terminal; scripts and continuous integration; Footfall's skills; after Footfall is updated; fixing problems. The connector comes first because most agents connect that way, as the spec says. Wrong, a reader with a terminal reads one section further.
2. **The terminal section starts with the connector.** A person signed in to Claude Code with their Claude account already has Footfall. `claude mcp add --transport http` and an agent token in `.mcp.json` are for Claude Code with an API key, or to keep Footfall to one project. The section says to use one route per session. A session with both lists every tool twice. Wrong, someone adds Footfall twice and sees each tool twice; the fixing table covers it.
3. **The token goes in `.mcp.json` as `${FOOTFALL_TOKEN}`.** The file holds only the variable's name and can be committed. Claude Code shows the name, not the value. The document leaves out `claude mcp add --header` because that command saves and prints the token itself. Wrong, nothing is lost: the route still works.
4. **The plugin is for scripts and continuous integration.** Cloud sessions now get the skills from the server. The document says not to install the plugin where the server's skills load. Each skill would then be listed twice. Pull request 9's plan left "adding it to a claude.ai account for cloud sessions" to this pull request, and cloud sessions now get the skills without it. Wrong, a cloud session without the server's skills has the tools but not the skills. The document's skills section gives the plugin's commands for that case.
5. **The section after an update says to start a new session.** A session learns what Footfall offers when it connects. On 17 December this session's connector, connected before the droplet's update, listed no resources and did not ask the server. Trial 3 starts with a new session and checks whether that is enough or whether the connector must be added again. The document says what trial 3 finds. Wrong, the document gives one step too few until trial 3 corrects it.
6. **Allowed clients.** The document says that `claude.ai` in **Allowed clients** admits Claude's connector and Claude Code. The build first checks Claude Code's document against Footfall's `check` (Task 1, step 1). If Footfall refuses it, the document says instead to leave **Allowed clients** empty for Claude Code's sign-in or to use an agent token. The build then opens an issue. Wrong, an admin who lists `claude.ai` locks out Claude Code's sign-in. The fixing table gives the cause.
7. **The setup steps gain an eighth.** The deployment guide's "8. Connect your agents" and `AGENTS.md`'s step 8 follow the manifest, as the spec's "end with connecting an agent" says. `AGENTS.md` loses "Connecting you to their Footfall over MCP arrives in phase 4." and says "eight steps". Under its credential rule the person adds the connector and approves Footfall's page; the agent checks by asking what Claude shows. The spec asks for this change. Approving this plan approves the wording.
8. **design.md changes in two places.** "Setup guided by an agent" lists the steps in the guide's order, with step 8 connecting an agent through the connector or an agent token. "What agents see" says the plugin is for scripts, continuous integration, and other places where Claude does not load skills from a server, instead of naming cloud sessions. Approving this plan approves both changes to docs/design.md.
9. **The index gains a section.** `docs/README.md` gets "Connecting your agents" between "Using it" and "Testing your app". The README's "Run it for your team" ends with a sentence pointing at the document.
10. **The overview captions drop phase 4.** Both captions say "Live updates arrive in phase 5." because the MCP endpoint is built. The README's status section stays for the release 0.4.0 pull request. That pull request rewrites it as release 0.3.0's did.
11. **The spec is not amended.** Its constraint on cloud sessions and skills records what Claude's documentation said on 10 December. The ledger and the pull request say where this pull request follows the newer documentation.

## Review focus

The five inputs most likely to bite someone that no other test covers. Each has its test in the task that owns the text.

1. A `.mcp.json` example that Claude Code refuses or reads differently, such as `"type": "streamable"` or `$FOOTFALL_TOKEN` without braces. The agent has no Footfall and no error that says why (Task 1).
2. A token pasted into a committed file because the document showed one in place of the variable (Task 1).
3. A label renamed on Footfall's pages. The document then sends a person to a button that is not there (Task 1).
4. A plugin command that names the wrong marketplace or plugin after either is renamed (Task 1).
5. A setup guide and `AGENTS.md` that disagree on the steps. An agent following one then loses the person following the other (Task 2).

---

### Task 1: The document

**Files:**
- Create: `docs/connecting-agents.md`
- Create: `tests/test_connecting_agents.py`

**Interfaces:**
- Consumes: `footfall.web.endpoint.TOOLS`; `tests.test_plugin.TOOL_WORD`; `footfall.orchestrator.instance_settings.LABELS`; `.claude-plugin/marketplace.json`.
- Produces: `docs/connecting-agents.md` with the heading anchors `#add-footfall-to-claude`, `#claude-code-in-a-terminal`, and `#scripts-and-continuous-integration`, which Task 2 links.

- [ ] **Step 1: Check Claude Code's document against Footfall's rules**

Read `https://claude.ai/oauth/claude-code-client-metadata` with the web-fetch agent. Pass its JSON on standard input to `uv run python -I -c "import json, sys; from footfall.client_metadata import check; print(check(json.load(sys.stdin), client_id='https://claude.ai/oauth/claude-code-client-metadata'))"`.
Expected: a `ClientMetadata` with Claude Code's name and its loopback addresses. If Footfall refuses it, follow ruling 6.

- [ ] **Step 2: Write the failing tests in `tests/test_connecting_agents.py`**

```python
DOC = (ROOT / "docs" / "connecting-agents.md").read_text()

def test_the_document_leads_with_the_connector() -> None:
    assert re.findall(r"^## (.+)$", DOC, re.MULTILINE) == [
        "Add Footfall to Claude",
        "Claude Code in a terminal",
        "Scripts and continuous integration",
        "Footfall's skills",
        "After Footfall is updated",
        "Fixing problems",
    ]
    assert "https://footfall.yourcompany.com/mcp" in DOC.split("\n## ")[1]

def test_the_mcp_json_example_reads_the_token_from_the_environment() -> None:
    blocks = re.findall(r"```json\n(.*?)```", DOC, re.DOTALL)
    config = json.loads(next(b for b in blocks if "mcpServers" in b))
    assert config == {"mcpServers": {"footfall": {
        "type": "http",
        "url": "https://footfall.yourcompany.com/mcp",
        "headers": {"Authorization": "Bearer ${FOOTFALL_TOKEN}"},
    }}}

def test_the_document_holds_no_token() -> None:
    assert not re.search(r"footfall_[A-Za-z0-9_-]{8,}", DOC)
    assert "--header" not in DOC

def test_the_plugin_commands_name_this_repositorys_plugin() -> None:
    marketplace = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    plugin = marketplace["plugins"][0]["name"]
    assert "claude plugin marketplace add Negroni-Venture-Studios/footfall" in DOC
    assert f"claude plugin install {plugin}@{marketplace['name']}" in DOC

def test_every_footfall_label_it_quotes_is_on_a_page() -> None:
    for label in ("Tokens", "Make the token", "Start and read runs", "Approve", "Agents", "Allowed clients", "Revoke"):
        assert f"**{label}**" in DOC, label
        assert label in TEMPLATES or label in SETTING_LABELS, label

def test_every_tool_it_names_exists() -> None:
    named = set(TOOL_WORD.findall(DOC))
    assert named and named <= set(endpoint.TOOLS), named - set(endpoint.TOOLS)
```

`TEMPLATES` is every `.html` file under `footfall/web/templates/`, as `tests/test_deploy_guide.py` reads them. `SETTING_LABELS` is `instance_settings.LABELS.values()`.

- [ ] **Step 3: Run the tests**

Run: `nice -n 19 uv run pytest -p no:xdist tests/test_connecting_agents.py -q`
Expected: every test fails with `FileNotFoundError` for `docs/connecting-agents.md`.

- [ ] **Step 4: Write `docs/connecting-agents.md`**

Its opening says what the document is for in two or three sentences: Footfall's MCP endpoint at `https://footfall.yourcompany.com/mcp` lets a coding agent list your apps, start a run, wait for it, and read what the testers found. Each connection reaches only the repositories you approve, and a run estimated above its allowance waits for you.

- **Add Footfall to Claude.** The steps on a Pro or Max plan, with Claude's labels: claude.ai/customize/connectors, **+ Add**, **Add custom connector**, the address, **Continue**, **Add**, **Connect**. Footfall's consent page then opens, as [Using Footfall](using-footfall.md#connecting-an-app) describes, and the person clicks **Approve**. On a Team or Enterprise plan an Owner adds it under **Organization settings**, **Connectors**, **Add**, **Custom**, **Web**, and each member connects it from their own connectors page and approves Footfall's page themselves. Then what reaches it: every chat and Code tab session on the account, Claude Desktop on any computer, Claude's mobile apps, cloud sessions at claude.ai/code, and Claude Code in a terminal signed in to the same account. A session started before the connector was added does not have it. An admin who sets **Allowed clients** in **Agents** on Settings to `claude.ai` admits Claude's connector and Claude Code and refuses apps that register themselves (ruling 6).
- **Claude Code in a terminal.** Signed in with a Claude account, it already has the connector. Otherwise `claude mcp add --transport http footfall https://footfall.yourcompany.com/mcp`, then `/mcp` to sign in through the browser. The default scope keeps Footfall to this project on this computer; `--scope user` adds it to every project. With an agent token: make one on **Tokens** with **Make the token**, the `.mcp.json` example at the top of the repository, and `FOOTFALL_TOKEN` set where Claude Code starts. Claude Code asks you to approve the project's server the first time. One route per session (ruling 2).
- **Scripts and continuous integration.** A token that can **Start and read runs** on the repositories it tests, kept in the CI system's secrets as `FOOTFALL_TOKEN`. The same `.mcp.json`. `claude -p` uses the project's servers without asking. A run above the token's allowance waits until you approve it on its page, because a token cannot approve. The plugin's two commands before `claude -p`.
- **Footfall's skills.** The three skills by name and what each does in a line, linking [the plugin's README](../plugins/footfall/README.md). Where the server's skills load (fact 3). Where they do not, the plugin: `claude plugin marketplace add Negroni-Venture-Studios/footfall` and `claude plugin install footfall@footfall`. Not both in one session.
- **After Footfall is updated.** A session learns what Footfall offers when it connects; start a new session to see new tools and skills (ruling 5).
- **Fixing problems.** A table: Footfall's page refuses the app (**Allowed clients**); a session has no Footfall tools (start a new session, check the connector is connected); each tool appears twice (two routes, remove one); a token is refused (revoked or expired, make a new one on **Tokens**; **Revoke** ends one); a run waits (its allowance, approve it on its page).

- [ ] **Step 5: Run the tests**

Run: `nice -n 19 uv run pytest -p no:xdist tests/test_connecting_agents.py tests/test_doc_links.py -q`
Expected: all pass.

- [ ] **Step 6: Read it back and run the checker**

Read every sentence against the writing-voice skill's read-back. Then run `python3 -I "$V" --register docs docs/connecting-agents.md`.
Expected: no errors. Warnings judged one by one.

- [ ] **Step 7: Commit**

```bash
git add docs/connecting-agents.md tests/test_connecting_agents.py
git commit -m "Say how to connect agents to Footfall"
```

### Task 2: The setup steps end with connecting agents

**Files:**
- Modify: `docs/deploy-digitalocean.md`, `AGENTS.md`, `docs/design.md` ("Setup guided by an agent")
- Modify: `tests/test_deploy_guide.py`

**Interfaces:**
- Consumes: Task 1's anchors.

- [ ] **Step 1: Write the failing tests in `tests/test_deploy_guide.py`**

In `test_agents_md_has_a_setup_section_an_agent_can_follow`, `range(1, 8)` becomes `range(1, 9)`. Then:

```python
def test_the_last_step_connects_an_agent() -> None:
    step = GUIDE.split("\n## 8. Connect your agents\n")[1].split("\n## ")[0]
    assert "](connecting-agents.md#add-footfall-to-claude)" in step
    section = agents_section()
    assert re.search(r"^8\. \*\*Connect their agents\.\*\*", section, re.MULTILINE)
    assert "](docs/connecting-agents.md)" in section
    assert "arrives in phase 4" not in section
    assert "eight steps" in section

def test_the_designs_setup_list_ends_with_connecting_an_agent() -> None:
    design = (ROOT / "docs" / "design.md").read_text()
    steps = design.split("### Setup guided by an agent")[1].split("\n### ")[0]
    numbered = re.findall(r"^(\d+)\. (.+)$", steps, re.MULTILINE)
    assert [n for n, _ in numbered] == [str(n) for n in range(1, 9)]
    assert "manifest" in numbered[6][1] and "connector" in numbered[7][1]
```

- [ ] **Step 2: Run the tests**

Run: `nice -n 19 uv run pytest -p no:xdist tests/test_deploy_guide.py -q`
Expected: the three tests fail: seven steps found, no step 8, and design.md's step 8 is the manifest.

- [ ] **Step 3: Write the step in each document**

The guide's "## 8. Connect your agents" says, in three to five numbered actions, to add Footfall to Claude as the new document's first section says, approve Footfall's page, and start a new Code tab session that calls `list_apps`. It links the new document for a terminal, scripts, and continuous integration. `AGENTS.md`'s step 8, **Connect their agents.**, says the person adds the connector at `https://<name>/mcp` and approves Footfall's page. The agent asks what Claude shows and whether a new session lists their repositories. The step links `docs/connecting-agents.md`. The section's opening says "the same eight steps". The line "Connecting you to their Footfall over MCP arrives in phase 4." goes. design.md's list puts the manifest at 7 and "add Footfall to Claude as a connector, or make an agent token and add it to the project's `.mcp.json`" at 8.

- [ ] **Step 4: Run the tests**

Run: `nice -n 19 uv run pytest -p no:xdist tests/test_deploy_guide.py tests/test_doc_links.py -q`
Expected: all pass.

- [ ] **Step 5: Read back, check, and commit**

Read back and run the checker with `--register docs` on the three files' changed sections. Then:

```bash
git add docs/deploy-digitalocean.md AGENTS.md docs/design.md tests/test_deploy_guide.py
git commit -m "End the setup steps with connecting an agent"
```

### Task 3: Point the other documents at it

**Files:**
- Modify: `docs/README.md`, `README.md`, `docs/design.md` ("What agents see"), `CHANGELOG.md`
- Modify: `tests/test_docs_story.py`, `tests/test_plugin.py` only if a name moves

**Interfaces:**
- Consumes: `docs/connecting-agents.md`.

- [ ] **Step 1: Write the failing tests in `tests/test_docs_story.py`**

- `INDEX` gains `("Connecting your agents", ["connecting-agents.md"])` between "Using it" and "Testing your app".
- `test_the_designs_table_lists_every_document_there_is` ends with `assert listed - {p.name for p in DOCS.glob("*.md")} == set()`.
- `test_the_overview_caption_says_when_the_unbuilt_parts_arrive` asserts `"phase 5" in caption and "phase 4" not in caption`.
- `test_the_readme_leads_with_a_run_and_the_server` also asserts `"](docs/connecting-agents.md)" in text.split("## Run it for your team")[1].split("\n## ")[0]`.
- A new test: design.md's "What agents see" says the plugin is for continuous integration and no longer names cloud sessions as a place without skills:

```python
def test_the_design_says_where_the_plugin_is_for() -> None:
    design = read("docs/design.md")
    paragraph = next(p for p in design.split("\n\n") if "published as a Claude Code plugin" in p)
    assert "continuous integration" in paragraph and "cloud sessions" not in paragraph
```

- [ ] **Step 2: Run the tests**

Run: `nice -n 19 uv run pytest -p no:xdist tests/test_docs_story.py -q`
Expected: the five tests fail, each on its own assertion.

- [ ] **Step 3: Change the documents**

`docs/README.md` gains the section, two or three sentences on what the new document covers. The README's "Run it for your team" ends with one sentence: once Footfall runs, docs/connecting-agents.md says how to connect your coding agents to it. Both captions become "Footfall's services and the containers of a run. Live updates arrive in phase 5." design.md's sentence becomes "The same files are also published as a Claude Code plugin for scripts, continuous integration, and other places where Claude does not load skills from a server." CHANGELOG.md gains, at the end of Added under [Unreleased]: "docs/connecting-agents.md says how to connect Claude, Claude Code, and continuous integration to your Footfall, starting with Claude's connector. The setup guide ends with that step."

- [ ] **Step 4: Run the tests**

Run: `nice -n 19 uv run pytest -p no:xdist tests/test_docs_story.py tests/test_doc_links.py tests/test_deploy_guide.py tests/test_connecting_agents.py tests/test_plugin.py -q`
Expected: all pass.

- [ ] **Step 5: Read back, check, and commit**

Read back and run the checker on each changed section. Then:

```bash
git add docs/README.md README.md docs/design.md CHANGELOG.md tests/test_docs_story.py
git commit -m "Point the index, README, and design at connecting agents"
```

## Before the pull request

- [ ] `uv run ruff check . && uv run ruff format --check .` and `uv run mypy`: no issues.
- [ ] `SKIP=pytest uv run pre-commit run --all-files`: all pass.
- [ ] The final whole-branch review. Then the pull request, with Auto-fix turned on for it. Its body lists the rulings above and where the document follows Claude's documentation of 17 December rather than the spec.
- [ ] After the merge, trial 3 starts with a new Code tab session on Floodwatch. What it finds about new sessions and the Code tab's skills goes into the document in a small pull request.
