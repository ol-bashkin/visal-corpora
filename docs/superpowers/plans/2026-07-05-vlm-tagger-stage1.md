# VLM-теггер (стадия 1) — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Пакет `pipeline/` размечает solo-картинки корпуса по схеме атрибутов через локальную VLM (OpenAI-совместимый API), пишет в таблицу `attributes` corpus.db, даёт калибровочный инструмент и сверку точности.

**Architecture:** Новый пакет `pipeline/` рядом с `corpus/` (corpus не трогаем, связь только через corpus.db). Схема атрибутов — pydantic-модели в `schema.py`, из них генерируются JSON Schema для guided decoding и валидация. Теггер идемпотентен: обрабатывает картинки без `attributes`-строки или с устаревшим `prompt_version`, коммит после каждой картинки.

**Tech Stack:** Python ≥3.11, pydantic v2, Pillow, requests (уже есть), pytest. Без GPU-зависимостей — VLM это внешний HTTP-сервер (vLLM в WSL), в тестах — фейк.

**Спека:** `docs/superpowers/specs/2026-07-05-vlm-tagging-pipeline-design.md`. Этот план покрывает стадию 1 (контракты + теггер + калибровка). Стадии 2–3 (эмбеддинги, кластеризация, борды) — отдельный план после запуска стадии 1.

## Карта файлов

| Файл | Ответственность |
|---|---|
| `pipeline/__init__.py` | пустой маркер пакета |
| `pipeline/schema.py` | pydantic-модели атрибутов, `PROMPT_VERSION`, тексты промптов |
| `pipeline/config.py` | секция `[vlm]` + `[paths]` из того же config.toml |
| `pipeline/db.py` | таблица `attributes`, общая выборка (solo+дедуп), апсерт |
| `pipeline/vlm.py` | подготовка картинки (даунскейл→JPEG→data URL), HTTP-клиент с ретраями |
| `pipeline/crosscheck.py` | правила danbooru-тег ↔ атрибут (данные) + проверка |
| `pipeline/tagger.py` | оркестрация: пайплайн одной картинки, счётчики сводки |
| `pipeline/calibrate.py` | выборка 30, генерация calibration.html, сверка golden |
| `pipeline/__main__.py` | CLI: `tag \| calibrate \| check` |
| `tests/test_pipeline_*.py` | тесты; фикстура валидного payload — в conftest.py |

Правила из стадии 1 репо: модули db никогда не коммитят (транзакцией владеет вызывающий), клиенты принимают `session`/`sleep` для тестов, ретраи с экспоненциальным бэкоффом.

---

### Task 1: Скелет пакета и зависимости

**Files:**
- Create: `pipeline/__init__.py`
- Modify: `pyproject.toml`

- [ ] **Step 1: Создать пустой `pipeline/__init__.py`**

```python
```

(пустой файл)

- [ ] **Step 2: Обновить pyproject.toml**

Заменить секции `[project.optional-dependencies]` и `[tool.setuptools]`:

```toml
[project.optional-dependencies]
dev = ["pytest>=8"]
pipeline = ["pydantic>=2.7", "pillow>=10"]

[tool.setuptools]
packages = ["corpus", "pipeline"]
```

И маркеры pytest (добавляется маркер `vlm`, дефолтный прогон исключает оба):

```toml
[tool.pytest.ini_options]
markers = [
  "live: tests that hit the real Danbooru API",
  "vlm: tests that need a running VLM server",
]
addopts = '-m "not live and not vlm"'
testpaths = ["tests"]
```

- [ ] **Step 3: Установить и проверить**

Run: `pip install -e ".[dev,pipeline]"` затем `pytest -q`
Expected: установка ок, существующие тесты зелёные.

- [ ] **Step 4: Commit**

```bash
git add pipeline/__init__.py pyproject.toml
git commit -m "feat: pipeline package skeleton and deps"
```

---

### Task 2: Схема атрибутов (`pipeline/schema.py`)

Главный артефакт. Все enum — `Literal`, единственный источник правды и для JSON Schema, и для валидации, и для калибровочного HTML.

**Files:**
- Create: `pipeline/schema.py`
- Test: `tests/test_pipeline_schema.py`
- Modify: `tests/conftest.py` (фикстура валидного payload)

- [ ] **Step 1: Добавить фикстуру валидного payload в `tests/conftest.py`**

Дописать в конец файла:

```python
@pytest.fixture
def make_annotation():
    """Factory for a valid annotation payload; override top-level keys per test."""

    def _make(**overrides) -> dict:
        payload = {
            "top": {
                "garment_type": "track_jacket",
                "silhouette": "oversized",
                "collar": "funnel",
                "closure": "full_zip",
                "sleeve_type": "raglan",
                "sleeve_length": "wrist",
                "stripes": "sleeve_stripe",
                "details": ["ribbed_cuffs", "contrast_zip"],
            },
            "bottom": {
                "garment_type": "shorts",
                "silhouette": "loose",
                "stripes": "side_stripe",
                "details": [],
            },
            "outfit": {
                "color_scheme": "colorblock",
                "base_color": "navy",
                "accent_color": "white",
                "typography": "kanji",
                "typography_placement": "chest",
                "era_vibe": "90s",
                "tradition": "jp",
            },
            "confidence": "high",
            "notes": "",
        }
        payload.update(overrides)
        return payload

    return _make
```

- [ ] **Step 2: Написать падающие тесты `tests/test_pipeline_schema.py`**

```python
import pytest
from pydantic import ValidationError

from pipeline import schema


def test_valid_payload_roundtrip(make_annotation):
    ann = schema.Annotation.model_validate(make_annotation())
    assert ann.top.garment_type == "track_jacket"
    assert ann.model_dump()["outfit"]["tradition"] == "jp"


def test_bottom_may_be_null(make_annotation):
    ann = schema.Annotation.model_validate(make_annotation(bottom=None))
    assert ann.bottom is None


def test_rejects_unknown_enum_value(make_annotation):
    bad = make_annotation()
    bad["top"]["collar"] = "turtleneck"
    with pytest.raises(ValidationError):
        schema.Annotation.model_validate(bad)


def test_rejects_long_notes(make_annotation):
    with pytest.raises(ValidationError):
        schema.Annotation.model_validate(make_annotation(notes="x" * 121))


def test_json_schema_has_enums_and_defs():
    js = schema.Annotation.model_json_schema()
    assert "$defs" in js
    top = js["$defs"]["Top"]["properties"]
    assert "chinese_button" in top["closure"]["enum"]
    assert "raglan" in top["sleeve_type"]["enum"]


def test_prompt_version_and_prompts_exist():
    assert isinstance(schema.PROMPT_VERSION, int)
    assert "ONLY" in schema.SYSTEM_PROMPT
    assert schema.USER_PROMPT
```

- [ ] **Step 3: Убедиться, что тесты падают**

Run: `pytest tests/test_pipeline_schema.py -q`
Expected: FAIL / ERROR — `No module named 'pipeline.schema'` (импорт).

- [ ] **Step 4: Реализовать `pipeline/schema.py`**

```python
"""Attribute schema: the single source of truth for tagging.

Pydantic models generate both the JSON Schema for vLLM guided decoding and
response validation. Any change to enums or prompts => bump PROMPT_VERSION.
"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

PROMPT_VERSION = 1

SYSTEM_PROMPT = """\
You are a fashion archivist describing sportswear in anime/manga illustrations.
Look ONLY at the clothing of the main (most prominent) character.
Fill every field of the JSON schema:
- "top": the main upper-body garment.
- "bottom": the lower-body garment, or null if not visible at all.
- "outfit": attributes of the outfit as a whole.
Pick "other" / "none" / "unknown" when the image does not clearly show the
answer; never guess. "notes": at most 120 characters for notable design
features not covered by the fields, empty string if none.
Answer with JSON only."""

USER_PROMPT = "Describe the main character's clothing as JSON."

TopDetail = Literal[
    "ribbed_cuffs", "ribbed_hem", "patch", "embroidery",
    "drawstring", "contrast_zip", "piping", "mesh_panel",
]
BottomDetail = Literal["piping", "drawstring", "ribbed_cuffs", "pleats"]
Color = Literal[
    "black", "white", "gray", "navy", "blue", "red",
    "green", "yellow", "orange", "purple", "pink", "brown",
]


class Top(BaseModel):
    garment_type: Literal[
        "track_jacket", "jersey", "hoodie", "tee", "tank_top", "windbreaker",
        "top", "hooded_vest", "vest", "crop_top", "sailor_shirt", "rugby_shirt",
        "polo_shirt", "longsleeve", "tunic", "shirt", "jacket", "camisole",
        "sweatshirt", "sweater", "dress", "other",
    ]
    silhouette: Literal["oversized", "boxy", "regular", "fitted"]
    collar: Literal["funnel", "stand", "hood", "ribbed_crew", "v_neck", "lapel", "none"]
    closure: Literal["full_zip", "half_zip", "buttons", "chinese_button", "pullover", "unknown"]
    sleeve_type: Literal["raglan", "set_in", "yoke", "none"]
    sleeve_length: Literal["cap", "short", "elbow", "three_quarter", "wrist", "none"]
    stripes: Literal["sleeve_stripe", "chest_band", "chevron", "multiple", "none"]
    details: list[TopDetail]


class Bottom(BaseModel):
    garment_type: Literal[
        "shorts", "track_pants", "leggings", "skirt", "bloomers",
        "jeans", "trousers", "other",
    ]
    silhouette: Literal["loose", "regular", "fitted"]
    stripes: Literal["side_stripe", "hem_band", "none"]
    details: list[BottomDetail]


class Outfit(BaseModel):
    color_scheme: Literal["colorblock", "mono", "single_accent", "multi"]
    base_color: Color
    accent_color: Literal[
        "black", "white", "gray", "navy", "blue", "red",
        "green", "yellow", "orange", "purple", "pink", "brown", "none",
    ]
    typography: Literal["kanji", "latin", "numbers", "mixed", "none"]
    typography_placement: Literal["chest", "back", "sleeve", "multiple", "none"]
    era_vibe: Literal["70s_80s", "90s", "2000s", "modern", "futuristic"]
    tradition: Literal["jp", "kr", "cn", "none"]


class Annotation(BaseModel):
    top: Top
    bottom: Bottom | None
    outfit: Outfit
    confidence: Literal["high", "mid", "low"]
    notes: str = Field(max_length=120)
```

- [ ] **Step 5: Прогнать тесты**

Run: `pytest tests/test_pipeline_schema.py -q`
Expected: PASS (6 тестов).

- [ ] **Step 6: Commit**

```bash
git add pipeline/schema.py tests/test_pipeline_schema.py tests/conftest.py
git commit -m "feat: attribute schema with prompt versioning"
```

---

### Task 3: Конфиг (`pipeline/config.py`)

**Files:**
- Create: `pipeline/config.py`
- Test: `tests/test_pipeline_config.py`
- Modify: `config.toml`

- [ ] **Step 1: Написать падающие тесты `tests/test_pipeline_config.py`**

```python
import pytest

from corpus.config import ConfigError
from pipeline.config import load_config

MINIMAL = """
[vlm]
model = "qwen3.5-9b"
"""


def write(tmp_path, text):
    p = tmp_path / "config.toml"
    p.write_text(text, encoding="utf-8")
    return p


def test_defaults(tmp_path):
    cfg = load_config(write(tmp_path, MINIMAL))
    assert cfg.base_url == "http://localhost:8000/v1"
    assert cfg.model == "qwen3.5-9b"
    assert cfg.max_image_side == 1280
    assert cfg.max_retries == 2
    assert cfg.data_dir == tmp_path / "data"
    assert cfg.db_path == tmp_path / "data" / "corpus.db"


def test_explicit_values(tmp_path):
    cfg = load_config(write(tmp_path, """
[vlm]
base_url = "http://10.0.0.5:8000/v1"
model = "m"
max_image_side = 1024
max_retries = 1

[paths]
data_dir = "corpus_data"
"""))
    assert cfg.base_url == "http://10.0.0.5:8000/v1"
    assert cfg.max_image_side == 1024
    assert cfg.data_dir == tmp_path / "corpus_data"


def test_missing_model_rejected(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, "[vlm]\n"))


def test_bad_int_rejected(tmp_path):
    with pytest.raises(ConfigError):
        load_config(write(tmp_path, '[vlm]\nmodel = "m"\nmax_image_side = 0\n'))


def test_missing_file_rejected(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.toml")
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `pytest tests/test_pipeline_config.py -q`
Expected: FAIL — `No module named 'pipeline.config'`.

- [ ] **Step 3: Реализовать `pipeline/config.py`**

Переиспользуем `ConfigError` из corpus — одинаковое поведение CLI.

```python
"""Load [vlm] and [paths] sections of config.toml for the pipeline."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from corpus.config import ConfigError


@dataclass(frozen=True)
class PipelineConfig:
    base_url: str
    model: str
    max_image_side: int
    max_retries: int
    data_dir: Path

    @property
    def db_path(self) -> Path:
        return self.data_dir / "corpus.db"


def _positive_int(section: dict, key: str, default: int) -> int:
    value = section.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ConfigError(f"vlm.{key} must be a positive integer")
    return value


def load_config(path: Path) -> PipelineConfig:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"Config not found: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"Invalid TOML in {path}: {exc}") from None

    vlm = raw.get("vlm", {})
    model = vlm.get("model")
    if not isinstance(model, str) or not model:
        raise ConfigError("vlm.model must be a non-empty string")

    data_dir = Path(raw.get("paths", {}).get("data_dir", "data"))
    if not data_dir.is_absolute():
        data_dir = path.parent / data_dir

    return PipelineConfig(
        base_url=vlm.get("base_url", "http://localhost:8000/v1"),
        model=model,
        max_image_side=_positive_int(vlm, "max_image_side", 1280),
        max_retries=_positive_int(vlm, "max_retries", 2),
        data_dir=data_dir,
    )
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_config.py -q`
Expected: PASS (5 тестов).

- [ ] **Step 5: Добавить секцию в `config.toml` проекта**

Дописать в конец config.toml:

```toml
[vlm]
base_url = "http://localhost:8000/v1"   # vllm serve в WSL (гейт 0)
model = ""                              # заполняется по результатам гейта 0
max_image_side = 1280
max_retries = 2
```

(пустой `model` означает: `pipeline tag` упадёт с ConfigError, пока гейт 0 не пройден — это осознанно)

- [ ] **Step 6: Commit**

```bash
git add pipeline/config.py tests/test_pipeline_config.py config.toml
git commit -m "feat: pipeline config with vlm section"
```

---

### Task 4: БД (`pipeline/db.py`)

Таблица `attributes`, общая выборка корпуса (solo + дедуп md5), очередь на разметку, идемпотентный апсерт. Как в corpus/db.py: **функции не коммитят**, транзакцией владеет вызывающий.

**Files:**
- Create: `pipeline/db.py`
- Test: `tests/test_pipeline_db.py`

- [ ] **Step 1: Написать падающие тесты `tests/test_pipeline_db.py`**

```python
import json

import pytest

from corpus import db as corpus_db
from pipeline import db


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "corpus.db")


def add_downloaded(conn, make_post, post_id, *, tags="solo track_jacket", md5=None):
    """Insert a post and mark it downloaded; returns post_id."""
    post = make_post(post_id, tag_string_general=tags)
    if md5 is not None:
        post["md5"] = md5
    corpus_db.upsert_post(conn, post, "track_jacket")
    corpus_db.mark_downloaded(
        conn, post_id, "http://cdn/x.jpg", "original",
        f"images/track_jacket/{post_id}.jpg",
    )
    return post_id


def test_connect_creates_attributes_table(conn):
    tables = {
        r["name"]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "attributes" in tables
    assert "posts" in tables  # corpus schema created too


def test_selection_requires_solo_and_downloaded(conn, make_post):
    add_downloaded(conn, make_post, 1)                          # solo, downloaded
    add_downloaded(conn, make_post, 2, tags="2girls jersey")    # not solo
    corpus_db.upsert_post(conn, make_post(3, tag_string_general="solo tee"), "tee")
    assert [r["id"] for r in db.corpus_selection(conn)] == [1]  # 3 not downloaded


def test_selection_dedupes_md5_lowest_id_wins(conn, make_post):
    add_downloaded(conn, make_post, 1, md5="same")
    add_downloaded(conn, make_post, 2, md5="same")
    add_downloaded(conn, make_post, 3, md5=None)  # null md5 kept as-is
    assert [r["id"] for r in db.corpus_selection(conn)] == [1, 3]


def test_pending_skips_fresh_and_retags_stale(conn, make_post, make_annotation):
    add_downloaded(conn, make_post, 1)
    add_downloaded(conn, make_post, 2)
    db.upsert_attributes(
        conn, 1, make_annotation(), model="m", prompt_version=1, retries=0,
        review_reasons=[],
    )
    assert [r["id"] for r in db.pending_annotations(conn, prompt_version=1)] == [2]
    # схема поменялась -> версия выросла -> 1 снова в очереди
    assert [r["id"] for r in db.pending_annotations(conn, prompt_version=2)] == [1, 2]


def test_upsert_attributes_is_idempotent(conn, make_post, make_annotation):
    add_downloaded(conn, make_post, 1)
    db.upsert_attributes(
        conn, 1, make_annotation(), model="m", prompt_version=1, retries=0,
        review_reasons=["tag:hood vs top.collar=funnel"],
    )
    db.upsert_attributes(
        conn, 1, make_annotation(confidence="low"), model="m2", prompt_version=2,
        retries=1, review_reasons=[],
    )
    rows = conn.execute("SELECT * FROM attributes").fetchall()
    assert len(rows) == 1
    row = rows[0]
    assert row["confidence"] == "low"
    assert row["model"] == "m2"
    assert row["prompt_version"] == 2
    assert row["needs_review"] == 0
    assert row["review_reasons"] is None
    assert json.loads(row["payload"])["confidence"] == "low"


def test_upsert_sets_review_flag_from_reasons(conn, make_post, make_annotation):
    add_downloaded(conn, make_post, 1)
    db.upsert_attributes(
        conn, 1, make_annotation(), model="m", prompt_version=1, retries=0,
        review_reasons=["tag:shorts vs bottom.garment_type=skirt"],
    )
    row = conn.execute("SELECT * FROM attributes").fetchone()
    assert row["needs_review"] == 1
    assert json.loads(row["review_reasons"]) == [
        "tag:shorts vs bottom.garment_type=skirt"
    ]


def test_post_tags_for(conn, make_post):
    add_downloaded(conn, make_post, 1, tags="solo hood track_jacket")
    assert {"solo", "hood", "track_jacket"} <= db.post_tags_for(conn, 1)
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `pytest tests/test_pipeline_db.py -q`
Expected: FAIL — `No module named 'pipeline.db'`.

- [ ] **Step 3: Реализовать `pipeline/db.py`**

```python
"""Pipeline tables in corpus.db and shared corpus selection queries.

Write helpers never commit; the caller owns the transaction (same contract
as corpus.db).
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from corpus import db as corpus_db

_SCHEMA = """
CREATE TABLE IF NOT EXISTS attributes (
    image_id       INTEGER PRIMARY KEY REFERENCES posts(id),
    payload        TEXT NOT NULL,
    confidence     TEXT NOT NULL,
    needs_review   INTEGER NOT NULL DEFAULT 0,
    review_reasons TEXT,
    model          TEXT NOT NULL,
    prompt_version INTEGER NOT NULL,
    retries        INTEGER NOT NULL DEFAULT 0,
    tagged_at      TEXT NOT NULL
);
"""

# solo + downloaded + дедуп по md5 (минимальный id среди подходящих строк)
_SELECTION_WHERE = """
    p.download_status = 'downloaded'
    AND EXISTS (SELECT 1 FROM post_tags t
                WHERE t.post_id = p.id AND t.name = 'solo')
    AND (p.md5 IS NULL OR p.id = (
        SELECT MIN(p2.id) FROM posts p2
        WHERE p2.md5 = p.md5
          AND p2.download_status = 'downloaded'
          AND EXISTS (SELECT 1 FROM post_tags t2
                      WHERE t2.post_id = p2.id AND t2.name = 'solo')))
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def connect(db_path: Path) -> sqlite3.Connection:
    conn = corpus_db.connect(db_path)
    conn.executescript(_SCHEMA)
    conn.commit()
    return conn


def corpus_selection(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """The analysis corpus: downloaded solo images, deduped by md5."""
    return conn.execute(
        f"SELECT p.id, p.local_path FROM posts p"
        f" WHERE {_SELECTION_WHERE} ORDER BY p.id"
    ).fetchall()


def pending_annotations(
    conn: sqlite3.Connection, prompt_version: int
) -> list[sqlite3.Row]:
    """Corpus images with no annotation or one older than prompt_version."""
    return conn.execute(
        f"""
        SELECT p.id, p.local_path
        FROM posts p
        LEFT JOIN attributes a ON a.image_id = p.id
        WHERE {_SELECTION_WHERE}
          AND (a.image_id IS NULL OR a.prompt_version < ?)
        ORDER BY p.id
        """,
        (prompt_version,),
    ).fetchall()


def upsert_attributes(
    conn: sqlite3.Connection,
    image_id: int,
    payload: dict,
    *,
    model: str,
    prompt_version: int,
    retries: int,
    review_reasons: list[str],
) -> None:
    conn.execute(
        """
        INSERT INTO attributes (image_id, payload, confidence, needs_review,
                                review_reasons, model, prompt_version, retries,
                                tagged_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(image_id) DO UPDATE SET
            payload = excluded.payload,
            confidence = excluded.confidence,
            needs_review = excluded.needs_review,
            review_reasons = excluded.review_reasons,
            model = excluded.model,
            prompt_version = excluded.prompt_version,
            retries = excluded.retries,
            tagged_at = excluded.tagged_at
        """,
        (
            image_id,
            json.dumps(payload),
            payload["confidence"],
            1 if review_reasons else 0,
            json.dumps(review_reasons) if review_reasons else None,
            model,
            prompt_version,
            retries,
            _utcnow(),
        ),
    )


def post_tags_for(conn: sqlite3.Connection, post_id: int) -> set[str]:
    return {
        r["name"]
        for r in conn.execute(
            "SELECT name FROM post_tags WHERE post_id = ?", (post_id,)
        )
    }
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_db.py -q`
Expected: PASS (7 тестов).

- [ ] **Step 5: Commit**

```bash
git add pipeline/db.py tests/test_pipeline_db.py
git commit -m "feat: attributes table, corpus selection and tagging queue"
```

---

### Task 5: VLM-клиент (`pipeline/vlm.py`)

Подготовка картинки + один HTTP-вызов chat/completions со structured output. Ретраи только на сетевые/5xx (паттерн danbooru-клиента); невалидный JSON — забота теггера (Task 7).

**Files:**
- Create: `pipeline/vlm.py`
- Test: `tests/test_pipeline_vlm.py`

- [ ] **Step 1: Написать падающие тесты `tests/test_pipeline_vlm.py`**

```python
import json

import pytest
from PIL import Image

from pipeline import vlm


class FakeResponse:
    def __init__(self, status_code=200, content_text="{}"):
        self.status_code = status_code
        self._content_text = content_text

    def json(self):
        return {"choices": [{"message": {"content": self._content_text}}]}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests

            raise requests.HTTPError(f"HTTP {self.status_code}")


class FakeSession:
    """Records posted bodies; pops responses from a scripted queue."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.bodies = []

    def post(self, url, *, json=None, timeout=None):
        self.bodies.append((url, json))
        resp = self.responses.pop(0)
        if isinstance(resp, Exception):
            raise resp
        return resp


@pytest.fixture
def image_path(tmp_path):
    path = tmp_path / "img.png"
    Image.new("RGB", (2000, 1000), "red").save(path)
    return path


def test_encode_image_downscales_to_jpeg_data_url(image_path):
    url = vlm.encode_image(image_path, max_side=1280)
    assert url.startswith("data:image/jpeg;base64,")
    # thumbnail сохраняет пропорции: 2000x1000 -> 1280x640
    import base64
    import io

    raw = base64.b64decode(url.split(",", 1)[1])
    with Image.open(io.BytesIO(raw)) as img:
        assert img.size == (1280, 640)


def test_complete_sends_schema_and_returns_content():
    session = FakeSession([FakeResponse(content_text='{"ok": 1}')])
    client = vlm.VlmClient("http://host:8000/v1", "model-x", session=session)
    out = client.complete("sys", "user", "data:image/jpeg;base64,AAAA", {"type": "object"})
    assert out == '{"ok": 1}'
    url, body = session.bodies[0]
    assert url == "http://host:8000/v1/chat/completions"
    assert body["model"] == "model-x"
    assert body["temperature"] == 0.0
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["schema"] == {"type": "object"}
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    parts = body["messages"][1]["content"]
    assert parts[0]["type"] == "image_url"
    assert parts[1] == {"type": "text", "text": "user"}


def test_complete_retries_retryable_status(no_sleep):
    session = FakeSession([FakeResponse(503), FakeResponse(content_text="x")])
    client = vlm.VlmClient("http://h/v1", "m", session=session, sleep=no_sleep)
    assert client.complete("s", "u", "data:...", {}) == "x"
    assert len(session.bodies) == 2


def test_complete_gives_up_after_retries(no_sleep):
    session = FakeSession([FakeResponse(500)] * (vlm.MAX_RETRIES + 1))
    client = vlm.VlmClient("http://h/v1", "m", session=session, sleep=no_sleep)
    with pytest.raises(vlm.VlmError):
        client.complete("s", "u", "data:...", {})


def test_complete_raises_on_client_error():
    import requests

    session = FakeSession([FakeResponse(400)])
    client = vlm.VlmClient("http://h/v1", "m", session=session)
    with pytest.raises(requests.HTTPError):
        client.complete("s", "u", "data:...", {})
```

И фикстура `no_sleep` в `tests/conftest.py` (дописать в конец):

```python
@pytest.fixture
def no_sleep():
    """Sleep stub for retry tests."""

    def _sleep(_seconds):
        pass

    return _sleep
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `pytest tests/test_pipeline_vlm.py -q`
Expected: FAIL — `No module named 'pipeline.vlm'`.

- [ ] **Step 3: Реализовать `pipeline/vlm.py`**

```python
"""Image preparation and OpenAI-compatible chat client for the local VLM."""
from __future__ import annotations

import base64
import io
import logging
import random
import time
from pathlib import Path

import requests
from PIL import Image

log = logging.getLogger(__name__)

MAX_RETRIES = 4  # backoff 1, 2, 4, 8 s (+ jitter), как в danbooru-клиенте
RETRYABLE_STATUS = {429, 500, 502, 503, 504}
REQUEST_TIMEOUT = 300.0  # ночной батч, большие промпты — щедрый таймаут
JPEG_QUALITY = 90


class VlmError(Exception):
    """VLM request failed after exhausting all retries."""


def _backoff(attempt: int) -> float:
    return 2.0**attempt + random.uniform(0.0, 0.5)


def encode_image(path: Path, max_side: int) -> str:
    """Downscale the longest side to max_side; return a JPEG data URL."""
    with Image.open(path) as img:
        img = img.convert("RGB")
        img.thumbnail((max_side, max_side))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=JPEG_QUALITY)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/jpeg;base64,{b64}"


class VlmClient:
    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        session: requests.Session | None = None,
        sleep=time.sleep,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._session = session or requests.Session()
        self._sleep = sleep

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        image_data_url: str,
        json_schema: dict,
    ) -> str:
        """One structured chat completion; returns the raw message content."""
        body = {
            "model": self._model,
            "temperature": 0.0,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": image_data_url}},
                        {"type": "text", "text": user_prompt},
                    ],
                },
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "garment_annotation", "schema": json_schema},
            },
        }
        delay = 0.0
        last_error = ""
        for attempt in range(MAX_RETRIES + 1):
            if delay:
                self._sleep(delay)
            try:
                resp = self._session.post(
                    f"{self._base_url}/chat/completions",
                    json=body,
                    timeout=REQUEST_TIMEOUT,
                )
            except requests.RequestException as exc:
                last_error = str(exc)
                delay = _backoff(attempt)
                log.warning("VLM: %s (retry in %.1fs)", last_error, delay)
                continue
            if resp.status_code in RETRYABLE_STATUS:
                last_error = f"HTTP {resp.status_code}"
                delay = _backoff(attempt)
                log.warning("VLM: %s (retry in %.1fs)", last_error, delay)
                continue
            resp.raise_for_status()
            return resp.json()["choices"][0]["message"]["content"]
        raise VlmError(
            f"POST chat/completions: giving up after {MAX_RETRIES + 1} attempts"
            f" ({last_error})"
        )
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_vlm.py -q`
Expected: PASS (5 тестов).

- [ ] **Step 5: Commit**

```bash
git add pipeline/vlm.py tests/test_pipeline_vlm.py tests/conftest.py
git commit -m "feat: vlm client with structured output and retries"
```

---

### Task 6: Кросс-чек (`pipeline/crosscheck.py`)

Декларативные правила: если danbooru-тег есть у поста, атрибут обязан попасть в разрешённое множество. Расхождение — строка-причина.

**Files:**
- Create: `pipeline/crosscheck.py`
- Test: `tests/test_pipeline_crosscheck.py`

- [ ] **Step 1: Написать падающие тесты `tests/test_pipeline_crosscheck.py`**

```python
from pipeline import crosscheck


def test_consistent_payload_no_reasons(make_annotation):
    # make_annotation: top=track_jacket/raglan, bottom=shorts
    tags = {"solo", "track_jacket", "shorts", "raglan_sleeves"}
    assert crosscheck.mismatches(make_annotation(), tags) == []


def test_mismatch_reports_tag_and_actual(make_annotation):
    payload = make_annotation()
    payload["top"]["collar"] = "funnel"
    reasons = crosscheck.mismatches(payload, {"hood"})
    assert reasons == ["tag:hood vs top.collar=funnel"]


def test_null_bottom_counts_as_mismatch(make_annotation):
    reasons = crosscheck.mismatches(make_annotation(bottom=None), {"shorts"})
    assert reasons == ["tag:shorts vs bottom.garment_type=null"]


def test_allowed_set_accepts_any_member(make_annotation):
    payload = make_annotation()
    payload["top"]["sleeve_length"] = "cap"
    assert crosscheck.mismatches(payload, {"short_sleeves"}) == []


def test_unrelated_tags_ignored(make_annotation):
    assert crosscheck.mismatches(make_annotation(), {"1girl", "smile"}) == []


def test_rules_reference_valid_schema_values():
    """Каждое правило указывает на существующее поле и валидные значения enum."""
    from typing import get_args

    from pipeline import schema

    models = {"top": schema.Top, "bottom": schema.Bottom, "outfit": schema.Outfit}
    for _tag, path, allowed in crosscheck.RULES:
        root, field = path.split(".")
        options = set(get_args(models[root].model_fields[field].annotation))
        assert allowed <= options, f"rule {path}: {allowed - options}"
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `pytest tests/test_pipeline_crosscheck.py -q`
Expected: FAIL — `No module named 'pipeline.crosscheck'`.

- [ ] **Step 3: Реализовать `pipeline/crosscheck.py`**

```python
"""Danbooru-tag vs attribute consistency rules (data, not code)."""
from __future__ import annotations

# (danbooru_tag, "slot.field", допустимые значения атрибута при этом теге)
RULES: list[tuple[str, str, frozenset[str]]] = [
    ("hood", "top.collar", frozenset({"hood"})),
    ("hoodie", "top.garment_type", frozenset({"hoodie"})),
    ("track_jacket", "top.garment_type", frozenset({"track_jacket"})),
    ("polo_shirt", "top.garment_type", frozenset({"polo_shirt"})),
    ("sailor_collar", "top.garment_type", frozenset({"sailor_shirt"})),
    ("raglan_sleeves", "top.sleeve_type", frozenset({"raglan"})),
    ("sleeveless", "top.sleeve_length", frozenset({"none"})),
    ("short_sleeves", "top.sleeve_length", frozenset({"cap", "short"})),
    ("long_sleeves", "top.sleeve_length", frozenset({"wrist", "three_quarter"})),
    ("shorts", "bottom.garment_type", frozenset({"shorts"})),
    ("track_pants", "bottom.garment_type", frozenset({"track_pants"})),
    ("pleated_skirt", "bottom.garment_type", frozenset({"skirt"})),
]


def _lookup(payload: dict, path: str) -> str | None:
    node: object = payload
    for key in path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node if isinstance(node, str) else None


def mismatches(payload: dict, tags: set[str]) -> list[str]:
    """Reasons like 'tag:hood vs top.collar=funnel'; empty list = consistent."""
    reasons = []
    for tag, path, allowed in RULES:
        if tag not in tags:
            continue
        actual = _lookup(payload, path)
        if actual is None:
            reasons.append(f"tag:{tag} vs {path}=null")
        elif actual not in allowed:
            reasons.append(f"tag:{tag} vs {path}={actual}")
    return reasons
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_crosscheck.py -q`
Expected: PASS (6 тестов).

- [ ] **Step 5: Commit**

```bash
git add pipeline/crosscheck.py tests/test_pipeline_crosscheck.py
git commit -m "feat: danbooru tag crosscheck rules"
```

---

### Task 7: Теггер (`pipeline/tagger.py`)

Оркестрация: очередь → картинка → VLM → валидация (с повторами на невалидный JSON) → кросс-чек → апсерт → commit. Ошибки одной картинки не роняют прогон; `VlmError` (сервер лежит) — роняет, как `DanbooruError` в стадии 1.

**Files:**
- Create: `pipeline/tagger.py`
- Test: `tests/test_pipeline_tagger.py`

- [ ] **Step 1: Написать падающие тесты `tests/test_pipeline_tagger.py`**

```python
import json

import pytest
from PIL import Image

from corpus import db as corpus_db
from pipeline import db, schema, tagger
from pipeline.config import PipelineConfig
from pipeline.vlm import VlmError


class FakeVlm:
    """Scripted client: returns/raises items from the queue per call."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def complete(self, system_prompt, user_prompt, image_data_url, json_schema):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def env(tmp_path, make_post):
    """corpus.db + один downloaded solo пост с реальным файлом картинки."""
    cfg = PipelineConfig(
        base_url="http://h/v1", model="m", max_image_side=64,
        max_retries=2, data_dir=tmp_path,
    )
    conn = db.connect(cfg.db_path)
    img_rel = "images/track_jacket/1.jpg"
    (tmp_path / "images/track_jacket").mkdir(parents=True)
    Image.new("RGB", (100, 100), "blue").save(tmp_path / img_rel)
    corpus_db.upsert_post(
        conn, make_post(1, tag_string_general="solo hood track_jacket"),
        "track_jacket",
    )
    corpus_db.mark_downloaded(conn, 1, "u", "original", img_rel)
    conn.commit()
    return conn, cfg


def valid_json(make_annotation, **overrides):
    return json.dumps(make_annotation(**overrides))


def test_tags_pending_and_persists(env, make_annotation):
    conn, cfg = env
    payload = make_annotation()
    payload["top"]["collar"] = "hood"  # согласован с тегом hood
    counts = tagger.tag_pending(conn, cfg, FakeVlm([json.dumps(payload)]))
    assert counts["tagged"] == 1 and counts["failed"] == 0
    row = conn.execute("SELECT * FROM attributes WHERE image_id = 1").fetchone()
    assert row["prompt_version"] == schema.PROMPT_VERSION
    assert row["needs_review"] == 0
    # повторный запуск — очередь пуста
    counts = tagger.tag_pending(conn, cfg, FakeVlm([]))
    assert counts["tagged"] == 0


def test_invalid_json_retried_then_ok(env, make_annotation):
    conn, cfg = env
    payload = make_annotation()
    payload["top"]["collar"] = "hood"
    fake = FakeVlm(["not json", json.dumps(payload)])
    counts = tagger.tag_pending(conn, cfg, fake)
    assert fake.calls == 2
    assert counts["tagged"] == 1 and counts["retried"] == 1
    assert conn.execute(
        "SELECT retries FROM attributes WHERE image_id = 1"
    ).fetchone()["retries"] == 1


def test_invalid_json_exhausted_counts_failed(env, make_annotation):
    conn, cfg = env
    fake = FakeVlm(["bad"] * (cfg.max_retries + 1))
    counts = tagger.tag_pending(conn, cfg, fake)
    assert fake.calls == cfg.max_retries + 1
    assert counts["failed"] == 1 and counts["tagged"] == 0
    assert conn.execute("SELECT COUNT(*) FROM attributes").fetchone()[0] == 0


def test_crosscheck_mismatch_flags_review(env, make_annotation):
    conn, cfg = env
    # тег hood есть, а collar=funnel — расхождение
    counts = tagger.tag_pending(conn, cfg, FakeVlm([valid_json(make_annotation)]))
    assert counts["needs_review"] == 1
    row = conn.execute("SELECT * FROM attributes WHERE image_id = 1").fetchone()
    assert row["needs_review"] == 1
    assert "tag:hood" in row["review_reasons"]


def test_low_confidence_counted(env, make_annotation):
    conn, cfg = env
    payload = make_annotation(confidence="low")
    payload["top"]["collar"] = "hood"
    counts = tagger.tag_pending(conn, cfg, FakeVlm([json.dumps(payload)]))
    assert counts["low_confidence"] == 1


def test_vlm_error_aborts_run(env):
    conn, cfg = env
    with pytest.raises(VlmError):
        tagger.tag_pending(conn, cfg, FakeVlm([VlmError("down")]))


def test_missing_image_file_counts_failed(env, make_annotation):
    conn, cfg = env
    (cfg.data_dir / "images/track_jacket/1.jpg").unlink()
    counts = tagger.tag_pending(conn, cfg, FakeVlm([valid_json(make_annotation)]))
    assert counts["failed"] == 1
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `pytest tests/test_pipeline_tagger.py -q`
Expected: FAIL — `No module named 'pipeline.tagger'`.

- [ ] **Step 3: Реализовать `pipeline/tagger.py`**

```python
"""Stage-1 orchestration: tag pending images, cross-check, persist."""
from __future__ import annotations

import logging
import sqlite3
from collections import Counter

import requests
from pydantic import ValidationError

from . import crosscheck, db, schema, vlm
from .config import PipelineConfig

log = logging.getLogger(__name__)


def _tag_one(client, image_path, max_image_side, max_retries):
    """Query the VLM until the payload validates; (payload, retries) or None."""
    data_url = vlm.encode_image(image_path, max_image_side)
    json_schema = schema.Annotation.model_json_schema()
    for attempt in range(max_retries + 1):
        content = client.complete(
            schema.SYSTEM_PROMPT, schema.USER_PROMPT, data_url, json_schema
        )
        try:
            annotation = schema.Annotation.model_validate_json(content)
        except ValidationError as exc:
            log.warning(
                "%s: invalid annotation on attempt %d: %s",
                image_path.name, attempt + 1, exc,
            )
            continue
        return annotation.model_dump(), attempt
    return None


def tag_pending(
    conn: sqlite3.Connection, cfg: PipelineConfig, client
) -> Counter:
    """Tag every pending image; commit per image; return outcome counters.

    Per-image errors (unreadable file, HTTP 4xx, invalid JSON after retries)
    are counted and skipped; VlmError (retries exhausted => server is down)
    propagates and aborts the run.
    """
    counts = Counter()
    for row in db.pending_annotations(conn, schema.PROMPT_VERSION):
        image_path = cfg.data_dir / row["local_path"]
        try:
            result = _tag_one(
                client, image_path, cfg.max_image_side, cfg.max_retries
            )
        except (requests.HTTPError, OSError) as exc:
            log.warning("post %s: %s", row["id"], exc)
            counts["failed"] += 1
            continue
        if result is None:
            counts["failed"] += 1
            continue
        payload, retries = result
        reasons = crosscheck.mismatches(payload, db.post_tags_for(conn, row["id"]))
        db.upsert_attributes(
            conn, row["id"], payload,
            model=cfg.model, prompt_version=schema.PROMPT_VERSION,
            retries=retries, review_reasons=reasons,
        )
        conn.commit()
        counts["tagged"] += 1
        if retries:
            counts["retried"] += 1
        if payload["confidence"] in ("low", "mid"):
            counts["low_confidence"] += 1
        if reasons:
            counts["needs_review"] += 1
    return counts
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_tagger.py -q`
Expected: PASS (7 тестов).

- [ ] **Step 5: Commit**

```bash
git add pipeline/tagger.py tests/test_pipeline_tagger.py
git commit -m "feat: tagger orchestration with retries and crosscheck"
```

---

### Task 8: CLI `pipeline tag` (`pipeline/__main__.py`)

Каркас CLI по образцу `corpus/__main__.py`; подкоманды `calibrate`/`check` добавятся в Task 9–10.

**Files:**
- Create: `pipeline/__main__.py`
- Test: `tests/test_pipeline_cli.py`

- [ ] **Step 1: Написать падающие тесты `tests/test_pipeline_cli.py`**

```python
from pipeline.__main__ import main


def write_config(tmp_path, model='"m"'):
    p = tmp_path / "config.toml"
    p.write_text(f'[vlm]\nmodel = {model}\n', encoding="utf-8")
    return p


def test_tag_with_empty_corpus_prints_summary(tmp_path, capsys, monkeypatch):
    # пустая БД: очередь пуста, VLM не нужен
    cfg_path = write_config(tmp_path)
    rc = main(["tag", "--config", str(cfg_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "tagged" in out


def test_bad_config_exits_2(tmp_path, capsys):
    cfg_path = write_config(tmp_path, model='""')
    rc = main(["tag", "--config", str(cfg_path)])
    assert rc == 2
    assert "error:" in capsys.readouterr().err
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `pytest tests/test_pipeline_cli.py -q`
Expected: FAIL — `No module named 'pipeline.__main__'`.

- [ ] **Step 3: Реализовать `pipeline/__main__.py`**

```python
"""CLI: python -m pipeline {tag,calibrate,check} [--config config.toml]"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from corpus.config import ConfigError

from . import db, tagger
from .config import PipelineConfig, load_config
from .vlm import VlmClient, VlmError

log = logging.getLogger("pipeline")


def cmd_tag(cfg: PipelineConfig) -> int:
    conn = db.connect(cfg.db_path)
    client = VlmClient(cfg.base_url, cfg.model)
    counts = tagger.tag_pending(conn, cfg, client)
    total = counts["tagged"] + counts["failed"]

    def share(key: str) -> str:
        return f"{counts[key] / counts['tagged']:.0%}" if counts["tagged"] else "-"

    print(f"tagged {counts['tagged']}, failed {counts['failed']} (of {total})")
    print(
        f"retried {share('retried')}, low/mid confidence {share('low_confidence')},"
        f" needs_review {share('needs_review')}"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", type=Path, default=Path("config.toml"))
    parser = argparse.ArgumentParser(
        prog="pipeline", description="VLM tagging pipeline"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("tag", parents=[common], help="tag pending images via the VLM")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    try:
        return cmd_tag(cfg)
    except VlmError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_cli.py -q`
Expected: PASS (2 теста). Затем весь набор: `pytest -q` — всё зелёное.

- [ ] **Step 5: Commit**

```bash
git add pipeline/__main__.py tests/test_pipeline_cli.py
git commit -m "feat: pipeline tag CLI with run summary"
```

---

### Task 9: Калибровка — выборка и HTML (`pipeline/calibrate.py`)

Детерминированная выборка 30 размеченных картинок (seed, стратификация по query_tag), одностраничный HTML с предзаполненными полями и кнопкой Export. Опции форм берутся интроспекцией pydantic-моделей — схема остаётся единственным источником правды. Файл кладётся в `data_dir` (рядом с `images/`), чтобы относительные `local_path` работали как `src`.

**Files:**
- Create: `pipeline/calibrate.py`
- Test: `tests/test_pipeline_calibrate.py`

- [ ] **Step 1: Написать падающие тесты `tests/test_pipeline_calibrate.py`**

```python
import json

import pytest

from corpus import db as corpus_db
from pipeline import calibrate, db, schema


@pytest.fixture
def conn(tmp_path):
    return db.connect(tmp_path / "corpus.db")


def add_tagged(conn, make_post, make_annotation, post_id, query_tag, **ann_overrides):
    corpus_db.upsert_post(
        conn, make_post(post_id, tag_string_general="solo jersey"), query_tag
    )
    corpus_db.mark_downloaded(
        conn, post_id, "u", "original", f"images/{query_tag}/{post_id}.jpg"
    )
    db.upsert_attributes(
        conn, post_id, make_annotation(**ann_overrides),
        model="m", prompt_version=1, retries=0, review_reasons=[],
    )


def test_sample_is_stratified_and_deterministic(conn, make_post, make_annotation):
    for i in range(1, 7):
        add_tagged(conn, make_post, make_annotation, i, "jersey")
    for i in range(7, 13):
        add_tagged(conn, make_post, make_annotation, i, "sportswear")
    first = [r["id"] for r in calibrate.sample_tagged(conn, size=4)]
    second = [r["id"] for r in calibrate.sample_tagged(conn, size=4)]
    assert first == second  # фиксированный seed
    assert len(first) == 4
    tags = {1, 2, 3, 4, 5, 6}
    assert len([i for i in first if i in tags]) == 2  # по 2 из каждой группы


def test_enum_fields_cover_schema():
    paths = [p for p, _ in calibrate._enum_fields()]
    assert "top.garment_type" in paths
    assert "outfit.tradition" in paths
    assert "confidence" in paths
    assert "top.details" not in paths  # details — чекбоксы, не select


def test_html_prefills_current_annotation(
    conn, tmp_path, make_post, make_annotation
):
    add_tagged(conn, make_post, make_annotation, 1, "jersey")
    out = calibrate.write_calibration_html(conn, tmp_path)
    html = out.read_text(encoding="utf-8")
    assert out == tmp_path / "calibration.html"
    assert 'data-image-id="1"' in html
    assert 'src="images/jersey/1.jpg"' in html
    assert "<option selected>track_jacket</option>" in html
    assert f"PROMPT_VERSION = {schema.PROMPT_VERSION}" in html
    assert 'name="bottom_present" checked' in html


def test_html_handles_null_bottom(conn, tmp_path, make_post, make_annotation):
    add_tagged(conn, make_post, make_annotation, 1, "jersey", bottom=None)
    html = calibrate.write_calibration_html(conn, tmp_path).read_text(encoding="utf-8")
    assert 'name="bottom_present" checked' not in html
    assert 'name="bottom_present"' in html
```

- [ ] **Step 2: Убедиться, что тесты падают**

Run: `pytest tests/test_pipeline_calibrate.py -q`
Expected: FAIL — `No module named 'pipeline.calibrate'`.

- [ ] **Step 3: Реализовать `pipeline/calibrate.py` (выборка + HTML)**

```python
"""Calibration tooling: sample, prefilled HTML editor, golden accuracy check."""
from __future__ import annotations

import json
import random
import sqlite3
from html import escape
from pathlib import Path
from typing import get_args

from . import schema

CALIBRATION_SIZE = 30
SEED = 42

_SLOT_MODELS = (("top", schema.Top), ("bottom", schema.Bottom), ("outfit", schema.Outfit))


def _enum_fields() -> list[tuple[str, list[str]]]:
    """('slot.field', options) для всех enum-полей схемы + confidence."""
    fields = []
    for slot, model in _SLOT_MODELS:
        for name, info in model.model_fields.items():
            args = get_args(info.annotation)
            if args and all(isinstance(a, str) for a in args):
                fields.append((f"{slot}.{name}", list(args)))
    conf = schema.Annotation.model_fields["confidence"].annotation
    fields.append(("confidence", list(get_args(conf))))
    return fields


def _detail_options(model) -> list[str]:
    inner = get_args(model.model_fields["details"].annotation)[0]
    return list(get_args(inner))


def sample_tagged(
    conn: sqlite3.Connection, size: int = CALIBRATION_SIZE
) -> list[sqlite3.Row]:
    """Round-robin по query_tag, перемешивание с фиксированным seed."""
    rows = conn.execute(
        """
        SELECT p.id, p.local_path, a.payload,
               (SELECT q.query_tag FROM post_queries q
                WHERE q.post_id = p.id ORDER BY q.rowid LIMIT 1) AS query_tag
        FROM attributes a JOIN posts p ON p.id = a.image_id
        ORDER BY p.id
        """
    ).fetchall()
    rng = random.Random(SEED)
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        groups.setdefault(row["query_tag"], []).append(row)
    for group in groups.values():
        rng.shuffle(group)
    picked: list[sqlite3.Row] = []
    while len(picked) < size and any(groups.values()):
        for key in sorted(groups):
            if groups[key] and len(picked) < size:
                picked.append(groups[key].pop())
    return picked


_PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>Calibration</title>
<style>
fieldset {{ margin: 1em 0; display: flex; gap: 1em; }}
img {{ max-width: 360px; max-height: 480px; object-fit: contain; }}
.fields {{ display: grid; grid-template-columns: repeat(4, auto);
           gap: .3em 1em; align-items: center; }}
label {{ font: 12px sans-serif; }}
#export {{ position: fixed; top: 8px; right: 8px; padding: .5em 1em; }}
</style></head><body>
<button id="export">Export golden.json</button>
{sections}
<script>
const PROMPT_VERSION = {prompt_version};
document.getElementById("export").onclick = () => {{
  const items = {{}};
  for (const fs of document.querySelectorAll("fieldset")) {{
    const payload = {{top: {{}}, bottom: {{}}, outfit: {{}}}};
    for (const sel of fs.querySelectorAll("select")) {{
      const [slot, field] = sel.name.split(".");
      if (field === undefined) payload[slot] = sel.value;
      else payload[slot][field] = sel.value;
    }}
    for (const slot of ["top", "bottom"]) {{
      payload[slot].details = [...fs.querySelectorAll(
        `input[name='${{slot}}.details']:checked`)].map(cb => cb.value);
    }}
    if (!fs.querySelector("input[name='bottom_present']").checked)
      payload.bottom = null;
    payload.notes = fs.querySelector("input[name='notes']").value;
    items[fs.dataset.imageId] = payload;
  }}
  const blob = new Blob(
    [JSON.stringify({{prompt_version: PROMPT_VERSION, items}}, null, 2)],
    {{type: "application/json"}});
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "golden.json";
  a.click();
}};
</script></body></html>
"""


def _select(name: str, options: list[str], current: str) -> str:
    opts = "".join(
        f'<option{" selected" if o == current else ""}>{escape(o)}</option>'
        for o in options
    )
    return f'<label>{escape(name)} <select name="{name}">{opts}</select></label>'


def _checkboxes(name: str, options: list[str], current: set[str]) -> str:
    return "".join(
        f'<label><input type="checkbox" name="{name}" value="{o}"'
        f'{" checked" if o in current else ""}>{o}</label>'
        for o in options
    )


def _section(row: sqlite3.Row) -> str:
    payload = json.loads(row["payload"])
    bottom = payload["bottom"] or {}
    parts = [
        f'<fieldset data-image-id="{row["id"]}">',
        f'<img src="{escape(row["local_path"])}" loading="lazy">',
        '<div class="fields">',
    ]
    for path, options in _enum_fields():
        slot, _, field = path.partition(".")
        if not field:
            current = payload[slot]
        elif slot == "bottom":
            current = bottom.get(field, options[0])
        else:
            current = payload[slot][field]
        parts.append(_select(path, options, current))
    for slot, model, current in (
        ("top", schema.Top, set(payload["top"]["details"])),
        ("bottom", schema.Bottom, set(bottom.get("details", []))),
    ):
        parts.append(
            f'<span>{slot}.details:</span><span style="grid-column: span 3">'
            + _checkboxes(f"{slot}.details", _detail_options(model), current)
            + "</span>"
        )
    checked = " checked" if payload["bottom"] else ""
    parts.append(
        f'<label><input type="checkbox" name="bottom_present"{checked}>'
        "bottom present</label>"
    )
    parts.append(
        f'<label>notes <input name="notes" value="{escape(payload["notes"])}"'
        ' maxlength="120"></label>'
    )
    parts.append("</div></fieldset>")
    return "\n".join(parts)


def write_calibration_html(conn: sqlite3.Connection, data_dir: Path) -> Path:
    rows = sample_tagged(conn)
    html = _PAGE.format(
        sections="\n".join(_section(r) for r in rows),
        prompt_version=schema.PROMPT_VERSION,
    )
    out = data_dir / "calibration.html"
    out.write_text(html, encoding="utf-8")
    return out
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_calibrate.py -q`
Expected: PASS (4 теста).

- [ ] **Step 5: Commit**

```bash
git add pipeline/calibrate.py tests/test_pipeline_calibrate.py
git commit -m "feat: calibration sampling and prefilled html editor"
```

---

### Task 10: Сверка golden (`pipeline/calibrate.py`, продолжение)

Точность текущей `attributes` против golden.json: enum-поля — exact match, `details` — Jaccard, присутствие bottom — отдельная метрика; bottom.*-поля сравниваются только на парах, где bottom есть у обоих.

**Files:**
- Modify: `pipeline/calibrate.py` (добавить `check_golden` и `_value`)
- Test: `tests/test_pipeline_calibrate.py` (добавить тесты)

- [ ] **Step 1: Дописать падающие тесты в `tests/test_pipeline_calibrate.py`**

```python
def write_golden(tmp_path, items):
    p = tmp_path / "golden.json"
    p.write_text(
        json.dumps({"prompt_version": 1, "items": items}), encoding="utf-8"
    )
    return p


def test_check_golden_perfect_match(conn, tmp_path, make_post, make_annotation):
    add_tagged(conn, make_post, make_annotation, 1, "jersey")
    golden = write_golden(tmp_path, {"1": make_annotation()})
    results = dict(
        (field, acc) for field, _n, acc in calibrate.check_golden(conn, golden)
    )
    assert results["top.garment_type"] == 1.0
    assert results["bottom_present"] == 1.0
    assert results["top.details"] == 1.0


def test_check_golden_counts_mismatch(conn, tmp_path, make_post, make_annotation):
    add_tagged(conn, make_post, make_annotation, 1, "jersey")
    gold = make_annotation()
    gold["top"]["garment_type"] = "hoodie"       # модель ошиблась
    gold["top"]["details"] = ["ribbed_cuffs"]    # jaccard 1/2
    golden = write_golden(tmp_path, {"1": gold})
    results = {f: (n, acc) for f, n, acc in calibrate.check_golden(conn, golden)}
    assert results["top.garment_type"] == (1, 0.0)
    assert results["top.collar"] == (1, 1.0)
    assert results["top.details"] == (1, 0.5)


def test_check_golden_null_bottom_pairs(conn, tmp_path, make_post, make_annotation):
    add_tagged(conn, make_post, make_annotation, 1, "jersey", bottom=None)
    golden = write_golden(tmp_path, {"1": make_annotation(bottom=None)})
    results = {f: (n, acc) for f, n, acc in calibrate.check_golden(conn, golden)}
    assert results["bottom_present"] == (1, 1.0)
    assert results["bottom.garment_type"][0] == 0  # нет пар для сравнения


def test_check_golden_skips_missing_annotations(
    conn, tmp_path, make_post, make_annotation
):
    golden = write_golden(tmp_path, {"99": make_annotation()})
    results = {f: (n, acc) for f, n, acc in calibrate.check_golden(conn, golden)}
    assert results["top.garment_type"][0] == 0
```

- [ ] **Step 2: Убедиться, что новые тесты падают**

Run: `pytest tests/test_pipeline_calibrate.py -q`
Expected: FAIL — `AttributeError: ... has no attribute 'check_golden'`.

- [ ] **Step 3: Дописать в `pipeline/calibrate.py`**

```python
def _value(payload: dict | None, path: str):
    node = payload
    for key in path.split("."):
        node = node.get(key) if isinstance(node, dict) else None
    return node


def check_golden(
    conn: sqlite3.Connection, golden_path: Path
) -> list[tuple[str, int, float]]:
    """Per-field accuracy of current attributes vs golden: (field, n, acc)."""
    golden = json.loads(golden_path.read_text(encoding="utf-8"))
    pairs = []
    for image_id, gold in golden["items"].items():
        row = conn.execute(
            "SELECT payload FROM attributes WHERE image_id = ?", (int(image_id),)
        ).fetchone()
        if row is not None:
            pairs.append((gold, json.loads(row["payload"])))

    results: list[tuple[str, int, float]] = []
    n = len(pairs)
    ok = sum((g["bottom"] is None) == (c["bottom"] is None) for g, c in pairs)
    results.append(("bottom_present", n, ok / n if n else 0.0))

    def scored_pairs(path: str):
        if path.startswith("bottom."):
            return [(g, c) for g, c in pairs if g["bottom"] and c["bottom"]]
        return pairs

    for path, _options in _enum_fields():
        scored = scored_pairs(path)
        ok = sum(_value(g, path) == _value(c, path) for g, c in scored)
        results.append((path, len(scored), ok / len(scored) if scored else 0.0))

    for path in ("top.details", "bottom.details"):
        scored = scored_pairs(path)
        jaccards = []
        for g, c in scored:
            gs, cs = set(_value(g, path) or []), set(_value(c, path) or [])
            union = gs | cs
            jaccards.append(1.0 if not union else len(gs & cs) / len(union))
        acc = sum(jaccards) / len(jaccards) if jaccards else 0.0
        results.append((path, len(jaccards), acc))
    return results
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_calibrate.py -q`
Expected: PASS (8 тестов).

- [ ] **Step 5: Commit**

```bash
git add pipeline/calibrate.py tests/test_pipeline_calibrate.py
git commit -m "feat: golden set accuracy check"
```

---

### Task 11: CLI `calibrate` и `check`

**Files:**
- Modify: `pipeline/__main__.py`
- Test: `tests/test_pipeline_cli.py` (добавить тесты)

- [ ] **Step 1: Дописать падающие тесты в `tests/test_pipeline_cli.py`**

```python
def test_calibrate_writes_html(tmp_path, capsys):
    cfg_path = write_config(tmp_path)
    rc = main(["calibrate", "--config", str(cfg_path)])
    assert rc == 0
    assert (tmp_path / "data" / "calibration.html").exists()


def test_check_prints_table(tmp_path, capsys):
    import json

    cfg_path = write_config(tmp_path)
    golden = tmp_path / "golden.json"
    golden.write_text(json.dumps({"prompt_version": 1, "items": {}}), "utf-8")
    rc = main(["check", "--golden", str(golden), "--config", str(cfg_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "bottom_present" in out
```

- [ ] **Step 2: Убедиться, что новые тесты падают**

Run: `pytest tests/test_pipeline_cli.py -q`
Expected: FAIL — argparse: `invalid choice: 'calibrate'`.

- [ ] **Step 3: Дописать `pipeline/__main__.py`**

Импорт: добавить `from . import calibrate` в строку импортов (`from . import db, tagger` → `from . import calibrate, db, tagger`).

Новые команды:

```python
def cmd_calibrate(cfg: PipelineConfig) -> int:
    conn = db.connect(cfg.db_path)
    out = calibrate.write_calibration_html(conn, cfg.data_dir)
    print(f"open {out} in a browser, fix fields, export golden.json")
    return 0


def cmd_check(cfg: PipelineConfig, golden: Path) -> int:
    conn = db.connect(cfg.db_path)
    print(f"{'field':<28}{'n':>5}{'acc':>8}")
    for field, n, acc in calibrate.check_golden(conn, golden):
        print(f"{field:<28}{n:>5}{acc:>8.2f}")
    return 0
```

В `main()` — регистрация подкоманд и диспетчеризация:

```python
    sub.add_parser("tag", parents=[common], help="tag pending images via the VLM")
    sub.add_parser(
        "calibrate", parents=[common], help="generate calibration.html"
    )
    check_parser = sub.add_parser(
        "check", parents=[common], help="accuracy vs golden set"
    )
    check_parser.add_argument(
        "--golden", type=Path, default=Path("calibration/golden.json")
    )
```

```python
    try:
        if args.command == "tag":
            return cmd_tag(cfg)
        if args.command == "calibrate":
            return cmd_calibrate(cfg)
        return cmd_check(cfg, args.golden)
    except VlmError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
```

- [ ] **Step 4: Прогнать тесты**

Run: `pytest tests/test_pipeline_cli.py -q`
Expected: PASS (4 теста). Затем `pytest -q` — весь набор зелёный.

- [ ] **Step 5: Commit**

```bash
git add pipeline/__main__.py tests/test_pipeline_cli.py
git commit -m "feat: calibrate and check CLI commands"
```

---

### Task 12: Гейт 0 — smoke-check vLLM на Blackwell (ручной, параллелится)

Код стадии 1 от него не зависит (тесты на фейках). Гейт нужен до первого реального `pipeline tag`.

**Files:**
- Create: `tests/test_vlm_live.py`

- [ ] **Step 1: Создать opt-in live-тест `tests/test_vlm_live.py`**

```python
"""Smoke test against a running VLM server: pytest -m vlm."""
from pathlib import Path

import pytest
from PIL import Image

from pipeline import schema
from pipeline.config import load_config
from pipeline.vlm import VlmClient, encode_image

pytestmark = pytest.mark.vlm


def test_server_returns_valid_annotation(tmp_path):
    cfg = load_config(Path("config.toml"))
    client = VlmClient(cfg.base_url, cfg.model)
    probe = tmp_path / "probe.png"
    Image.new("RGB", (512, 512), "red").save(probe)
    content = client.complete(
        schema.SYSTEM_PROMPT,
        schema.USER_PROMPT,
        encode_image(probe, cfg.max_image_side),
        schema.Annotation.model_json_schema(),
    )
    schema.Annotation.model_validate_json(content)  # валидный JSON по схеме
```

- [ ] **Step 2: Прогон дефолтного набора — live-тест не подхватился**

Run: `pytest -q`
Expected: PASS, `test_vlm_live.py` в списке deselected.

- [ ] **Step 3: Commit**

```bash
git add tests/test_vlm_live.py
git commit -m "test: opt-in vlm server smoke test"
```

- [ ] **Step 4 (ручной, в WSL): поднять vLLM и проверить image input**

```bash
# в WSL
python3 -m venv ~/vlm-env && source ~/vlm-env/bin/activate
pip install -U vllm
# модель из спеки: Qwen3.5-9B (int4/FP8-вариант под 16 GB)
vllm serve <hf-id модели> --max-model-len 8192 --gpu-memory-utilization 0.90
```

Проверка по чеклисту спеки:
- сервер стартует на Blackwell (sm_120); если нет — nightly vLLM по инструкции проекта;
- image input работает: заполнить `vlm.model` в config.toml именем served-модели и из Windows прогнать `pytest -m vlm -q` — тест зелёный;
- если vLLM не годится — fallback: `llama-server` (llama.cpp) с Gemma 4 / Qwen3.5-35B-A3B (MoE, CPU-offload экспертов) и `--mmproj`; он отдаёт тот же OpenAI-совместимый API — меняется только `vlm.base_url`/`vlm.model` в config.toml, код не трогаем.

Результат гейта: заполненный `vlm.model` в config.toml (коммитится) и зелёный `pytest -m vlm`.

---

## Финальная верификация

- [ ] `pytest -q` — весь набор зелёный (live/vlm deselected).
- [ ] `pip install -e ".[dev,pipeline]"` на чистом venv проходит.
- [ ] Реальный прогон (после гейта 0 и `python -m corpus fetch`):
  1. `python -m pipeline tag` — ночной батч; сводка: tagged/failed, ретраи, low-confidence, needs_review;
  2. `python -m pipeline calibrate` → открыть `data/calibration.html`, поправить, экспортировать в `calibration/golden.json`, закоммитить;
  3. `python -m pipeline check` — таблица точности по полям.
- [ ] Прерывание `pipeline tag` (Ctrl+C) и повторный запуск продолжают с места остановки — проверить на паре картинок.

## Вне скоупа этого плана

Стадии 2–3 спеки (эмбеддинги, sqlite-vec, UMAP/HDBSCAN, HTML-борды) — отдельный план после того, как стадия 1 отработает на реальном корпусе и golden-сет покажет приемлемую точность схемы.
