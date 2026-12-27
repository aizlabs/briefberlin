#!/bin/bash
# Collects the bot's keys at hidden prompts and saves them to bot.env beside this file
# (ignored by git, mode 600). docker compose reads that file. Nothing is echoed or logged.
# Run it again to change one key: pressing Enter keeps the saved value.
#
# Usage: openclaw/deploy/set-secrets.sh [ENV_FILE]
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
ENV_FILE=${1:-$HERE/bot.env}
PUB_FILE=$(dirname "$ENV_FILE")/bot-deploy-key.pub
GITHUB_REPO=aizlabs/briefberlin
umask 077
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"

have() { grep -q "^$1=." "$ENV_FILE"; }
get() { grep "^$1=" "$ENV_FILE" | head -1 | cut -d= -f2-; }
save() {
  local tmp
  tmp=$(mktemp "$ENV_FILE.XXXXXX")
  grep -v "^$1=" "$ENV_FILE" > "$tmp" || true
  printf '%s=%s\n' "$1" "$2" >> "$tmp"
  mv -f "$tmp" "$ENV_FILE"
}
# ask NAME LABEL [visible]
ask() {
  local name=$1 label=$2 value hint=""
  if have "$name"; then hint=" [saved, Enter keeps it]"; fi
  if [ "${3:-}" = visible ]; then
    read -rp "$label$hint: " value || true
  else
    read -rsp "$label$hint (hidden): " value || true
    echo
  fi
  value=$(printf '%s' "$value" | tr -d '\r' | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')
  if [ -z "$value" ]; then
    have "$name" || echo "  skipped $name"
    return 0
  fi
  case "$value" in
    *[[:space:]\"\'\\]*) echo "  ERROR: $name contains spaces or quotes; not saved"; return 0 ;;
  esac
  save "$name" "$value"
  echo "  saved $name (${#value} characters)"
}

echo "Saving to $ENV_FILE"
echo
echo "1. Telegram"
ask TELEGRAM_BOT_TOKEN "Bot token from @BotFather"
if ! have BB_TELEGRAM_CHAT_ID && have TELEGRAM_BOT_TOKEN; then
  # Reads your own user ID from the bot's inbox, so no third-party ID bot is needed.
  read -rp "Send any message to your new bot in Telegram, then press Enter (or type your numeric user ID): " typed || true
  if [ -n "$typed" ]; then
    save BB_TELEGRAM_CHAT_ID "$typed"
  else
    found=$(curl -fsS -m 20 "https://api.telegram.org/bot$(get TELEGRAM_BOT_TOKEN)/getUpdates" 2>/dev/null \
      | python3 -c 'import json,sys
ms=[u["message"] for u in json.load(sys.stdin).get("result",[]) if "message" in u]
if ms: f=ms[-1]["from"]; print(f["id"], f.get("first_name",""))' 2>/dev/null || true)
    if [ -n "$found" ]; then
      read -rp "  Found ${found#* } (user ID ${found%% *}). Use it? [Y/n] " yn || true
      case "$yn" in n*|N*) ;; *) save BB_TELEGRAM_CHAT_ID "${found%% *}"; echo "  saved BB_TELEGRAM_CHAT_ID" ;; esac
    else
      echo "  No message found. Run this script again after messaging the bot."
    fi
  fi
else
  ask BB_TELEGRAM_CHAT_ID "Your Telegram user ID" visible
fi

echo
echo "2. Model and media keys"
ask ANTHROPIC_API_KEY "Anthropic API key"
ask OPENAI_API_KEY "OpenAI API key (optional: without it Claude translates and there are no pictures)"
ask ELEVENLABS_API_KEY "ElevenLabs API key"
ask AWS_ACCESS_KEY_ID "AWS access key ID (audio upload user)"
ask AWS_SECRET_ACCESS_KEY "AWS secret access key"

echo
echo "3. GitHub deploy key"
if have BB_GIT_SSH_KEY_B64; then
  echo "  already saved"
else
  dir=$(mktemp -d)
  ssh-keygen -q -t ed25519 -N '' -C briefberlin-bot -f "$dir/key"
  save BB_GIT_SSH_KEY_B64 "$(base64 < "$dir/key" | tr -d '\n')"
  cp "$dir/key.pub" "$PUB_FILE"
  chmod 644 "$PUB_FILE"
  rm -rf "$dir"
  echo "  generated. The private half is only in $ENV_FILE."
  add="gh repo deploy-key add $PUB_FILE --repo $GITHUB_REPO --allow-write --title briefberlin-bot"
  yn=n
  if command -v gh >/dev/null 2>&1; then
    read -rp "  Register the public half on GitHub now, with write access to $GITHUB_REPO? [Y/n] " yn || true
  fi
  case "$yn" in
    n*|N*) echo "  Register it later with:"; echo "    $add" ;;
    *) $add && echo "  registered" || { echo "  FAILED. Run it yourself:"; echo "    $add"; } ;;
  esac
fi

echo
echo "Saved in $ENV_FILE:"
for name in TELEGRAM_BOT_TOKEN BB_TELEGRAM_CHAT_ID ANTHROPIC_API_KEY ELEVENLABS_API_KEY \
  AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY BB_GIT_SSH_KEY_B64; do
  if have "$name"; then echo "  set      $name"; else echo "  MISSING  $name"; fi
done
if have OPENAI_API_KEY; then echo "  set      OPENAI_API_KEY"; else echo "  not set  OPENAI_API_KEY (optional)"; fi
