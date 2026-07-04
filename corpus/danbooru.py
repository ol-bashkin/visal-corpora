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
    """HTTP client for Danbooru API — full implementation added in next cycle."""
