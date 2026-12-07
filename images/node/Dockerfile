# The Node base image for apps under test. Footfall starts an app in it with
# the root file system read-only, so npm caches into /tmp and installs go into
# /workspace.

FROM node:26-slim@sha256:0266f6c9d930c7e62881a56f737231ea23fc02b0e96703da0784a09032f71389

# The base image's own node user has uid 1000; every app runs as 10010.
RUN groupadd --gid 10010 app \
 && useradd --uid 10010 --gid 10010 --home-dir /workspace --no-create-home --shell /usr/sbin/nologin app \
 && install --directory --owner 10010 --group 10010 /workspace

ENV npm_config_cache=/tmp/npm

USER 10010:10010
WORKDIR /workspace
