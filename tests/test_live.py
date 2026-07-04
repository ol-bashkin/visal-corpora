import pytest

from corpus.danbooru import DanbooruClient, build_query

pytestmark = pytest.mark.live


def test_one_page_live():
    client = DanbooruClient(
        "visual-corpora-tests/0.1 (design research; ol.bashkin@gmail.com)"
    )
    query = build_query("track_jacket", ["official_art"], "g,s")
    pages = list(client.search_pages(query, limit=3))
    posts = [p for page in pages for p in page]
    assert 0 < len(posts) <= 3
    assert all("id" in p and "rating" in p for p in posts)
    assert all(p["rating"] in ("g", "s") for p in posts)
