"""Retries in the bot's Telegram sender (openclaw/skills/briefberlin/scripts/bb_tg.py)."""
import importlib.util
import io
import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "openclaw/skills/briefberlin/scripts/bb_tg.py"


@pytest.fixture
def bb_tg(monkeypatch):
    spec = importlib.util.spec_from_file_location("bb_tg", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.time, "sleep", lambda _seconds: None)
    return module


def _answers(monkeypatch, bb_tg, outcomes):
    """Makes urlopen raise or return each outcome in turn; returns the call counter."""
    calls = []

    def fake_urlopen(request, timeout):
        calls.append(timeout)
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return io.BytesIO(json.dumps(outcome).encode())

    monkeypatch.setattr(bb_tg.urllib.request, "urlopen", fake_urlopen)
    return calls


REQUEST = urllib.request.Request("https://api.telegram.org/botX/sendMessage", data=b"{}")
OK = {"ok": True, "result": {"message_id": 7}}


def test_retries_connection_failures_then_succeeds(monkeypatch, bb_tg):
    calls = _answers(monkeypatch, bb_tg, [urllib.error.URLError("timed out"), TimeoutError(), OK])
    assert bb_tg._request(REQUEST, timeout=10) == OK
    assert len(calls) == 3


def test_gives_up_after_all_attempts(monkeypatch, bb_tg):
    calls = _answers(monkeypatch, bb_tg, [urllib.error.URLError("timed out")] * bb_tg.ATTEMPTS)
    with pytest.raises(RuntimeError, match="unreachable after"):
        bb_tg._request(REQUEST, timeout=10)
    assert len(calls) == bb_tg.ATTEMPTS


def test_does_not_retry_an_answer_from_telegram(monkeypatch, bb_tg):
    refused = urllib.error.HTTPError(
        REQUEST.full_url, 400, "Bad Request", {}, io.BytesIO(b'{"description": "chat not found"}')
    )
    calls = _answers(monkeypatch, bb_tg, [refused, OK])
    with pytest.raises(RuntimeError, match="HTTP 400: chat not found"):
        bb_tg._request(REQUEST, timeout=10)
    assert len(calls) == 1
