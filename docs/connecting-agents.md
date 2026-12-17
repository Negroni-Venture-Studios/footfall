# Connecting your agents

Footfall's MCP endpoint lets a coding agent test the app it is changing. A connected agent lists your apps, starts a run at a commit, waits for it to end, and reads what the testers found. The endpoint is at `/mcp` on your Footfall's address, such as `https://footfall.yourcompany.com/mcp`.

Each connection reaches only the repositories you approve. A run estimated to cost more than the connection's allowance waits until you approve it.

## Add Footfall to Claude

Most agents reach Footfall through a custom connector in Claude. You add it once. Every chat and session on your Claude account can then call Footfall: Claude Desktop on any of your computers, Claude's mobile apps, the sessions in Claude Desktop's Code tab, and cloud sessions at claude.ai/code. Claude Code in a terminal has it too when you sign in to Claude Code with your Claude account.

On a Free, Pro, Max, or Ultra plan, as [Claude's guide to custom connectors](https://support.claude.com/en/articles/11175166-about-custom-connectors-remote-mcp) describes:

1. Open [your connectors](https://claude.ai/customize/connectors) in Claude.
2. Click **+ Add**, then **Add custom connector**.
3. Type `https://footfall.yourcompany.com/mcp` and click **Continue**.
4. Name it Footfall and click **Add**.
5. Click **Connect**. Footfall's consent page opens in your browser. It asks you to sign in with GitHub first when you are not signed in.
6. Choose what Claude can do, the repositories it may reach, and its allowance, as [Using Footfall](using-footfall.md#connecting-an-app) describes. Click **Approve**.

On a Team or Enterprise plan an owner adds the connector for everyone. In **Organization settings**, under **Connectors**, they click **Add**, point to **Custom**, and choose **Web**. They type the address and click **Continue**, then **Add**. Each member then connects it from their own connectors page and approves Footfall's page. A member's approval reaches only the repositories that member can read.

A chat or session that started before you connected does not have Footfall. To check the connection, start a new session and ask it to list your apps with Footfall. It calls `list_apps` and names each repository Footfall can test.

An admin can choose which apps may connect. In Footfall's Settings, under **Agents**, type `claude.ai` in **Allowed clients** and click **Save**. Footfall then accepts Claude's connector and Claude Code. Both identify themselves with a document on claude.ai. Footfall refuses apps that register themselves.

## Claude Code in a terminal

If you added the connector and sign in to Claude Code with your Claude account, Claude Code already has Footfall. Add Footfall yourself when Claude Code uses an API key, or to connect with an agent token.

To add it with your own sign-in to Footfall, run:

```bash
claude mcp add --transport http footfall https://footfall.yourcompany.com/mcp
```

Then type `/mcp` in a Claude Code session and follow the steps in your browser to sign in. Footfall's consent page calls Claude Code an app on this computer.

The command adds Footfall to this project on this computer. Add `--scope user` to add it to every project. A server you add takes the connector's place. Claude Code uses your server there. `/mcp` lists the connector as hidden. [Claude Code's guide to MCP](https://code.claude.com/docs/en/mcp) has the other options.

To use an agent token instead, fill in the form on Footfall's **Tokens** page and click **Make the token**, as [Using Footfall](using-footfall.md#tokens) describes. Then put this `.mcp.json` at the top of the repository:

```json
{
  "mcpServers": {
    "footfall": {
      "type": "http",
      "url": "https://footfall.yourcompany.com/mcp",
      "headers": {
        "Authorization": "Bearer ${FOOTFALL_TOKEN}"
      }
    }
  }
}
```

Set `FOOTFALL_TOKEN` to the token in the shell from which you start Claude Code. The file holds only the variable's name. Claude Code asks you to approve the project's server the first time it starts there.

Once approved, the project's server takes the connector's place for everyone who opens the repository. Commit the file only when everyone who works there uses an agent token. Anyone else declines the server when Claude Code asks.

## Scripts and continuous integration

A script or a continuous integration job connects with an agent token. Make one that can **Start and read runs** and tick only the repositories the job tests. Keep the token in your CI system's secrets as `FOOTFALL_TOKEN`. Have the job write the `.mcp.json` above before Claude Code starts. A committed file takes the connector's place for everyone who opens the repository. `claude -p` uses the project's servers without asking.

A run estimated above the token's allowance waits until you approve it on the run's page. A token cannot approve its own runs.

Under `claude -p` Claude Code does not load Footfall's skills from the server. Install the plugin in the job before Claude Code runs:

```bash
claude plugin marketplace add Negroni-Venture-Studios/footfall
claude plugin install footfall@footfall
```

## Footfall's skills

Footfall's three skills say when an agent should test, how to add Footfall to a repository, and what to do with the findings. With `testing` an agent starts a run with `start_run` and waits on `run_status`. With `manifest` it writes the repository's `footfall.toml` and a brief. With `triage` it reads the findings with `get_results` and checks each against its screenshots with `get_screenshot`. [The plugin's README](../plugins/footfall/README.md) lists them.

Footfall's server sends the skills to the Claude clients that [load skills from MCP servers](https://code.claude.com/docs/en/mcp#use-skills-from-mcp-servers). Claude Code 2.1.331 or later loads them in a terminal. So do cloud sessions started at claude.ai/code or in Claude's apps. Claude is turning them on for the local sessions in Claude Desktop's Code tab a few accounts at a time. On a Team or Enterprise plan Claude Code loads them once an owner turns on **Skills over MCP** in **Organization settings**, under **Connectors**.

They do not load under `claude -p`, in GitHub Actions, or in the Agent SDK. Install the plugin there. The section above gives the commands. [Claude's guide to plugins](https://code.claude.com/docs/en/plugins/install) says how the Agent SDK loads one. Leave the plugin out where the server's skills load. A session with both lists each skill twice.

## After Footfall is updated

A session learns what Footfall offers when it connects. After you update Footfall start a new chat or session to get its new tools and skills.

## Fixing problems

| What you see | What to do |
|---|---|
| Footfall refuses the app when it connects | An admin listed hosts in **Allowed clients**, and the app is not from one of them. Add its host under **Agents** in Settings, or empty the list. |
| A session has no Footfall tools | Start a new session. In Claude, check that the Footfall connector is connected. |
| `/mcp` lists Footfall as failed | Footfall refused the token Claude Code sent. Check that `FOOTFALL_TOKEN` is set where you start Claude Code. If the token expired or was revoked, make a new one on **Tokens**. **Revoke** ends a token you no longer use. |
| `/mcp` lists the Footfall connector as hidden | A server you added takes its place. To use the connector, remove yours with `claude mcp remove footfall`. For a project's server, run `claude mcp reset-project-choices` and decline it when Claude Code asks. |
| `run_status` says a run is awaiting approval | Its estimate is above the allowance. Approve it on the run's page. An app you approved on Footfall's consent page can also approve the runs it starts. |
