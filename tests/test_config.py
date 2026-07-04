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


def test_authenticated_allows_more_tags(tmp_path):
    text = (
        '[danbooru]\nusername = "u"\napi_key = "k"\n\n'
        '[corpus]\nquery_tags = ["a"]\nextra_tags = ["b", "c"]\n'
    )
    cfg = load_config(write(tmp_path, text))
    assert cfg.extra_tags == ("b", "c")


def test_string_query_tags_rejected(tmp_path):
    with pytest.raises(ConfigError, match="query_tags"):
        load_config(write(tmp_path, '[corpus]\nquery_tags = "sportswear"\n'))


def test_empty_tag_entry_rejected(tmp_path):
    with pytest.raises(ConfigError, match="query_tags"):
        load_config(write(tmp_path, '[corpus]\nquery_tags = ["", "a"]\n'))


def test_bool_posts_per_tag_rejected(tmp_path):
    with pytest.raises(ConfigError, match="posts_per_tag"):
        load_config(
            write(tmp_path, '[corpus]\nquery_tags = ["a"]\nposts_per_tag = true\n')
        )
