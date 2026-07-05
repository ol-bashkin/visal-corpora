# Danbooru Corpus Fetcher Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** CLI-инструмент, который выкачивает арты спортивной одежды с Danbooru по тегам в SQLite + файловое хранилище (спека: `docs/superpowers/specs/2026-07-04-visual-corpora-design.md`).

**Architecture:** Пакет `corpus/` из четырёх модулей с одной ответственностью каждый: `config.py` (TOML → frozen dataclass с валидацией), `danbooru.py` (HTTP-клиент: rate limit ≥1 c, ретраи с бэкоффом, пагинация), `db.py` (схема SQLite + идемпотентные апсерты), `downloader.py` (выбор варианта файла + атомарное скачивание). `__main__.py` связывает их в команды `fetch` и `stats`.

**Tech Stack:** Python 3.11+, requests (единственная runtime-зависимость), stdlib `sqlite3`/`tomllib`/`argparse`, pytest (dev).

**Working directory:** все команды выполняются из `C:\__sportswear\visual-corpora` (синтаксис Git Bash). Виртуальное окружение: `.venv`, python внутри — `.venv/Scripts/python`.

**Отклонение от спеки (осознанное):** вместо каталога `tests/fixtures/` с JSON-файлами — фабрика-фикстура `make_post()` в `tests/conftest.py`. Это те же JSON-данные поста, но с переопределением полей per-test (DRY).

---

## Контракты модулей (сводка для сверки типов)

- `corpus.config`: `ConfigError(Exception)`, `load_config(path: Path) -> Config`;
  `Config` (frozen dataclass): `user_agent: str`, `ratings: tuple[str, ...]`,
  `username: str | None`, `api_key: str | None`, `query_tags: tuple[str, ...]`,
  `extra_tags: tuple[str, ...]`, `posts_per_tag: int`, `data_dir: Path`;
  свойства `rating_letters -> str` («g,s»), `db_path -> Path`.
- `corpus.danbooru`: `DanbooruError(Exception)`, `build_query(query_tag, extra_tags, rating_letters) -> str`,
  `RateLimiter(min_interval, *, sleep, clock)` c методом `wait()`,
  `DanbooruClient(user_agent, *, auth, base_url, session, limiter, sleep)`
  с методами `search_pages(tags: str, limit: int) -> Iterator[list[dict]]` и
  `download(url: str, dest: Path) -> None`.
- `corpus.db`: `connect(db_path) -> sqlite3.Connection`, `upsert_post(conn, post: dict, query_tag: str)`,
  `pending_downloads(conn) -> list[sqlite3.Row]` (колонки `id`, `raw_json`, `query_tag`),
  `mark_downloaded(conn, post_id, file_url, variant, local_path)`,
  `set_download_status(conn, post_id, status)`, `stats_by_query(conn) -> list[sqlite3.Row]`
  (колонки `query_tag`, `found`, `downloaded`, `pending`, `failed`, `skipped`).
- `corpus.downloader`: `choose_url(post: dict) -> tuple[str, str] | None`,
  `download_pending(conn, client, data_dir: Path) -> Counter`.

---

### Task 1: Каркас проекта

**Files:**
- Create: `pyproject.toml`
- Create: `corpus/__init__.py`

- [ ] **Step 1: Проверить Python ≥ 3.11**

Run: `python --version`
Expected: `Python 3.11.x` или новее. Если старше — остановиться и сообщить пользователю.

- [ ] **Step 2: Создать `pyproject.toml`**

```toml
[project]
name = "visual-corpora"
version = "0.1.0"
description = "Danbooru sportswear reference corpus fetcher"
requires-python = ">=3.11"
dependencies = ["requests>=2.31"]

[project.optional-dependencies]
dev = ["pytest>=8"]

[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[tool.setuptools]
packages = ["corpus"]

[tool.pytest.ini_options]
markers = ["live: tests that hit the real Danbooru API"]
addopts = '-m "not live"'
```

- [ ] **Step 3: Создать `corpus/__init__.py`**

```python
"""Danbooru visual corpus fetcher."""
```

- [ ] **Step 4: Создать окружение и установить пакет**

Run: `python -m venv .venv && .venv/Scripts/python -m pip install -e ".[dev]"`
Expected: `Successfully installed ... visual-corpora-0.1.0` (плюс requests, pytest).

- [ ] **Step 5: Смоук pytest**

Run: `.venv/Scripts/python -m pytest`
Expected: `no tests ran` (exit code 5 — это нормально, тестов ещё нет).

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml corpus/__init__.py
git commit -m "chore: scaffold corpus package"
```

---

### Task 2: config.py — загрузка и валидация TOML

**Files:**
- Create: `corpus/config.py`
- Test: `tests/test_config.py`

- [ ] **Step 1: Написать падающие тесты `tests/test_config.py`**

```python
import pytest

from corpus.config import ConfigError, load_config

VALID = """
[danbooru]
user_agent = "test-agent/1.0"
ratings = ["general"]

[corpus]
query_tags = ["track_jacket", "gym_uniform"]
extra_tags = ["official_art"]
posts_per_tag = 50

[paths]
data_dir = "data"
"""


def write(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_valid_config_parses(tmp_path):
    cfg = load_config(write(tmp_path, VALID))
    assert cfg.query_tags == ("track_jacket", "gym_uniform")
    assert cfg.extra_tags == ("official_art",)
    assert cfg.posts_per_tag == 50
    assert cfg.user_agent == "test-agent/1.0"
    assert cfg.rating_letters == "g"
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.db_path == tmp_path / "data" / "corpus.db"


def test_defaults(tmp_path):
    cfg = load_config(write(tmp_path, '[corpus]\nquery_tags = ["a"]\n'))
    assert cfg.posts_per_tag == 200
    assert cfg.rating_letters == "g,s"
    assert cfg.username is None
    assert cfg.api_key is None


def test_missing_query_tags_rejected(tmp_path):
    with pytest.raises(ConfigError, match="query_tags"):
        load_config(write(tmp_path, "[corpus]\nquery_tags = []\n"))


def test_unknown_rating_rejected(tmp_path):
    text = '[danbooru]\nratings = ["explicit"]\n\n[corpus]\nquery_tags = ["a"]\n'
    with pytest.raises(ConfigError, match="ratings"):
        load_config(write(tmp_path, text))


def test_bad_posts_per_tag_rejected(tmp_path):
    text = '[corpus]\nquery_tags = ["a"]\nposts_per_tag = 0\n'
    with pytest.raises(ConfigError, match="posts_per_tag"):
        load_config(write(tmp_path, text))


def test_anonymous_tag_budget_enforced(tmp_path):
    text = '[corpus]\nquery_tags = ["a"]\nextra_tags = ["official_art", "highres"]\n'
    with pytest.raises(ConfigError, match="anonymous limit"):
        load_config(write(tmp_path, text))


def test_missing_file_rejected(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_config.py -v`
Expected: FAIL / ERROR с `ModuleNotFoundError: No module named 'corpus.config'`

- [ ] **Step 3: Реализовать `corpus/config.py`**

```python
"""Load and validate config.toml into an immutable Config."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

VALID_RATINGS = {"general": "g", "sensitive": "s"}
ANON_TAG_LIMIT = 2  # counted tags per query for anonymous/Member access


class ConfigError(Exception):
    """Invalid or missing configuration."""


@dataclass(frozen=True)
class Config:
    user_agent: str
    ratings: tuple[str, ...]
    username: str | None
    api_key: str | None
    query_tags: tuple[str, ...]
    extra_tags: tuple[str, ...]
    posts_per_tag: int
    data_dir: Path

    @property
    def rating_letters(self) -> str:
        return ",".join(VALID_RATINGS[r] for r in self.ratings)

    @property
    def db_path(self) -> Path:
        return self.data_dir / "corpus.db"


def load_config(path: Path) -> Config:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Config not found: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from None

    danbooru = raw.get("danbooru", {})
    corpus = raw.get("corpus", {})
    paths = raw.get("paths", {})

    query_tags = tuple(corpus.get("query_tags", ()))
    if not query_tags:
        raise ConfigError("corpus.query_tags must be a non-empty list")

    posts_per_tag = corpus.get("posts_per_tag", 200)
    if not isinstance(posts_per_tag, int) or posts_per_tag <= 0:
        raise ConfigError("corpus.posts_per_tag must be a positive integer")

    ratings = tuple(danbooru.get("ratings", ("general", "sensitive")))
    if not ratings or set(ratings) - set(VALID_RATINGS):
        raise ConfigError(
            f"danbooru.ratings must be a non-empty subset of {sorted(VALID_RATINGS)}"
        )

    extra_tags = tuple(corpus.get("extra_tags", ()))
    username = danbooru.get("username") or None
    api_key = danbooru.get("api_key") or None

    counted = 1 + len(extra_tags)  # query tag itself + extras; metatags are free
    if not (username and api_key) and counted > ANON_TAG_LIMIT:
        raise ConfigError(
            f"query would use {counted} counted tags; anonymous limit is {ANON_TAG_LIMIT}."
            " Reduce corpus.extra_tags or set danbooru.username/api_key."
        )

    data_dir = Path(paths.get("data_dir", "data"))
    if not data_dir.is_absolute():
        data_dir = path.parent / data_dir

    return Config(
        user_agent=danbooru.get("user_agent", "visual-corpora/0.1"),
        ratings=ratings,
        username=username,
        api_key=api_key,
        query_tags=query_tags,
        extra_tags=extra_tags,
        posts_per_tag=posts_per_tag,
        data_dir=data_dir,
    )
```

- [ ] **Step 4: Убедиться, что тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_config.py -v`
Expected: `7 passed`

- [ ] **Step 5: Commit**

```bash
git add corpus/config.py tests/test_config.py
git commit -m "feat: config loading with tag-budget validation"
```

---

### Task 3: db.py — схема и идемпотентные апсерты

**Files:**
- Create: `corpus/db.py`
- Create: `tests/conftest.py`
- Test: `tests/test_db.py`

- [ ] **Step 1: Создать фабрику постов `tests/conftest.py`**

```python
import pytest


@pytest.fixture
def make_post():
    """Factory for realistic /posts.json items; override any field per test."""

    def _make(post_id: int = 1, **overrides) -> dict:
        post = {
            "id": post_id,
            "md5": f"md5-{post_id}",
            "rating": "g",
            "source": "https://example.com/artwork",
            "image_width": 1200,
            "image_height": 1600,
            "file_ext": "jpg",
            "file_size": 345678,
            "created_at": "2024-05-01T12:00:00.000+09:00",
            "file_url": f"https://cdn.donmai.us/original/{post_id}.jpg",
            "large_file_url": f"https://cdn.donmai.us/sample/{post_id}.jpg",
            "tag_string_general": "1girl track_jacket red_jacket",
            "tag_string_character": "some_character",
            "tag_string_copyright": "some_series",
            "tag_string_artist": "some_artist",
            "tag_string_meta": "official_art",
        }
        post.update(overrides)
        return post

    return _make
```

- [ ] **Step 2: Написать первую половину тестов `tests/test_db.py` (схема + апсерты)**

```python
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
```

- [ ] **Step 3: Убедиться, что тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_db.py -v`
Expected: ERROR с `ModuleNotFoundError` / `AttributeError` (модуля `corpus.db` нет)

- [ ] **Step 4: Реализовать схему, `connect`, `upsert_post`, `mark_downloaded` в `corpus/db.py`**

```python
"""SQLite schema and idempotent persistence for the corpus."""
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
    file_url        TEXT,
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
    """Insert or refresh metadata for one API post; never touches download state."""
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
```

- [ ] **Step 5: Убедиться, что тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_db.py -v`
Expected: `5 passed`

- [ ] **Step 6: Commit**

```bash
git add corpus/db.py tests/conftest.py tests/test_db.py
git commit -m "feat: sqlite schema with idempotent post upserts"
```

- [ ] **Step 7: Дописать тесты выборок в конец `tests/test_db.py`**

```python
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
```

- [ ] **Step 8: Убедиться, что новые тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_db.py -v`
Expected: 4 новых FAIL с `AttributeError: ... has no attribute 'pending_downloads'`

- [ ] **Step 9: Дописать выборки в конец `corpus/db.py`**

```python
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
```

- [ ] **Step 10: Убедиться, что все тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_db.py -v`
Expected: `9 passed`

- [ ] **Step 11: Commit**

```bash
git add corpus/db.py tests/test_db.py
git commit -m "feat: download queue queries and per-tag stats"
```

---

### Task 4: danbooru.py — клиент API

**Files:**
- Create: `corpus/danbooru.py`
- Test: `tests/test_danbooru.py`

- [ ] **Step 1: Написать тесты `build_query` и `RateLimiter` в `tests/test_danbooru.py`**

```python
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
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_danbooru.py -v`
Expected: ERROR с `ModuleNotFoundError: No module named 'corpus.danbooru'`

- [ ] **Step 3: Реализовать `corpus/danbooru.py` (константы, `build_query`, `RateLimiter`)**

```python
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
```

- [ ] **Step 4: Убедиться, что тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_danbooru.py -v`
Expected: `4 passed`

- [ ] **Step 5: Commit**

```bash
git add corpus/danbooru.py tests/test_danbooru.py
git commit -m "feat: query builder and rate limiter"
```

- [ ] **Step 6: Дописать в `tests/test_danbooru.py` фейки и тесты клиента (ретраи + пагинация)**

Добавить в конец файла:

```python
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
```

- [ ] **Step 7: Убедиться, что новые тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_danbooru.py -v`
Expected: 9 новых FAIL/ERROR с `ImportError`/`NameError: DanbooruClient`

- [ ] **Step 8: Реализовать `DanbooruClient.__init__`, `_get`, `search_pages` (в конец `corpus/danbooru.py`)**

```python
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
```

- [ ] **Step 9: Убедиться, что тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_danbooru.py -v`
Expected: `13 passed`

- [ ] **Step 10: Commit**

```bash
git add corpus/danbooru.py tests/test_danbooru.py
git commit -m "feat: danbooru client with retries and pagination"
```

- [ ] **Step 11: Дописать тесты атомарного скачивания в конец `tests/test_danbooru.py`**

```python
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
```

- [ ] **Step 12: Убедиться, что новые тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_danbooru.py -v`
Expected: 2 FAIL с `AttributeError: ... no attribute 'download'`

- [ ] **Step 13: Добавить метод `download` в класс `DanbooruClient`**

```python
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
```

- [ ] **Step 14: Убедиться, что все тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_danbooru.py -v`
Expected: `15 passed`

- [ ] **Step 15: Commit**

```bash
git add corpus/danbooru.py tests/test_danbooru.py
git commit -m "feat: atomic image download"
```

---

### Task 5: downloader.py — выбор варианта и скачивание очереди

**Files:**
- Create: `corpus/downloader.py`
- Test: `tests/test_downloader.py`

- [ ] **Step 1: Написать тесты `choose_url` в `tests/test_downloader.py`**

```python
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
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_downloader.py -v`
Expected: ERROR с `ImportError: cannot import name 'downloader'`

- [ ] **Step 3: Реализовать `corpus/downloader.py` (пока только `choose_url`)**

```python
"""Pick file variants and download the pending queue."""
from __future__ import annotations

import json
import logging
from collections import Counter
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import requests

from . import db
from .danbooru import DanbooruClient

log = logging.getLogger(__name__)


def choose_url(post: dict) -> tuple[str, str] | None:
    """Pick (url, variant): original preferred, large as fallback."""
    if post.get("file_url"):
        return post["file_url"], "original"
    if post.get("large_file_url"):
        return post["large_file_url"], "large"
    return None
```

- [ ] **Step 4: Убедиться, что тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_downloader.py -v`
Expected: `3 passed`

- [ ] **Step 5: Commit**

```bash
git add corpus/downloader.py tests/test_downloader.py
git commit -m "feat: file variant selection with large fallback"
```

- [ ] **Step 6: Дописать тесты `download_pending` в конец `tests/test_downloader.py`**

```python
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
```

- [ ] **Step 7: Убедиться, что новые тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_downloader.py -v`
Expected: 4 FAIL с `AttributeError: ... no attribute 'download_pending'`

- [ ] **Step 8: Дописать `download_pending` в конец `corpus/downloader.py`**

```python
def download_pending(conn, client: DanbooruClient, data_dir: Path) -> Counter:
    """Download every pending/failed post; return counters per outcome.

    Per-post HTTP errors (404 etc.) mark the post failed and move on;
    DanbooruError (retries exhausted => network is down) propagates and aborts.
    """
    counts = Counter()
    for row in db.pending_downloads(conn):
        post = json.loads(row["raw_json"])
        choice = choose_url(post)
        if choice is None:
            db.set_download_status(conn, row["id"], "skipped_no_url")
            counts["skipped_no_url"] += 1
            conn.commit()
            continue
        url, variant = choice
        ext = PurePosixPath(urlsplit(url).path).suffix.lstrip(".") or post.get(
            "file_ext", "bin"
        )
        dest = data_dir / "images" / row["query_tag"] / f"{row['id']}.{ext}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            client.download(url, dest)
        except (requests.HTTPError, OSError) as exc:
            log.warning("post %s: %s", row["id"], exc)
            db.set_download_status(conn, row["id"], "failed")
            counts["failed"] += 1
        else:
            local_path = dest.relative_to(data_dir).as_posix()
            db.mark_downloaded(conn, row["id"], url, variant, local_path)
            counts["downloaded"] += 1
        conn.commit()
    return counts
```

- [ ] **Step 9: Убедиться, что все тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_downloader.py -v`
Expected: `7 passed`

- [ ] **Step 10: Commit**

```bash
git add corpus/downloader.py tests/test_downloader.py
git commit -m "feat: pending queue downloader with per-post error isolation"
```

---

### Task 6: CLI и дефолтный конфиг

**Files:**
- Create: `corpus/__main__.py`
- Create: `config.toml`
- Test: `tests/test_cli.py`

- [ ] **Step 1: Написать тесты `tests/test_cli.py`**

```python
from corpus.__main__ import main


def test_stats_on_empty_corpus(tmp_path, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text('[corpus]\nquery_tags = ["a"]\n', encoding="utf-8")
    assert main(["stats", "--config", str(cfg)]) == 0
    assert "empty" in capsys.readouterr().out


def test_bad_config_exits_2(tmp_path, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text("[corpus]\nquery_tags = []\n", encoding="utf-8")
    assert main(["stats", "--config", str(cfg)]) == 2
    assert "query_tags" in capsys.readouterr().err
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `.venv/Scripts/python -m pytest tests/test_cli.py -v`
Expected: ERROR с `ModuleNotFoundError: No module named 'corpus.__main__'`

- [ ] **Step 3: Реализовать `corpus/__main__.py`**

```python
"""CLI: python -m corpus {fetch,stats} [--config config.toml]"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from . import db, downloader
from .config import Config, ConfigError, load_config
from .danbooru import DanbooruClient, DanbooruError, build_query

log = logging.getLogger("corpus")


def make_client(cfg: Config) -> DanbooruClient:
    auth = (cfg.username, cfg.api_key) if cfg.username and cfg.api_key else None
    return DanbooruClient(user_agent=cfg.user_agent, auth=auth)


def cmd_fetch(cfg: Config) -> int:
    conn = db.connect(cfg.db_path)
    client = make_client(cfg)
    for tag in cfg.query_tags:
        query = build_query(tag, cfg.extra_tags, cfg.rating_letters)
        found = 0
        for page in client.search_pages(query, cfg.posts_per_tag):
            for post in page:
                db.upsert_post(conn, post, tag)
            conn.commit()
            found += len(page)
        log.info("%s: %d posts fetched", tag, found)
    counts = downloader.download_pending(conn, client, cfg.data_dir)
    log.info(
        "downloaded %d, failed %d, skipped %d",
        counts["downloaded"],
        counts["failed"],
        counts["skipped_no_url"],
    )
    _print_stats(conn)
    return 0


def cmd_stats(cfg: Config) -> int:
    _print_stats(db.connect(cfg.db_path))
    return 0


def _print_stats(conn) -> None:
    rows = db.stats_by_query(conn)
    if not rows:
        print("corpus is empty")
        return
    print(
        f"{'query_tag':<24}{'found':>7}{'done':>7}{'pend':>7}{'fail':>7}{'skip':>7}"
    )
    for r in rows:
        print(
            f"{r['query_tag']:<24}{r['found']:>7}{r['downloaded']:>7}"
            f"{r['pending']:>7}{r['failed']:>7}{r['skipped']:>7}"
        )


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=Path("config.toml"))
    parser = argparse.ArgumentParser(
        prog="corpus", description="Danbooru visual corpus fetcher"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("fetch", parents=[common], help="fetch metadata and download images")
    sub.add_parser("stats", parents=[common], help="print corpus summary")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        if args.command == "fetch":
            return cmd_fetch(cfg)
        return cmd_stats(cfg)
    except DanbooruError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Убедиться, что тесты проходят**

Run: `.venv/Scripts/python -m pytest tests/test_cli.py -v`
Expected: `2 passed`

- [ ] **Step 5: Создать боевой `config.toml`**

```toml
[danbooru]
user_agent = "visual-corpora/0.1 (design research; ol.bashkin@gmail.com)"
ratings = ["general", "sensitive"]
# username = ""    # опционально: поднимает лимиты (Gold: 6 тегов)
# api_key = ""

[corpus]
query_tags = [
  "track_jacket",
  "track_suit",
  "gym_uniform",
  "sportswear",
  "jersey",
  "basketball_uniform",
  "volleyball_uniform",
]
extra_tags = ["official_art"]
posts_per_tag = 200

[paths]
data_dir = "data"
```

- [ ] **Step 6: Прогнать весь тестовый набор**

Run: `.venv/Scripts/python -m pytest -v`
Expected: `40 passed` (7 config + 9 db + 15 danbooru + 7 downloader + 2 cli — если добавлялись тесты сверх плана, число может быть больше; главное — 0 failed)

- [ ] **Step 7: Commit**

```bash
git add corpus/__main__.py config.toml tests/test_cli.py
git commit -m "feat: fetch/stats CLI and default config"
```

---

### Task 7: Живой смоук против реального API

**Files:**
- Create: `tests/test_live.py`

- [ ] **Step 1: Написать живой тест `tests/test_live.py`**

```python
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
```

- [ ] **Step 2: Убедиться, что live-тест исключён из дефолтного прогона**

Run: `.venv/Scripts/python -m pytest tests/test_live.py`
Expected: `1 deselected` (сработал `addopts = '-m "not live"'`)

- [ ] **Step 3: Прогнать live-тест явно (нужна сеть)**

Run: `.venv/Scripts/python -m pytest tests/test_live.py -m live -v`
Expected: `1 passed`. Если API вернул 0 постов или ошибку — СТОП: разобраться (изменился API? сеть?), не помечать задачу выполненной.

- [ ] **Step 4: Сквозной смоук CLI на 3 постах**

Создать временный `smoke.toml`:

```toml
[danbooru]
user_agent = "visual-corpora/0.1 (design research; ol.bashkin@gmail.com)"

[corpus]
query_tags = ["track_jacket"]
extra_tags = ["official_art"]
posts_per_tag = 3

[paths]
data_dir = "data-smoke"
```

Run: `.venv/Scripts/python -m corpus fetch --config smoke.toml`
Expected: лог `track_jacket: 3 posts fetched`, затем `downloaded 3, failed 0, skipped 0` (изредка meньше — если у поста нет file_url, это нормально).

Run: `.venv/Scripts/python -m corpus stats --config smoke.toml`
Expected: строка `track_jacket` с found=3.

Проверить файлы: `ls data-smoke/images/track_jacket/`
Expected: 3 файла изображений (`{id}.jpg`/`.png`), без `.part`.

- [ ] **Step 5: Идемпотентность — повторный прогон ничего не докачивает**

Run: `.venv/Scripts/python -m corpus fetch --config smoke.toml`
Expected: `downloaded 0, failed 0, skipped 0` (всё уже скачано), found по-прежнему 3.

- [ ] **Step 6: Убрать смоук-артефакты**

Run: `rm -rf data-smoke smoke.toml`

- [ ] **Step 7: Commit**

```bash
git add tests/test_live.py
git commit -m "test: live API smoke test (opt-in via -m live)"
```

---

## Финальная верификация

- [ ] Полный тестовый прогон: `.venv/Scripts/python -m pytest -v` — 0 failed.
- [ ] `git status` — чистое дерево (data/ и .venv/ в .gitignore).
- [ ] Сообщить пользователю: боевой прогон — `.venv/Scripts/python -m corpus fetch` из
  `C:\__sportswear\visual-corpora`; ~7 тегов × ≤200 постов ≈ до 1400 HTTP-запросов
  при 1 rps ≈ 25–40 минут; прерывать безопасно, перезапуск докачает остаток.
