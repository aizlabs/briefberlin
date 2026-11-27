"""Offline cases for exhaustive feed reading, shared feeds and host pacing."""

import io
import json
from contextlib import closing
from email.utils import formatdate

import pytest
import requests
from pyrate_limiter import Rate
from requests.adapters import HTTPAdapter

from scripts.editorial import collection, feed_check
from scripts.editorial.collection import CONTINUITY_GAP, collect
from scripts.editorial.db import connect, transaction
from scripts.editorial.http import Client, CollectionGapError, Response, max_age
from scripts.editorial.inventory import read_registry
from scripts.editorial.registry import due_endpoints, sync_registry

NOW = 1700000000
ORIGIN = "https://example.org"
FEED = ORIGIN + "/feed?q="


def registry(path, *members, **poll):
    """Members are (source id, feed address, extra poll settings, extra source fields)."""
    sources = []
    for name, url, options, fields in members:
        sources.append({"id": name, "publisher": name.title(), "scope": "Berlin", "active": True,
                        "monitor_url": ORIGIN + "/" + name, "rss_url": url, **fields,
                        "poll": {"endpoint_id": "shared", "adapter": "feed", "interval_minutes": 10,
                                 **poll, **options}})
    path.write_text(json.dumps({"schema_version": 1, "sources": sources}))
    return path


@pytest.fixture
def conn(tmp_path):
    with closing(connect(tmp_path / "host.db")) as db:
        yield db


def feed(*numbers, tags=None):
    items = "".join(f"""<item><title>Release {n}</title><link>{ORIGIN}/release/{n}</link>
        <guid isPermaLink="false">guid-{n}</guid><pubDate>{formatdate(NOW - 3600, usegmt=True)}</pubDate>
        {f'<category domain="source">{tags[n]}</category>' if tags else ''}
        <description>The district office announced measure number {n} for residents.</description>
        </item>""" for n in numbers)
    return f'<rss version="2.0"><channel><title>All</title>{items}</channel></rss>'.encode()


def pages(book, seen=None):
    def fetch(url, headers):
        if seen is not None:
            seen.append(url)
        if isinstance(book[url], Exception):
            raise book[url]
        return Response(url, book[url])
    return fetch


def state(conn):
    return dict(conn.execute("SELECT next_due,failures,last_failure,cursor FROM poll_state").fetchone())


def gaps(conn):
    return [row[0] for row in conn.execute("SELECT category FROM collection_gaps ORDER BY category")]


def test_paged_feed_reads_back_to_a_known_item(conn, tmp_path):
    sync_registry(conn, registry(tmp_path / "r", ("all", FEED, {}, {}), paginate="page"))
    collect(conn, now=NOW, fetch=pages({FEED: feed(2, 1)}))
    asked = []
    book = {FEED: feed(8, 7), FEED + "&page=2": feed(6, 5), FEED + "&page=3": feed(4, 3),
            FEED + "&page=4": feed(2, 1)}
    row, = collect(conn, now=NOW + 700, fetch=pages(book, asked))["endpoints"]
    assert asked == list(book)  # It stops at the first page holding a known item.
    assert row["new_revisions"] == 6 and row["errors"] == []
    assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 8
    asked.clear()
    collect(conn, now=NOW + 1400, fetch=pages({FEED: feed(9, 8)}, asked))
    assert asked == [FEED]  # An overlapping newest page needs no older page.


def test_feed_that_ends_before_a_known_item_is_complete(conn, tmp_path):
    sync_registry(conn, registry(tmp_path / "r", ("all", FEED, {}, {}), paginate="page"))
    collect(conn, now=NOW, fetch=pages({FEED: feed(1)}))
    book = {FEED: feed(5, 4), FEED + "&page=2": feed(3), FEED + "&page=3": feed()}
    row, = collect(conn, now=NOW + 700, fetch=pages(book))["endpoints"]
    assert row["new_revisions"] == 3 and row["errors"] == []  # The whole feed was read.


def test_lost_continuity_is_reported_for_a_day(conn, tmp_path):
    sync_registry(conn, registry(tmp_path / "r", ("all", FEED, {}, {})))
    collect(conn, now=NOW, fetch=pages({FEED: feed(2, 1)}))
    row, = collect(conn, now=NOW + 700, fetch=pages({FEED: feed(9, 8)}))["endpoints"]
    assert row["errors"] == [CONTINUITY_GAP] and row["new_revisions"] == 2
    row, = collect(conn, now=NOW + 1400, fetch=pages({FEED: feed(10, 9)}))["endpoints"]
    assert row["errors"] == [CONTINUITY_GAP] and gaps(conn) == [CONTINUITY_GAP]
    row, = collect(conn, now=NOW + 700 + 86400, fetch=pages({FEED: feed(11, 10)}))["endpoints"]
    assert row["errors"] == [] and gaps(conn) == []


def test_unreadable_older_page_is_retried_from_the_same_memory(conn, tmp_path):
    sync_registry(conn, registry(tmp_path / "r", ("all", FEED, {}, {}), paginate="page"))
    collect(conn, now=NOW, fetch=pages({FEED: feed(2, 1)}))
    broken = {FEED: feed(6, 5), FEED + "&page=2": CollectionGapError("HTTP 500")}
    row, = collect(conn, now=NOW + 700, fetch=pages(broken))["endpoints"]
    assert row["errors"] == ["older feed page unavailable: HTTP 500"]
    assert "guid-6" not in json.loads(state(conn)["cursor"])["recent"]
    whole = {FEED: feed(6, 5), FEED + "&page=2": feed(4, 3), FEED + "&page=3": feed(2, 1)}
    row, = collect(conn, now=NOW + 1400, fetch=pages(whole))["endpoints"]
    assert row["errors"] == [] and conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 6


def test_shared_feed_credits_the_tagged_issuer(conn, tmp_path):
    tags = {1: "Bezirksamt Mitte", 2: "Polizei Berlin", 3: "Neue Stelle"}
    members = [("mitte", FEED, {"tag": "Bezirksamt Mitte"}, {}), ("polizei", FEED, {"tag": "Polizei Berlin"}, {}),
               ("portal", FEED, {}, {})]
    sync_registry(conn, registry(tmp_path / "r", *members))
    collect(conn, now=NOW, fetch=pages({FEED: feed(3, 2, 1, tags=tags)}))
    credited = {(row["url"], row["source_id"], row["publisher"]) for row in conn.execute("""
        SELECT r.url,s.source_id,v.publisher FROM source_sightings s
        JOIN report_revisions v ON v.id=s.revision_id JOIN reports r ON r.id=v.report_id""")}
    assert credited == {(ORIGIN + "/release/1", "mitte", "Mitte"), (ORIGIN + "/release/2", "polizei", "Polizei"),
                        (ORIGIN + "/release/3", "portal", "Portal")}
    sync_registry(conn, registry(tmp_path / "r", *members[:2]))
    tags[4] = "Noch eine Stelle"
    row, = collect(conn, now=NOW + 700, fetch=pages({FEED: feed(4, 3, tags=tags)}))["endpoints"]
    assert row["new_revisions"] == 0 and "no configured issuer" in row["errors"][0]


def test_registry_rejects_paging_and_tags_outside_feeds(tmp_path):
    path = registry(tmp_path / "r", ("a", FEED, {"paginate": "page=1"}, {}))
    with pytest.raises(ValueError, match="invalid paginate"):
        read_registry(path)
    raw = json.loads(registry(tmp_path / "r", ("a", FEED, {"tag": "A"}, {})).read_text())
    raw["sources"][0]["poll"]["adapter"] = "listing"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="require the feed adapter"):
        read_registry(path)


def test_host_wait_defers_the_poll_without_blaming_the_endpoint(conn, tmp_path):
    sync_registry(conn, registry(tmp_path / "r", ("all", FEED, {}, {})))
    collect(conn, now=NOW, fetch=pages({FEED: feed(1)}))
    wait = pages({FEED: CollectionGapError("HTTP 429", NOW + 5000)})
    row, = collect(conn, now=NOW + 700, fetch=wait)["endpoints"]
    after = state(conn)
    assert row["deferred"] and row["errors"] == ["HTTP 429"]
    assert after["failures"] == 0 and after["last_failure"] is None and gaps(conn) == []
    assert NOW + 5000 <= after["next_due"] < NOW + 5000 + 240
    assert collect(conn, now=NOW + 4000, fetch=wait)["endpoints"] == []
    broken = pages({FEED: CollectionGapError("HTTP 500")})
    row, = collect(conn, now=NOW + 6000, fetch=broken)["endpoints"]
    assert not row["deferred"] and state(conn)["failures"] == 1 and gaps(conn) == ["HTTP 500"]


def test_poll_waits_for_the_servers_freshness_and_the_sources_pace(conn, tmp_path):
    sync_registry(conn, registry(tmp_path / "r", ("all", FEED, {}, {})))
    collect(conn, now=NOW, fetch=lambda url, headers: Response(url, feed(1), max_age=1800))
    assert state(conn)["next_due"] == NOW + 1800  # Longer than the configured ten minutes.
    ep, = due_endpoints(conn, now=NOW + 1800)
    week = 7 * 86400
    assert collection.interval(conn, ep, NOW + 3600, NOW) == 600  # No week of history yet.
    assert collection.interval(conn, ep, NOW + week, NOW) == 2400  # Nothing new in a week.
    with transaction(conn):
        revision = conn.execute("SELECT id FROM report_revisions").fetchone()[0]
        conn.execute("UPDATE source_sightings SET first_seen=?", (NOW + week,))
    assert collection.interval(conn, ep, NOW + week + 1, NOW) == 2400  # One item a week.
    with transaction(conn):
        for n in range(400):
            conn.execute("INSERT INTO reports(url,first_seen,last_seen) VALUES(?,?,?)", (f"u{n}", NOW, NOW))
            conn.execute("""INSERT INTO report_revisions(report_id,content_hash,title,evidence,publisher,
                observed_at,eligible) SELECT max(id),'h','t','e','p',?,0 FROM reports""", (NOW,))
            conn.execute("""INSERT INTO source_sightings SELECT max(id),'all','shared',1,?,?,1
                FROM report_revisions""", (NOW + week, NOW + week))
    assert revision and collection.interval(conn, ep, NOW + week + 1, NOW) == week // 401


class Canned(HTTPAdapter):
    def __init__(self, status=200, headers=None):
        super().__init__()
        self.status, self.headers, self.sent = status, headers or {}, []

    def send(self, request, **kwargs):
        self.sent.append(request.url)
        reply = requests.Response()
        reply.status_code, reply.url, reply.request = self.status, request.url, request
        reply.headers.update(self.headers)
        reply.raw = io.BytesIO(b"<rss/>")
        return reply


def test_client_paces_each_host_and_reads_freshness(tmp_path):
    with Client(state=tmp_path / "rates.db", rates=(Rate(1, 60_000),), max_wait=0.2) as client:
        wire = Canned(headers={"Cache-Control": "public, max-age=600"})
        client.session.mount("https://", wire)
        assert client("https://example.org/a", {}).max_age == 600
        with pytest.raises(CollectionGapError, match="host rate limit") as waited:
            client("https://example.org/b", {})
        assert waited.value.throttled and wire.sent == ["https://example.org/a"]
        assert client("https://example.net/a", {}).status == 200  # Another host has its own bucket.
    with Client(state=tmp_path / "rates.db", rates=(Rate(1, 60_000),), max_wait=0.2) as later:
        later.session.mount("https://", Canned())
        with pytest.raises(CollectionGapError, match="host rate limit"):
            later("https://example.org/c", {})  # A new run inherits the host's bucket.
    with Client(max_wait=0.2) as client:
        client.session.mount("https://", Canned(429))
        with pytest.raises(CollectionGapError, match="HTTP 429") as refused:
            client("https://example.com/a", {})
        assert refused.value.throttled  # No Retry-After still means the host wants a pause.
    assert max_age("no-cache, max-age=600") == 0 and max_age("s-maxage=5") == 0


def test_feed_check_accepts_the_feeds_own_form_of_an_address(conn):
    with transaction(conn):
        for n, url in enumerate(("http://www.example.org/de/pressemitteilungen_30365.php",
                                 "https://example.org/kundennaehe-mit-sprechzeiten.html",
                                 "https://example.org/news/7"), 1):
            conn.execute("INSERT INTO reports(id,url,first_seen,last_seen) VALUES(?,?,0,0)", (n, url))
            conn.execute("INSERT INTO report_urls VALUES(?,?)", (url, n))
    assert feed_check.collected(conn, "https://www.example.org/de/pressemitteilungen_30365.php")
    assert feed_check.collected(conn, "https://example.org/presse/detail/kundennaehe-mit-sprechzeiten.html")
    assert not feed_check.collected(conn, "https://example.net/presse/detail/kundennaehe-mit-sprechzeiten.html")
    assert not feed_check.collected(conn, "https://example.org/presse/7")  # Short names need the full path.
    assert not feed_check.collected(conn, "https://example.org/de/pressemitteilungen%30365.php")


def test_feed_check_reports_what_the_feed_never_delivered(conn, tmp_path):
    own = ORIGIN + "/own-feed"
    sync_registry(conn, registry(tmp_path / "r", ("mitte", own, {}, {"poll_url": FEED})))
    assert due_endpoints(conn, now=NOW)[0].url == FEED
    collect(conn, now=NOW, fetch=pages({FEED: feed(1)}))
    first = feed_check.check(conn, now=NOW, fetch=pages({own: feed(1)}))
    assert first["checked"][0]["baseline"] and first["missing"] == 0
    collect(conn, now=NOW + 700, fetch=pages({FEED: feed(2, 1)}))
    row, = feed_check.check(conn, now=NOW + 800, fetch=pages({own: feed(4, 3, 2, 1)}))["checked"]
    assert (row["new"], row["covered"], row["pending"], row["missing"]) == (3, 1, 2, [])
    late = feed_check.check(conn, now=NOW + 800 + feed_check.GRACE + 1, fetch=pages({own: feed(4, 3, 2, 1)}))
    assert late["missing"] == 2 and feed_check.summary(conn)["missing"] == 2
    collect(conn, now=NOW + 20000, fetch=pages({FEED: feed(3, 2)}))
    row, = feed_check.check(conn, now=NOW + 20100, fetch=pages({own: CollectionGapError("HTTP 500")}))["checked"]
    assert row["error"] == "HTTP 500" and row["late"] == 1 and row["missing"] == [ORIGIN + "/release/4"]
    before = conn.execute("SELECT checked_at FROM feed_checks").fetchone()[0]
    wait = pages({own: CollectionGapError("HTTP 429", NOW + 30000)})
    row, = feed_check.check(conn, now=NOW + 20200, fetch=wait)["checked"]
    assert row["deferred"] and conn.execute("SELECT checked_at FROM feed_checks").fetchone()[0] == before
