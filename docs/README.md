# Footfall's documentation

Footfall tests web apps the way strangers would use them. It runs your app in a sandbox on your own server and sends AI testers at it. Each one plays a different person on a different phone, tablet, or laptop. They report what went wrong with a screenshot of each problem and the steps to see it again.

## Setting it up

If you run Footfall for your team, start here. [Putting Footfall on DigitalOcean](deploy-digitalocean.md) takes you from an empty DigitalOcean account to a first run. Every step happens in your web browser. [Configuring Footfall](configuration.md) says how to change a limit or a ceiling once Footfall is running.

## Using it

[Using Footfall](using-footfall.md) shows each of Footfall's pages with a picture. It says how to start a run, how to read what the testers found, and what admins change in Settings.

## Connecting your agents

Your coding agents can test their own changes with Footfall. [Connecting your agents](connecting-agents.md) says how to add Footfall to Claude as a connector. It also says how Claude Code connects from a terminal and how scripts and continuous integration use an agent token.

## Testing your app

Footfall needs two files in your app's repository before it can test the app. [Writing a manifest and briefs](manifest.md) says how to write them. [Editing the personas](personas.md) describes the twelve personas the testers play and the devices they use. Your manifest chooses which of them test your app.

## What runs find and what they cost

[What Footfall's runs found and cost](measured-runs.md) gives four full runs of the demo app on a droplet. It says which planted bugs each run found, what it cost, how much memory it used, and how long it took.

## Keeping it safe

Footfall runs other people's code and lets a model drive a browser against it. [What Footfall protects against](security.md) says how Footfall keeps that code away from your server and your keys. A run reaches only the hosts its manifest names. While it installs the app it can also reach the package registries. It ends with the risks Footfall cannot remove.

## How it works

[How Footfall works](architecture.md) follows a run through Footfall's five services. It says how the runner starts each run's containers, how the egress proxy decides what a run may reach, and how the testers work.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/diagrams/overview-dark.svg">
  <img alt="Agents and people reach Footfall through Caddy. The web process serves the pages, sign-in, the MCP endpoint and live updates. The orchestrator runs the queue, clones repositories, runs the testers and merges their findings. It alone talks to the Anthropic API and fetches code from GitHub. The web process and the orchestrator each have a database of their own. The orchestrator writes the screenshots. The web process asks it for them over its socket. Only the runner holds the Docker socket. For each run it starts an app container for every persona and one browser container. All of them run under gVisor and hold no secrets. The orchestrator drives the browsers through Playwright and the browsers reach the app. Anything else either container fetches goes through the egress proxy. The proxy allows only the hosts the run's manifest names." src="images/diagrams/overview-light.svg">
</picture>

*Footfall's services and the containers of a run. Live updates arrive in phase 5.*

## Working on Footfall

[CONTRIBUTING.md](../CONTRIBUTING.md) says how to run the development stack and the tests. It also says how to send a pull request. [AGENTS.md](../AGENTS.md) holds the rules for AI coding agents. [Container images](../images/README.md) describes Footfall's four container images. [The design](design.md) is the source of truth for what Footfall is and its build order. Each phase's detailed designs are in [specs/](specs/). The plans for building them are in [plans/](plans/).
