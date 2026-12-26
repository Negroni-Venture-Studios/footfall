# The Python base image for apps under test. Footfall starts an app in it with
# the root file system read-only, so installs go into /workspace.

FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

RUN groupadd --gid 10010 app \
 && useradd --uid 10010 --gid 10010 --home-dir /workspace --no-create-home --shell /usr/sbin/nologin app \
 && install --directory --owner 10010 --group 10010 /workspace

ENV PIP_USER=1 \
    PYTHONUSERBASE=/workspace/.local \
    PIP_NO_CACHE_DIR=1 \
    PATH=/workspace/.local/bin:$PATH

USER 10010:10010
WORKDIR /workspace
