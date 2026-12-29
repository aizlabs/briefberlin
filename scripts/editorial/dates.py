"""Find the day a public page or document was published, without guessing.

A page shows many dates: events, deadlines, validity, last change, other articles. The chain
below asks the most explicit sources first and stops at the first answer. The text steps answer
only when the place they look at shows exactly one date, so an ambiguous page stays undated.
"""

import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import unquote, urlsplit

from bs4 import BeautifulSoup, Tag

MONTHS = {name: number for number, names in enumerate((
    ("januar", "jan", "january"), ("februar", "feb", "february"), ("märz", "maerz", "mär", "mrz", "march", "mar"),
    ("april", "apr"), ("mai", "may"), ("juni", "jun", "june"), ("juli", "jul", "july"),
    ("august", "aug"), ("september", "sep", "sept"), ("oktober", "okt", "october", "oct"),
    ("november", "nov"), ("dezember", "dez", "december", "dec")), 1) for name in names}
NUMERIC = r"(?<![\d.])(\d{1,2})\.\s?(\d{1,2})\.\s?(20\d\d)(?!\d)"
NAMED = r"(?<!\d)(\d{1,2})\.?\s+(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?\s+(20\d\d)(?!\d)"
ISO = r"(?<!\d)(20\d\d)-(\d{2})-(\d{2})(?!\d)"
TEXT_DATE = re.compile(f"{NUMERIC}|{NAMED}|{ISO}", re.I)
URL_DATE = re.compile(r"/(20\d\d)/(\d{1,2})/(\d{1,2})(?:/|$)|/(20\d\d)-(\d{2})-(\d{2})(?:[-_/.]|$)"
                      r"|[/~_](\d{2})-(\d{2})-(20\d\d)(?:[-_/.]|$)")
# Words that introduce the day a text was issued: a release label or a city dateline.
ISSUED = re.compile(
    r"(?:(?:Pressemitteilung|Polizeimeldung|Pressemeldung|Presseinformation|Weisung)(?:\s+Nr\.?)?(?:\s+[\w/.-]+)?\s+vom"
    r"|Nr\.\s*[\w/.-]+\s+vom|Erschienen\s+am|Veröffentlicht(?:\s+am)?:?|Datum:?"
    r"|(?:Pressemitteilung|Presseinformation)\s*[,|]"
    r"|(?:Berlin|Potsdam|Schwerin)\s*,(?:\s+den)?)\s*$", re.I)
HEAD_META = ('meta[property="article:published_time" i], meta[itemprop=datePublished], '
             'meta[name="article:published_time" i], meta[property="og:article:published_time" i], '
             'meta[name="dc.date.issued" i], meta[name="dcterms.issued" i], meta[name="dcterms.date" i], '
             'meta[name="dc.date" i], meta[name="date" i]')
REGION = "article, main, [role=main], #content"
BEFORE_HEADLINE, AFTER_HEADLINE, DATELINE_REACH, DOCUMENT_START = 300, 400, 1500, 700


def day(year, month, number) -> date | None:
    try:
        return date(int(year), int(month), int(number))
    except (TypeError, ValueError):
        return None


def stamp(raw: str) -> date | None:
    """A machine-written date: ISO 8601 with or without a time."""
    match = re.match(r"\s*(20\d\d)-(\d{2})-(\d{2})", raw or "")
    return day(*match.groups()) if match else None


def text_dates(text: str) -> list[date]:
    found = []
    for m in TEXT_DATE.finditer(text):
        if m[1]:
            value = day(m[3], m[2], m[1])
        elif m[4]:
            value = day(m[6], MONTHS[m[5].lower()], m[4])
        else:
            value = day(m[7], m[8], m[9])
        if value:
            found.append(value)
    return found


def only(text: str) -> date | None:
    """The date of a passage that shows exactly one."""
    distinct = set(text_dates(text))
    return next(iter(distinct)) if len(distinct) == 1 else None


def issued(text: str) -> date | None:
    """The first date that directly follows a release label or a city dateline."""
    for m in TEXT_DATE.finditer(text):
        if ISSUED.search(text[max(0, m.start() - 60):m.start()]):
            return next(iter(text_dates(m[0])), None)
    return None


def touching(before: str, after: str) -> date | None:
    """A date that ends right at the headline's start or begins right at its end."""
    edge = " \t–—-|·:,;/"
    tail, head = before.rstrip(edge)[-24:], after.lstrip(edge)[:24]
    last = [m for m in TEXT_DATE.finditer(tail) if m.end() == len(tail)]
    first = TEXT_DATE.match(head)
    match = last[-1] if last else first
    return next(iter(text_dates(match[0])), None) if match else None


def structured(doc: BeautifulSoup) -> str:
    for script in doc.select('script[type="application/ld+json"]'):
        try:
            pending = [json.loads(script.string or "", strict=False)]
        except ValueError:
            continue
        while pending:
            node = pending.pop()
            if isinstance(node, list):
                pending.extend(node)
            elif isinstance(node, dict):
                value = node.get("datePublished")
                if isinstance(value, str) and stamp(value):
                    return value
                pending.extend(v for v in node.values() if isinstance(v, (dict, list)))
    return ""


def from_url(url: str) -> date | None:
    match = URL_DATE.search(unquote(urlsplit(url).path))
    if not match:
        return None
    g = match.groups()
    return day(*g[:3]) if g[0] else day(*g[3:6]) if g[3] else day(g[8], g[7], g[6])


def visible(doc: BeautifulSoup) -> tuple[str, int, int, bool]:
    """The main region's text, where its headline starts and ends (-1: none found), and whether
    the whole page had to be read because the headline lies outside the main region."""
    for node in doc.select("script, style, nav, footer, form, noscript, svg, aside, [hidden]"):
        node.decompose()
    root = doc.select_one("article") or doc.select_one(REGION) or doc.body or doc
    headline = root.find("h1") or doc.find("h1")
    text = re.sub(r"\s+", " ", root.get_text(" ", strip=True))
    title = re.sub(r"\s+", " ", headline.get_text(" ", strip=True)) if isinstance(headline, Tag) else ""
    at = text.find(title) if title else -1
    whole = bool(title) and at < 0
    if whole:
        # The headline sits outside the main region: read the whole page instead.
        text = re.sub(r"\s+", " ", (doc.body or doc).get_text(" ", strip=True))
        at = text.find(title)
    return text, at, at + len(title) if at >= 0 else -1, whole


def page_date(body: bytes, url: str = "", link_title: str = "", *,
              today: date | None = None) -> tuple[date | None, str, str]:
    """The publication day of an HTML page, the step that found it, and the page's own
    machine-written timestamp when that is where the day came from (it may carry a time)."""
    today = today or date.today()
    doc = BeautifulSoup(body, "html.parser")

    def steps():
        node = doc.select_one(HEAD_META)
        raw = str(node.get("content") or "") if node else ""
        yield "meta", stamp(raw), raw
        raw = structured(doc)
        yield "structured-data", stamp(raw), raw
        node = doc.select_one("[itemprop=datePublished], time[pubdate]")
        raw = str(node.get("content") or node.get("datetime") or "") if node else ""
        yield "markup", stamp(raw) or (only(node.get_text(" ", strip=True)) if node else None), raw
        yield from ((step, value, "") for step, value in text_steps())

    def text_steps():
        yield "address", from_url(url)
        text, at, end, whole = visible(doc)
        if at < 0:
            yield "issued-label", issued(text[:DATELINE_REACH])
            return
        # A date inside the headline belongs to the story (an event, an earlier release),
        # so only the text before and after the headline is searched.
        before, after = text[max(0, at - BEFORE_HEADLINE):at], text[end:end + DATELINE_REACH]
        # Around a headline outside the main region lie menus and teasers of other texts, so
        # there only a date set directly against the headline counts.
        if not whole:
            yield "issued-label", issued(before) or issued(after)
        # A date set directly against the headline is its dateline, whatever follows.
        yield "beside-headline", touching(before, after)
        if not whole:
            yield "headline", only(before + " " + after[:AFTER_HEADLINE])

    for step, value, raw in steps():
        if value and value <= today + timedelta(days=1):
            return value, step, raw if stamp(raw) == value else ""
    return None, "", ""


def document_date(text: str, link_title: str = "", url: str = "", *,
                  today: date | None = None) -> tuple[date | None, str]:
    """The issue day of a PDF from its link title, address or opening lines."""
    today = today or date.today()
    for step, value in (("link-title", only(link_title)), ("address", from_url(url)),
                        ("issued-label", issued(text[:DOCUMENT_START])),
                        ("document-start", only(text[:DOCUMENT_START]))):
        if value and value <= today + timedelta(days=1):
            return value, step
    return None, ""


def iso(value: date | None) -> str:
    return datetime(value.year, value.month, value.day).date().isoformat() if value else ""
