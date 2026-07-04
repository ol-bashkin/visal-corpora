from collections import Counter

import pytest
import requests

from corpus import db, downloader


class FakeClient:
    """Writes stub bytes instead of hitting the network; can fail per URL."""

    def __init__(self, fail=None):
        self._fail = fail or {}

    def download(self, url, dest):
        if url in self._fail:
            raise self._fail[url]
        dest.write_bytes(b"img")


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "data" / "corpus.db")


def test_choose_url_prefers_original(make_post):
    post = make_post(1)
    assert downloader.choose_url(post) == (post["file_url"], "original")


def test_choose_url_falls_back_to_large(make_post):
    post = make_post(1, file_url=None)
    assert downloader.choose_url(post) == (post["large_file_url"], "large")


def test_choose_url_none_when_no_urls(make_post):
    post = make_post(1, file_url=None, large_file_url=None)
    assert downloader.choose_url(post) is None


def test_download_pending_happy_path(tmp_path, conn, make_post):
    db.upsert_post(conn, make_post(1), "track_jacket")
    data_dir = tmp_path / "data"
    counts = downloader.download_pending(conn, FakeClient(), data_dir)
    assert counts == Counter({"downloaded": 1})
    dest = data_dir / "images" / "track_jacket" / "1.jpg"
    assert dest.read_bytes() == b"img"
    row = conn.execute("SELECT * FROM posts WHERE id = 1").fetchone()
    assert row["download_status"] == "downloaded"
    assert row["local_path"] == "images/track_jacket/1.jpg"
    assert row["variant"] == "original"
    assert row["file_url"] == make_post(1)["file_url"]


def test_download_pending_uses_first_query_tag_dir(tmp_path, conn, make_post):
    db.upsert_post(conn, make_post(1), "gym_uniform")
    db.upsert_post(conn, make_post(1), "sportswear")
    data_dir = tmp_path / "data"
    downloader.download_pending(conn, FakeClient(), data_dir)
    assert (data_dir / "images" / "gym_uniform" / "1.jpg").exists()


def test_download_pending_skips_posts_without_urls(tmp_path, conn, make_post):
    db.upsert_post(conn, make_post(1, file_url=None, large_file_url=None), "jersey")
    counts = downloader.download_pending(conn, FakeClient(), tmp_path / "data")
    assert counts == Counter({"skipped_no_url": 1})
    status = conn.execute("SELECT download_status FROM posts WHERE id = 1").fetchone()[0]
    assert status == "skipped_no_url"


def test_download_pending_marks_http_failures_and_continues(tmp_path, conn, make_post):
    p1, p2 = make_post(1), make_post(2)
    db.upsert_post(conn, p1, "jersey")
    db.upsert_post(conn, p2, "jersey")
    client = FakeClient(fail={p1["file_url"]: requests.HTTPError("HTTP 404")})
    counts = downloader.download_pending(conn, client, tmp_path / "data")
    assert counts == Counter({"failed": 1, "downloaded": 1})
    statuses = dict(conn.execute("SELECT id, download_status FROM posts"))
    assert statuses == {1: "failed", 2: "downloaded"}
