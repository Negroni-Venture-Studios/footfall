# Container images

Footfall builds four images. They are tagged `dev` when built locally. The release workflow pushes each one to GitHub's container registry as `ghcr.io/negroni-venture-studios/<name>:<version>`. `footfall update` on a server pulls each by the digest the release published. The base images are pinned by digest. Dependabot opens a pull request when a newer one is published.

## footfall

`footfall` is Footfall's own image and is built from the repository root. The runner, the egress proxy, the orchestrator, and the web process all start from it and Docker Compose runs them. On a server, `footfall update --build` builds the four images from a branch and tags them `ghcr.io/negroni-venture-studios/<name>:build-<12 hex>`. The 12 hex characters are the start of the commit. It has a locked install without development dependencies, precompiled bytecode for a read-only root file system, and an unprivileged user with uid 10001. A second user, `footfall-web` (uid 10002), is for the web process. Both are in the group `footfall-shared` (gid 10003), which owns the orchestrator's socket. On the host the group also owns the results folder, which only the orchestrator mounts. It also has git from its Debian release. `footfall run` and `footfall test` use git to copy only the files git tracks. The egress proxy runs as a user of its own, `footfall-proxy` (uid 10004), which is in neither the runner's group nor the shared one.

## python3.13

`footfall-python3.13` is the base image for Python apps under test. The runner starts an app in it when the manifest asks for the Python runtime. The app's own install and run commands work as they would on a developer's machine. It runs as uid 10010 in `/workspace`. `pip` installs into `/workspace/.local` and the root file system stays read-only.

The image sets `PIP_USER=1` so that a plain `pip install` lands in `/workspace/.local`. pip inside a virtual environment refuses a user install. An `install` command that makes its own environment must turn the setting off for that pip. `python -m venv .venv && PIP_USER=0 .venv/bin/pip install -r requirements.txt` does that.

## node26

`footfall-node26` is the equivalent for Node apps. It runs Node 26, a long-term support release. The runner starts it in the same way as uid 10010 in `/workspace`. The `npm` cache is in `/tmp/npm`.

In both images `/tmp` is a 256 MiB memory file system that holds no runnable files. Every container the runner starts has the same. The npm cache shares it and an install that downloads more than that runs out of space. A build step cannot run a program it has just written to `/tmp`. `/workspace` has neither limit beyond the run's disk budget.

## browsers

`footfall-browsers` serves [Playwright](https://playwright.dev/)'s `run-server`. That is a WebSocket endpoint that lets a client drive Chromium or WebKit in another container. The runner starts one for each run and the orchestrator connects to it on port 3000. run-server listens on loopback alone behind `gate.js`. The gate passes on only a WebSocket upgrade for the run's own secret path and answers everything else with an empty 404. The image also installs a Chromium managed policy. The policy turns off Encrypted Client Hello because the egress proxy refuses it. It also turns off the features that call Google. Autofill's server, Safe Browsing, and the spellcheck dictionaries are among them. The Playwright version in this image must equal the one in `uv.lock` because the server refuses a client of a different release. A test checks that they match.
