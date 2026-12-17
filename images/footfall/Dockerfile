# Footfall's own image. The runner, the egress proxy, and the orchestrator all
# run from it. Build it from the repository root.
#
# Base images are pinned by digest. A build always starts from the same bytes.
# Dependabot opens a pull request when a newer digest is published.

FROM ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027 AS uv

# ---------------------------------------------------------------- build
FROM python:3.14.11-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS build

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app
# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY stdmcp/pyproject.toml stdmcp/README.md stdmcp/LICENSE ./stdmcp/
# stdmcp's code is not here yet, so neither it nor Footfall is installed.
RUN uv sync --locked --no-dev --no-install-workspace
COPY stdmcp/src ./stdmcp/src
COPY footfall ./footfall
COPY plugins/footfall/skills ./plugins/footfall/skills
# uv compiles the dependencies; Footfall and stdmcp are installed from /app/footfall
# and /app/stdmcp/src, so they are compiled here. The root file system is
# read-only, so without this every start would compile their code again.
RUN uv sync --locked --no-dev \
 && /app/.venv/bin/python -m compileall -q --invalidation-mode unchecked-hash /app/footfall /app/stdmcp/src

# ---------------------------------------------------------------- runtime
FROM python:3.14.11-slim-trixie@sha256:03d49e06b761277805c529646a538515c22d7b1e2240fc62b704b0e027a2ae2e AS runtime

LABEL org.opencontainers.image.source="https://github.com/Negroni-Venture-Studios/footfall" \
      org.opencontainers.image.description="Footfall: tests web apps with AI personas on emulated devices" \
      org.opencontainers.image.licenses="MIT"

# git, from the base image's own Debian release (trixie) and its security
# updates: footfall test copies only the files git tracks. git reads a
# repository someone else owns only where it is told to trust it; the dev
# stack mounts the repository under test at /repo, and nowhere else is trusted.
# libatomic1, without which the Node that Playwright bundles cannot start.
RUN apt-get update \
 && apt-get install --yes --no-install-recommends git libatomic1 \
 && rm -rf /var/lib/apt/lists/* \
 && git config --system --add safe.directory /repo

# The three socket folders are mount points for volumes, which take their owner
# and mode from here: the runner's socket, which the orchestrator's group may
# reach, the proxy's control socket, which only the proxy's user and root may
# reach, and the orchestrator's own, which the orchestrator and the web process
# may reach through the group footfall-shared (10003). That group also owns the
# working folder, /var/lib/footfall. The web process passes through it to the
# web and results folders mounted inside it. A command that
# `docker compose exec` runs has its service's user. The proxy has a user and
# group of its own outside the runner's group and the shared one. It cannot
# reach the runner's socket or enter /var/lib/footfall.
RUN groupadd --system --gid 10001 footfall \
 && groupadd --system --gid 10002 footfall-web \
 && groupadd --system --gid 10003 footfall-shared \
 && groupadd --system --gid 10004 footfall-proxy \
 && useradd --system --uid 10001 --gid footfall --groups footfall-shared --home-dir /var/lib/footfall --shell /usr/sbin/nologin footfall \
 && useradd --system --uid 10002 --gid footfall-web --groups footfall-shared --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin footfall-web \
 && useradd --system --uid 10004 --gid footfall-proxy --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin footfall-proxy \
 && install --directory --owner footfall --group footfall-shared --mode 0750 /var/lib/footfall \
 && install --directory --owner root --group footfall --mode 0750 /run/footfall \
 && install --directory --owner footfall-proxy --group footfall-proxy --mode 0700 /run/footfall-proxy \
 && install --directory --owner footfall --group footfall-shared --mode 0750 /run/footfall-orchestrator

COPY --from=build --chown=root:root /app /app
# The base image ships Python's standard library without compiled files, and
# the root file system is read-only, so every start would compile what it used.
RUN python -m compileall -q --invalidation-mode unchecked-hash \
    "$(python -c 'import sysconfig; print(sysconfig.get_path("stdlib"))')"

ENV PATH=/app/.venv/bin:$PATH \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Compose starts the runner as root, because it holds the Docker socket. The
# image itself defaults to the unprivileged user.
USER footfall
WORKDIR /var/lib/footfall

# `footfall orchestrator`, `footfall runner` or `footfall proxy`, which
# deploy/dev/compose.yaml runs, or a command such as `footfall run`.
ENTRYPOINT ["footfall"]

# ---------------------------------------------------------------- test
# The isolation tests' orchestrator: the image above with the development
# dependencies and tests/, so that pytest runs in a container on each run's
# network, as the commands do. Built only with `--target test`, in the
# isolation workflow; deploy/dev/compose.test.yaml uses it.
FROM runtime AS test

USER root
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app
RUN uv sync --locked \
 && rm /usr/local/bin/uv
COPY tests ./tests
USER footfall

# ---------------------------------------------------------------- the default
# Last, so that a build without --target is the runtime image.
FROM runtime
