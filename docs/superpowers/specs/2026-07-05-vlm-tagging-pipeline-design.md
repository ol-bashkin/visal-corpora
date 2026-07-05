# Спека: пайплайн VLM-разметки, эмбеддингов и кластеризации

Дата: 2026-07-05. Основана на постановке `docs/visual-corpora_rag.md`,
уточнена в обсуждении. Заменяет черновую схему из постановки.

## Цель

Разметить локальный корпус (~1000–2000 картинок спортивной одежды из
аниме/манги, собранных пакетом `corpus` в SQLite + файлы) по атрибутам одежды
через локальную VLM, построить эмбеддинги, кластеризовать и выдать
HTML-борды кластеров с доминирующими атрибутами (lift). Цель анализа — найти
повторяющиеся дизайн-коды для бренда одежды.

## Ключевые решения

| Решение | Выбор |
|---|---|
| Единица разметки | Слоты `top` (обязателен) + `bottom` (nullable) + общий блок `outfit` |
| Окружение | Код пайплайна — Windows, в этом репо; VLM — `vllm serve` в WSL, OpenAI-совместимый API на localhost; fallback llama.cpp даёт тот же API (меняется только `base_url`) |
| Вход теггера | Только `solo`-картинки + дедуп по md5 (из дублей минимальный id) |
| Цвета | `base_color` + `accent_color` на уровне аутфита, фиксированная палитра |
| Калибровка | HTML-инструмент «правка вывода VLM»: 30 картинок, предзаполненные поля, Export → `golden.json` |
| Структура кода | Новый пакет `pipeline/` рядом с `corpus/`; `corpus` не трогаем; связь только через corpus.db |
| Скоуп спеки | Все три стадии в одной спеке; реализация — по стадиям |

## Схема атрибутов (главный артефакт)

Определяется один раз в `pipeline/schema.py` как pydantic-модели. Из них
генерируются и JSON Schema для guided decoding vLLM, и валидация ответов.
Любая правка enum'ов или промпта — инкремент `PROMPT_VERSION`.

```jsonc
{
  "top": {
    "garment_type": "track_jacket | jersey | hoodie | tee | tank_top | windbreaker |
                     top | hooded_vest | vest | crop_top | sailor_shirt | rugby_shirt |
                     polo_shirt | longsleeve | tunic | shirt | jacket | camisole |
                     sweatshirt | sweater | dress | other",
    "silhouette":    "oversized | boxy | regular | fitted",
    "collar":        "funnel | stand | hood | ribbed_crew | v_neck | lapel | none",
    "closure":       "full_zip | half_zip | buttons | chinese_button | pullover | unknown",
    "sleeve_type":   "raglan | set_in | yoke | none",
    "sleeve_length": "cap | short | elbow | three_quarter | wrist | none",
    "stripes":       "sleeve_stripe | chest_band | chevron | multiple | none",
    "details":       ["ribbed_cuffs", "ribbed_hem", "patch", "embroidery",
                      "drawstring", "contrast_zip", "piping", "mesh_panel"]
  },
  "bottom": {                               // null, если низ не виден/отсутствует
    "garment_type": "shorts | track_pants | leggings | skirt | bloomers |
                     jeans | trousers | other",
    "silhouette":   "loose | regular | fitted",
    "stripes":      "side_stripe | hem_band | none",
    "details":      ["piping", "drawstring", "ribbed_cuffs", "pleats"]
  },
  "outfit": {
    "color_scheme": "colorblock | mono | single_accent | multi",
    "base_color":   "black | white | gray | navy | blue | red | green | yellow |
                     orange | purple | pink | brown",
    "accent_color": "black | white | gray | navy | blue | red | green | yellow |
                     orange | purple | pink | brown | none",
    "typography":   "kanji | latin | numbers | mixed | none",
    "typography_placement": "chest | back | sleeve | multiple | none",
    "era_vibe":     "70s_80s | 90s | 2000s | modern | futuristic",
    "tradition":    "jp | kr | cn | none"
  },
  "confidence": "high | mid | low",
  "notes": "свободный текст ≤120 символов"
}
```

Все поля enum, кроме `notes`; `details` — подмножество перечисленного.
`full_suit` из черновика убран: комплект = top+bottom, видно при агрегации.
Лампасы (`side_stripe`) — атрибут низа; у верха свои `sleeve_stripe` /
`chest_band` / `chevron`. Конструкция рукава — отдельное поле `sleeve_type`,
поэтому `raglan` из `details` исключён.

## Схема БД (дополнение corpus.db)

```sql
-- Стадия 1: одна актуальная разметка на картинку, идемпотентный апсерт
CREATE TABLE attributes (
    image_id       INTEGER PRIMARY KEY REFERENCES posts(id),
    payload        TEXT NOT NULL,      -- полный JSON по схеме
    confidence     TEXT NOT NULL,      -- дубль из payload для быстрых выборок
    needs_review   INTEGER NOT NULL DEFAULT 0,
    review_reasons TEXT,               -- JSON-массив расхождений кросс-чека
    model          TEXT NOT NULL,      -- provenance
    prompt_version INTEGER NOT NULL,   -- provenance
    retries        INTEGER NOT NULL DEFAULT 0,
    tagged_at      TEXT NOT NULL
);

-- Стадия 2: sqlite-vec; по одной vec0-таблице на модель (размерности разные)
CREATE VIRTUAL TABLE embeddings_<model_key> USING vec0(
    image_id INTEGER PRIMARY KEY,
    embedding FLOAT[<dim>]
);

-- Стадия 3: результаты кластеризации в БД, отчёт только читает (append-only)
CREATE TABLE cluster_runs (
    id              INTEGER PRIMARY KEY,
    embedding_model TEXT NOT NULL,
    params          TEXT NOT NULL,     -- JSON параметров UMAP+HDBSCAN
    created_at      TEXT NOT NULL
);
CREATE TABLE cluster_members (
    run_id     INTEGER NOT NULL REFERENCES cluster_runs(id),
    image_id   INTEGER NOT NULL,
    cluster_id INTEGER NOT NULL,       -- -1 = шум
    PRIMARY KEY (run_id, image_id)
);
```

Атрибуты по колонкам не разворачиваем: на ~1500 строк `json_extract`
достаточно для lift-анализа. Никаких промежуточных JSON-файлов между
стадиями — только SQLite.

## Стадия 1 — VLM-теггер

**Выборка входа** (общая функция в `pipeline/db.py`, используется и
эмбеддингами): `download_status='downloaded'` + тег `solo` + дедуп по md5.
Теггер обрабатывает картинки без строки в `attributes` или с
`prompt_version` старше текущего; `--force` перетеггирует всё. Прерванный
прогон возобновляется автоматически.

**Клиент** (`pipeline/vlm.py`): `requests` POST на
`{base_url}/chat/completions`, без SDK. Картинка: Pillow, даунскейл длинной
стороны до `max_image_side` (1280), JPEG → base64 data URL.
`temperature=0`, `response_format: json_schema` (schema из pydantic).
Ответ валидируется той же pydantic-моделью.

**Промпт**: «опиши ТОЛЬКО одежду основного персонажа», один предмет на слот;
текст промпта — версионированная константа рядом с `PROMPT_VERSION`.

**Ретраи**: сетевые/HTTP — бэкофф (паттерн danbooru-клиента); невалидный
JSON / провал валидации — до `max_retries` (2) повторов, после чего картинка
не пишется в `attributes` и попадает в сводку как failed (подхватится
следующим запуском). Коммит после каждой картинки.

**Кросс-чек** (`pipeline/crosscheck.py`): декларативные правила
danbooru-тег → предикат по атрибутам, стартовый набор ~10 штук
(`hood` ↔ `top.collar=hood`, `shorts` ↔ `bottom.garment_type=shorts`,
`sailor_collar` ↔ `top.garment_type=sailor_shirt`,
`raglan_sleeves` ↔ `top.sleeve_type=raglan`, …). Расхождение →
`needs_review=1`, причины в `review_reasons`.

**Сводка прогона**: обработано/failed, доля ретраев, доля low/mid
confidence, доля needs_review — метрики здоровья пайплайна.

## Калибровка

- `pipeline calibrate` — детерминированная выборка 30 размеченных картинок
  (фиксированный seed, стратификация по query_tag) → одностраничный
  `calibration.html`: превью + все поля схемы дропдаунами/чекбоксами,
  предзаполненными ответами VLM. Правка ошибок → кнопка Export (чистый JS)
  скачивает `golden.json`.
- `calibration/golden.json` коммитится в репо (внутри — `prompt_version`).
- `pipeline check` — точность текущей `attributes` против golden по каждому
  полю: enum — exact match, `details` — Jaccard. Прогонять после каждой
  смены модели/промпта.

## Стадия 2 — эмбеддинги

Общий интерфейс `embed_images(paths) -> np.ndarray`; три адаптера:
SigLIP 2 (transformers, дефолт), Marqo-FashionSigLIP (open_clip),
Qwen3-VL-Embedding (transformers). Ленивая загрузка библиотек. PyTorch CUDA
нативно на Windows. Векторы L2-нормализуются → vec0-таблица модели.
Инкрементально (только отсутствующие), `--force` пересчитывает.
Сравнение моделей — на глаз по бордам кластеров.

## Стадия 3 — кластеризация и борды

- Векторы модели → память → UMAP (metric=cosine, фиксированный
  `random_state`) → HDBSCAN; параметры из `[clustering]`.
- Каждый `pipeline cluster` — новая строка `cluster_runs` + назначения в
  `cluster_members`; шум (-1) сохраняется и показывается.
- `pipeline report --run latest|<id>` → `data/report/run_<id>/`:
  `index.html` + `cluster_<k>.html`. Инлайновые CSS/JS, без CDN и серверов.
- Миниатюры `data/thumbs/<image_id>.jpg` (256px) генерируются один раз,
  страницы ссылаются относительными путями, `loading=lazy`, клик — оригинал.
- Lift считается при рендере: `lift = доля значения в кластере / доля по
  корпусу`; показываются топ-N значений с минимальной поддержкой
  (`min_support`, дефолт 0.25).
- Индекс: кластер — размер, полоска миниатюр, топ-3 атрибута по lift.
  Страница кластера: сетка превью + таблица атрибутов (lift, доля в
  кластере vs по корпусу) + параметры прогона.

## Структура пакета и CLI

```
pipeline/
  __main__.py     # CLI: tag | embed | cluster | report | calibrate | check
  config.py       # свои секции из того же config.toml
  schema.py       # pydantic-модели, enum'ы, PROMPT_VERSION, JSON Schema
  db.py           # новые таблицы, общая выборка (solo+дедуп), апсерты
  vlm.py          # OpenAI-совместимый клиент, подготовка картинок
  tagger.py       # оркестрация стадии 1, сводка метрик
  crosscheck.py   # правила тег↔атрибут (данные) + применение
  embedder.py     # адаптеры трёх моделей эмбеддингов
  clusterer.py    # UMAP + HDBSCAN, cluster_runs
  report.py       # HTML-борды
  calibrate.py    # calibration.html + сверка golden
calibration/      # golden.json (коммитится)
```

## Конфиг (дополнение config.toml)

```toml
[vlm]
base_url = "http://localhost:8000/v1"   # vllm serve в WSL
model = "<served model name>"           # после smoke-check (гейт 0)
max_image_side = 1280
max_retries = 2

[embeddings]
default = "siglip2"
[embeddings.models.siglip2]
hf_id = "google/siglip2-base-patch16-256"
dim = 768
batch_size = 32
# marqo_fashion, qwen3_vl_emb — аналогично

[clustering]
n_neighbors = 15
min_dist = 0.1
n_components = 10
min_cluster_size = 15
min_samples = 5

[report]
top_attributes = 8
min_support = 0.25
thumb_size = 256
```

## Зависимости

Опциональная группа `pipeline` в pyproject: `pydantic>=2`, `pillow`,
`numpy`, `sqlite-vec`, `umap-learn`, `hdbscan`, `transformers`,
`open_clip_torch`. **torch не пинится в pyproject** — ставится вручную с
CUDA-индексом под Blackwell, команда документируется в README.

## Тесты

Дефолтный прогон — без GPU и сервера (паттерн `live`-маркера стадии 1):

- schema: генерация JSON Schema, валидация хороших/плохих payload;
- db-контракты: идемпотентный апсерт, выборка solo+дедуп, перевыборка по
  устаревшему prompt_version;
- tagger с фейковым VLM: ретрай на невалидный JSON, failed не пишется,
  корректная сводка;
- crosscheck-правила; расчёт lift на синтетике; smoke-рендер отчёта из
  фикстурной БД.

Маркеры `vlm` (нужен работающий сервер) и `gpu` (эмбеддинги) — opt-in.

## Порядок реализации

0. **Гейт (параллельно с кодом)**: smoke-check в WSL — Qwen3.5-9B с image
   input на vLLM/Blackwell (возможно, nightly); при провале — fallback
   llama.cpp (Gemma 4 / Qwen3.5-35B-A3B c CPU-offload). Результат — имя
   модели и base_url в конфиге; код теггера от этого не зависит
   (разрабатывается на фейковом VLM).
1. `schema.py` + `db.py` + `config.py` — контракты.
2. `vlm.py` + `tagger.py` + `crosscheck.py` — стадия 1 целиком.
3. `calibrate` + `check` — после первого прогона теггера размечается golden.
4. `embedder.py`.
5. `clusterer.py`.
6. `report.py`.

## Валидация результата

- Точность по полям на golden-сете после каждой смены модели/промпта
  (`pipeline check`).
- Метрики здоровья в сводке каждого прогона (ретраи, low-confidence,
  needs_review).
- Финальная проверка цели: борды кластеров дают осмысленные, визуально
  связные группы с интерпретируемыми доминирующими атрибутами — оценка
  на глаз, это исследовательский инструмент.
