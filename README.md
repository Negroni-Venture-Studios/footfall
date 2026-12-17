# <img src="docs/design/logo/footfall-icon-campari.svg" alt="" width="40" height="40"> Footfall

Coding agents now build and change web apps in minutes. But most of the code they write is never read by a person. While tests check what the app is expected to do they won't show whether someone with their text at its largest can still sign up on a small phone, or whether the arrows point the right way for someone who reads Arabic.

Developers have always found those problems by watching someone use the app. The cheapest version is hallway testing. You grab whoever is walking past, hand them your phone, and watch where they get stuck. Larger teams pay for QA, usability studies, and beta testers. All of it assumes people write the code at the speed people work and that somebody remembers to ask.

Agents don't work that way. They change an app many times a day with nobody watching. Often the app has a single user. There is nobody in the hallway.

Footfall is the hallway. When an agent finishes a change it calls Footfall. Footfall runs the app in a sandbox and sends a dozen AI testers at it. Each one plays a different person on a different phone, tablet, or laptop and tries to do what the app is meant to do. They report what went wrong with a screenshot of each problem and the steps to see it again. The agent fixes what they found before anyone else looks.

Footfall is open source and self-hosted. You run it on your own server with your own Anthropic API key.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/screenshots/run-dark.png">
  <img alt="The page of a finished run of Negroni-Venture-Studios/tiny-tasks at 5699f6e on main, started by octocat at 10:14 UTC on 10 December 2026 and finished at 10:16. Four figures sit across the page: the state Finished, 6 of 6 testers done, 54 findings, and $0.25 spent. Under Testers, six cards each give a persona, its device, language, text size, and theme, its steps out of 30, and its findings: largest-text on an iPhone SE in Swedish at 200% text in dark, low-vision on a Pixel 7, skims, less-motion on an iPhone 13 in French, right-to-left in Arabic, and first-visit. Below them the findings begin, most severe first, under a note that the testers' text is what they observed." src="docs/images/screenshots/run-light.png">
</picture>

*The page of a finished run of Footfall's demo app Tiny Tasks.*

## How it works

Each app's repository holds a manifest and a brief. The manifest says how to install the app, fill it with data, and start it. It also lists the pages to check. The brief says what the app is for and what each kind of person should try to do there. The testers work from that brief. The brief stays the same however often the code is rebuilt.

A person starts a run of a branch or a commit from Footfall's Runs page. Footfall fetches the code from GitHub. It starts a copy of the app for each persona in a sandbox of its own under [gVisor](https://gvisor.dev/), Google's sandbox for containers. Scripted checks load each page the manifest lists on every persona's device and find problems without a model. A quick run stops there. It needs no model and costs nothing. Then each AI tester works through the brief on its own device. Footfall merges what they all found into one list of problems, most severe first. Each problem has screenshots and the steps to see it again.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/diagrams/overview-dark.svg">
  <img alt="Agents and people reach Footfall through Caddy. The web process serves the pages, sign-in, the MCP endpoint and live updates. The orchestrator runs the queue, clones repositories, runs the testers and merges their findings. It alone talks to the Anthropic API and fetches code from GitHub. The web process and the orchestrator each have a database of their own. The orchestrator writes the screenshots. The web process asks it for them over its socket. Only the runner holds the Docker socket. For each run it starts an app container for every persona and one browser container. All of them run under gVisor and hold no secrets. The orchestrator drives the browsers through Playwright and the browsers reach the app. Anything else either container fetches goes through the egress proxy. The proxy allows only the hosts the run's manifest names." src="docs/images/diagrams/overview-light.svg">
</picture>

*Footfall's services and the containers of a run. Live updates arrive in phase 5.*

[docs/architecture.md](docs/architecture.md) says how the orchestrator, the runner, the egress proxy, and the testers work. The rest of the documentation starts at [docs/README.md](docs/README.md). It goes from setting up Footfall to working on its code.

## Run it for your team

Footfall runs on one DigitalOcean droplet for a GitHub organisation or for your own account. The droplet needs 4 vCPUs and 8 GB of memory for a run of twelve personas. You also need a domain whose DNS you can change, an Anthropic API key, and owner rights on the organisation.

[docs/deploy-digitalocean.md](docs/deploy-digitalocean.md) takes you through every step in your web browser. You create the droplet, point a name at it, and run `sudo footfall setup` in DigitalOcean's console. Footfall then creates its GitHub App for you. You add the Anthropic key in Settings and start a run.

[docs/using-footfall.md](docs/using-footfall.md) shows each of Footfall's pages once it is running. Admins change its settings there or as [docs/configuration.md](docs/configuration.md) describes.

[docs/connecting-agents.md](docs/connecting-agents.md) says how to connect your coding agents to Footfall.

## Test your app

Footfall tests a web app that runs on Python 3.13 or Node 26. Its repository needs two files. `footfall.toml` at the root says how to install, seed, and start the app. A brief in `footfall/briefs/` says what the app is for and what each persona should try to do there. [docs/manifest.md](docs/manifest.md) describes both. [docs/personas.md](docs/personas.md) describes the twelve personas and their devices.

Footfall's demo app [Tiny Tasks](demo-app/README.md) is a small to-do list with twelve bugs planted for the testers to find. Its [manifest](demo-app/footfall.toml) and [brief](demo-app/footfall/briefs/default.md) are a working example. On 10 December 2026 a full run of six personas found six of the twelve bugs for $0.25. [docs/measured-runs.md](docs/measured-runs.md) gives what every run found and what it cost.


## Status

Release [0.3.0](https://github.com/Negroni-Venture-Studios/footfall/releases/tag/v0.3.0) is the first that you can install on your own server. It completes phase 3 of the [design's build order](docs/design.md#build-order). People sign in with GitHub and start runs of their repositories from the Runs page. Each run's page shows its testers, its findings, and the hosts it reached. Admins add the Anthropic key, set spending ceilings and run limits in Settings, and read the audit log. Footfall signs in to the app under test with a throwaway password. When the app asks for a code from an authenticator app, Footfall types it.

Phase 4 will let a coding agent start a run itself and read what the testers found. It does that over [MCP](https://modelcontextprotocol.io/), the protocol coding agents use to call other tools. A Claude Code session will then test its own change and fix what Footfall found before anyone else looks. Phase 5 will add a live page that shows each tester's screen as the run goes on, and a report of each run.

## Contributing and security

- [CONTRIBUTING.md](CONTRIBUTING.md) explains how to run Footfall's development stack, run the tests, and send a pull request.
- Please report vulnerabilities privately. [SECURITY.md](SECURITY.md) says how.
- [docs/security.md](docs/security.md) says what Footfall protects against and what it cannot.
- Everyone taking part is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).
- [AGENTS.md](AGENTS.md) holds the working rules for AI coding agents.

## Licence

Footfall is published by [Negroni Venture Studios](https://negroniventurestudios.com/) under the [MIT licence](LICENSE). The Footfall name identifies this project. If you ship a fork as your own product please see [TRADEMARKS.md](TRADEMARKS.md). The third-party software and assets Footfall uses are listed in [THIRD_PARTY_LICENCES.md](THIRD_PARTY_LICENCES.md).
