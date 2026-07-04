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
