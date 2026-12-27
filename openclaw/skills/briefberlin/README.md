# BriefBerlin OpenClaw skill

The Telegram workflow the OpenClaw bot runs: paste an article → **Generate** → preview →
**Publish** or **Discard**. Nothing reaches GitHub until Publish.

| File | Role |
|---|---|
| `SKILL.md` | Instructions the OpenClaw agent follows |
| `scripts/bb` | `generate`, `preview`, `publish`, `discard`, `status` |
| `scripts/bb_tg.py` | Sends messages and buttons straight to the Telegram chat |
| `scripts/bb_preview.py` | Sends the A2/B1 article text for review |
| `scripts/bb_report.py` | Turns a failed run's log into a short report |
| `scripts/bb_watch.sh` | Messages again when GitHub Pages has deployed |
| `scripts/bb_setkey` | Saves API keys into the bot's `.env` at a hidden prompt |

## Behaviour

- **Generate** runs `briefberlin-manual --environment production --provider anthropic`
  (Opus writes, adapts and grades; Terra translates). `BB_PROVIDER=openai` uses Terra only.
- **Publish** narrates both approved posts with ElevenLabs, uploads the MP3s to
  `briefberlin-audio-prod/articles/`, then commits and pushes. If audio fails, the posts
  still go live and the Telegram message says so. `BB_AUDIO=0` turns audio off.

## Secrets (never in this repo)

- The Telegram bot token stays in OpenClaw's config and is only read by `bb_tg.py`.
- Keys live in `/opt/openclaw/work/briefberlin/.env`: `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`,
  `ELEVENLABS_API_KEY`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`. The AWS user may only
  `s3:PutObject`/`s3:AbortMultipartUpload` on `briefberlin-audio-prod/articles/*`.
  `OPENAI_API_KEY` is optional: without it `claude-sonnet-5-5` translates and posts get no
  picture.
- Save or replace a key (the account has no login shell, hence `--exec`):

  ```powershell
  wsl.exe -d Ubuntu -u openclaw --exec /bin/bash /opt/openclaw/.openclaw/workspace/skills/briefberlin/scripts/bb_setkey ELEVENLABS_API_KEY
  ```

## Install or update on the bot

The running copy lives in OpenClaw's workspace. After changing files here and pushing:

```bash
openclaw/skills/briefberlin/install.sh
```

Run it as the `openclaw` user from the bot's clone (`/opt/openclaw/work/briefberlin`).
It copies these files into `/opt/openclaw/.openclaw/workspace/skills/briefberlin/` and
keeps the previous copy as `*.prev`.
