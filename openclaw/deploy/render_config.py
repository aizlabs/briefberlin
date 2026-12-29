#!/usr/bin/env python3
"""Writes OpenClaw's config from the template in this folder plus environment variables.

Runs at every boot, so the template in the repo is the source of truth and nothing is
configured by hand on the machine. The output is strict JSON because bb_tg.py reads the
bot token from it with json.load.

Usage: render_config.py TEMPLATE DEST
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

DISCOVERY_AGENT = "briefberlin-discovery"
MAIN_WORKSPACE = "/opt/openclaw/.openclaw/workspace"
DISCOVERY_WORKSPACE = "/opt/openclaw/.openclaw/workspace-discovery"


def render(template: dict, env: dict[str, str]) -> dict:
    config = json.loads(json.dumps(template))
    get = lambda name: env.get(name, "").strip()  # noqa: E731

    if get("OPENCLAW_MODEL"):
        config["agents"]["defaults"]["model"]["primary"] = get("OPENCLAW_MODEL")
    config["gateway"]["bind"] = get("BB_GATEWAY_BIND") or "loopback"

    if get("BB_DISCOVERY") == "1":
        # A second agent that only scores collected reports. It has no channel binding: the
        # scheduler starts its runs, and the chat stays with the main agent.
        agents = config["agents"]
        agents.setdefault("defaults", {})["systemAgent"] = {"agentId": "main"}
        agents["entries"] = {
            # Naming entries moves an unnamed main agent to workspace-main. Keep the folder the
            # entrypoint and the bb skill installer write to.
            "main": {"workspace": MAIN_WORKSPACE},
            DISCOVERY_AGENT: {
                "workspace": DISCOVERY_WORKSPACE,
                "model": {"primary": get("BB_TRIAGE_MODEL") or agents["defaults"]["model"]["primary"],
                          "fallbacks": []},
                "tools": {"allow": ["exec", "read", "write"]},
            },
        }

    token, chat = get("TELEGRAM_BOT_TOKEN"), get("BB_TELEGRAM_CHAT_ID")
    if get("BB_DISCOVERY") == "1" and get("BB_DISCOVERY_CARDS") == "1":
        # The discovery scheduler polls this bot for review-card buttons, and a bot has one
        # reader. The chat agent stays off Telegram here.
        print("[bb-boot] BB_DISCOVERY_CARDS=1: the bot serves review cards only, the chat agent is off Telegram")
        config.pop("channels", None)
        config.pop("bindings", None)
        return config
    if not (token and chat):
        # Without both, the bot must not come up reachable by anyone: leave Telegram out.
        print("[bb-boot] no TELEGRAM_BOT_TOKEN/BB_TELEGRAM_CHAT_ID: Telegram is off")
        config.pop("channels", None)
        config.pop("bindings", None)
        return config

    telegram = config["channels"]["telegram"]
    telegram["botToken"] = token
    telegram["allowFrom"] = [chat]
    url, secret = get("BB_TELEGRAM_WEBHOOK_URL"), get("BB_TELEGRAM_WEBHOOK_SECRET")
    if url:
        if not secret:
            raise SystemExit("BB_TELEGRAM_WEBHOOK_URL is set but BB_TELEGRAM_WEBHOOK_SECRET is not")
        telegram["webhookUrl"] = url
        telegram["webhookSecret"] = secret
    return config


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: render_config.py TEMPLATE DEST", file=sys.stderr)
        return 2
    src, dest = argv
    with open(src, encoding="utf-8") as f:
        config = render(json.load(f), dict(os.environ))
    # Written beside the target and moved into place, so a reader never sees half a file.
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(dest), prefix=".openclaw.json.")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2)
        f.write("\n")
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
