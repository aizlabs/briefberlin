"""Host SQLite state. All timestamps are integer UTC Unix seconds."""

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# Append a tuple of individual statements for each release. DDL and user_version
# commit together; executescript() would implicitly commit the transaction.
MIGRATIONS = [
    (
        """CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
        """CREATE TABLE sources (
            id TEXT PRIMARY KEY, publisher TEXT NOT NULL, scope TEXT NOT NULL,
            active INTEGER NOT NULL CHECK(active IN (0,1)),
            present INTEGER NOT NULL CHECK(present IN (0,1)), metadata TEXT NOT NULL
        )""",
        """CREATE TABLE endpoints (
            id TEXT PRIMARY KEY, registry_key TEXT NOT NULL, url TEXT NOT NULL,
            generation INTEGER NOT NULL DEFAULT 1, adapter TEXT NOT NULL,
            interval_minutes INTEGER NOT NULL, selector TEXT, link_pattern TEXT,
            active INTEGER NOT NULL CHECK(active IN (0,1))
        )""",
        """CREATE INDEX endpoints_family ON endpoints(registry_key, url)""",
        """CREATE TABLE poll_state (
            endpoint_id TEXT NOT NULL REFERENCES endpoints(id), generation INTEGER NOT NULL,
            url TEXT NOT NULL, state_version INTEGER NOT NULL DEFAULT 0,
            next_due INTEGER NOT NULL DEFAULT 0, last_success INTEGER,
            cursor TEXT NOT NULL DEFAULT '{}', failures INTEGER NOT NULL DEFAULT 0,
            last_failure TEXT, baseline_complete INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(endpoint_id,generation)
        )""",
        """CREATE INDEX poll_due ON poll_state(next_due)""",
        """CREATE TABLE source_endpoints (
            source_id TEXT NOT NULL REFERENCES sources(id),
            endpoint_id TEXT NOT NULL REFERENCES endpoints(id), generation INTEGER NOT NULL,
            current INTEGER NOT NULL CHECK(current IN (0,1)),
            PRIMARY KEY(source_id,endpoint_id,generation),
            FOREIGN KEY(endpoint_id,generation) REFERENCES poll_state(endpoint_id,generation)
        )""",
        """CREATE UNIQUE INDEX source_current_endpoint
            ON source_endpoints(source_id) WHERE current=1""",
        """CREATE TABLE source_resources (
            source_id TEXT NOT NULL REFERENCES sources(id), field TEXT NOT NULL,
            url TEXT NOT NULL, purpose TEXT NOT NULL,
            current INTEGER NOT NULL CHECK(current IN (0,1)),
            PRIMARY KEY(source_id,field,url)
        )""",
    ),
    (
        """ALTER TABLE endpoints ADD COLUMN rebaseline_on_activation INTEGER NOT NULL
            DEFAULT 0 CHECK(rebaseline_on_activation IN (0,1))""",
    ),
    (
        """CREATE TABLE reports (
            id INTEGER PRIMARY KEY, url TEXT NOT NULL UNIQUE,
            first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL
        )""",
        """CREATE TABLE report_urls (
            url TEXT PRIMARY KEY, report_id INTEGER NOT NULL REFERENCES reports(id)
        )""",
        """CREATE TABLE report_guids (
            endpoint_id TEXT NOT NULL, generation INTEGER NOT NULL, guid TEXT NOT NULL,
            report_id INTEGER NOT NULL REFERENCES reports(id),
            PRIMARY KEY(endpoint_id,generation,guid),
            FOREIGN KEY(endpoint_id,generation) REFERENCES poll_state(endpoint_id,generation)
        )""",
        """CREATE TABLE report_revisions (
            id INTEGER PRIMARY KEY, report_id INTEGER NOT NULL REFERENCES reports(id),
            content_hash TEXT NOT NULL, title TEXT NOT NULL, evidence TEXT NOT NULL,
            publisher TEXT NOT NULL, published_at INTEGER, source_date TEXT,
            observed_at INTEGER NOT NULL, eligible INTEGER NOT NULL CHECK(eligible IN (0,1)),
            UNIQUE(report_id,content_hash)
        )""",
        """CREATE TABLE source_sightings (
            revision_id INTEGER NOT NULL REFERENCES report_revisions(id),
            source_id TEXT NOT NULL REFERENCES sources(id), endpoint_id TEXT NOT NULL,
            generation INTEGER NOT NULL, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,
            seen_count INTEGER NOT NULL, PRIMARY KEY(revision_id,source_id,endpoint_id,generation),
            FOREIGN KEY(source_id,endpoint_id,generation)
                REFERENCES source_endpoints(source_id,endpoint_id,generation)
        )""",
        """CREATE TABLE collection_gaps (
            endpoint_id TEXT NOT NULL, generation INTEGER NOT NULL,
            observed_at INTEGER NOT NULL, category TEXT NOT NULL,
            PRIMARY KEY(endpoint_id,generation,category),
            FOREIGN KEY(endpoint_id,generation) REFERENCES poll_state(endpoint_id,generation)
        )""",
        """CREATE TABLE host_cooldowns (host TEXT PRIMARY KEY, until_epoch INTEGER NOT NULL)""",
        """CREATE VIEW editorial_inputs AS
            SELECT v.id AS revision_id,r.id AS report_id,v.title,r.url,v.publisher,
                   v.published_at,v.observed_at,v.evidence,v.eligible
            FROM report_revisions v JOIN reports r ON r.id=v.report_id""",
    ),
    (
        """CREATE TABLE stories (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '',
            place TEXT NOT NULL DEFAULT '', entities TEXT NOT NULL DEFAULT '[]',
            event_date TEXT, first_seen INTEGER NOT NULL, updated_at INTEGER NOT NULL,
            parent_id TEXT REFERENCES stories(id), relationship TEXT NOT NULL DEFAULT 'new',
            status TEXT NOT NULL DEFAULT 'pending', evidence_version INTEGER NOT NULL DEFAULT 1,
            model_score INTEGER CHECK(model_score BETWEEN 0 AND 10),
            editor_score INTEGER CHECK(editor_score BETWEEN 0 AND 10),
            deadline INTEGER, expires_at INTEGER, sufficient INTEGER NOT NULL DEFAULT 0,
            needs_review INTEGER NOT NULL DEFAULT 0
        )""",
        """CREATE INDEX story_state ON stories(status,expires_at)""",
        """CREATE VIEW editorial_queue AS SELECT rated.*, CASE
            WHEN score >= 9 THEN 0 WHEN score >= 7 THEN 1 WHEN score >= 4 THEN 2 ELSE 3 END AS tier
            FROM (SELECT s.*,coalesce(editor_score,model_score) AS score FROM stories s) rated""",
        """CREATE TABLE editions (
            path TEXT PRIMARY KEY, story_id TEXT NOT NULL REFERENCES stories(id),
            lang TEXT NOT NULL, level TEXT NOT NULL, title TEXT NOT NULL
        )""",
        """CREATE INDEX editions_story ON editions(story_id)""",
        """CREATE TABLE live_publications (
            story_id TEXT PRIMARY KEY REFERENCES stories(id), publication_key TEXT NOT NULL UNIQUE,
            verified_at INTEGER, origin TEXT NOT NULL
        )""",
        """CREATE TABLE story_evidence (
            story_id TEXT NOT NULL REFERENCES stories(id),
            revision_id INTEGER NOT NULL REFERENCES report_revisions(id),
            evidence_version INTEGER, relationship TEXT NOT NULL, fact TEXT NOT NULL,
            quote TEXT NOT NULL, attribution TEXT NOT NULL, url TEXT NOT NULL, recorded_at INTEGER NOT NULL,
            PRIMARY KEY(story_id,revision_id)
        )""",
        """CREATE TABLE model_decisions (
            id INTEGER PRIMARY KEY, story_id TEXT REFERENCES stories(id),
            revision_id INTEGER NOT NULL REFERENCES report_revisions(id),
            evidence_version INTEGER, token TEXT NOT NULL, rubric TEXT NOT NULL,
            model TEXT NOT NULL, score INTEGER CHECK(score BETWEEN 0 AND 10),
            outcome TEXT NOT NULL, response TEXT NOT NULL, recorded_at INTEGER NOT NULL
        )""",
        """CREATE TABLE editor_feedback (
            action_id TEXT PRIMARY KEY, story_id TEXT REFERENCES stories(id),
            revision_id INTEGER REFERENCES report_revisions(id), actor TEXT NOT NULL,
            action TEXT NOT NULL, rating INTEGER CHECK(rating BETWEEN 0 AND 10),
            note TEXT NOT NULL, recorded_at INTEGER NOT NULL
        )""",
        """CREATE TABLE triage_cases (
            revision_id INTEGER PRIMARY KEY REFERENCES report_revisions(id),
            state TEXT NOT NULL, invalid_count INTEGER NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT ''
        )""",
        """CREATE TABLE triage_leases (
            token TEXT PRIMARY KEY, revision_id INTEGER NOT NULL REFERENCES triage_cases(revision_id),
            owner TEXT NOT NULL, expires_at INTEGER NOT NULL, context_version INTEGER NOT NULL,
            packet TEXT NOT NULL, state TEXT NOT NULL, receipt TEXT
        )""",
        """CREATE UNIQUE INDEX one_triage_worker ON triage_leases(state) WHERE state='active'""",
        """INSERT INTO settings VALUES('story_context_version','0')""",
        """CREATE TRIGGER stories_insert_context AFTER INSERT ON stories BEGIN
            UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='story_context_version'; END""",
        """CREATE TRIGGER stories_update_context AFTER UPDATE ON stories BEGIN
            UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='story_context_version'; END""",
    ),
    (
        """CREATE TABLE publication_keys (
            publication_key TEXT PRIMARY KEY, story_id TEXT NOT NULL REFERENCES live_publications(story_id)
        )""",
        """INSERT INTO publication_keys SELECT publication_key,story_id FROM live_publications""",
        """CREATE TABLE archive_comparisons (
            live_id TEXT NOT NULL REFERENCES live_publications(story_id),
            candidate_id TEXT NOT NULL REFERENCES stories(id), outcome TEXT, actor TEXT, resolved_at INTEGER,
            PRIMARY KEY(live_id,candidate_id)
        )""",
        """CREATE UNIQUE INDEX one_live_alias ON archive_comparisons(candidate_id) WHERE outcome='same'""",
        """CREATE TABLE evidence_holds (
            story_id TEXT PRIMARY KEY REFERENCES stories(id),
            revision_id INTEGER NOT NULL REFERENCES report_revisions(id), reason TEXT NOT NULL
        )""",
        """INSERT INTO evidence_holds SELECT s.id,e.revision_id,'Editor assessment required'
            FROM stories s JOIN story_evidence e ON e.story_id=s.id WHERE s.status='held' AND s.sufficient=0
            AND e.revision_id=(SELECT max(ev.revision_id) FROM story_evidence ev WHERE ev.story_id=s.id)""",
        """CREATE TABLE invalid_submissions (
            token TEXT NOT NULL REFERENCES triage_leases(token), digest TEXT NOT NULL, receipt TEXT NOT NULL,
            PRIMARY KEY(token,digest)
        )""",
        """CREATE TABLE notice_changes (
            revision_id INTEGER PRIMARY KEY REFERENCES report_revisions(id)
        )""",
        """INSERT INTO notice_changes SELECT DISTINCT v.id FROM report_revisions v
            JOIN source_sightings sight ON sight.revision_id=v.id AND sight.first_seen=v.observed_at
            JOIN endpoints ep ON ep.id=sight.endpoint_id AND ep.generation=sight.generation AND ep.adapter='notice'
            JOIN report_revisions old ON old.report_id=v.report_id AND old.content_hash!=v.content_hash
            JOIN source_sightings prior ON prior.revision_id=old.id AND prior.endpoint_id=sight.endpoint_id
                AND prior.generation=sight.generation AND prior.first_seen<v.observed_at
            WHERE v.eligible=1""",
        """ALTER TABLE story_evidence ADD COLUMN wire_origin TEXT""",
        """CREATE INDEX syndicated_content ON report_revisions(content_hash)""",
        """CREATE TRIGGER edition_insert_context AFTER INSERT ON editions BEGIN
            UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='story_context_version'; END""",
        """CREATE TRIGGER edition_update_context AFTER UPDATE ON editions BEGIN
            UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='story_context_version'; END""",
        """CREATE TRIGGER edition_delete_context AFTER DELETE ON editions BEGIN
            UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='story_context_version'; END""",
    ),
    (
        """INSERT INTO settings VALUES('dispatch_mode','observe'),('publish_paused','0')""",
        """CREATE TABLE review_requests (
            id TEXT PRIMARY KEY, story_id TEXT NOT NULL REFERENCES stories(id), version INTEGER NOT NULL,
            slot INTEGER NOT NULL, mode TEXT NOT NULL, state TEXT NOT NULL, card TEXT NOT NULL,
            created_at INTEGER NOT NULL, response_at INTEGER, delivery_count INTEGER NOT NULL DEFAULT 0,
            delivered_at INTEGER
        )""",
        """CREATE UNIQUE INDEX one_waiting_review ON review_requests(mode)
            WHERE state IN ('pending','approved')""",
        """CREATE INDEX review_history ON review_requests(story_id,mode)""",
        """CREATE TABLE review_receipts (
            event_id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES review_requests(id),
            actor TEXT NOT NULL, payload TEXT NOT NULL, result TEXT NOT NULL, recorded_at INTEGER NOT NULL
        )""",
        """CREATE TABLE review_deliveries (
            receipt TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES review_requests(id)
        )""",
        """CREATE TABLE dispatch_deferrals (
            story_id TEXT PRIMARY KEY REFERENCES stories(id), retry_at INTEGER NOT NULL DEFAULT 0,
            failures INTEGER NOT NULL DEFAULT 0, hold_until INTEGER NOT NULL DEFAULT 0
        )""",
        """CREATE TABLE manual_previews (
            story_id TEXT PRIMARY KEY REFERENCES stories(id), version INTEGER NOT NULL, preview_id TEXT NOT NULL UNIQUE
        )""",
        """CREATE TABLE dispatch_work (
            id TEXT PRIMARY KEY, story_id TEXT NOT NULL REFERENCES stories(id), version INTEGER NOT NULL,
            kind TEXT NOT NULL, slot INTEGER, request_id TEXT REFERENCES review_requests(id),
            state TEXT NOT NULL, created_at INTEGER NOT NULL, worker TEXT, token TEXT,
            expires_at INTEGER, commit_sha TEXT, manifest TEXT,
            prior_status TEXT, reason TEXT, manual_preview_id TEXT
        )""",
        """CREATE UNIQUE INDEX one_publication_worker ON dispatch_work((1))
            WHERE state IN ('requested','preparing','push-authorized','external-uncertain')""",
        """CREATE UNIQUE INDEX one_expected_commit ON dispatch_work(commit_sha) WHERE commit_sha IS NOT NULL
            AND state!='absent'""",
        """CREATE TABLE dispatch_transitions (
            id INTEGER PRIMARY KEY, work_id TEXT NOT NULL REFERENCES dispatch_work(id),
            state TEXT NOT NULL, reason TEXT NOT NULL, recorded_at INTEGER NOT NULL
        )""",
    ),
    (
        """CREATE TABLE observation_decisions (
            story_id TEXT NOT NULL REFERENCES stories(id), version INTEGER NOT NULL,
            rating INTEGER CHECK(rating BETWEEN 0 AND 10), hold_until INTEGER,
            PRIMARY KEY(story_id,version)
        )""",
        """CREATE TABLE manual_preview_history (
            preview_id TEXT PRIMARY KEY, story_id TEXT NOT NULL REFERENCES stories(id), version INTEGER NOT NULL
        )""",
        """INSERT INTO manual_preview_history SELECT preview_id,story_id,version FROM manual_previews""",
    ),
    (
        """CREATE TABLE publication_drafts (
            id TEXT PRIMARY KEY, story_id TEXT REFERENCES stories(id), version INTEGER,
            state TEXT NOT NULL, source_hash TEXT NOT NULL, created_at INTEGER NOT NULL,
            tries INTEGER NOT NULL DEFAULT 0, snapshot TEXT,
            display_id TEXT UNIQUE, message_id TEXT, route TEXT, approved_event TEXT
        )""",
        """CREATE UNIQUE INDEX one_manual_inbox ON publication_drafts((1))
            WHERE state NOT IN ('discarded','live')""",
        """CREATE TABLE manual_match_candidates (
            draft_id TEXT NOT NULL REFERENCES publication_drafts(id),
            story_id TEXT NOT NULL REFERENCES stories(id), version INTEGER NOT NULL,
            PRIMARY KEY(draft_id,story_id)
        )""",
        """CREATE TABLE manual_actions (
            event_key TEXT PRIMARY KEY, actor TEXT NOT NULL, display_id TEXT NOT NULL,
            verb TEXT NOT NULL, draft_id TEXT NOT NULL REFERENCES publication_drafts(id)
        )""",
        """CREATE TABLE publication_notices (
            work_id TEXT NOT NULL REFERENCES dispatch_work(id), state TEXT NOT NULL,
            PRIMARY KEY(work_id,state)
        )""",
    ),
    (
        """ALTER TABLE manual_actions ADD COLUMN update_hash TEXT""",
        """ALTER TABLE manual_match_candidates ADD COLUMN priority INTEGER NOT NULL DEFAULT 0""",
        """UPDATE publication_drafts SET state='waiting',approved_event=NULL,display_id=NULL,message_id=NULL,snapshot=NULL
            WHERE state='approved' AND NOT EXISTS (SELECT 1 FROM dispatch_work w
            WHERE w.manual_preview_id=publication_drafts.id AND w.state IN ('push-authorized','external-uncertain','live'))""",
        """UPDATE dispatch_work SET state='superseded',reason='fresh authenticated preview required after upgrade'
            WHERE kind='manual' AND state IN ('requested','preparing') AND manual_preview_id IN
            (SELECT id FROM publication_drafts WHERE state='waiting' AND approved_event IS NULL)""",
        """UPDATE stories SET status='pending',expires_at=coalesce(expires_at,first_seen+172800) WHERE status='manual'""",
    ),
    (
        """CREATE TABLE telegram_cards (
            id TEXT PRIMARY KEY, request_id TEXT NOT NULL REFERENCES review_requests(id),
            account TEXT NOT NULL, chat TEXT NOT NULL, message_id TEXT,
            created_at INTEGER NOT NULL, UNIQUE(account,chat,message_id)
        )""",
        """CREATE INDEX telegram_card_request ON telegram_cards(request_id)""",
        """CREATE TABLE telegram_controls (
            token TEXT PRIMARY KEY, card_id TEXT NOT NULL REFERENCES telegram_cards(id),
            verb TEXT NOT NULL, rating INTEGER
        )""",
    ),
    (
        "ALTER TABLE telegram_cards ADD COLUMN retry_at INTEGER",
    ),
    (
        # Stories that observation would have published, written to a local branch instead.
        """CREATE TABLE preview_editions (
            story_id TEXT NOT NULL REFERENCES stories(id), version INTEGER NOT NULL,
            state TEXT NOT NULL CHECK(state IN ('written','failed')), branch TEXT NOT NULL,
            commit_sha TEXT, manifest TEXT, reason TEXT, recorded_at INTEGER NOT NULL,
            PRIMARY KEY(story_id,version)
        )""",
    ),
]


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[None]:
    """Commit a short write unit, rolling back on stale claims and other errors."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except BaseException:
        conn.rollback()
        raise


def migrate(conn: sqlite3.Connection) -> None:
    with transaction(conn):
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            raise ValueError(f"database schema {version} is newer than this installation")
        for number, statements in enumerate(MIGRATIONS[version:], version + 1):
            for statement in statements:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {number}")


def connect(path: str | Path | None = None, *, recovery: bool = False) -> sqlite3.Connection:
    """Open and migrate a host DB; the caller closes the returned connection."""
    if path is None:
        state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
        path = os.environ.get("BRIEFBERLIN_EDITORIAL_DB") or state / "briefberlin/editorial.sqlite3"
    requested = Path(path).expanduser()
    target = requested.resolve()
    public_roots = {(root / "output").resolve() for root in (ROOT, Path.cwd())}
    for candidate in {Path(os.path.abspath(requested)), target}:
        if any(candidate.is_relative_to(root) for root in public_roots) or any(
            (ancestor / "_config.yml").is_file()
            and (ancestor.name == "output" or (ancestor / "_posts").is_dir())
            for ancestor in candidate.parents
        ):
            raise ValueError("editorial database must be outside public output")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    conn = sqlite3.connect(target, timeout=5, isolation_level=None)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        migrate(conn)
        if not recovery and conn.execute("SELECT 1 FROM settings WHERE key='restore_quarantine'").fetchone():
            raise ValueError("restored database quarantined; complete the operator reconciliation")
        return conn
    except BaseException:
        conn.close()
        raise
