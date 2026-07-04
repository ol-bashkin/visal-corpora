import pytest
import requests

from corpus.danbooru import (
    DanbooruClient,
    DanbooruError,
    RateLimiter,
    build_query,
)


def test_build_query():
    q = build_query("track_jacket", ["official_art"], "g,s")
    assert q == "track_jacket official_art rating:g,s filetype:jpg,png,webp"


def test_rate_limiter_first_call_is_free():
    sleeps = []
    limiter = RateLimiter(1.0, sleep=sleeps.append, clock=lambda: 100.0)
    limiter.wait()
    assert sleeps == []


def test_rate_limiter_spaces_calls():
    sleeps = []
    now = [100.0]
    limiter = RateLimiter(1.0, sleep=sleeps.append, clock=lambda: now[0])
    limiter.wait()
    now[0] += 0.3
    limiter.wait()
    assert sleeps == [pytest.approx(0.7)]


def test_rate_limiter_no_sleep_when_interval_passed():
    sleeps = []
    now = [100.0]
    limiter = RateLimiter(1.0, sleep=sleeps.append, clock=lambda: now[0])
    limiter.wait()
    now[0] += 5.0
    limiter.wait()
    assert sleeps == []
