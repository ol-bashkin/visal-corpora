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
