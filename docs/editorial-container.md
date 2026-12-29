# Automatic discovery in one container

The discovery pipeline (collect sources, score reports, dispatch) can run inside the same
image as the Telegram bot (`openclaw/deploy/`). It is off unless `BB_DISCOVERY=1`, so the
bot deployment on Fly is not affected. This replaces the systemd units of
[the host handover](editorial-discovery-handover.md) for a container host.

## What runs

| Part | Host installation | In the container |
|---|---|---|
| Collect sources every 5 minutes | `briefberlin-poll.timer` | `briefberlin-discovery-loop` |
| Dispatch every 5 minutes, and at once after a decision | `briefberlin-dispatch.timer`, `.path` | `briefberlin-discovery-loop` |
| Door for the scoring agent (`claim`, `decide`) | `briefberlin-discovery.socket` | a Unix socket served by the loop |
| Start the scoring agent | OpenClaw cron, every 5 minutes | the loop, only when reports wait |

One process (`scripts/editorial/container_loop.py`) does all four. A tick collects until
nothing is due, starts the scoring agent while unscored reports remain and a run still
makes progress, then dispatches. No model is called when nothing is new.

The schedule is stored per source in SQLite on the volume, and ticks follow the wall
clock. A machine that was off or asleep runs a tick as soon as it is back and collects
every source that became due meanwhile.

The scoring agent is a second OpenClaw agent, `briefberlin-discovery`, with its own
workspace and no chat binding. Its skill files keep their fixed paths through two links in
the image: `/workspace` and `/opt/briefberlin-socket`.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `BB_DISCOVERY` | `0` | `1` starts the scheduler |
| `BB_DISCOVERY_DISPATCH` | `1` | `0` collects and scores only: nothing is dispatched |
| `BB_DISCOVERY_SCORING` | `1` | `0` never starts the scoring agent |
| `BB_TRIAGE_MODEL` | `OPENCLAW_MODEL` | model of the scoring agent, no fallbacks |
| `BB_DISCOVERY_TICK_SECONDS` | `300` | time between ticks |
| `BB_DISCOVERY_AGENT_RUNS` | `4` | most scoring runs in one tick (three reports each) |
| `BB_DISCOVERY_LOOKBACK_HOURS` | `0` (trial compose: `48`) | on a source's first successful check, also take reports from this many hours before; `0` counts only later ones as news |
| `BB_DISCOVERY_SCORE_LIMIT` | `0` (trial compose: `12`) | most reports ever sent to the scoring model, picked at random from those waiting; `0` is no cap. Raise it to score more |
| `BB_DISCOVERY_CARDS` | `0` (trial compose: `1`) | the scheduler owns the bot: it delivers review cards, also the ones observation mode only simulates, and reads their buttons by long polling. A bot has one reader, so the chat agent is then off Telegram. A host with a public address uses the webhook ingress instead and can serve both |
| `BB_DISCOVERY_PREVIEW` | `0` (trial compose: `1`) | in observation mode, a story that would be published is generated and checked as for the live site, then committed to the branch below in the container's own clone. Nothing is pushed. The story leaves the queue with status `previewed`. A failed attempt backs off like a failed live preparation |
| `BB_PREVIEW_BRANCH` | `discovery-preview` | the local branch previews are committed to; `main` is refused |
| `BB_PREVIEW_TRANSLATION_MODEL` | `claude-sonnet-5-5` | translation model for previews when no `OPENAI_API_KEY` is set. With an OpenAI key the normal models are used and the illustration is attempted; audio is never made for a preview |
| `BB_COLLECT_HOST_GAP` | `1.0` | least seconds between two requests to the same site |
| `BB_FEED_TEASER_BELOW` | `800` | a feed entry with less text than this is a teaser: its own page is read for the full release |
| `BB_MIN_EVIDENCE_CHARS` | `800` | a report with less text than this is stored but never sent to the scoring model |
| `BB_CODE_REMOTE`, `BB_CODE_REF` | unset | run code from another git remote and ref (trials) |

Dispatch starts in observe mode (`dispatch-mode`), which decides and sends review cards
but never reserves, generates or pushes a story.

## Trial on a laptop

```sh
BB_HOST_GIT_DIR=/path/to/briefberlin/.git \
  docker compose -f openclaw/deploy/docker-compose.discovery.yml up -d --build
```

- Keys live in `~/.config/briefberlin/discovery.env`, outside the checkout, so they survive
  deleting a worktree or branch. Run `openclaw/deploy/discovery-keys` and copy the values one
  after another: it recognizes `ANTHROPIC_API_KEY`, `TELEGRAM_BOT_TOKEN` and
  `BB_TELEGRAM_CHAT_ID` on the clipboard and stores them without printing them. Use a
  **separate test bot**: one token cannot serve two running bots. `BB_DISCOVERY_ENV` names
  another file.
- Give it no `BB_GIT_SSH_KEY_B64`. The clone is then read-only and nothing can reach the
  live site.
- The compose file mounts the host checkout's `.git` read-only and runs the branch named by
  `BB_CODE_REF`, because the discovery code is not on `main` yet. Commit before restarting:
  the container only sees committed code.
- The published archive is read from `origin/main` on GitHub and the live sitemap.

Look at what it found:

```sh
docker compose -f openclaw/deploy/docker-compose.discovery.yml exec discovery discovery-ctl report
docker compose -f openclaw/deploy/docker-compose.discovery.yml exec discovery discovery-ctl log
docker compose -f openclaw/deploy/docker-compose.discovery.yml exec discovery discovery-ctl triage-status
```

## Reading a preview

    openclaw/deploy/discovery-preview --show

copies the container's preview branch into the local branch of the same name and prints the
newest articles. `discovery-ctl preview-status` lists what was written or failed, and
`discovery-ctl preview-retry STORY` lets a failed one run again on the next tick. Moving a
preview to `main` is a separate, manual step.

## Not in the container yet

- **Review cards and the chat agent on one bot.** With `BB_DISCOVERY_CARDS=1` the scheduler
  polls the bot for button presses, so the chat agent is off Telegram. Serving both needs the
  webhook ingress (`briefberlin-telegram-ingress`) in front of OpenClaw, on a host with a
  public address.
- **Publishing.** The publisher pushes to `origin main` and then verifies the live site.
  A local preview needs a sandbox remote and a preview verifier. Keep dispatch in observe
  mode until then.
- **Separation.** On a host the scoring agent is sandboxed and reaches only the socket. In
  one container it runs as the same user as the database. Tighten this before a
  production deployment (a second container sharing only the socket directory).
- **Manual and automatic work side by side.** Articles published by hand through the bot
  reach the dispatcher only through the archive refresh from `origin/main`.
