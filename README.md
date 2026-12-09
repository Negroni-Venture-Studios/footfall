# <img src="docs/design/logo/footfall-icon-campari.svg" alt="" width="40" height="40"> Footfall

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/mockups/live-run-device-wall-dark.png">
  <img alt="A mockup of Footfall's live device wall for an app on 12 devices. A bar across the top gives the commit and branch, how many testers are done, the findings so far and the model use. Below it are five device frames in their real proportions: a small phone, a large phone, a tablet, another phone and a laptop. Each frame is labelled with what its tester checks, the device, the language, the text size and the theme. A finished tester shows how many issues it found. The others show their current step." src="docs/images/mockups/live-run-device-wall-light.png">
</picture>

*A mockup of the live device wall.*

Coding agents now build and change web apps in minutes. But most of the code they write is never read by a person. While tests check what the app is expected to do they won't show whether someone with their text at its largest can still sign up on a small phone, or whether the arrows point the right way for someone who reads Arabic.

Developers have always found those problems by watching someone use the app. The cheapest version is hallway testing. You grab whoever is walking past, hand them your phone, and watch where they get stuck. Larger teams pay for QA, usability studies, and beta testers. All of it assumes people write the code at the speed people work and that somebody remembers to ask.

Agents don't work that way. They change an app many times a day with nobody watching. Often the app has a single user. There is nobody in the hallway.

Footfall is the hallway. When an agent finishes a change it calls Footfall. Footfall runs the app in a sandbox and sends a dozen AI testers at it. Each one plays a different person on a different phone, tablet, or laptop and tries to do what the app is meant to do. They report what went wrong with a screenshot of each problem and the steps to see it again. The agent fixes what they found before anyone else looks.

Footfall is open source and self-hosted. You run it on your own server with your own Anthropic API key.

## How it works

The agent asks Footfall over MCP to test its change. Each app's repository holds a brief that says what the app is for and what each kind of person should try to do there. The testers work from that brief. The brief stays the same however often the code is rebuilt.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/diagrams/overview-dark.svg">
  <img alt="Agents and people reach Footfall through Caddy. The web process serves the pages, sign-in, the MCP endpoint and live updates. The orchestrator runs the queue, clones repositories, runs the testers and merges their findings. It alone talks to the Anthropic API and fetches code from GitHub. The web process and the orchestrator each have a database of their own. The orchestrator writes the screenshots. The web process asks it for them over its socket. Only the runner holds the Docker socket. For each run it starts an app container for every persona and one browser container. All of them run under gVisor and hold no secrets. The orchestrator drives the browsers through Playwright and the browsers reach the app. Anything else either container fetches goes through the egress proxy. The proxy allows only the hosts the run's manifest names." src="docs/images/diagrams/overview-light.svg">
</picture>

[docs/architecture.md](docs/architecture.md) says how the orchestrator, the runner, the egress proxy, and the testers work.

## Status

Phases 1 and 2 of the [design](docs/design.md) are done. Phase 1 built the runner, the gVisor containers, the egress proxy, the browsers, the tester's tools and loop, and a demo app with planted bugs. Phase 2 added runs: a queue, scripted checks, merged findings, and spend limits. Phase 3 puts Footfall on a droplet and is under way. Footfall runs there behind Caddy. The first-run page creates the instance's GitHub App. People sign in with GitHub. Admins add the Anthropic key and change limits in Settings. They read the audit log on its own page. People start runs of their repositories on GitHub from the Runs page. Each run has a page with its testers, its findings, and a button to stop it. Once the run ends, the page lists the hosts it reached. Footfall types the code when an app asks for one from an authenticator app after the password. [docs/deploy-digitalocean.md](docs/deploy-digitalocean.md) sets up an instance from one of Footfall's releases. Release 0.3.0 completes phase 3. Later phases add the MCP endpoint and the live device wall. Nothing here is ready to deploy yet.

## Trying it

`footfall run <folder>` sends the testers at an app in a folder on your own machine. You'll need an Anthropic API key and a Linux machine with Docker and gVisor.

Build the images as [images/README.md](images/README.md) describes. Then start the development stack in [deploy/dev/compose.yaml](deploy/dev/compose.yaml) with the commands at the top of that file. The demo app [Tiny Tasks](demo-app/README.md) is a small to-do list with twelve bugs planted for the testers to find. `docker compose exec orchestrator footfall run /repo/demo-app --wait` tests it. It prints the run's id first. When the run ends it prints a table of the testers' results. `docker compose exec orchestrator footfall results <run> --json` then gives their findings and any groups of findings that describe the same problem. The scripted checks find console errors, unnamed controls, and small touch targets without a model. `footfall run --quick` runs them alone and needs no API key. With `--wait` it prints how many problems they found.

[docs/manifest.md](docs/manifest.md) says how to write the manifest and briefs for your own app. [docs/personas.md](docs/personas.md) describes the twelve personas.

Twelve testers ran against Tiny Tasks twice on a droplet in phase 1. Their results are in [docs/phase-1-run.md](docs/phase-1-run.md). Phase 2's run added the scripted checks and a merged report. Its results are in [docs/phase-2-run.md](docs/phase-2-run.md).

Docker Desktop on a Mac has no gVisor. To develop on a Mac set `FOOTFALL_RUNTIME=runc`. Footfall then runs the containers under test without gVisor and warns you. Never set it on a server.

## Contributing and security

- [CONTRIBUTING.md](CONTRIBUTING.md) explains how to set up Footfall, run the tests, and send a pull request.
- Please report vulnerabilities privately. [SECURITY.md](SECURITY.md) says how.
- [docs/security.md](docs/security.md) says what Footfall protects against and what it cannot.
- Everyone taking part is expected to follow the [code of conduct](CODE_OF_CONDUCT.md).
- [AGENTS.md](AGENTS.md) holds the working rules for AI coding agents.

## Licence

Footfall is published by [Negroni Venture Studios](https://negroniventurestudios.com/) under the [MIT licence](LICENSE). The Footfall name identifies this project. If you ship a fork as your own product please see [TRADEMARKS.md](TRADEMARKS.md). The third-party software and assets Footfall uses are listed in [THIRD_PARTY_LICENCES.md](THIRD_PARTY_LICENCES.md).
