"""Publication dates: one reduced page per pattern met on real sources, and the saved corpus."""

import collections
import json
import os
import subprocess
from datetime import date
from pathlib import Path

import pytest

from scripts.editorial import dates

TODAY = date(2026, 12, 29)
CORPUS = Path(os.environ.get("BB_DATE_CORPUS", Path(__file__).parents[1] / "private-input/date-corpus"))


def page(inner: str, head: str = "") -> bytes:
    return f"<html><head>{head}</head><body><nav>Presse 01.01.2026</nav>{inner}</body></html>".encode()


# (name of the source the pattern comes from, page, address, expected day, expected step)
FOUND = [
    ("press portal: structured data beats the visible teaser dates",
     page("<article><h1>Graffiti: Festnahme auf frischer Tat</h1><p>28.12.2026 – 11:32</p>"
          "<p>Weitere Meldungen 23.12.2026</p></article>",
          '<script type="application/ld+json">{"@graph": [{"@type": "NewsArticle", '
          '"datePublished": "2026-12-28T11:32:49", "dateModified": "2026-12-29T08:00:00"}]}</script>'),
     "https://example.org/pm/70238/6417072", date(2026, 12, 28), "structured-data"),
    ("public prosecutor: dcterms.date meta tag",
     page("<main><h1>Haftbefehl vollstreckt</h1><p>In der Nacht zum 3. Dezember 2026 fielen Schüsse.</p></main>",
          '<meta name="dcterms.date" content="2026-12-10">'),
     "https://example.org/presse/pressemitteilung.1750297.php", date(2026, 12, 10), "meta"),
    ("science news service: day in the address",
     page("<main><h1>Resiliente Städte</h1><p>Die Tagung findet am 14.01.2027 statt.</p></main>"),
     "https://example.org/2026/12/22/resiliente-staedte", date(2026, 12, 22), "address"),
    ("finance ministry: day-month-year in the address",
     page("<main><h1>Umsatzsteuer-Regeln</h1><p>Ab dem 1. Januar 2027 gelten neue Regeln.</p></main>"),
     "https://example.org/pressemitteilung/~15-12-2026-umsatzsteuer", date(2026, 12, 15), "address"),
    ("public prosecutor: 'Pressemitteilung Nr. 229 vom' beats the day of the event",
     page("<main><h1>Versuchtes Tötungsdelikt in Tegel</h1><p>Pressemitteilung Nr. 229 vom 10.12.2026</p>"
          "<p>In der Nacht zum 3. Dezember 2026 wurden zwei Männer verletzt.</p></main>"),
     "", date(2026, 12, 10), "issued-label"),
    ("university: 'Nr. 153/2026 vom' after a subtitle with the day of the event",
     page("<main><h1>Uni im Gespräch</h1><p>Reihe startet am 2. Dezember 2026</p>"
          "<p>Nr. 153/2026 vom 01.12.2026</p></main>"),
     "", date(2026, 12, 1), "issued-label"),
    ("state police: 'Datum' field beside the day of the accident",
     page("<main><h1>Verkehrsunfall mit Verletzten</h1><p>Kategorie Verkehrsunfall Datum 28.12.2026</p>"
          "<p>Vier Fahrzeuge waren am 27.12.2026 in einen Unfall verwickelt.</p></main>"),
     "", date(2026, 12, 28), "issued-label"),
    ("housing company: 'Pressemitteilung | Berlin,' with a month name, deadline in the headline",
     page("<main><h1>Bewerbungsfrist verlängert: Noch bis zum 23. November 2026</h1>"
          "<p>Pressemitteilung | Berlin, 02. November 2026</p><p>Noch bis zum 23. November 2026.</p></main>"),
     "", date(2026, 11, 2), "issued-label"),
    ("housing company: city dateline far below the headline",
     page("<main><h1>Richtfest für 53 Wohnungen</h1><p>" + "Rohbau fertiggestellt. " * 30 + "</p>"
          "<p>Berlin, 11. November 2026 – Die Gesellschaft feierte am 10.11.2026 Richtfest.</p></main>"),
     "", date(2026, 11, 11), "issued-label"),
    ("waste management: day directly after the headline, event day in the teaser",
     page("<main><h1>Freier Eintritt am Samstag</h1><p>18.11.2026 – Am 21. November 2026 wird gefeiert.</p></main>"),
     "", date(2026, 11, 18), "beside-headline"),
    ("water utility: day directly before the headline",
     page("<main><p>30.10.2026</p><h1>Wasserbetriebe passen Gebühren an</h1>"
          "<p>Ab 1. Januar 2027 gelten neue Gebühren.</p></main>"),
     "", date(2026, 10, 30), "beside-headline"),
    ("development bank: headline outside the article, day beside it",
     page("<header><h1>IBA startet Suche</h1><p><time datetime='2026-12-11'>11.12.2026</time> Berlin</p></header>"
          "<article><p>Der Aufsichtsrat beschließt die Stellenprofile.</p></article>"),
     "", date(2026, 12, 11), "beside-headline"),
    ("memorial foundation: one single day near the headline",
     page("<main><p>Zurück</p><h1>Neue Ausstellung</h1><p>Das Museum, Stand 22.7.2026, bleibt geöffnet.</p></main>"),
     "", date(2026, 7, 22), "headline"),
]

# (reason no date may be given, page, address)
NOT_FOUND = [
    ("a deadline in a time tag is not a publication day",
     page('<article><h1>Event</h1><time datetime="2023-11-14">Deadline</time><p>Registration closes.</p></article>'), ""),
    ("two different days near the headline and no label",
     page("<main><h1>Programm</h1><p>Vom 3.12.2026 bis 5.12.2026 geöffnet.</p></main>"), ""),
    ("the only day lies in the future (an announced event)",
     page("<main><h1>Tag der offenen Tür</h1><p>Wir laden am 14.03.2027 ein.</p></main>"), ""),
    ("the only day stands inside the headline",
     page("<main><h1>Korrektur der Pressemitteilung vom 11.09.2026</h1><p>Beginn um 12.30 Uhr.</p></main>"), ""),
    ("an overview page: headline outside the main region, teasers with days around it",
     page("<header><h1>Aktuelles aus Lichtenberg</h1><p>Alle Meldungen</p></header>"
          "<main><p>28.12.2026 – 18:39 Presseschau</p><p>27.12.2026 Polizei</p></main>"), ""),
    ("last change is not publication",
     page("<main><h1>Hinweise</h1><p>Hier stehen Hinweise.</p></main>",
          '<meta property="article:modified_time" content="2026-11-19T13:57:22+00:00">'), ""),
]


@pytest.mark.parametrize(("name", "body", "url", "expected", "step"), FOUND, ids=[row[0] for row in FOUND])
def test_page_date_is_found_where_real_sources_put_it(name, body, url, expected, step):
    assert dates.page_date(body, url, today=TODAY)[:2] == (expected, step)


@pytest.mark.parametrize(("name", "body", "url"), NOT_FOUND, ids=[row[0] for row in NOT_FOUND])
def test_page_stays_undated_rather_than_guessed(name, body, url):
    assert dates.page_date(body, url, today=TODAY)[0] is None


def test_structured_timestamp_keeps_its_time_of_day():
    found, step, raw = dates.page_date(FOUND[0][1], today=TODAY)
    assert (step, raw) == ("structured-data", "2026-12-28T11:32:49")
    assert dates.page_date(FOUND[5][1], today=TODAY)[2] == ""


@pytest.mark.parametrize(("text", "title", "url", "expected", "step"), [
    ("Weisung 202612021 vom 23.12.2026 – Materialien Gültig ab: 18.01.2027", "Weisung 202612021 vom 23.12.2026",
     "https://example.org/datei/weisung.pdf", date(2026, 12, 23), "link-title"),
    ("Amtsblatt für Berlin 76. Jahrgang Nr. 55 Ausgegeben zu Berlin am 18. Dezember 2026", "Amtsblatt Nr. 55",
     "https://example.org/abl_55.pdf", date(2026, 12, 18), "document-start"),
    ("Pressemitteilung vom 09.12.2026 Anklage wegen Betrugs am 02.03.2025", "Anklage erhoben",
     "https://example.org/pm.pdf", date(2026, 12, 9), "issued-label"),
    ("Gültig ab 01.01.2027 bis 31.12.2027", "Merkblatt", "https://example.org/merkblatt.pdf", None, ""),
])
def test_document_date_comes_from_title_address_or_opening_lines(text, title, url, expected, step):
    assert dates.document_date(text, title, url, today=TODAY) == (expected, step)


@pytest.mark.parametrize(("text", "expected"), [
    ("am 3. Dez. 2026 und", [date(2026, 12, 3)]), ("14.01.2026", [date(2026, 1, 14)]),
    ("22.7.2026", [date(2026, 7, 22)]), ("2026-12-28 11:32", [date(2026, 12, 28)]),
    ("1. März 2026", [date(2026, 3, 1)]), ("31.02.2026", []), ("Tel. 030.12.2026789", []), ("Mai 2026", []),
])
def test_text_dates_read_german_and_numeric_forms(text, expected):
    assert dates.text_dates(text) == expected


@pytest.mark.skipif(not (CORPUS / "index.json").exists(), reason="no saved pages (private-input/date-corpus)")
def test_saved_pages_keep_their_labelled_dates():
    """The pages that arrived undated in the first trial, with dates labelled by reading them."""
    labels = {}
    for path in sorted(CORPUS.glob("labels_*.json")):
        labels.update(json.loads(path.read_text()))
    outcome = collections.Counter()
    for row in json.loads((CORPUS / "index.json").read_text()):
        truth = labels[str(row["id"])]["date"]
        body = (CORPUS / f"{row['id']}.bin").read_bytes()
        if body.startswith(b"%PDF-"):
            text = subprocess.run(["pdftotext", "-f", "1", "-l", "5", "-enc", "UTF-8", "-", "-"], input=body,
                                  capture_output=True, timeout=30).stdout.decode("utf8", "replace")
            found = dates.document_date(" ".join(text.split()), row["title"], row["url"], today=TODAY)[0]
        else:
            found = dates.page_date(body, row["url"], row["title"], today=TODAY)[0]
        got = dates.iso(found) or None
        outcome["right" if got == truth else "missed" if not got else "invented" if not truth else "wrong"] += 1
    total = sum(outcome.values())
    assert outcome["right"] >= 0.98 * total, dict(outcome)
    assert outcome["wrong"] + outcome["invented"] <= 0.01 * total, dict(outcome)
