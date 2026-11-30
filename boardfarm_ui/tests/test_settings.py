from boardfarm_ui.settings import Settings, load_settings, save_settings, settings_path


def test_defaults_when_missing(tmp_path):
    s = load_settings(tmp_path / "nope.json")
    assert s == Settings(inventories=[], envs=[])
    assert s.theme == "classic" and s.results_dir == "./results"


def test_round_trip(tmp_path):
    p = tmp_path / "s.json"
    save_settings(Settings(inventories=["/a.json"], envs=["/e.json"], theme="evergreen", last_board="b1"), p)
    assert load_settings(p).inventories == ["/a.json"]
    assert load_settings(p).theme == "evergreen"


def test_corrupt_file_gives_defaults_and_backup(tmp_path):
    p = tmp_path / "s.json"
    p.write_text("{not json")
    assert load_settings(p) == Settings(inventories=[], envs=[])
    assert (tmp_path / "s.json.bak").read_text() == "{not json"


def test_unknown_keys_ignored_and_bad_theme_reset(tmp_path):
    p = tmp_path / "s.json"
    p.write_text('{"theme": "neon", "foo": 1, "envs": ["/e"]}')
    s = load_settings(p)
    assert s.theme == "classic" and s.envs == ["/e"]


def test_config_dir_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARDFARM_UI_CONFIG_DIR", str(tmp_path / "x"))
    assert settings_path() == tmp_path / "x" / "settings.json"
