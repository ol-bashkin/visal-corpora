"""SQLite schema and idempotent persistence for the corpus.

Write helpers here never commit; the caller owns the transaction and must
call conn.commit() to persist (the fetch loop commits once per page).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id              INTEGER PRIMARY KEY,
    md5             TEXT,
    rating          TEXT NOT NULL,
    source          TEXT,
    image_width     INTEGER,
    image_height    INTEGER,
    file_ext        TEXT,
    file_size       INTEGER,
    file_url        TEXT,    -- URL actually fetched; set at download time, not from API
    variant         TEXT,
    local_path      TEXT,
    download_status TEXT NOT NULL DEFAULT 'pending',
    posted_at       TEXT,
    fetched_at      TEXT NOT NULL,
    downloaded_at   TEXT,
    raw_json        TEXT
);

CREATE TABLE IF NOT EXISTS post_tags (
    post_id  INTEGER NOT NULL REFERENCES posts(id),
    name     TEXT NOT NULL,
    category TEXT NOT NULL,
    PRIMARY KEY (post_id, name)
);

CREATE INDEX IF NOT EXISTS idx_post_tags_name ON post_tags(name, category);

CREATE TABLE IF NOT EXISTS post_queries (
    post_id   INTEGER NOT NULL REFERENCES posts(id),
    query_tag TEXT NOT NULL,
    PRIMARY KEY (post_id, query_tag)
);

CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
"""

_TAG_FIELDS = {
    "tag_string_general": "general",
    "tag_string_character": "character",
    "tag_string_copyright": "copyright",
    "tag_string_artist": "artist",
    "tag_string_meta": "meta",
}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(_SCHEMA)
    if conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 0:
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
    conn.commit()
    return conn


def upsert_post(conn: sqlite3.Connection, post: dict, query_tag: str) -> None:
    """Insert or refresh metadata for one API post; never touches download state.

    Does not commit — the caller owns the transaction.
    """
    conn.execute(
        """
        INSERT INTO posts (id, md5, rating, source, image_width, image_height,
                           file_ext, file_size, posted_at, fetched_at, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            md5 = excluded.md5,
            rating = excluded.rating,
            source = excluded.source,
            image_width = excluded.image_width,
            image_height = excluded.image_height,
            file_ext = excluded.file_ext,
            file_size = excluded.file_size,
            posted_at = excluded.posted_at,
            fetched_at = excluded.fetched_at,
            raw_json = excluded.raw_json
        """,
        (
            post["id"],
            post.get("md5"),
            post["rating"],
            post.get("source"),
            post.get("image_width"),
            post.get("image_height"),
            post.get("file_ext"),
            post.get("file_size"),
            post.get("created_at"),
            _utcnow(),
            json.dumps(post),
        ),
    )
    conn.execute("DELETE FROM post_tags WHERE post_id = ?", (post["id"],))
    for field, category in _TAG_FIELDS.items():
        for name in (post.get(field) or "").split():
            conn.execute(
                "INSERT INTO post_tags (post_id, name, category) VALUES (?, ?, ?)",
                (post["id"], name, category),
            )
    conn.execute(
        "INSERT OR IGNORE INTO post_queries (post_id, query_tag) VALUES (?, ?)",
        (post["id"], query_tag),
    )


def mark_downloaded(
    conn: sqlite3.Connection, post_id: int, file_url: str, variant: str, local_path: str
) -> None:
    conn.execute(
        """
        UPDATE posts
        SET download_status = 'downloaded', file_url = ?, variant = ?,
            local_path = ?, downloaded_at = ?
        WHERE id = ?
        """,
        (file_url, variant, local_path, _utcnow(), post_id),
    )


def pending_downloads(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Posts awaiting (re-)download, with the query tag that found them first."""
    return conn.execute(
        """
        SELECT p.id, p.raw_json,
               (SELECT q.query_tag FROM post_queries q
                WHERE q.post_id = p.id ORDER BY q.rowid LIMIT 1) AS query_tag
        FROM posts p
        WHERE p.download_status IN ('pending', 'failed')
        ORDER BY p.id
        """
    ).fetchall()


def set_download_status(conn: sqlite3.Connection, post_id: int, status: str) -> None:
    conn.execute(
        "UPDATE posts SET download_status = ? WHERE id = ?", (status, post_id)
    )


def stats_by_query(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT q.query_tag,
               COUNT(*)                                        AS found,
               SUM(p.download_status = 'downloaded')           AS downloaded,
               SUM(p.download_status = 'pending')              AS pending,
               SUM(p.download_status = 'failed')               AS failed,
               SUM(p.download_status = 'skipped_no_url')       AS skipped
        FROM post_queries q
        JOIN posts p ON p.id = q.post_id
        GROUP BY q.query_tag
        ORDER BY q.query_tag
        """
    ).fetchall()
