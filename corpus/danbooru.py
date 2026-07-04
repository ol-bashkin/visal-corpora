"""Danbooru API client: query building, pagination, retries, rate limiting."""
from __future__ import annotations

import logging
import random
import time
from collections.abc import Iterator, Sequence
from pathlib import Path

import requests

log = logging.getLogger(__name__)

BASE_URL = "https://danbooru.donmai.us"
PAGE_LIMIT = 200  # /posts.json hard cap per request
MAX_RETRIES = 4  # backoff 1, 2, 4, 8 s (+ jitter)
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
FILETYPE_FILTER = "jpg,png,webp"  # free metatag: excludes video/ugoira server-side
REQUEST_TIMEOUT = 30.0


class DanbooruError(Exception):
    """Request failed after exhausting all retries."""


def build_query(query_tag: str, extra_tags: Sequence[str], rating_letters: str) -> str:
    """Compose a search string; rating:/filetype: are free metatags (not counted)."""
    return " ".join(
        [query_tag, *extra_tags, f"rating:{rating_letters}", f"filetype:{FILETYPE_FILTER}"]
    )


def _backoff(attempt: int) -> float:
    return 2.0**attempt + random.uniform(0.0, 0.5)


class RateLimiter:
    """Enforce a minimum interval between HTTP requests (monotonic clock)."""

    def __init__(
        self,
        min_interval: float = 1.0,
        *,
        sleep=time.sleep,
        clock=time.monotonic,
    ) -> None:
        self._min_interval = min_interval
        self._sleep = sleep
        self._clock = clock
        self._last: float | None = None

    def wait(self) -> None:
        if self._last is not None:
            remaining = self._min_interval - (self._clock() - self._last)
            if remaining > 0:
                self._sleep(remaining)
        self._last = self._clock()


class DanbooruClient:
    def __init__(
        self,
        user_agent: str,
        *,
        auth: tuple[str, str] | None = None,
        base_url: str = BASE_URL,
        session: requests.Session | None = None,
        limiter: RateLimiter | None = None,
        sleep=time.sleep,
    ) -> None:
        self._session = session or requests.Session()
        self._session.headers["User-Agent"] = user_agent
        if auth is not None:
            self._session.auth = auth
        self._base_url = base_url
        self._limiter = limiter or RateLimiter()
        self._sleep = sleep

    def search_pages(self, tags: str, limit: int) -> Iterator[list[dict]]:
        """Yield pages of posts until `limit` posts or the results run out."""
        page = 1
        remaining = limit
        while remaining > 0:
            page_size = min(PAGE_LIMIT, remaining)
            resp = self._get(
                f"{self._base_url}/posts.json",
                params={"tags": tags, "limit": page_size, "page": page},
            )
            posts = resp.json()
            if not posts:
                return
            yield posts
            remaining -= len(posts)
            if len(posts) < page_size:
                return
            page += 1

    def _get(self, url, *, params=None, stream=False):
        last_error = ""
        delay = 0.0
        for attempt in range(MAX_RETRIES + 1):
            if delay:
                self._sleep(delay)
            self._limiter.wait()
            try:
                resp = self._session.get(
                    url, params=params, stream=stream, timeout=REQUEST_TIMEOUT
                )
            except requests.RequestException as exc:
                last_error = str(exc)
                delay = _backoff(attempt)
                log.warning("GET %s: %s (retry in %.1fs)", url, last_error, delay)
                continue
            if resp.status_code in RETRYABLE_STATUS:
                last_error = f"HTTP {resp.status_code}"
                delay = _backoff(attempt)
                if resp.status_code == 429:
                    header = resp.headers.get("Retry-After", "")
                    if header.isdigit():
                        delay = max(delay, float(header))
                log.warning("GET %s: %s (retry in %.1fs)", url, last_error, delay)
                continue
            resp.raise_for_status()
            return resp
        raise DanbooruError(
            f"GET {url}: giving up after {MAX_RETRIES + 1} attempts ({last_error})"
        )

    def download(self, url: str, dest: Path) -> None:
        """Stream `url` into `dest` atomically (temp .part file + rename)."""
        resp = self._get(url, stream=True)
        tmp = dest.with_name(dest.name + ".part")
        try:
            with open(tmp, "wb") as fh:
                for chunk in resp.iter_content(chunk_size=65536):
                    fh.write(chunk)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
