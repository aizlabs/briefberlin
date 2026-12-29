"""Preview publishing: observation's choice is written to a local branch and never pushed."""

import time

import pytest

from scripts.editorial import container_loop, dispatch, preview
from scripts.editorial import publication_files as files
from scripts.editorial import publication_host as host
from tests.test_editorial_dispatch import P, story
from tests.test_editorial_publication import db, edition, isolate_host_environment, tree  # noqa: F401


@pytest.fixture
def desk(db, tree, monkeypatch):  # noqa: F811
    """An observing trial with one story that would be published at once."""
    monkeypatch.setattr(host, "REPO", tree)
    monkeypatch.setattr(host, "fetch", lambda: files.git(tree, "rev-parse", "main").decode().strip())
    monkeypatch.setattr(dispatch.Policy, "load", classmethod(lambda cls: P))
    monkeypatch.setattr(preview, "notify", lambda text: True)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    now = int(time.time())
    dispatch.configure(db, mode="observe", now=now)
    db.execute("UPDATE settings SET value='0' WHERE key='dispatch_requires_archive'")
    story(db, "story-one", 9, now=now)
    return db


def generated(calls):
    def child(checkout, args, log, **kwargs):
        calls.append(kwargs.get("extra"))
        story_id = args[args.index("--story-id") + 1]
        edition(checkout, "A2", story_id=story_id)
        edition(checkout, "B1", story_id=story_id)
        return 0
    return child


def test_would_publish_story_is_committed_to_the_branch_only(desk, tree, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(host, "child", generated(calls))
    main = files.git(tree, "rev-parse", "main")
    decision = dispatch.tick(desk)
    assert decision["state"] == "would-publish"
    result = preview.write(desk, host.state_dir(desk), decision["story_id"], decision["evidence_version"])
    assert result["state"] == "written" and len(result["posts"]) == 2
    assert files.git(tree, "rev-parse", "discovery-preview").decode().strip() == result["commit"]
    assert files.git(tree, "rev-parse", "main") == main  # the live branch never moves
    assert files.git(tree, "rev-parse", result["commit"] + "^") == main
    assert not files.git(tree, "remote")  # there is nowhere to push to, and nothing tried
    # Without an OpenAI key the translation runs on a Claude model.
    assert calls == [{"LLM_TRANSLATION_MODEL": "claude-sonnet-5-5"}]
    assert desk.execute("SELECT status FROM stories WHERE id='story-one'").fetchone()[0] == "previewed"
    assert dispatch.tick(desk)["state"] != "would-publish"
    assert preview.status(desk)[0]["state"] == "written"
    assert not (host.state_dir(desk) / "worker").exists() or not list((host.state_dir(desk) / "worker").iterdir())
    again = preview.write(desk, host.state_dir(desk), "story-one", 1)
    assert again["state"] == "already-written" and calls == calls[:1]


def test_failed_generation_backs_off_and_leaves_no_branch(desk, tree, monkeypatch):  # noqa: F811
    monkeypatch.setattr(host, "child", lambda *a, **k: 1)
    result = preview.write(desk, host.state_dir(desk), "story-one", 1)
    assert result["state"] == "failed" and "generation failed" in result["reason"]
    assert preview.tip("refs/heads/discovery-preview") is None
    assert desk.execute("SELECT status FROM stories WHERE id='story-one'").fetchone()[0] == "pending"
    assert dispatch.tick(desk)["state"] != "would-publish"  # deferred, not retried every tick
    assert preview.retry(desk, "story-one")["cleared"] == 1
    assert dispatch.tick(desk)["state"] == "would-publish"


def test_live_branch_names_are_refused(monkeypatch):
    for name in ("main", "master", "../x", "a b"):
        monkeypatch.setenv("BB_PREVIEW_BRANCH", name)
        with pytest.raises(ValueError):
            preview.branch()


def test_loop_writes_a_preview_only_when_switched_on(desk, monkeypatch):
    cycle = {"state": "would-publish", "story_id": "story-one", "evidence_version": 1}
    monkeypatch.setattr(container_loop.discovery_host, "dispatch_cycle", lambda conn: dict(cycle))
    wrote = []
    monkeypatch.setattr(preview, "write", lambda conn, root, story, version: wrote.append((story, version)) or {})

    def settings(**env):
        return container_loop.Settings({"BB_DISCOVERY_SOCKET": "/unused", **env})

    assert "preview" not in container_loop.dispatch_once(desk, settings())
    assert "preview" in container_loop.dispatch_once(desk, settings(BB_DISCOVERY_PREVIEW="1"))
    assert wrote == [("story-one", 1)]
