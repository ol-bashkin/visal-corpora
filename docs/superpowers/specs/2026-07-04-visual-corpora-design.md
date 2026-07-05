# Visual Corpora — сборщик визуального корпуса с Danbooru

**Дата:** 2026-07-04
**Статус:** согласовано (схема БД и дизайн одобрены пользователем)
**Исходная постановка:** `visual-corpora/docs/visual-corpora_rag.md`

## 1. Цель

CLI-инструмент на Python 3.11+, который выкачивает официальные арты спортивной
одежды с Danbooru по списку тегов и складывает изображения + метаданные в
локальную базу (SQLite + файлы). Корпус пойдёт на VLM-разметку и кластеризацию
для дизайн-исследования бренда одежды.

## 2. Проверенные ограничения Danbooru API

Проверено 2026-07-04 по `danbooru.donmai.us/wiki_pages/help:api` и
`help:cheatsheet`:

- **Лимит тегов на запрос:** аноним / Member — 2 тега, Gold — 6, Platinum — без
  лимита.
- **Бесплатные метатеги** (не считаются в лимит): `rating`, `status`, `id`,
  `limit`, `score`, `filetype`, `width`, `height`, `age`, `date`, `md5` и др.
  Значит запрос `{tag} official_art rating:g,s filetype:jpg,png,webp` — это
  ровно 2 считаемых тега, работает анонимно.
- **API-ключ** для чтения не нужен; нужен только для действий от имени
  аккаунта. Опциональная авторизация поднимает лимиты (Gold: 6 тегов, 5000
  страниц).
- **Rate limit:** глобальный на чтение ~10 rps; для API-запросов от Member —
  1/s. Мы держим вежливый ≥1 с интервал между любыми запросами.
- **Пагинация:** аноним — до 1000 страниц; `limit` до 200 постов на страницу
  для `/posts.json`.
- **Рейтинги:** с 2022 года старый `safe` разбит на `g` (general) и `s`
  (sensitive). Значения `safe` больше не существует.

## 3. Согласованные решения

| Вопрос | Решение |
|---|---|
| Пост матчится на несколько query-тегов | Одна копия файла (под первым нашедшим тегом) + junction-таблица `post_queries` в БД |
| Фильтр рейтинга | `general` + `sensitive`, список настраивается в конфиге |
| Качество изображения | `original` с фолбэком на `large`; что скачано — фиксируется в `posts.variant` |
| Структура проекта | Небольшой пакет `corpus/` с модулями по одной ответственности |
| Зависимости | Только `requests`; конфиг — TOML через stdlib `tomllib`; CLI — `argparse` |

## 4. Структура проекта

```
visual-corpora/
├─ pyproject.toml        # deps: requests; dev: pytest
├─ config.toml           # теги, лимиты, пути, rating
├─ corpus/
│  ├─ __init__.py
│  ├─ __main__.py        # argparse CLI: python -m corpus {fetch,stats}
│  ├─ config.py          # загрузка/валидация TOML → dataclass
│  ├─ danbooru.py        # API-клиент: сборка запроса, пагинация,
│  │                     #   ретраи с бэкоффом, rate limit, User-Agent
│  ├─ db.py              # схема, идемпотентные апсерты, выборки
│  └─ downloader.py      # скачивание файлов, фолбэк, атомарная запись
├─ tests/
│  ├─ test_danbooru.py   # JSON-фикстуры, подставной транспорт
│  ├─ test_db.py         # tmp SQLite
│  ├─ test_downloader.py
│  └─ fixtures/
└─ data/                 # в .gitignore
   ├─ images/{query_tag}/{id}.{ext}
   └─ corpus.db
```

Каждый модуль тестируется изолированно; фаза 2 (эмбеддинги) добавляется новым
модулем без изменения существующих.

## 5. Схема БД (SQLite)

```sql
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE posts (
    id              INTEGER PRIMARY KEY,   -- danbooru post id (естественный PK)
    md5             TEXT,                  -- NULL у части ограниченных постов
    rating          TEXT NOT NULL,         -- 'g' | 's'
    source          TEXT,
    image_width     INTEGER,
    image_height    INTEGER,
    file_ext        TEXT,
    file_size       INTEGER,
    file_url        TEXT,                  -- URL, который реально качали
    variant         TEXT,                  -- 'original' | 'large' (что скачалось)
    local_path      TEXT,                  -- относительный путь от data_dir; NULL до скачивания
    download_status TEXT NOT NULL DEFAULT 'pending',
                     -- 'pending' | 'downloaded' | 'skipped_no_url' | 'failed'
    posted_at       TEXT,                  -- дата создания поста на Danbooru
    fetched_at      TEXT NOT NULL,         -- когда апсертнули метаданные (UTC ISO-8601)
    downloaded_at   TEXT,
    raw_json        TEXT                   -- полный ответ API по посту
);

CREATE TABLE post_tags (                   -- теги нормализованно, по категориям
    post_id  INTEGER NOT NULL REFERENCES posts(id),
    name     TEXT NOT NULL,
    category TEXT NOT NULL,                -- 'general'|'character'|'copyright'|'artist'|'meta'
    PRIMARY KEY (post_id, name)
);
CREATE INDEX idx_post_tags_name ON post_tags(name, category);

CREATE TABLE post_queries (                -- какими query-тегами пост найден
    post_id   INTEGER NOT NULL REFERENCES posts(id),
    query_tag TEXT NOT NULL,               -- 'track_jacket', 'gym_uniform', ...
    PRIMARY KEY (post_id, query_tag)
);

CREATE TABLE schema_version (version INTEGER NOT NULL);  -- = 1
```

Обоснования:

- **Дедупликация** — `posts.id` как естественный PK: пост, найденный вторым
  тегом, не создаёт ни второй строки, ни второго файла — только запись в
  `post_queries`.
- **Теги нормализованы** в `post_tags` (а не строкой через пробел): для
  исследования нужны co-occurrence-анализ и фильтрация по художнику/франшизе
  простыми JOIN, без LIKE по строкам.
- **`raw_json`** — страховка: поля, которые сейчас не извлекаем (score,
  fav_count, parent_id), уже в базе (~2–4 КБ на пост, на ~1400 постов
  незначительно).
- **Идемпотентность:** `INSERT ... ON CONFLICT(id) DO UPDATE` для метаданных —
  без затирания `local_path` / `download_status` / `downloaded_at` /
  `variant` у уже скачанных; `INSERT OR IGNORE` для junction-таблиц.
  Перезапуск докачивает только `pending` и `failed`.
- **Задел под фазу 2:** стабильный integer PK — единственное, что нужно
  sqlite-vec. Эмбеддинги пристыкуются виртуальной таблицей
  (`CREATE VIRTUAL TABLE post_embeddings USING vec0(embedding float[N],
  +post_id INTEGER, +model TEXT)`) или обычной таблицей
  `(post_id, model, vector BLOB)` с PK `(post_id, model)` — выбор в фазе 2.
  Миграций в `posts` не потребуется; `schema_version` уже заведена.

## 6. Поток данных

Прогон = фаза метаданных по всем query-тегам, затем одна общая фаза
скачивания. Обе идемпотентные:

1. **Метаданные.**
   `GET /posts.json?tags={tag} official_art rating:g,s filetype:jpg,png,webp
   &limit=200&page=N` — пагинация до достижения `posts_per_tag` или пустой
   страницы. `rating:` и `filetype:` — бесплатные метатеги, считаемых тегов
   ровно 2 — проходит анонимно. `filetype` отсекает видео/ugoira на сервере.
   Каждый пост → апсерт `posts` + `post_tags` + `post_queries`; коммит на
   страницу.
   Значения `rating:g,s` формируются из конфига (`ratings`), маппинг:
   `general → g`, `sensitive → s`.
2. **Скачивание.** Выборка `download_status IN ('pending','failed')` →
   URL: `file_url` (original), иначе `large_file_url` (variant='large'),
   иначе `download_status='skipped_no_url'` (баны/ограниченные посты).
   Скачивание во временный файл `{id}.{ext}.part` + атомарный rename в
   `data/images/{query_tag}/{id}.{ext}` — Ctrl-C не оставляет битых файлов.
   Папка = первый query-тег, нашедший пост: запись `post_queries` с
   минимальным `rowid` (порядок вставки).
   После успеха: `local_path`, `variant`, `downloaded_at`,
   `download_status='downloaded'`.

## 7. API-клиент (`danbooru.py`)

- Один `requests.Session` на прогон.
- **Троттлинг:** монотонный таймер, ≥1.0 с между любыми HTTP-запросами
  (API и CDN — один общий лимитер).
- **Ретраи:** на 429 / 5xx / сетевые ошибки — экспоненциальный бэкофф
  1 → 2 → 4 → 8 с + джиттер, максимум 4 попытки; для 429 уважаем
  заголовок `Retry-After`, если он больше расчётного бэкоффа.
- **User-Agent:** честный, с контактом:
  `visual-corpora/0.1 (design research; ol.bashkin@gmail.com)` — настраивается
  в конфиге.
- **Авторизация:** опциональные `username` + `api_key` в конфиге → HTTP Basic
  auth. Не обязательна; с Gold-ключом поднимаются лимиты.

## 8. Обработка ошибок

- Ошибка одного поста (404 на CDN, битый файл) не роняет прогон: лог +
  `download_status='failed'`, продолжаем.
- Исчерпанные ретраи API-запроса — прерывание прогона с внятным сообщением
  (сеть недоступна — продолжать бессмысленно). Уже записанное в БД остаётся.
- В конце прогона — сводка: найдено / скачано / пропущено / упало по каждому
  query-тегу.
- Повторный запуск подхватывает `pending` и `failed`.

## 9. Конфиг (`config.toml`)

```toml
[danbooru]
user_agent = "visual-corpora/0.1 (design research; ol.bashkin@gmail.com)"
ratings = ["general", "sensitive"]
# username = ""    # опционально
# api_key = ""     # опционально

[corpus]
query_tags = ["track_jacket", "track_suit", "gym_uniform", "sportswear",
              "jersey", "basketball_uniform", "volleyball_uniform"]
extra_tags = ["official_art"]   # AND к каждому query-тегу
posts_per_tag = 200

[paths]
data_dir = "data"               # внутри: images/ и corpus.db
```

Валидация при загрузке: непустой `query_tags`, `posts_per_tag > 0`,
`ratings ⊆ {general, sensitive}`; понятные сообщения об ошибках.
Число считаемых тегов в запросе (`1 + len(extra_tags)`) проверяется против
лимита уровня доступа (2 без ключа) с внятной ошибкой до похода в сеть.

## 10. CLI

- `python -m corpus fetch [--config config.toml]` — основной прогон
  (метаданные + скачивание).
- `python -m corpus stats [--config config.toml]` — сводка: постов всего /
  скачано / pending / failed, разбивка по query-тегам.

## 11. Тестирование

- **pytest**, разработка через TDD (superpowers).
- `danbooru.py` — JSON-фикстуры + подставной транспорт (инъекция; без сети):
  сборка строки запроса, пагинация, остановка на пустой странице, бэкофф и
  `Retry-After`.
- `db.py` — tmp-SQLite: создание схемы, идемпотентность апсертов (повторный
  апсерт не затирает статусы скачивания), junction-таблицы.
- `downloader.py` — фолбэк original → large, `skipped_no_url`, атомарность
  (нет `.part` после успеха), простановка статусов.
- Живой смоук-тест против реального API — `@pytest.mark.live`, из дефолтного
  прогона исключён.

## 12. Вне скоупа (фаза 2 — отдельная спека)

- CLIP/SigLIP-эмбеддинги, sqlite-vec, кластеризация.
- VLM-разметка.
- Другие бору-источники (Gelbooru, Safebooru).
