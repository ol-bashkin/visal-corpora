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


def test_pending_downloads_reports_first_query_tag(conn, make_post):
    db.upsert_post(conn, make_post(7), "gym_uniform")
    db.upsert_post(conn, make_post(7), "sportswear")
    db.upsert_post(conn, make_post(8), "jersey")
    db.mark_downloaded(conn, 8, "u", "original", "p")
    rows = db.pending_downloads(conn)
    assert [(r["id"], r["query_tag"]) for r in rows] == [(7, "gym_uniform")]


def test_failed_posts_are_retried(conn, make_post):
    db.upsert_post(conn, make_post(3), "jersey")
    db.set_download_status(conn, 3, "failed")
    assert [r["id"] for r in db.pending_downloads(conn)] == [3]


def test_skipped_posts_are_not_retried(conn, make_post):
    db.upsert_post(conn, make_post(4), "jersey")
    db.set_download_status(conn, 4, "skipped_no_url")
    assert db.pending_downloads(conn) == []


def test_stats_by_query(conn, make_post):
    db.upsert_post(conn, make_post(1), "jersey")
    db.upsert_post(conn, make_post(2), "jersey")
    db.mark_downloaded(conn, 1, "u", "original", "p")
    rows = db.stats_by_query(conn)
    assert len(rows) == 1
    r = rows[0]
    assert (r["query_tag"], r["found"], r["downloaded"], r["pending"]) == (
        "jersey", 2, 1, 1,
    )
    assert (r["failed"], r["skipped"]) == (0, 0)


def test_data_persists_after_commit_and_reopen(tmp_path, make_post):
    path = tmp_path / "corpus.db"
    conn = db.connect(path)
    db.upsert_post(conn, make_post(1), "jersey")
    conn.commit()
    conn.close()
    reopened = db.connect(path)
    assert reopened.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 1
