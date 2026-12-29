"""The single-container scheduler: catch-up polling, model runs on demand, scoped socket."""

import json
import subprocess
import sys
import tempfile
import threading
from contextlib import closing
from pathlib import Path

import pytest

from scripts.editorial import container_loop, dispatch, review_telegram, triage
from scripts.editorial.archive import set_setting
from scripts.editorial.db import connect
from tests.test_editorial_triage import ingest

CLIENT = Path(__file__).resolve().parents[1] / "openclaw/skills/briefberlin-discovery/scripts/bb-discovery"


@pytest.fixture
def db(tmp_path, monkeypatch):
    path = tmp_path / "state" / "editorial.sqlite3"
    monkeypatch.setenv("BRIEFBERLIN_EDITORIAL_DB", str(path))
    monkeypatch.setenv("BB_TRIAGE_MODEL", "test-provider/test-model")
    with closing(connect(path)) as conn:
        set_setting(conn, "archive_ready", 1)
        yield conn


def settings(**env):
    return container_loop.Settings({"BB_DISCOVERY_SOCKET": "/unused", **env})


def test_settings_reject_unbounded_values():
    assert settings().tick_seconds == 300 and settings().dispatch and settings().scoring
    assert not settings(BB_DISCOVERY_DISPATCH="0").dispatch
    assert settings().lookback_hours == 0 and settings(BB_DISCOVERY_LOOKBACK_HOURS="48").lookback_hours == 48
    for bad in ({"BB_DISCOVERY_TICK_SECONDS": "5"}, {"BB_DISCOVERY_AGENT_RUNS": "99"},
                {"BB_DISCOVERY_POLL_ROUNDS": "0"}, {"BB_DISCOVERY_AGENT_TIMEOUT": "1"},
                {"BB_DISCOVERY_LOOKBACK_HOURS": "72"}):
        with pytest.raises(ValueError):
            settings(**bad)


def test_poll_repeats_until_nothing_is_due():
    batches = [[{"new_revisions": 2}, {"new_revisions": 0, "errors": ["x"]}], [{"new_revisions": 1}], []]
    calls = []

    def poll(conn):
        calls.append(1)
        return {"paused": False, "endpoints": batches[len(calls) - 1]}

    totals = container_loop.poll_until_caught_up(None, 20, poll)
    assert totals == {"rounds": 2, "endpoints": 3, "new_revisions": 3, "with_errors": 1, "paused": False}
    assert len(calls) == 3
    # A backlog larger than the round limit is left for the next tick.
    assert container_loop.poll_until_caught_up(None, 2, lambda c: {"endpoints": [{}]})["rounds"] == 2
    assert container_loop.poll_until_caught_up(None, 5, lambda c: {"paused": True, "endpoints": []})["paused"]


def test_model_runs_only_while_reports_wait_and_progress(db):
    runs = []

    def idle(cfg):
        runs.append("idle")
        return 0

    assert container_loop.score(db, settings(), idle) == {"runs": 0, "waiting": 0, "stalled": False}
    assert not runs
    ingest(db, 1)
    ingest(db, 2)
    # A run that scores nothing must not be repeated: it would only spend tokens.
    assert container_loop.score(db, settings(), idle) == {"runs": 1, "waiting": 2, "stalled": True, "exit": 0}

    def scores_one(cfg):
        revision = db.execute("""SELECT i.revision_id FROM editorial_inputs i LEFT JOIN triage_cases c
            USING(revision_id) WHERE c.state IS NULL LIMIT 1""").fetchone()[0]
        db.execute("INSERT INTO triage_cases(revision_id,state) VALUES(?,'done')", (revision,))
        return 0

    assert container_loop.score(db, settings(), scores_one) == {"runs": 2, "waiting": 0, "stalled": False}
    ingest(db, 3)
    assert container_loop.score(db, settings(), lambda cfg: 1)["exit"] == 1


def test_reports_do_not_wait_before_the_archive_is_ready(db):
    ingest(db, 1)
    set_setting(db, "archive_ready", 0)
    assert container_loop.waiting(db) == 0


def test_tick_keeps_going_after_a_failed_step(db, monkeypatch):
    def broken(conn):
        raise OSError("network down")

    monkeypatch.setattr(container_loop, "dispatch_once", lambda conn, cfg: {"state": "idle"})
    report = container_loop.tick(db, settings(), agent=lambda cfg: 0, poll=broken)
    assert report["poll"] == {"error": "OSError: network down"}
    assert report["score"]["runs"] == 0 and report["dispatch"] == {"state": "idle"}
    # Without dispatch nothing can be published; the archive is refreshed for scoring instead.
    monkeypatch.setattr(container_loop, "refresh_archive", lambda conn: {"ready": True})
    quiet = container_loop.tick(db, settings(BB_DISCOVERY_DISPATCH="0"), agent=lambda cfg: 0,
                                poll=lambda conn: {"endpoints": []})
    assert "dispatch" not in quiet and quiet["archive"] == {"ready": True}


def test_loop_follows_the_wall_clock(db, monkeypatch):
    """After a machine was off, the first check sees the due time has passed and ticks at once."""
    times = iter([1000.0, 1010.0, 1020.0, 9000.0])
    ticks = []
    stop = threading.Event()

    def clock():
        try:
            return next(times)
        except StopIteration:
            stop.set()
            return 9000.0

    monkeypatch.setattr(container_loop, "tick", lambda conn, cfg, agent=None: ticks.append(1) or {})
    monkeypatch.setattr(stop, "wait", lambda seconds: None)
    container_loop.run(settings(BB_DISCOVERY_DISPATCH="0"), stop, clock=clock, prepared=True)
    assert len(ticks) == 2


def test_policy_allows_exactly_the_configured_chat(db, tmp_path, monkeypatch):
    target = tmp_path / "chat"
    target.write_text("4242\n")
    monkeypatch.setenv("BB_TELEGRAM_TARGET", str(target))
    monkeypatch.setenv("BB_TELEGRAM_ACCOUNT", "default")
    monkeypatch.setenv("BRIEFBERLIN_EDITORIAL_POLICY", str(tmp_path / "private" / "policy.yaml"))
    monkeypatch.setenv("BRIEFBERLIN_REVIEW_KEY_FILE", str(tmp_path / "private" / "review.key"))
    assert container_loop.write_policy() == 1
    policy = dispatch.Policy.load()
    assert policy.editor_allowlist == ["telegram/default/4242/4242"]
    assert review_telegram.route(policy) == ("default", "4242")
    key = container_loop.ensure_review_key()
    first = key.read_bytes()
    assert len(first) == 32 and key.stat().st_mode & 0o077 == 0
    assert container_loop.ensure_review_key().read_bytes() == first
    target.unlink()
    assert container_loop.write_policy() == 0


def test_agent_client_reaches_only_claim_and_decide(db):
    # macOS limits socket paths to about 100 characters, so not under pytest's tmp_path.
    with tempfile.TemporaryDirectory(prefix="bb-", dir="/tmp") as short:
        path = Path(short) / "s" / "discovery.sock"
        server = container_loop.serve(path)
        try:
            assert path.stat().st_mode & 0o177 == 0

            def call(*args, data=None):
                return subprocess.run([sys.executable, str(CLIENT), *args], input=data, capture_output=True,
                                      text=True, timeout=30, env={"BB_DISCOVERY_SOCKET": str(path)})

            empty = call("claim", "run-1")
            assert empty.returncode == 0 and json.loads(empty.stdout) == {"state": "empty"}
            ingest(db, 1)
            claimed = json.loads(call("claim", "run-2").stdout)
            assert claimed["state"] == "claimed" and claimed["source"]["revision_id"] == 1
            refused = call("decide", "0" * 32, data="{}")
            assert refused.returncode != 0 and "unknown triage capability" in refused.stderr
        finally:
            server.shutdown()


def test_bot_config_gains_a_scoring_agent_only_when_discovery_is_on():
    import importlib.util

    deploy = Path(__file__).resolve().parents[1] / "openclaw/deploy"
    spec = importlib.util.spec_from_file_location("render_config", deploy / "render_config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    template = json.loads((deploy / "openclaw.template.json").read_text())
    keys = {"TELEGRAM_BOT_TOKEN": "1:x", "BB_TELEGRAM_CHAT_ID": "4242"}
    assert "entries" not in module.render(template, keys)["agents"]
    config = module.render(template, {**keys, "BB_DISCOVERY": "1", "BB_TRIAGE_MODEL": "p/m"})
    scoring = config["agents"]["entries"]["briefberlin-discovery"]
    assert scoring["model"] == {"primary": "p/m", "fallbacks": []}
    assert scoring["tools"]["allow"] == ["exec", "read", "write"]
    # The chat stays with the main agent, and no binding routes messages to the scoring agent.
    assert config["agents"]["defaults"]["systemAgent"] == {"agentId": "main"}
    assert config["agents"]["entries"]["main"] == {"workspace": "/opt/openclaw/.openclaw/workspace"}
    assert [b["agentId"] for b in config["bindings"]] == ["main"]


def test_score_limit_caps_reports_sent_to_the_model(db):
    for number in range(1, 6):
        ingest(db, number)
    assert container_loop.waiting(db) == 5
    set_setting(db, "score_limit", 2)
    assert container_loop.waiting(db) == 2
    for _ in range(4):
        if triage.claim(db, owner="test")["state"] != "claimed":
            break
        db.execute("UPDATE triage_cases SET state='done'")
        db.execute("UPDATE triage_leases SET state='done'")
    assert db.execute("SELECT count(*) FROM triage_cases").fetchone()[0] == 2
    assert container_loop.waiting(db) == 0 and triage.claim(db, owner="test") == {"state": "empty"}
    set_setting(db, "score_limit", 3)
    assert container_loop.waiting(db) == 1


def test_button_presses_are_applied_acknowledged_and_skipped_past(db, monkeypatch):
    calls, seen = [], []
    updates = [{"update_id": 7, "callback_query": {"id": "q1", "data": "bb-review:" + "a" * 32,
                                                   "message": {"message_id": 5, "chat": {"id": 42}}}},
               {"update_id": 8, "callback_query": {"id": "q2", "data": "other"}}]

    def call(method, body, **_):
        calls.append((method, body))
        if method == "sendMessage":
            raise OSError("lost acknowledgement")
        return updates if method == "getUpdates" else True

    monkeypatch.setattr(review_telegram, "answer", lambda conn, update, account: seen.append(account) or "ok")
    assert review_telegram.poll_controls(db, 0, "default", call=call) == 9
    assert seen == ["default"]
    assert [m for m, _ in calls] == ["getUpdates", "answerCallbackQuery", "sendMessage"]
    assert calls[0][1]["allowed_updates"] == ["callback_query"] and calls[1][1]["callback_query_id"] == "q1"
    # An unknown or foreign control never reaches the database as a decision.
    monkeypatch.undo()
    assert review_telegram.answer(db, updates[0], "default").startswith("This control is unavailable")


def test_observation_cards_are_delivered_only_when_the_loop_owns_the_bot(db, monkeypatch):
    sent = []
    cycle = {"state": "review", "card": {"request_id": "r1", "mode": "observe"}}
    monkeypatch.setattr(container_loop.discovery_host, "dispatch_cycle", lambda conn: dict(cycle))
    monkeypatch.setattr(review_telegram, "send_pending",
                        lambda conn, observation=None: sent.append(observation) or {"state": "sent"})
    assert "outbox" not in container_loop.dispatch_once(db, settings())
    assert container_loop.dispatch_once(db, settings(BB_DISCOVERY_CARDS="1"))["outbox"] == {"state": "sent"}
    cycle["state"] = "awaiting-editor"  # a card created earlier and still unanswered
    assert "outbox" in container_loop.dispatch_once(db, settings(BB_DISCOVERY_CARDS="1"))
    sent.pop()
    cycle["card"]["mode"] = "live"  # a live card is delivered by the dispatch cycle itself
    assert "outbox" not in container_loop.dispatch_once(db, settings(BB_DISCOVERY_CARDS="1"))
    assert sent == ["r1"]


def test_card_mode_keeps_the_chat_agent_off_the_bot():
    import importlib.util
    spec = importlib.util.spec_from_file_location("render_config", "openclaw/deploy/render_config.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    template = json.loads(Path("openclaw/deploy/openclaw.template.json").read_text())
    env = {"TELEGRAM_BOT_TOKEN": "1:x", "BB_TELEGRAM_CHAT_ID": "42", "BB_DISCOVERY": "1"}
    assert "channels" in module.render(json.loads(json.dumps(template)), env)
    assert "channels" not in module.render(json.loads(json.dumps(template)), {**env, "BB_DISCOVERY_CARDS": "1"})
