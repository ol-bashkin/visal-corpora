"""Load and validate config.toml into an immutable Config."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

VALID_RATINGS = {"general": "g", "sensitive": "s"}
ANON_TAG_LIMIT = 2  # counted tags per query without an API key (Gold+ gets more)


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

    query_tags_raw = corpus.get("query_tags", [])
    if not isinstance(query_tags_raw, list) or not query_tags_raw:
        raise ConfigError("corpus.query_tags must be a non-empty list")
    query_tags = tuple(query_tags_raw)
    if any(not isinstance(t, str) or not t for t in query_tags):
        raise ConfigError("corpus.query_tags entries must be non-empty strings")

    posts_per_tag = corpus.get("posts_per_tag", 200)
    if (
        isinstance(posts_per_tag, bool)
        or not isinstance(posts_per_tag, int)
        or posts_per_tag <= 0
    ):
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
