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
  if [ -f "$WORK/.bb-pending" ]; then
    log "an article is waiting for publish or discard: not updating the repo"
  elif [ -n "$(git -C "$REPO" status --porcelain)" ]; then
    log "WARNING: repo has uncommitted changes: not updating it"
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
if [ -n "${BB_TELEGRAM_CHAT_ID:-}" ]; then
  printf '%s\n' "$BB_TELEGRAM_CHAT_ID" > "$WORK/.bb-telegram-target"
fi
# Tells the agent what this chat is for; without it a pasted article is just answered.
mkdir -p "$HOME/.openclaw/workspace"
cp "$LIB/workspace-AGENTS.md" "$HOME/.openclaw/workspace/AGENTS.md"
python3 "$LIB/render_config.py" "$LIB/openclaw.template.json" "$HOME/.openclaw/openclaw.json"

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
