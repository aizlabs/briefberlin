"""Bounded, sequential HTTP reads. Each collection tick shares one host budget."""

import os
import threading
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit

import requests

from .inventory import check_url


class CollectionGapError(Exception):
    """A printable category, without downloaded text, URLs or request headers."""

    def __init__(self, category: str, retry_at: int = 0):
        super().__init__(category)
        self.retry_at = retry_at


@dataclass(frozen=True)
class Response:
    url: str
    body: bytes
    status: int = 200
    media: str = "text/html"
    etag: str = ""
    modified: str = ""


def retry_time(value: str, now: int) -> int:
    try:
        if value.isascii() and value.isdecimal() and len(value) <= 10:
            return now + int(value)
        dt = parsedate_to_datetime(value)
        return max(now, int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()))
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


# One site is asked at most once per this many seconds, across every client in the process.
# A burst is what makes a site answer 429 and close itself to us for minutes.
HOST_GAP = float(os.environ.get("BB_COLLECT_HOST_GAP", "1.0"))
_last_request: dict[str, float] = {}
_pace_lock = threading.Lock()


def pace(name: str, gap: float | None = None, *, clock=time.monotonic, sleep=time.sleep) -> None:
    """Wait until this site may be asked again, and book the slot."""
    gap = HOST_GAP if gap is None else gap
    with _pace_lock:
        start = max(clock(), _last_request.get(name, 0.0) + gap)
        _last_request[name] = start
    delay = start - clock()
    if delay > 0:
        sleep(delay)


class Client:
    def __init__(self, *, per_host: int = 16, max_bytes: int = 4 * 1024 * 1024,
                 before_request: Callable[[str], None] | None = None):
        self.per_host = per_host
        self.max_bytes = max_bytes
        self.counts: Counter[str] = Counter()
        self.before_request = before_request

    def __call__(self, url: str, headers: dict[str, str]) -> Response:
        original_host = host(url)
        deadline = time.monotonic() + 25
        with requests.Session() as session:
            session.trust_env = False  # Public reads never consult .netrc or proxy credentials.
            session.headers["User-Agent"] = "BriefBerlin-Editorial/1.0"
            for _ in range(4):
                try:
                    check_url(url)
                except ValueError:
                    raise CollectionGapError("invalid public URL") from None
                if host(url) != original_host:
                    raise CollectionGapError("redirect outside source host")
                if self.before_request:
                    self.before_request(url)
                if self.counts[original_host] >= self.per_host:
                    raise CollectionGapError("tick host request limit")
                self.counts[original_host] += 1
                pace(original_host)
                if time.monotonic() >= deadline:
                    raise CollectionGapError("request deadline")
                try:
                    with session.get(url, headers=headers, timeout=(4, 10), stream=True,
                                     allow_redirects=False) as response:
                        code = response.status_code
                        if code in (301, 302, 303, 307, 308):
                            location = response.headers.get("Location")
                            if not location:
                                raise CollectionGapError("redirect missing location")
                            url = urljoin(url, location)
                            continue
                        if code not in (200, 304):
                            retry = retry_time(response.headers.get("Retry-After", ""), int(time.time()))
                            raise CollectionGapError(f"HTTP {code}", retry)
                        body = bytearray()
                        for chunk in response.iter_content(16384):
                            if time.monotonic() >= deadline:
                                raise CollectionGapError("request deadline")
                            if len(body) + len(chunk) > self.max_bytes:
                                raise CollectionGapError("response size limit")
                            body.extend(chunk)
                        return Response(response.url, bytes(body), code,
                                        response.headers.get("Content-Type", "").lower(),
                                        response.headers.get("ETag", ""),
                                        response.headers.get("Last-Modified", ""))
                except requests.RequestException as exc:
                    raise CollectionGapError(type(exc).__name__) from None
        raise CollectionGapError("redirect limit")
