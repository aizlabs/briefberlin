"""Scheduler for the single-container deployment.

One process stands in for the systemd units of the host installation: the poll timer, the
dispatch timer, the dispatch wake path and the discovery socket. The schedule itself lives
in SQLite (each endpoint's next due time), so a machine that was off or asleep catches up
on its next tick: ticks follow the wall clock, not a count of sleeps.

The model is only started when unscored reports are waiting.
"""

import argparse
import fcntl
import json
import os
import secrets
import shlex
import socketserver
import subprocess
import sys
import threading
import time
import uuid
from contextlib import closing
from pathlib import Path

import yaml

from . import discovery_host, dispatch, preview, publication_host, review, review_telegram, triage
from .archive import set_setting, setting, sync_archive
from .db import ROOT, connect
from .inventory import DEFAULT_REGISTRY
from .registry import sync_registry

ERRORS = (ValueError, OSError, KeyError, subprocess.SubprocessError)
AGENT_MESSAGE = ("Run the briefberlin-discovery skill once: read "
                 "/workspace/skills/briefberlin-suite/briefberlin-discovery/SKILL.md and follow it.")


def log(event, **fields):
    print(json.dumps({"at": int(time.time()), "event": event, **fields}, ensure_ascii=False), flush=True)


class Settings:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.tick_seconds = int(env.get("BB_DISCOVERY_TICK_SECONDS", "300"))
        self.poll_rounds = int(env.get("BB_DISCOVERY_POLL_ROUNDS", "20"))
        self.agent_runs = int(env.get("BB_DISCOVERY_AGENT_RUNS", "4"))
        # How far back a source's first successful check reaches. 0: only reports published
        # after that check count as news.
        self.lookback_hours = int(env.get("BB_DISCOVERY_LOOKBACK_HOURS", "0"))
        self.agent_timeout = int(env.get("BB_DISCOVERY_AGENT_TIMEOUT", "1200"))
        self.agent = env.get("BB_DISCOVERY_AGENT", "briefberlin-discovery")
        self.cli = shlex.split(env.get("BB_OPENCLAW_CLI", "node /app/openclaw.mjs"))
        self.dispatch = env.get("BB_DISCOVERY_DISPATCH", "1").strip() == "1"
        self.scoring = env.get("BB_DISCOVERY_SCORING", "1").strip() == "1"
        # The loop itself talks to the review bot: it polls for button presses and, in
        # observation mode, delivers the cards that mode only simulates.
        self.cards = env.get("BB_DISCOVERY_CARDS", "0").strip() == "1"
        # Write what observation would publish to a local branch. Nothing is pushed.
        self.preview = preview.enabled(env)
        self.socket = Path(env.get("BB_DISCOVERY_SOCKET", "/opt/briefberlin-socket/discovery.sock"))
        if not 30 <= self.tick_seconds <= 86400 or not 1 <= self.poll_rounds <= 100:
            raise ValueError("tick must be 30..86400 seconds and poll rounds 1..100")
        if not 0 <= self.agent_runs <= 20 or not 60 <= self.agent_timeout <= 7200:
            raise ValueError("agent runs must be 0..20 and its timeout 60..7200 seconds")
        if not 0 <= self.lookback_hours <= 48:
            raise ValueError("lookback must be 0..48 hours")
        # Most reports ever sent to the scoring model, chosen at random. 0: no cap.
        self.score_limit = int(env.get("BB_DISCOVERY_SCORE_LIMIT", "0"))
        if not 0 <= self.score_limit <= 100000:
            raise ValueError("score limit must be 0..100000")


# --- one-time and per-boot preparation -------------------------------------------------

def write_private(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    path.chmod(0o600)


def ensure_review_key():
    path = Path(os.environ["BRIEFBERLIN_REVIEW_KEY_FILE"])
    if not path.exists():
        write_private(path, secrets.token_bytes(32))
    return path


def write_policy():
    """Repo policy plus the one editor this container may send review cards to."""
    target = Path(os.environ["BRIEFBERLIN_EDITORIAL_POLICY"])
    data = yaml.safe_load((ROOT / "config/editorial_policy.yaml").read_text())
    chat_file = publication_host.telegram_target()
    allow = []
    if chat_file.exists():
        chat = chat_file.read_text().strip()
        # In a private chat the conversation ID is the editor's own user ID.
        allow.append(review.identity(dict(transport="telegram", account=os.environ["BB_TELEGRAM_ACCOUNT"],
                                          conversation=chat, sender=chat)))
    data["editor_allowlist"] = allow
    write_private(target, yaml.safe_dump(data, sort_keys=True).encode())
    dispatch.Policy.load()
    return len(allow)


def refresh_archive(conn, *, bootstrap=False):
    """Published editions on fetched main, checked against the live sitemap."""
    root = publication_host.state_dir(conn)
    if not bootstrap:
        return publication_host.refresh_archive(conn, root)
    with publication_host.locked(root, "archive"):
        directory = root / "archive"
        if directory.exists():
            publication_host.cleanup(directory)
        try:
            tree = publication_host.checkout(directory)
            return sync_archive(conn, output=tree / "output", bootstrap_epoch=int(time.time()))
        finally:
            if directory.exists():
                publication_host.cleanup(directory)


def prepare(conn):
    ensure_review_key()
    editors = write_policy()
    sync_registry(conn, Path(os.environ.get("BB_SOURCE_REGISTRY", DEFAULT_REGISTRY)))
    first = setting(conn, "archive_bootstrapped") is None
    archive = refresh_archive(conn, bootstrap=first)
    return {"editors": editors, "archive_ready": bool(archive.get("ready")), "first_boot": first,
            "archive_issues": len(archive.get("issues", [])), "mode": setting(conn, "dispatch_mode")}


# --- the steps of one tick ----------------------------------------------------------------

def poll_until_caught_up(conn, rounds, poll=discovery_host.poll):
    """Each poll takes a bounded batch, oldest due first. Repeat until nothing is due."""
    totals = {"rounds": 0, "endpoints": 0, "new_revisions": 0, "with_errors": 0, "paused": False}
    for _ in range(rounds):
        result = poll(conn)
        if result.get("paused"):
            totals["paused"] = True
            break
        batch = result.get("endpoints", [])
        if not batch:
            break
        totals["rounds"] += 1
        totals["endpoints"] += len(batch)
        totals["new_revisions"] += sum(row.get("new_revisions", 0) for row in batch)
        totals["with_errors"] += sum(1 for row in batch if row.get("errors"))
    return totals


def waiting(conn):
    state = triage.status(conn)
    return state["unprocessed"] if state["archive_ready"] else 0


def run_agent(settings):
    command = [*settings.cli, "agent", "--agent", settings.agent, "--session-id", str(uuid.uuid4()),
               "--message", AGENT_MESSAGE, "--timeout", str(settings.agent_timeout)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=settings.agent_timeout + 60)
    return result.returncode


def score(conn, settings, agent=run_agent):
    """Start the model only while reports wait, and stop as soon as a run makes no progress."""
    before = waiting(conn)
    runs = 0
    while before and runs < settings.agent_runs:
        code = agent(settings)
        runs += 1
        after = waiting(conn)
        if code or after >= before:
            return {"runs": runs, "waiting": after, "stalled": True, "exit": code}
        before = after
    return {"runs": runs, "waiting": before, "stalled": False}


def dispatch_once(conn, settings=None):
    result = discovery_host.dispatch_cycle(conn)
    card = result.get("card") or {}
    waiting = result.get("state") in {"review", "awaiting-editor"}
    if settings and settings.cards and waiting and card.get("mode") == "observe":
        # Observation never delivers by itself. Show the editor what a live run would send.
        # A card that is already in the chat is not sent again.
        result["outbox"] = review_telegram.send_pending(conn, observation=card["request_id"])
    if settings and settings.preview and result.get("state") == "would-publish":
        result["preview"] = preview.write(conn, publication_host.state_dir(conn), result["story_id"],
                                          result["evidence_version"])
    return result


def watch_buttons(stop, *, poll=review_telegram.poll_controls, pause=15):
    """Apply button presses as they arrive. A failure waits and tries again."""
    offset = 0
    with closing(connect()) as conn:
        while not stop.is_set():
            try:
                offset = poll(conn, offset, os.environ.get("BB_TELEGRAM_ACCOUNT", "default"))
            except Exception as exc:  # noqa: BLE001 - this thread must outlive any single failure
                log("buttons", error=f"{type(exc).__name__}: {str(exc)[:300]}")
                stop.wait(pause)


def tick(conn, settings, *, agent=run_agent, poll=None):
    """Collect, score, dispatch. A failed step is reported and does not stop the later ones."""
    report = {}
    if poll is None:
        def poll(c):
            return discovery_host.poll(c, settings.lookback_hours)
    steps = [("poll", lambda: poll_until_caught_up(conn, settings.poll_rounds, poll))]
    if not settings.dispatch:
        # The dispatch cycle refreshes the archive itself. Without it, scoring still needs
        # current live stories to compare against.
        steps.append(("archive", lambda: {"ready": bool(refresh_archive(conn).get("ready"))}))
    if settings.scoring:
        steps.append(("score", lambda: score(conn, settings, agent)))
    if settings.dispatch:
        steps.append(("dispatch", lambda: dispatch_once(conn, settings)))
    for name, step in steps:
        try:
            report[name] = step()
        except ERRORS as exc:
            report[name] = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    return report


def report(conn, limit=40):
    """What the trial has found so far, newest first. Read-only."""
    stories = [dict(row) for row in conn.execute("""SELECT s.id,s.status,s.model_score,s.editor_score,
        s.title,s.place,s.event_date,s.updated_at,
        (SELECT e.url FROM story_evidence e WHERE e.story_id=s.id ORDER BY e.recorded_at LIMIT 1) AS url
        FROM stories s WHERE s.status<>'live' ORDER BY s.updated_at DESC LIMIT ?""", (limit,))]
    endpoints = conn.execute("""SELECT count(*),sum(p.last_success IS NOT NULL),sum(p.failures>0)
        FROM endpoints e JOIN poll_state p ON p.endpoint_id=e.id AND p.generation=e.generation
        WHERE e.active=1""").fetchone()
    return {"mode": setting(conn, "dispatch_mode"), "waiting_for_score": waiting(conn),
            "endpoints": {"active": endpoints[0], "collected": endpoints[1] or 0, "failing": endpoints[2] or 0},
            "stories": stories}


# --- the scoped socket the scoring agent talks to ---------------------------------------

class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        raw = self.rfile.readline(discovery_host.MAX_REQUEST + 1)
        self.wfile.write(json.dumps(discovery_host.respond(raw)).encode() + b"\n")


class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True


def serve(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    previous = os.umask(0o177)
    try:
        server = Server(str(path), Handler)
    finally:
        os.umask(previous)
    threading.Thread(target=server.serve_forever, name="discovery-socket", daemon=True).start()
    return server


# --- the loop ---------------------------------------------------------------------------------

def try_prepare(conn, settings):
    """Needs the network (fetch, sitemap). Until it succeeds, every tick tries again."""
    try:
        set_setting(conn, "score_limit", settings.score_limit)
        conn.commit()
        log("prepared", dispatch=settings.dispatch, scoring=settings.scoring,
            score_limit=settings.score_limit, **prepare(conn))
        return True
    except ERRORS as exc:
        log("prepare-failed", error=f"{type(exc).__name__}: {str(exc)[:300]}")
        return False


def run(settings, stop, *, agent=run_agent, clock=time.time, prepared=False):
    next_tick = 0.0
    while not stop.is_set():
        now = clock()
        with closing(connect()) as conn:
            wake = publication_host.state_dir(conn) / "dispatch.wake"
            if now >= next_tick:
                next_tick = now + settings.tick_seconds
                prepared = prepared or try_prepare(conn, settings)
                if prepared:
                    log("tick", **tick(conn, settings, agent=agent))
            elif settings.dispatch and wake.exists():
                try:
                    log("wake", dispatch=dispatch_once(conn, settings))
                except ERRORS as exc:
                    log("wake", error=f"{type(exc).__name__}: {str(exc)[:300]}")
        stop.wait(10)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once", action="store_true", help="prepare, run a single tick and exit")
    parser.add_argument("--report", action="store_true", help="print scored stories and source health")
    args = parser.parse_args(argv)
    os.umask(0o077)
    if args.report:
        with closing(connect()) as conn:
            print(json.dumps(report(conn), ensure_ascii=False, indent=1))
        return 0
    settings = Settings()
    with closing(connect()) as conn:
        root = publication_host.state_dir(conn)
        lock = (root / "loop.lock").open("a+b")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("another discovery loop already runs on this database", file=sys.stderr)
            return 1
        prepared = try_prepare(conn, settings)
    server = serve(settings.socket)
    stop = threading.Event()
    try:
        if args.once:
            if not prepared:
                return 1
            with closing(connect()) as conn:
                log("tick", **tick(conn, settings))
            return 0
        import signal

        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        if settings.cards and settings.dispatch:
            threading.Thread(target=watch_buttons, args=(stop,), daemon=True, name="buttons").start()
        run(settings, stop, prepared=prepared)
        return 0
    finally:
        server.shutdown()
        settings.socket.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
