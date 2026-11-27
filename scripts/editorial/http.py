"""Bounded, sequential HTTP reads, spaced per host by a shared leaky bucket."""

import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timezone
from email.utils import parsedate_to_datetime
from http.cookiejar import DefaultCookiePolicy
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests
from pyrate_limiter import Limiter, Rate, SQLiteBucket
from requests_ratelimiter import HostBucketFactory, LimiterSession

from .inventory import check_url

DAY = 86400
# One request every five seconds and twenty in ten minutes, for each host.
HOST_RATES = (Rate(1, 5_000), Rate(20, 600_000))
# How long one read may wait for its host's turn before the poll is deferred.
MAX_WAIT = 20
# Used when a host says "too many requests" without saying for how long.
DEFAULT_BACKOFF = 600
THROTTLED = (429, 503)
MAX_AGE = re.compile(r"(?:^|[,\s])max-age=(\d{1,9})", re.I)


class CollectionGapError(Exception):
    """A printable category, without downloaded text, URLs or request headers.

    A retry time means the host asked every client to wait. That says nothing
    about the health of the one address that happened to be requested.
    """

    def __init__(self, category: str, retry_at: int = 0):
        super().__init__(category)
        self.retry_at = retry_at

    @property
    def throttled(self) -> bool:
        return bool(self.retry_at)


@dataclass(frozen=True)
class Response:
    url: str
    body: bytes
    status: int = 200
    media: str = "text/html"
    etag: str = ""
    modified: str = ""
    max_age: int = 0


def retry_time(value: str, now: int) -> int:
    try:
        if value.isascii() and value.isdecimal() and len(value) <= 10:
            return now + int(value)
        dt = parsedate_to_datetime(value)
        return max(now, int((dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()))
    except (ValueError, TypeError, OverflowError, OSError):
        return 0


def max_age(cache_control: str) -> int:
    """Seconds for which the server calls its own response fresh."""
    if re.search(r"no-(?:cache|store)", cache_control, re.I):
        return 0
    found = MAX_AGE.search(cache_control)
    return min(DAY, int(found[1])) if found else 0


def host(url: str) -> str:
    return (urlsplit(url).hostname or "").removeprefix("www.")


class Client:
    """One per collection run. A state file shares the host buckets between runs."""

    def __init__(self, *, max_bytes: int = 4 * 1024 * 1024,
                 before_request: Callable[[str], None] | None = None,
                 state: Path | None = None, rates: tuple[Rate, ...] = HOST_RATES,
                 max_wait: float = MAX_WAIT):
        self.max_bytes = max_bytes
        self.before_request = before_request
        self.factory = (HostBucketFactory(list(rates), SQLiteBucket, {"path": str(state)}) if state
                        else HostBucketFactory(list(rates)))
        self.session = LimiterSession(limiter=Limiter(self.factory), per_host=True, max_delay=max_wait)
        self.session.trust_env = False  # Public reads never consult .netrc or proxy credentials.
        self.session.cookies.set_policy(DefaultCookiePolicy(allowed_domains=[]))
        self.session.headers["User-Agent"] = "BriefBerlin-Editorial/1.0"

    def close(self) -> None:
        self.session.close()
        self.factory.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __call__(self, url: str, headers: dict[str, str]) -> Response:
        original_host = host(url)
        deadline = time.monotonic() + 25 + (self.session.max_delay or 0)
        for _ in range(4):
            try:
                check_url(url)
            except ValueError:
                raise CollectionGapError("invalid public URL") from None
            if host(url) != original_host:
                raise CollectionGapError("redirect outside source host")
            if self.before_request:
                self.before_request(url)
            if time.monotonic() >= deadline:
                raise CollectionGapError("request deadline")
            try:
                with self.session.get(url, headers=headers, timeout=(4, 6), stream=True,
                                      allow_redirects=False) as response:
                    code = response.status_code
                    if code in (301, 302, 303, 307, 308):
                        location = response.headers.get("Location")
                        if not location:
                            raise CollectionGapError("redirect missing location")
                        url = urljoin(url, location)
                        continue
                    if code not in (200, 304):
                        now = int(time.time())
                        retry = retry_time(response.headers.get("Retry-After", ""), now)
                        if code in THROTTLED and not retry:
                            retry = now + DEFAULT_BACKOFF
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
                                    response.headers.get("Last-Modified", ""),
                                    max_age(response.headers.get("Cache-Control", "")))
            except requests.Timeout as exc:
                if exc.request is None and exc.response is None and "Rate limit" in str(exc):
                    # Our own bucket for this host is full: come back after a short pause.
                    raise CollectionGapError("host rate limit", int(time.time()) + 120) from None
                raise CollectionGapError(type(exc).__name__) from None
            except requests.RequestException as exc:
                raise CollectionGapError(type(exc).__name__) from None
        raise CollectionGapError("redirect limit")
