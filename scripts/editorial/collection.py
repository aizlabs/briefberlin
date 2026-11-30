"""Collect due public material and atomically acknowledge each endpoint snapshot."""

import hashlib
import json
import sqlite3
import time
import zlib
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from . import adapters
from .adapters import Item, Link
from .db import transaction
from .http import Client, CollectionGapError, Response, host
from .registry import Endpoint, StaleEndpointError, due_endpoints, update_poll_state

Fetcher = Callable[[str, dict[str, str]], Response]
DAY = 86400
WEEK = 7 * DAY
# Older pages read in one poll when the newest page shows nothing we already know.
MAX_PAGES = 10
CHILD_RETRY = 300
# Item identities remembered per endpoint for the overlap check.
RECENT = 400
# A quiet source is polled at most this many times slower than its configured interval.
MAX_SLOWDOWN = 4
CONTINUITY_GAP = "continuity lost: no known item on the newest page, so items may have been missed"


def paused(conn: sqlite3.Connection) -> bool:
    row = conn.execute("SELECT value FROM settings WHERE key='collection_paused'").fetchone()
    return bool(row and row[0] == "1")


def set_paused(conn: sqlite3.Connection, value: bool) -> None:
    with transaction(conn):
        if paused(conn) != value:
            conn.execute("INSERT INTO settings VALUES('collection_paused',?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str(int(value)),))
            # Discard any batch fetched across a pause/resume boundary.
            conn.execute("UPDATE poll_state SET state_version=state_version+1")


@dataclass
class Batch:
    cursor: dict
    observations: list[tuple[Item, bool, int, int]] = field(default_factory=list)
    gaps: set[str] = field(default_factory=set)
    retry_at: int = 0
    unchanged: bool = False
    parent_failure: str | None = None
    throttled: bool = False
    held: bool = False


def page_url(url: str, parameter: str, number: int) -> str:
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != parameter]
    return urlunsplit(parts._replace(query=urlencode([*query, (parameter, str(number))])))


def key(entry: Item | Link) -> str:
    return entry.guid or entry.url


def follow(ep: Endpoint, fetch: Fetcher, now: int, cursor: dict, items: list[Item],
           links: list[Link], gaps: set[str]) -> int:
    """Prove that this poll joins the previous one, reading older pages if it must.

    A poll is continuous when its newest page holds an item the previous polls saw.
    If it does not, items may have scrolled past unseen: read older pages until a
    known item appears. When that is impossible the gap is recorded, never hidden.
    """
    known = set(cursor.get("recent") or ())
    keys = [key(item) for item in items] + [key(link) for link in links]
    if ep.baseline_complete and known and keys and not known.intersection(keys):
        joined = False
        parameter = ep.paginate or ""
        for number in range(2, MAX_PAGES + 1) if parameter else ():
            try:
                more, more_links, more_gaps = adapters.feed(fetch(page_url(ep.url, parameter, number), {}))
            except CollectionGapError as exc:
                # Keep the old memory, so the next poll resumes this walk.
                gaps.add(f"older feed page unavailable: {exc}")
                return exc.retry_at
            older = [key(item) for item in more] + [key(link) for link in more_links]
            fresh = set(older).difference(keys)
            items.extend(item for item in more if key(item) in fresh)
            links.extend(link for link in more_links if key(link) in fresh)
            gaps.update(more_gaps)
            keys.extend(k for k in dict.fromkeys(older) if k in fresh)
            if not fresh or known.intersection(older):
                joined = True  # Reached known material, or the end of the feed.
                break
        if not joined:
            cursor["continuity_lost"] = now
    seen = set(keys)
    cursor["recent"] = (keys + [k for k in cursor.get("recent") or () if k not in seen])[:RECENT]
    return 0


def retrieve(ep: Endpoint, fetch: Fetcher, now: int, lookback: int, children: int) -> Batch:
    cursor = dict(ep.cursor)
    batch = Batch(cursor)
    cutoff = cursor.setdefault("baseline_at", now)
    first_floor = cursor.setdefault("baseline_floor", cutoff - lookback * 3600 if lookback else cutoff + 1)
    headers = {header: cursor[key] for header, key in
               (("If-None-Match", "etag"), ("If-Modified-Since", "modified")) if cursor.get(key)}
    prior = cursor.get("children", {})
    queue = {url: dict(task) for url, task in prior.items()}
    # Pages left over from the last listing bring the endpoint back early. Read only
    # those then: the listing itself keeps its own pace.
    batch.held = now < cursor.get("parent_due", 0) and any(t["pending"] for t in prior.values())
    try:
        if not batch.held:
            response = fetch(ep.url, headers)
            if response.status == 304:
                if not ep.baseline_complete:
                    raise CollectionGapError("304 without baseline")
                batch.unchanged = True
            else:
                items: list[Item] = []
                links: list[Link] = []
                item_gaps: set[str] = set()
                if ep.adapter == "feed":
                    items, links, item_gaps = adapters.feed(response)
                    batch.retry_at = follow(ep, fetch, now, cursor, items, links, item_gaps)
                elif ep.adapter in {"listing", "documents"}:
                    links = adapters.listing(ep, response)
                    if ep.adapter == "listing":
                        follow(ep, fetch, now, cursor, items, links, item_gaps)
                elif ep.adapter == "notice":
                    items = [adapters.extract(ep, response)]
                else:
                    raise CollectionGapError("unsupported adapter")
                for item in items:
                    batch.observations.append((item, ep.baseline_complete, first_floor, cutoff))
                if len(links) > adapters.MAX_LINKS:
                    item_gaps.add("feed child link limit")
                queue = {url: task for url, task in queue.items() if task["pending"]}
                for link in links[:adapters.MAX_LINKS]:
                    task = dict(prior.get(link.url) or {
                        "pending": True, "after_baseline": ep.baseline_complete,
                        "last_attempt": 0, "retry_at": 0,
                    })
                    task["link"] = asdict(link)
                    queue[link.url] = task
                cursor.update(etag=response.etag, modified=response.modified, item_gaps=sorted(item_gaps))
            # The server names how long its answer stays fresh; asking sooner returns the same.
            cursor["fresh_until"] = now + response.max_age
    except CollectionGapError as exc:
        batch.parent_failure = str(exc)
        batch.gaps.add(str(exc))
        batch.retry_at = exc.retry_at
        batch.throttled = exc.throttled
    batch.gaps.update(cursor.get("item_gaps", []))
    if now - cursor.get("continuity_lost", now - DAY) < DAY:
        batch.gaps.add(CONTINUITY_GAP)
    scheduled = sorted(
        (task for task in queue.values() if task["retry_at"] <= now
         and (task["pending"] or not (batch.parent_failure or batch.held))),
        key=lambda task: (task["last_attempt"], not task["pending"]),
    )
    for task in scheduled[:children]:
        link = Link(**task["link"])
        task["last_attempt"] = now
        try:
            child = fetch(link.url, {})
            if child.status != 200:
                raise CollectionGapError("unexpected child status")
            item = adapters.extract(ep, child, link)
        except CollectionGapError as exc:
            # A host pause says nothing about the page. Any other failure doubles the wait, up to a day.
            tries = task.get("tries", 0) + (0 if exc.throttled else 1)
            wait = min(DAY, CHILD_RETRY * 2 ** max(0, tries - 1))
            task.update(pending=True, retry_at=max(now + wait, exc.retry_at), error=str(exc), tries=tries)
            batch.retry_at = max(batch.retry_at, exc.retry_at)
        else:
            batch.observations.append((item, task["after_baseline"], first_floor, cutoff))
            task.update(pending=False, retry_at=0, after_baseline=True)
            task.pop("error", None)
            task.pop("tries", None)
    batch.gaps.update(t["error"] for t in queue.values() if t.get("error"))
    cursor["children"] = queue
    return batch


def save_item(conn: sqlite3.Connection, ep: Endpoint, item: Item, sources: list,
              now: int, after_baseline: bool, floor: int, baseline_at: int) -> tuple[int, int]:
    urls = list(dict.fromkeys(url for url in (item.url, item.alias) if url))
    if not urls:
        raise ValueError("observation requires a public address")
    identity = conn.execute("SELECT report_id FROM report_urls WHERE url=?", (item.url,)).fetchone()
    if not identity and item.alias:
        identity = conn.execute("SELECT report_id FROM report_urls WHERE url=?", (item.alias,)).fetchone()
    if not identity and item.guid:
        identity = conn.execute("SELECT report_id FROM report_guids WHERE endpoint_id=? "
                                "AND generation=? AND guid=?",
                                (ep.endpoint_id, ep.generation, item.guid)).fetchone()
    if identity:
        report_id = identity[0]
        conn.execute("UPDATE reports SET url=CASE WHEN last_seen<=? THEN ? ELSE url END, "
                     "last_seen=max(last_seen,?) WHERE id=?", (now, item.url, now, report_id))
    else:
        report_id = conn.execute("INSERT INTO reports(url,first_seen,last_seen) VALUES(?,?,?)",
                                 (item.url, now, now)).lastrowid
    conn.executemany("INSERT OR IGNORE INTO report_urls VALUES(?,?)", [(url, report_id) for url in urls])
    if item.guid:
        conn.execute("INSERT OR IGNORE INTO report_guids VALUES(?,?,?,?)",
                     (ep.endpoint_id, ep.generation, item.guid, report_id))
    content = f"{item.title}\0{item.evidence}" if ep.adapter == "notice" else item.evidence
    content_hash = hashlib.sha256(content.encode()).hexdigest()
    date = adapters.epoch(item.date)
    ceiling = now if after_baseline else baseline_at
    eligible = bool(date is not None and max(now - 2 * DAY, floor) <= date <= ceiling)
    changed_notice = ep.adapter == "notice" and after_baseline and bool(conn.execute("""
        SELECT 1 FROM report_revisions v JOIN source_sightings s ON s.revision_id=v.id
        WHERE v.report_id=? AND v.content_hash<>? AND s.endpoint_id=? AND s.generation=?
        AND s.first_seen<? LIMIT 1""", (report_id, content_hash, ep.endpoint_id, ep.generation, now)).fetchone())
    if changed_notice:
        eligible = True
    inserted = conn.execute("""
        INSERT INTO report_revisions(report_id,content_hash,title,evidence,publisher,published_at,
                                     source_date,observed_at,eligible) VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(report_id,content_hash) DO NOTHING
    """, (report_id, content_hash, item.title[:1000], item.evidence[:12000], sources[0]["publisher"],
          date, item.date or None, now, eligible)).rowcount
    revision_id = conn.execute("SELECT id FROM report_revisions WHERE report_id=? AND content_hash=?",
                               (report_id, content_hash)).fetchone()[0]
    if inserted and changed_notice:
        conn.execute("INSERT INTO notice_changes VALUES(?)", (revision_id,))
    if eligible and after_baseline and not inserted:
        # Another endpoint's first poll stored this as history; here it is new.
        conn.execute("UPDATE report_revisions SET eligible=1 WHERE id=? AND eligible=0", (revision_id,))
    conn.executemany("""
        INSERT INTO source_sightings VALUES(?,?,?,?,?,?,1)
        ON CONFLICT(revision_id,source_id,endpoint_id,generation) DO UPDATE SET
            last_seen=max(last_seen,excluded.last_seen),seen_count=seen_count+1
    """, [(revision_id, row["id"], ep.endpoint_id, ep.generation, now, now) for row in sources])
    return inserted, len(sources)


def interval(conn: sqlite3.Connection, ep: Endpoint, now: int, baseline_at: int) -> int:
    """Seconds until the next regular poll, following the source's own publishing rate.

    The configured interval is the fastest pace. After a week of history the pace is
    one poll per item published in that week, never more than MAX_SLOWDOWN times slower.
    A notice page is always read at its configured pace: its changes carry no rhythm.
    """
    fastest = ep.interval_minutes * 60
    if ep.adapter == "notice" or now - baseline_at < WEEK:
        return fastest
    published = conn.execute("""
        SELECT count(DISTINCT revision_id) FROM source_sightings
        WHERE endpoint_id=? AND generation=? AND first_seen>?
    """, (ep.endpoint_id, ep.generation, now - WEEK)).fetchone()[0]
    slowest = max(fastest, min(DAY, MAX_SLOWDOWN * fastest))
    return int(min(slowest, max(fastest, WEEK // max(published, 1))))


def issuers(sources: list[dict], item: Item) -> list[dict]:
    """Members of a shared feed own the items carrying their tag; untagged members own the rest."""
    if not any(source["tag"] for source in sources):
        return sources
    named = [source for source in sources if source["tag"] and source["tag"] in item.labels]
    return named or [source for source in sources if not source["tag"]]


def poll(conn: sqlite3.Connection, ep: Endpoint, fetch: Fetcher, now: int,
         lookback: int, children: int) -> dict:
    sources = [{"id": row["id"], "publisher": row["publisher"],
                "tag": (json.loads(row["metadata"]).get("poll") or {}).get("tag")}
               for row in conn.execute("""
        SELECT s.id,s.publisher,s.metadata FROM source_endpoints se JOIN sources s ON s.id=se.source_id
        WHERE se.endpoint_id=? AND se.generation=? AND se.current=1 AND s.active=1 AND s.present=1
        ORDER BY s.id
    """, (ep.endpoint_id, ep.generation))]
    result = {"endpoint": ep.endpoint_id, "sources": [s["id"] for s in sources], "adapter": ep.adapter,
              "new_revisions": 0, "sightings": 0, "errors": [], "pending": 0, "unchanged": False}
    batch = retrieve(ep, fetch, now, lookback, children)
    deferred = bool(batch.parent_failure and batch.throttled)
    with transaction(conn):
        if paused(conn):
            raise StaleEndpointError(ep.endpoint_id)
        pending = [t for t in batch.cursor.get("children", {}).values() if t["pending"]]
        child_progress = batch.cursor["children"] if ep.cursor.get("children") else None
        if deferred:
            # The host asked every client to wait. Spread its endpoints over the
            # minutes after that, so they do not all return in the same second.
            next_due = max(now + 60, batch.retry_at) + zlib.crc32(ep.endpoint_id.encode()) % 240
            update_poll_state(conn, ep, next_due=next_due, deferred=True, child_progress=child_progress)
        else:
            next_due = (now + min(DAY, 60 * 2 ** min(ep.failures, 10)) if batch.parent_failure
                        else batch.cursor["parent_due"] if batch.held
                        else max(now + interval(conn, ep, now, batch.cursor["baseline_at"]),
                                 batch.cursor.get("fresh_until", 0)))
            if not batch.parent_failure:
                batch.cursor["parent_due"] = next_due
            if pending:
                next_due = min(next_due, max(now + 60, min(t["retry_at"] for t in pending)))
            next_due = max(next_due, batch.retry_at)
            if batch.parent_failure:
                update_poll_state(conn, ep, next_due=next_due, failure=batch.parent_failure,
                                  child_progress=child_progress)
            else:
                update_poll_state(conn, ep, next_due=next_due, success_at=now,
                                  cursor=batch.cursor, baseline_complete=True)
            conn.execute("DELETE FROM collection_gaps WHERE endpoint_id=? AND generation=?",
                         (ep.endpoint_id, ep.generation))
        unowned = False
        for item, after_baseline, floor, baseline_at in batch.observations:
            owners = issuers(sources, item)
            if not owners:
                unowned = True
                continue
            revisions, sightings = save_item(conn, ep, item, owners, now, after_baseline, floor, baseline_at)
            result["new_revisions"] += revisions
            result["sightings"] += sightings
        if unowned:
            batch.gaps.add("feed item names no configured issuer; add an untagged member to keep it")
        if not deferred:
            conn.executemany("INSERT INTO collection_gaps VALUES(?,?,?,?)", [
                (ep.endpoint_id, ep.generation, now, reason) for reason in batch.gaps
            ])
        result.update(errors=sorted(batch.gaps), pending=len(pending), unchanged=batch.unchanged,
                      deferred=deferred)
    return result


def limiter_state(conn: sqlite3.Connection) -> Path | None:
    """Host buckets live next to the database, so separate runs share them."""
    file = conn.execute("PRAGMA database_list").fetchone()[2]
    return Path(file).with_name("host-rates.sqlite3") if file else None


@contextmanager
def host_fetcher(conn: sqlite3.Connection, now: int | None = None,
                 fetch: Fetcher | None = None) -> Iterator[Fetcher]:
    """A fetcher that honors, and records, every host's request to wait."""
    def check_cooldown(address: str) -> None:
        row = conn.execute("SELECT until_epoch FROM host_cooldowns WHERE host=?", (host(address),)).fetchone()
        current = int(time.time()) if now is None else now
        if row and row[0] > current:
            raise CollectionGapError("host Retry-After", row[0])

    client = None if fetch else Client(before_request=check_cooldown, state=limiter_state(conn))

    def guarded_fetch(url: str, headers: dict[str, str]) -> Response:
        if fetch:
            check_cooldown(url)
        try:
            return (fetch or client)(url, headers)  # type: ignore[misc]
        except CollectionGapError as exc:
            if exc.retry_at:
                # The server's instruction outlives a stale endpoint snapshot.
                with transaction(conn):
                    conn.execute("INSERT INTO host_cooldowns VALUES(?,?) ON CONFLICT(host) "
                                 "DO UPDATE SET until_epoch=max(until_epoch,excluded.until_epoch)",
                                 (host(url), exc.retry_at))
            raise

    try:
        yield guarded_fetch
    finally:
        if client:
            client.close()


def collect(conn: sqlite3.Connection, *, now: int | None = None, limit: int = 20,
            lookback_hours: int = 0, children: int = 4, fetch: Fetcher | None = None,
            endpoint_ids: Iterable[str] | None = None) -> dict:
    if not 0 <= lookback_hours <= 48 or not 1 <= children <= 16 or not 1 <= limit <= 500:
        raise ValueError("lookback_hours must be 0..48, children 1..16, limit 1..500")
    tick_now = int(time.time()) if now is None else now
    selected = set(endpoint_ids) if endpoint_ids is not None else None
    rows = []
    with host_fetcher(conn, now, fetch) as guarded_fetch:
        for ep in due_endpoints(conn, now=tick_now, limit=500 if selected is not None else limit):
            if paused(conn) or len(rows) >= limit:
                break
            if selected is not None and ep.endpoint_id not in selected:
                continue
            try:
                rows.append(poll(conn, ep, guarded_fetch, tick_now, lookback_hours, children))
            except StaleEndpointError:
                rows.append({"endpoint": ep.endpoint_id, "adapter": ep.adapter, "errors": ["stale snapshot"]})
    return {"paused": paused(conn), "endpoints": rows}
