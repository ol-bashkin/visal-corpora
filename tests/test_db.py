import pytest

from corpus import db


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "corpus.db")


def test_connect_creates_schema_and_version(conn):
    tables = {
        r["name"]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert {"posts", "post_tags", "post_queries", "schema_version"} <= tables
    assert conn.execute("SELECT version FROM schema_version").fetchone()["version"] == 1


def test_connect_is_idempotent(tmp_path):
    db.connect(tmp_path / "corpus.db").close()
    conn = db.connect(tmp_path / "corpus.db")
    assert conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1


def test_upsert_inserts_post_tags_and_query(conn, make_post):
    db.upsert_post(conn, make_post(1), "track_jacket")
    row = conn.execute("SELECT * FROM posts WHERE id = 1").fetchone()
    assert row["rating"] == "g"
    assert row["download_status"] == "pending"
    assert row["local_path"] is None
    pairs = [
        (t["name"], t["category"])
        for t in conn.execute("SELECT name, category FROM post_tags WHERE post_id = 1")
    ]
    assert ("some_artist", "artist") in pairs
    assert ("track_jacket", "general") in pairs
    assert ("official_art", "meta") in pairs
    queries = [
        r["query_tag"]
        for r in conn.execute("SELECT query_tag FROM post_queries WHERE post_id = 1")
    ]
    assert queries == ["track_jacket"]


def test_second_query_tag_adds_link_not_row(conn, make_post):
    db.upsert_post(conn, make_post(1), "track_jacket")
    db.upsert_post(conn, make_post(1), "sportswear")
    assert conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
    queries = [
        r["query_tag"]
        for r in conn.execute(
            "SELECT query_tag FROM post_queries WHERE post_id = 1 ORDER BY rowid"
        )
    ]
    assert queries == ["track_jacket", "sportswear"]


def test_reupsert_preserves_download_state(conn, make_post):
    db.upsert_post(conn, make_post(1), "track_jacket")
    db.mark_downloaded(
        conn, 1, "https://cdn/x.jpg", "original", "images/track_jacket/1.jpg"
    )
    db.upsert_post(conn, make_post(1, source="https://new.example"), "track_jacket")
    row = conn.execute("SELECT * FROM posts WHERE id = 1").fetchone()
    assert row["download_status"] == "downloaded"
    assert row["local_path"] == "images/track_jacket/1.jpg"
    assert row["variant"] == "original"
    assert row["source"] == "https://new.example"
