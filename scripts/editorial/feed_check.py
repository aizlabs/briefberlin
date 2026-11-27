"""Prove that a feed misses nothing its issuer shows on another public channel.

A source polled through poll_url keeps its audited address: the page a feed
replaced, or one issuer's own feed inside a shared one. Each check reads that
reference and remembers what it shows. Whatever appears there later
must also have been collected. A publication still uncollected after the grace
period is reported as missing, and stays reported until it is collected.
"""

import json
import sqlite3
import time
from urllib.parse import urlsplit

from . import adapters
from .collection import Fetcher, host_fetcher
from .db import transaction
from .http import CollectionGapError, Response
from .registry import Endpoint

GRACE = 3 * 3600
REMEMBERED = 1000
REPORTED = 100
# The issuer's own feed where the registry has one, otherwise its monitored page.
REFERENCES = """
    WITH reference AS (
        SELECT p.source_id,coalesce(
            (SELECT url FROM source_resources r WHERE r.source_id=p.source_id AND r.current=1
             AND r.field='rss_url' AND r.url<>p.url),
            (SELECT url FROM source_resources r WHERE r.source_id=p.source_id AND r.current=1
             AND r.field='monitor_url' AND r.url<>p.url)) AS url
        FROM source_resources p WHERE p.field='poll_url' AND p.current=1
    )
"""


def shown(source: dict, url: str, response: Response) -> set[str]:
    """Public addresses listed by a feed, or by a page read with the source's own selectors."""
    try:
        items, links, _ = adapters.feed(response)
        return {item.url for item in items} | {link.url for link in links}
    except CollectionGapError:
        options = source.get("poll") or {}
        page = Endpoint(source["id"], 0, 0, url, "listing", 1, options.get("selector"),
                        options.get("link_pattern"), {}, True, 0)
        return {link.url for link in adapters.listing(page, response)}


def collected(conn: sqlite3.Connection, url: str) -> bool:
    """A feed may name the same publication by http, or by a shorter path, than its page."""
    parts = urlsplit(url)
    name = parts.path.rstrip("/").rsplit("/", 1)[-1]
    if len(name) < 12:  # Too short to identify one publication: require the whole address.
        name = parts.path + ("?" + parts.query if parts.query else "")
    stem = parts.netloc.removeprefix("www.")
    return any(
        urlsplit(row[0]).netloc.removeprefix("www.") == stem
        for row in conn.execute(
            "SELECT url FROM report_urls WHERE url=? OR url LIKE ? ESCAPE '!'",
            (url, "%" + name.replace("!", "!!").replace("%", "!%").replace("_", "!_")))
    )


def check(conn: sqlite3.Connection, *, now: int | None = None, limit: int = 5,
          fetch: Fetcher | None = None, grace: int = GRACE) -> dict:
    if not 1 <= limit <= 100:
        raise ValueError("limit must be 1..100")
    current = int(time.time()) if now is None else now
    due = list(conn.execute(REFERENCES + """
        SELECT s.id,s.metadata,f.url,c.state FROM sources s JOIN reference f ON f.source_id=s.id AND f.url IS NOT NULL
        LEFT JOIN feed_checks c ON c.source_id=s.id
        WHERE s.present=1 AND s.active=1 ORDER BY coalesce(c.checked_at,0),s.id LIMIT ?
    """, (limit,)))
    rows = []
    with host_fetcher(conn, now, fetch) as guarded:
        for row in due:
            state = json.loads(row["state"]) if row["state"] else None
            result = {"source": row["id"], "baseline": state is None, "new": 0, "error": None}
            try:
                links = shown(json.loads(row["metadata"]), row["url"], guarded(row["url"], {}))
            except CollectionGapError as exc:
                links, result["error"] = None, str(exc)
                if exc.throttled:
                    # The host asked for a pause: this source keeps its turn for the next run.
                    rows.append({**result, "deferred": True})
                    continue
            if links is not None:
                if state is None:
                    state = {"seen": [], "pending": {}, "missing": [], "covered": 0, "late": 0}
                else:
                    fresh = links.difference(state["seen"])
                    result["new"] = len(fresh)
                    for url in fresh:
                        state["pending"].setdefault(url, current)
                state["seen"] = (sorted(links) + [u for u in state["seen"] if u not in links])[:REMEMBERED]
            if state is not None:
                for url, first in list(state["pending"].items()):
                    if collected(conn, url):
                        state["covered"] += 1
                    elif current - first > grace:
                        state["missing"] = [*state["missing"], url][-REPORTED:]
                    else:
                        continue
                    del state["pending"][url]
                late = [url for url in state["missing"] if collected(conn, url)]
                state["late"] += len(late)
                state["missing"] = [url for url in state["missing"] if url not in late]
                result.update(covered=state["covered"], late=state["late"],
                              pending=len(state["pending"]), missing=state["missing"])
            with transaction(conn):
                # A failed read keeps its place in the rotation and its earlier findings.
                conn.execute("""
                    INSERT INTO feed_checks VALUES(?,?,?) ON CONFLICT(source_id)
                    DO UPDATE SET checked_at=excluded.checked_at,state=excluded.state
                """, (row["id"], current, json.dumps(state) if state is not None else ""))
            rows.append(result)
    return {"checked": rows, "missing": sum(len(r.get("missing") or ()) for r in rows)}


def summary(conn: sqlite3.Connection) -> dict:
    """Every checked source's standing, without reading the network."""
    rows = []
    for row in conn.execute("SELECT source_id,checked_at,state FROM feed_checks ORDER BY source_id"):
        state = json.loads(row["state"]) if row["state"] else {}
        rows.append({"source": row["source_id"], "checked_at": row["checked_at"],
                     "covered": state.get("covered", 0), "late": state.get("late", 0),
                     "pending": len(state.get("pending", {})), "missing": state.get("missing", [])})
    unchecked = conn.execute(REFERENCES + """
        SELECT count(*) FROM sources s JOIN reference f ON f.source_id=s.id AND f.url IS NOT NULL
        WHERE s.present=1 AND s.active=1 AND s.id NOT IN (SELECT source_id FROM feed_checks)
    """).fetchone()[0]
    return {"sources": rows, "unchecked": unchecked,
            "covered": sum(r["covered"] for r in rows), "missing": sum(len(r["missing"]) for r in rows)}
