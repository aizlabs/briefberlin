"""Write a story that observation would publish to a local branch. Nothing is pushed.

Observation only records that a story would have been published. With BB_DISCOVERY_PREVIEW=1
the same story is generated and checked exactly as for the live site, and committed to a
branch in this machine's clone, so the whole flow can be inspected before anything is live.
"""

import json
import os
import re
import time
import uuid
from datetime import datetime

from scripts.publisher import PUBLICATION_ZONE

from . import dispatch, publication_worker
from . import publication_host as host
from .db import transaction
from .publication_files import artifacts, ensure_private, git, restamp, verify_commit

ERRORS = publication_worker.ERRORS
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,60}(?:/[A-Za-z0-9][A-Za-z0-9._-]{0,60})*")


def enabled(env=None):
    return (os.environ if env is None else env).get("BB_DISCOVERY_PREVIEW", "0").strip() == "1"


def branch():
    name = os.environ.get("BB_PREVIEW_BRANCH", "discovery-preview")
    if not BRANCH.fullmatch(name) or name in {"main", "master"} or ".." in name:
        raise ValueError("preview branch needs a plain name other than main")
    return name


def tip(ref):
    try:
        return git(host.REPO, "rev-parse", "--verify", "--quiet", ref + "^{commit}").decode().strip()
    except ValueError:
        return None


def generate(tree, story, source, log):
    """The live generation command. Without an OpenAI key, translations use a Claude model."""
    env = host.child_environment()
    provider = env.get("BB_PROVIDER", "anthropic")
    extra = {}
    if not env.get("OPENAI_API_KEY"):
        if provider != "anthropic" or not env.get("ANTHROPIC_API_KEY"):
            raise ValueError("configure a generation provider key for the preview")
        extra["LLM_TRANSLATION_MODEL"] = env.get("BB_PREVIEW_TRANSLATION_MODEL", "claude-sonnet-5-5")
    code = host.child(tree, ["-m", "scripts.manual_pipeline", "--environment", "production", "--provider",
                             provider, "--story-id", story, "--level", "A2", "--level", "B1", str(source)],
                      log, extra=extra)
    if code:
        tail = " ".join(log.read_text(errors="replace")[-400:].split()) if log.exists() else ""
        raise ValueError(f"generation failed (exit {code}): {tail}"[:800])


def commit(tree, story, evidence):
    manifest, posts = artifacts(tree, story)
    when = datetime.now(PUBLICATION_ZONE)
    restamp(tree, manifest, posts, when)
    manifest, posts = artifacts(tree, story)
    ensure_private(tree, manifest, evidence)
    git(tree, "add", "--", *sorted(manifest["files"]))
    git(tree, "commit", "-m", "Generate articles - " + when.strftime("%Y-%m-%d %H:%M %Z"))
    sha = git(tree, "rev-parse", "HEAD").decode().strip()
    verify_commit(tree, sha, manifest, delta=True)
    return sha, manifest, posts


def record(conn, story, version, state, *, name, sha=None, manifest=None, reason=None, now=None):
    conn.execute("""INSERT INTO preview_editions(story_id,version,state,branch,commit_sha,manifest,reason,recorded_at)
        VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(story_id,version) DO UPDATE SET state=excluded.state,
        branch=excluded.branch,commit_sha=excluded.commit_sha,manifest=excluded.manifest,
        reason=excluded.reason,recorded_at=excluded.recorded_at""",
                 (story, version, state, name, sha, json.dumps(manifest, sort_keys=True) if manifest else None,
                  reason, dispatch.clock(now)))


def notify(text):
    """Tell the editor. A lost message never undoes or repeats a written preview."""
    from . import review_telegram

    try:
        chat = host.telegram_target().read_text().strip()
        review_telegram.api("sendMessage", {"chat_id": chat, "text": text[:3800]})
        return True
    except (OSError, KeyError):
        return False


def write(conn, root, story, version, *, policy=None, now=None):
    """Generate one story onto the preview branch. The story then leaves the queue."""
    name = branch()
    ref = "refs/heads/" + name
    done = conn.execute("SELECT state,commit_sha FROM preview_editions WHERE story_id=? AND version=?",
                        (story, version)).fetchone()
    if done and done["state"] == "written":
        return {"state": "already-written", "branch": name, "commit": done["commit_sha"]}
    with host.locked(root, "sender"):
        host.prune(root, "worker")
        directory = host.area(root, "worker", uuid.uuid4().hex)
        try:
            evidence = publication_worker.frozen(conn, {"story_id": story, "version": version})
            before = tip(ref)
            # The first preview starts from the code this installation runs, which may be
            # ahead of main; later ones stack on the branch.
            base = before or tip("HEAD")
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            tree = directory / "checkout"
            git(host.REPO, "worktree", "add", "--detach", str(tree), base)
            source = directory / "evidence.source.txt"
            source.write_text(evidence)
            generate(tree, story, source, directory / "generation.log")
            manifest, posts = artifacts(tree, story)
            ensure_private(tree, manifest, evidence)
            media = []
            if os.environ.get("BB_ILLUSTRATE", "1") == "1" and host.child_environment().get("OPENAI_API_KEY"):
                command = [str(host.helpers() / "bb_images.py"), "auto", story, *posts.values()]
                if not publication_worker.optional_media(tree, story, evidence, command,
                                                         directory / "illustration.log", None, 600):
                    media.append("illustration")
            sha, manifest, posts = commit(tree, story, evidence)
            # Move the branch only from the commit this article was built on.
            git(host.REPO, "update-ref", ref, sha, before or "0" * len(sha))
        except ERRORS as exc:
            reason = str(exc)[:900] or type(exc).__name__
            with transaction(conn):
                record(conn, story, version, "failed", name=name, reason=reason, now=now)
                # Back off like a failed live preparation, so one story cannot loop every tick.
                dispatch.defer(conn, story, dispatch.clock(now), policy or dispatch.Policy.load())
            return {"state": "failed", "story_id": story, "reason": reason}
        finally:
            if directory.exists() and not os.environ.get("BB_PREVIEW_KEEP_WORK"):
                host.cleanup(directory)
        with transaction(conn):
            record(conn, story, version, "written", name=name, sha=sha, manifest=manifest, now=now)
            conn.execute("UPDATE stories SET status='previewed',updated_at=? WHERE id=? AND evidence_version=?",
                         (dispatch.clock(now), story, version))
            conn.execute("""UPDATE review_requests SET state='previewed' WHERE story_id=? AND version=?
                AND mode='observe' AND state='approved'""", (story, version))
    title = conn.execute("SELECT title FROM stories WHERE id=?", (story,)).fetchone()[0]
    result = {"state": "written", "story_id": story, "branch": name, "commit": sha,
              "posts": sorted(posts.values())}
    if media:
        result["media_unavailable"] = media
    result["notified"] = notify(
        f"Preview written, not published.\n{title}\nBranch {name}, commit {sha[:12]}\n"
        + "\n".join(sorted(posts.values()))
        + "\nFetch it to the laptop with openclaw/deploy/discovery-preview")
    return result


def status(conn, limit=20):
    rows = conn.execute("""SELECT p.story_id,p.version,p.state,p.branch,p.commit_sha,p.reason,p.recorded_at,
        s.title FROM preview_editions p JOIN stories s ON s.id=p.story_id
        ORDER BY p.recorded_at DESC LIMIT ?""", (limit,))
    return [dict(row) for row in rows]


def retry(conn, story):
    """Let a failed preview run again on the next tick."""
    with transaction(conn):
        changed = conn.execute("DELETE FROM preview_editions WHERE story_id=? AND state='failed'", (story,)).rowcount
        conn.execute("DELETE FROM dispatch_deferrals WHERE story_id=?", (story,))
    return {"cleared": changed, "at": int(time.time())}
