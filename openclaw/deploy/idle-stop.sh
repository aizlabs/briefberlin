#!/bin/bash
# Stops the gateway when the bot has had nothing to do for a while, so a host that bills by
# running time (Fly.io) costs nothing between articles. The next Telegram message starts
# the machine again. Started by entrypoint.sh only when BB_IDLE_STOP_MINUTES is set.
#
# Usage: idle-stop.sh GATEWAY_PID MINUTES MARKER_FILE
#
# Busy means: a bb command, the pipeline or the deploy watcher is running, or the agent
# wrote to its run log since the last check. An article waiting for Publish/Discard does
# not count: its state is on the volume and survives the stop.
set -u
pid=$1
minutes=$2
marker=$3
limit=$((minutes * 60))
RUNS=$HOME/.openclaw/agents

busy() { pgrep -f 'skills/briefberlin/scripts/bb|briefberlin-(manual|audio-post)' >/dev/null; }
# Newest write to any agent run log, in seconds since the epoch (empty if there is none).
last_agent_write() {
  find "$RUNS" -type f -path '*trajectories*' -printf '%T@\n' 2>/dev/null | sort -n | tail -1 | cut -d. -f1
}

last=$(date +%s)  # the boot itself counts as activity
while kill -0 "$pid" 2>/dev/null; do
  sleep "${BB_IDLE_CHECK_SECONDS:-30}"
  now=$(date +%s)
  if busy; then
    last=$now
    continue
  fi
  written=$(last_agent_write)
  if [ -n "$written" ] && [ "$written" -gt "$last" ]; then last=$written; fi
  if [ $((now - last)) -ge "$limit" ]; then
    echo "[bb-idle] nothing to do for $minutes minutes, stopping"
    : > "$marker"
    kill -TERM "$pid" 2>/dev/null
    exit 0
  fi
done
