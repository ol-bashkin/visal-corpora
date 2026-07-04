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


class FakeResponse:
    def __init__(self, status_code=200, json_data=None, body=b"", headers=None):
        self.status_code = status_code
        self._json = json_data
        self._body = body
        self.headers = headers or {}

    def json(self):
        return self._json

    def iter_content(self, chunk_size):
        yield self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False


class FakeSession:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self.headers = {}
        self.auth = None

    def get(self, url, params=None, stream=False, timeout=None):
        self.calls.append({"url": url, "params": params})
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(responses, sleeps=None):
    session = FakeSession(responses)
    client = DanbooruClient(
        "test-agent/1.0",
        session=session,
        limiter=RateLimiter(0),
        sleep=(sleeps if sleeps is not None else []).append,
    )
    return client, session


def test_client_sets_user_agent_and_auth():
    session = FakeSession([])
    DanbooruClient("ua/1.0", session=session, auth=("user", "key"))
    assert session.headers["User-Agent"] == "ua/1.0"
    assert session.auth == ("user", "key")


def test_search_pages_single_page(make_post):
    posts = [make_post(i) for i in (1, 2, 3)]
    client, session = make_client([FakeResponse(json_data=posts)])
    pages = list(client.search_pages("q", limit=3))
    assert [p["id"] for p in pages[0]] == [1, 2, 3]
    assert session.calls[0]["params"] == {"tags": "q", "limit": 3, "page": 1}
    assert len(session.calls) == 1


def test_search_pages_paginates_and_stops_on_short_page(monkeypatch, make_post):
    monkeypatch.setattr("corpus.danbooru.PAGE_LIMIT", 2)
    client, session = make_client(
        [
            FakeResponse(json_data=[make_post(1), make_post(2)]),
            FakeResponse(json_data=[make_post(3)]),
        ]
    )
    pages = list(client.search_pages("q", limit=10))
    assert [len(p) for p in pages] == [2, 1]
    assert [c["params"]["page"] for c in session.calls] == [1, 2]
    assert len(session.calls) == 2  # short page 2 => no third request


def test_search_pages_stops_on_empty_page():
    client, session = make_client([FakeResponse(json_data=[])])
    assert list(client.search_pages("q", limit=10)) == []
    assert len(session.calls) == 1


def test_retry_on_500_then_success():
    sleeps = []
    client, session = make_client(
        [FakeResponse(500), FakeResponse(json_data=[])], sleeps=sleeps
    )
    assert list(client.search_pages("q", limit=10)) == []
    assert len(session.calls) == 2
    assert len(sleeps) == 1
    assert 1.0 <= sleeps[0] <= 1.5  # 2**0 + jitter


def test_retry_respects_retry_after():
    sleeps = []
    client, _ = make_client(
        [
            FakeResponse(429, headers={"Retry-After": "7"}),
            FakeResponse(json_data=[]),
        ],
        sleeps=sleeps,
    )
    list(client.search_pages("q", limit=10))
    assert sleeps[0] >= 7.0


def test_network_errors_are_retried():
    sleeps = []
    client, session = make_client(
        [requests.ConnectionError("boom"), FakeResponse(json_data=[])], sleeps=sleeps
    )
    assert list(client.search_pages("q", limit=10)) == []
    assert len(session.calls) == 2


def test_gives_up_after_max_retries():
    client, session = make_client([FakeResponse(503)] * 5, sleeps=[])
    with pytest.raises(DanbooruError, match="giving up"):
        list(client.search_pages("q", limit=10))
    assert len(session.calls) == 5  # 1 attempt + MAX_RETRIES


def test_non_retryable_4xx_raises_immediately():
    client, session = make_client([FakeResponse(404)])
    with pytest.raises(requests.HTTPError):
        list(client.search_pages("q", limit=10))
    assert len(session.calls) == 1


def test_download_writes_file_atomically(tmp_path):
    client, _ = make_client([FakeResponse(body=b"imagebytes")])
    dest = tmp_path / "1.jpg"
    client.download("https://cdn.donmai.us/original/1.jpg", dest)
    assert dest.read_bytes() == b"imagebytes"
    assert list(tmp_path.glob("*.part")) == []


def test_download_failure_leaves_no_partial_file(tmp_path):
    class ExplodingResponse(FakeResponse):
        def iter_content(self, chunk_size):
            yield b"partial"
            raise requests.ConnectionError("mid-stream")

    client, _ = make_client([ExplodingResponse()])
    dest = tmp_path / "1.jpg"
    with pytest.raises(requests.ConnectionError):
        client.download("https://cdn.donmai.us/original/1.jpg", dest)
    assert not dest.exists()
    assert list(tmp_path.glob("*.part")) == []
