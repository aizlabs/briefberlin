# BriefBerlin Telegram bot: OpenClaw plus the tools the `bb` workflow needs.
# The repo itself is NOT in the image: the entrypoint clones it onto the volume and
# updates it at boot, so pipeline and skill changes need no rebuild.
# Build context is this folder: docker build openclaw/deploy

# Update OpenClaw by changing this pin, testing with docker compose, then deploying.
ARG OPENCLAW_VERSION=2026.12.21
FROM ghcr.io/astral-sh/uv:0.8.13 AS uv
FROM ghcr.io/openclaw/openclaw:${OPENCLAW_VERSION}

USER root
COPY --from=uv /uv /usr/local/bin/uv

# `bb`, SKILL.md and install.sh expect a user named openclaw with everything under
# /opt/openclaw. The base image's user (uid 1000) is renamed to match, so those files
# run unchanged. /opt/openclaw is the one volume.
RUN usermod -l openclaw -d /opt/openclaw node \
 && groupmod -n openclaw node \
 && mkdir -p /opt/openclaw \
 && chown 1000:1000 /opt/openclaw
# Automatic discovery (BB_DISCOVERY=1): pdftotext reads published PDFs, and the two links
# give the scoring agent's skill files the fixed paths they name. Unused otherwise.
RUN apt-get update \
 && apt-get install -y --no-install-recommends poppler-utils \
 && rm -rf /var/lib/apt/lists/* \
 && ln -s /opt/openclaw/.openclaw/workspace-discovery /workspace \
 && ln -s /opt/openclaw/work/discovery/socket /opt/briefberlin-socket
ENV HOME=/opt/openclaw \
    PATH=/opt/openclaw/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

COPY --chmod=755 entrypoint.sh idle-stop.sh /usr/local/lib/briefberlin-bot/
COPY --chmod=755 discovery-ctl /usr/local/bin/discovery-ctl
COPY --chmod=644 render_config.py openclaw.template.json workspace-AGENTS.md workspace-discovery-AGENTS.md /usr/local/lib/briefberlin-bot/

VOLUME /opt/openclaw
EXPOSE 18789

# Starts as root only to fix volume ownership, then drops to the openclaw user.
ENTRYPOINT ["tini", "-s", "--", "/usr/local/lib/briefberlin-bot/entrypoint.sh"]
CMD ["node", "openclaw.mjs", "gateway"]
