"""Command-line parsing."""

import pytest

from boardfarm_ui import cli
from boardfarm_ui.cli import create, parse_args
from boardfarm_ui.sources import Sources


def test_parse_defaults():
    a = parse_args([])
    assert (a.host, a.port, a.native, a.no_browser) == ("127.0.0.1", 8080, False, False)


def test_parse_multiple_files():
    a = parse_args(["--inventory", "a.json", "--inventory", "b.json", "--env", "e.json"])
    assert a.inventory == ["a.json", "b.json"] and a.env == ["e.json"]


def test_native_without_pywebview_exits_with_hint(monkeypatch, capsys):
    monkeypatch.setattr(cli.importlib.util, "find_spec", lambda name: None)
    with pytest.raises(SystemExit) as exc:
        cli.main(["--native"])
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert 'pip install "boardfarm-ui[native]"' in err and "gir1.2-webkit2-4.1" in err


def test_parse_config_flag():
    assert parse_args(["--config", "a.yaml"]).config == "a.yaml"


def test_no_config_warns_and_starts_empty(capsys):
    state = create([])
    err = capsys.readouterr().err
    assert "warning: no --config given; starting with an empty configuration" in err
    assert state.config_path is None and state.store.inventories == [] and state.sources == Sources()


def test_invalid_config_exits_2(tmp_path, capsys):
    bad = tmp_path / "c.yaml"
    bad.write_text("theme: neon\n")
    with pytest.raises(SystemExit) as exc:
        create(["--config", str(bad)])
    assert exc.value.code == 2 and capsys.readouterr().err.startswith(f"error: {bad}")


def test_config_loads_files_and_cli_adds_and_overrides(tmp_path, example_inv, example_env, capsys):
    cfg = tmp_path / "lab.yaml"
    cfg.write_text(f"inventory-config: {example_inv}\nresults-dir: r\ndefault-board: nope\n")
    state = create(
        ["--config", str(cfg), "--env", str(example_env), "--results-dir", str(tmp_path / "x")]
    )
    assert state.config_path == cfg.resolve()
    assert state.store.inventories == [example_inv.resolve()]
    assert state.store.envs == [example_env.resolve()]
    assert state.results_dir == tmp_path / "x"
    assert "warning: default-board 'nope' is not in the loaded inventories" in capsys.readouterr().err
