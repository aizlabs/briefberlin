#!/bin/bash
# Boot script for the BriefBerlin bot container. Prepares the volume from environment
# variables, then starts the OpenClaw gateway. Safe to run on every boot.
#
# Reads (all optional, so the container also boots with no secrets for a smoke test):
#   TELEGRAM_BOT_TOKEN, BB_TELEGRAM_CHAT_ID      Telegram bot and the one allowed chat
#   BB_TELEGRAM_WEBHOOK_URL, BB_TELEGRAM_WEBHOOK_SECRET   webhook mode (unset: long polling)
#   BB_GATEWAY_BIND                              loopback (default) or lan
#   OPENCLAW_MODEL                               model the agent uses
#   BB_GIT_SSH_KEY_B64                           base64 deploy key with write access
#   BB_GIT_NAME, BB_GIT_EMAIL                    commit author
#   BB_IDLE_STOP_MINUTES                         stop the gateway after this long idle (unset: never)
#   BB_CODE_REMOTE, BB_CODE_REF                  run the code of this git remote and ref instead of
#                                                origin main (trials of an unmerged branch)
#   BB_DISCOVERY=1                               also run automatic discovery in this container:
#                                                see docs/editorial-container.md for its settings
#   OPENAI_API_KEY, ANTHROPIC_API_KEY, ELEVENLABS_API_KEY,
#   AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY     written to the repo .env for the pipeline
set -eu

BOT_HOME=/opt/openclaw
if [ "$(id -u)" = 0 ]; then
  # A fresh volume is owned by root. Hand it to the bot user, then drop privileges.
  mkdir -p "$BOT_HOME"
  [ "$(stat -c %u "$BOT_HOME")" = 1000 ] || chown -R 1000:1000 "$BOT_HOME"
  exec setpriv --reuid=1000 --regid=1000 --init-groups -- "$0" "$@"
fi

export HOME=$BOT_HOME
LIB=$(dirname "$(readlink -f "$0")")
WORK=$HOME/work
REPO=$WORK/briefberlin
GITHUB_REPO=${BB_GITHUB_REPO:-aizlabs/briefberlin}
log() { echo "[bb-boot] $*"; }

umask 077
mkdir -p "$WORK/inbox" "$WORK/logs" "$HOME/.ssh" "$HOME/.local/bin" "$HOME/.openclaw"
# `bb` looks for uv here.
ln -sfn /usr/local/bin/uv "$HOME/.local/bin/uv"

# --- git access -------------------------------------------------------------
# GitHub's published ed25519 host key, so the first connection is not trusted blindly.
echo "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl" \
  > "$HOME/.ssh/known_hosts"
if [ -n "${BB_GIT_SSH_KEY_B64:-}" ]; then
  printf '%s' "$BB_GIT_SSH_KEY_B64" | base64 -d > "$HOME/.ssh/id_ed25519"
  chmod 600 "$HOME/.ssh/id_ed25519"
  REMOTE=git@github.com:$GITHUB_REPO.git
else
  rm -f "$HOME/.ssh/id_ed25519"
  REMOTE=https://github.com/$GITHUB_REPO.git
  log "no BB_GIT_SSH_KEY_B64: read-only clone, publishing will fail at the push"
fi
git config --global user.name "${BB_GIT_NAME:-BriefBerlin OpenClaw}"
git config --global user.email "${BB_GIT_EMAIL:-openclaw@users.noreply.github.com}"

# --- repo clone: pipeline code and skill files ---------------------------------
if [ ! -d "$REPO/.git" ]; then
  log "cloning $GITHUB_REPO"
  git clone -q "$REMOTE" "$REPO" || log "ERROR: clone failed"
else
  git -C "$REPO" remote set-url origin "$REMOTE"
fi
if [ -d "$REPO/.git" ]; then
  if [ -f "$WORK/.bb-pending" ]; then
    log "an article is waiting for publish or discard: not updating the repo"
  elif [ -n "$(git -C "$REPO" status --porcelain)" ]; then
    log "WARNING: repo has uncommitted changes: not updating it"
  elif [ -n "${BB_CODE_REF:-}" ]; then
    # A trial runs another ref. origin stays the published repo: the archive is read from it.
    case "${BB_CODE_REMOTE:-}" in /*) git config --global --replace-all safe.directory "$BB_CODE_REMOTE" ;; esac
    git -C "$REPO" remote remove code 2>/dev/null || true
    git -C "$REPO" remote add code "${BB_CODE_REMOTE:-$REMOTE}"
    if git -C "$REPO" fetch -q code "$BB_CODE_REF" && git -C "$REPO" checkout -q -B trial FETCH_HEAD; then
      log "running code from $BB_CODE_REF ($(git -C "$REPO" rev-parse --short HEAD))"
    else
      log "ERROR: could not check out $BB_CODE_REF"
    fi
  else
    git -C "$REPO" pull -q --ff-only origin main || log "WARNING: could not update the repo"
  fi
fi

if [ -d "$REPO/.git" ]; then
  # Keys for the pipeline. `bb` checks this file, and it never leaves the volume.
  tmp=$(mktemp "$REPO/.env.XXXXXX")
  for name in OPENAI_API_KEY ANTHROPIC_API_KEY ELEVENLABS_API_KEY AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY; do
    value=${!name:-}
    [ -n "$value" ] && printf '%s=%s\n' "$name" "$value" >> "$tmp"
  done
  if [ -s "$tmp" ]; then mv -f "$tmp" "$REPO/.env"; else rm -f "$tmp"; fi

  # Skill files into OpenClaw's workspace. Only here, at boot, never while `bb` runs.
  bash "$REPO/openclaw/skills/briefberlin/install.sh" || log "ERROR: skill install failed"

  # Python environment, in the background so the bot is reachable at once. The first boot
  # downloads it (minutes), later boots only check it. `uv run` waits for it if needed.
  (cd "$REPO" && uv sync --frozen > "$WORK/logs/uv-sync.log" 2>&1) &
fi

# --- Telegram target and OpenClaw config ------------------------------------
export BB_TRIAGE_MODEL=${BB_TRIAGE_MODEL:-${OPENCLAW_MODEL:-anthropic/claude-sonnet-5-5}}
if [ -n "${BB_TELEGRAM_CHAT_ID:-}" ]; then
  printf '%s\n' "$BB_TELEGRAM_CHAT_ID" > "$WORK/.bb-telegram-target"
fi
# Tells the agent what this chat is for; without it a pasted article is just answered.
mkdir -p "$HOME/.openclaw/workspace"
cp "$LIB/workspace-AGENTS.md" "$HOME/.openclaw/workspace/AGENTS.md"
python3 "$LIB/render_config.py" "$LIB/openclaw.template.json" "$HOME/.openclaw/openclaw.json"

# --- Automatic discovery (off unless BB_DISCOVERY=1) ----------------------------
# One scheduler process collects the sources, starts the scoring agent when reports wait,
# and dispatches. Its state is SQLite on the volume, so a machine that was off catches up.
if [ "${BB_DISCOVERY:-0}" = 1 ] && [ ! -f "$REPO/scripts/editorial/container_loop.py" ]; then
  log "ERROR: BB_DISCOVERY=1 but this checkout has no discovery code (set BB_CODE_REF?)"
elif [ "${BB_DISCOVERY:-0}" = 1 ]; then
  [ -z "${BB_IDLE_STOP_MINUTES:-}" ] || log "WARNING: idle stop is on: discovery only runs while the machine is up"
  DISC=$WORK/discovery
  AGENT_WS=$HOME/.openclaw/workspace-discovery
  SUITE=$AGENT_WS/skills/briefberlin-suite
  mkdir -p "$DISC/state" "$DISC/socket" "$AGENT_WS/decisions" "$SUITE"
  for skill in briefberlin-discovery briefberlin-triage; do
    rm -rf "${SUITE:?}/$skill"
    cp -R "$REPO/openclaw/skills/$skill" "$SUITE/$skill"
  done
  chmod 755 "$SUITE/briefberlin-discovery/scripts/bb-discovery"
  cp "$LIB/workspace-discovery-AGENTS.md" "$AGENT_WS/AGENTS.md"
  export BRIEFBERLIN_EDITORIAL_DB=$DISC/state/editorial.sqlite3
  export BRIEFBERLIN_EDITORIAL_POLICY=$DISC/policy.yaml
  export BRIEFBERLIN_REVIEW_KEY_FILE=$DISC/review.key
  export BB_DISCOVERY_SOCKET=$DISC/socket/discovery.sock
  export BB_REPO=$REPO
  export BB_TELEGRAM_ACCOUNT=default
  export BB_TELEGRAM_TARGET=$WORK/.bb-telegram-target
  export BB_TELEGRAM_BOT_TOKEN=${TELEGRAM_BOT_TOKEN:-}
  # A manually pasted article waiting in this container is not the old host's legacy state.
  export BB_STATE=$DISC/no-legacy-pointer
  # The same settings for `discovery-ctl` (docker exec). No secrets in this file.
  for name in BRIEFBERLIN_EDITORIAL_DB BRIEFBERLIN_EDITORIAL_POLICY BRIEFBERLIN_REVIEW_KEY_FILE \
              BB_DISCOVERY_SOCKET BB_REPO BB_TELEGRAM_ACCOUNT BB_TELEGRAM_TARGET BB_STATE BB_TRIAGE_MODEL; do
    printf 'export %s=%q\n' "$name" "${!name}"
  done > "$DISC/env.sh"
  (
    # `uv run` waits for the environment that the sync above is still building.
    cd "$REPO"
    while :; do
      uv run --frozen briefberlin-discovery-loop >> "$WORK/logs/discovery.log" 2>&1 || true
      sleep 30
    done
  ) &
  log "discovery scheduler started (dispatch=${BB_DISCOVERY_DISPATCH:-1}, log: $WORK/logs/discovery.log)"
fi

log "starting OpenClaw"
cd /app
if [ -z "${BB_IDLE_STOP_MINUTES:-}" ]; then
  exec node /app/docker-entrypoint.mjs "$@"
fi

# --- Stop when idle (hosts that bill by running time) --------------------------
# The gateway runs as a child so that an idle stop can end with exit code 0: the host
# then leaves the machine stopped instead of restarting it as a crash.
marker=/tmp/bb-idle-stop
rm -f "$marker" "$WORK/.bb-done"
node /app/docker-entrypoint.mjs "$@" &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null' TERM INT
"$LIB/idle-stop.sh" "$pid" "$BB_IDLE_STOP_MINUTES" "$marker" &
rc=0
while kill -0 "$pid" 2>/dev/null; do
  rc=0
  wait "$pid" || rc=$?
done
if [ -f "$marker" ]; then
  log "stopped because idle"
  exit 0
fi
exit "$rc"
