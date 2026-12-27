#!/bin/bash
# Copy the bot's keys from bot.env to Fly secrets. Values are never printed.
#
# Usage: openclaw/deploy/fly-secrets.sh [ENV_FILE]
# Run set-secrets.sh first. Also creates the two secrets only Fly needs (the Telegram
# webhook secret and the gateway token) and keeps them in the same file.
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ENV_FILE=${1:-$HERE/bot.env}
APP=$(sed -nE 's/^app[[:space:]]*=[[:space:]]*"([^"]+)".*/\1/p' "$HERE/fly.toml")
[ -f "$ENV_FILE" ] || { echo "ERROR: $ENV_FILE not found. Run set-secrets.sh first."; exit 1; }
[ -n "$APP" ] || { echo "ERROR: no app name in fly.toml"; exit 1; }

umask 077
for name in BB_TELEGRAM_WEBHOOK_SECRET OPENCLAW_GATEWAY_TOKEN; do
  grep -q "^$name=." "$ENV_FILE" || printf '%s=%s\n' "$name" "$(openssl rand -hex 32)" >> "$ENV_FILE"
done

# --stage: stored now, applied at the next deploy (no restart from here).
grep -E '^[A-Z][A-Z0-9_]*=.' "$ENV_FILE" | fly secrets import --app "$APP" --stage >/dev/null
echo "Staged for $APP:"
grep -oE '^[A-Z][A-Z0-9_]*=.' "$ENV_FILE" | sed 's/=.$//; s/^/  /'
