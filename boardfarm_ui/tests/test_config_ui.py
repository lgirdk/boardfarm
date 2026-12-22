"""Tests for loading, validating and saving YAML config files."""

import textwrap
from datetime import datetime
from pathlib import Path

import pytest

from boardfarm_ui.config_ui import ConfigError, empty_config, load_config, save_config
from boardfarm_ui.sources import Sources


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text))
    return path


def test_full_config(tmp_path):
    (tmp_path / "inv").mkdir()
    cfg = write(
        tmp_path / "lab.yaml",
        """
        inventory-config: inv
        env-config: [envs/a.json, /abs/envs]
        exclude: inv/old.json
        results-dir: out
        test-dir: ~/suite
        default-board: b1
        default-env: envs/a.json
        theme: evergreen
        plugin-args: {ldap_credentials: "u;p"}
        """,
    )
    c = load_config(cfg)
    assert c.sources.inventories == [tmp_path / "inv"]
    assert c.sources.envs == [tmp_path / "envs" / "a.json", Path("/abs/envs")]
    assert c.sources.exclude == {tmp_path / "inv" / "old.json"}
    assert c.results_dir == tmp_path / "out"
    assert c.test_dir == str(Path.home() / "suite")
    assert (c.default_board, c.default_env) == ("b1", str(tmp_path / "envs" / "a.json"))
    assert c.theme == "evergreen" and c.plugin_args == {"ldap_credentials": "u;p"}
    assert c.path == cfg.resolve() and c.warnings == []


def test_relative_paths_resolve_against_config_folder(tmp_path, monkeypatch):
    cfg = write(tmp_path / "lab" / "lab.yaml", "inventory-config: inv.json\n")
    monkeypatch.chdir(tmp_path)
    assert load_config(cfg).sources.inventories == [tmp_path / "lab" / "inv.json"]


def test_empty_yaml_is_empty_config(tmp_path):
    c = load_config(write(tmp_path / "e.yaml", ""))
    assert c.sources == Sources() and c.theme == "classic"


def test_unknown_key_warns(tmp_path):
    assert load_config(write(tmp_path / "c.yaml", "inventry-config: x\n")).warnings == [
        "unknown key 'inventry-config' ignored"
    ]


@pytest.mark.parametrize(
    ("text", "fragment"),
    [
        ("- a\n- b\n", "mapping"),
        ("theme: neon\n", "theme"),
        ("inventory-config: 3\n", "inventory-config"),
        ("plugin-args: [a]\n", "plugin-args"),
        ("results-dir: [a]\n", "results-dir"),
        ("a: [\n", "YAML"),
    ],
)
def test_invalid_config_raises(tmp_path, text, fragment):
    with pytest.raises(ConfigError, match=fragment):
        load_config(write(tmp_path / "c.yaml", text))


def test_missing_config_file_raises(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml")


def test_save_then_load_round_trip(tmp_path):
    lab = tmp_path / "lab"
    (lab / "inv").mkdir(parents=True)
    s = Sources(
        inventories=[lab / "inv"],
        envs=[Path("/abs/env.json")],
        exclude={lab / "inv" / "x.json"},
    )
    target = lab / "saved.yaml"
    save_config(
        target,
        sources=s,
        theme="blueprint",
        results_dir=str(lab / "res"),
        test_dir="",
        default_board="b1",
        default_env="/abs/env.json",
        plugin_args={"k": "v=1"},
        now=datetime(2026, 12, 22, 9, 30),
    )
    text = target.read_text()
    assert text.startswith("# written by boardfarm-ui on 2026-12-22 09:30")
    assert "inventory-config:\n- inv\n" in text
    assert "/abs/env.json" in text and "test-dir" not in text
    c = load_config(target)
    assert c.sources == s and c.theme == "blueprint" and c.results_dir == lab / "res"
    assert c.plugin_args == {"k": "v=1"} and c.default_board == "b1"


def test_empty_config_defaults(tmp_path):
    c = empty_config(tmp_path)
    assert c.path is None and c.results_dir == tmp_path / "results" and c.sources == Sources()


def test_plugin_args_must_be_strings(tmp_path):
    with pytest.raises(ConfigError, match="plugin-args: value of 'pin' must be a string"):
        load_config(write(tmp_path / "c.yaml", "plugin-args: {pin: 0123}\n"))


def test_save_resolves_relative_dirs_against_cwd(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    monkeypatch.chdir(root)
    target = tmp_path / "cfg" / "lab.yaml"
    target.parent.mkdir()
    save_config(
        target, sources=Sources(), theme="classic", results_dir="myres",
        test_dir="tests/suite", default_board="", default_env="", plugin_args={},
    )
    c = load_config(target)
    assert c.results_dir == root / "myres" and c.test_dir == str(root / "tests" / "suite")


def test_non_utf8_config_raises_config_error(tmp_path):
    bad = tmp_path / "c.yaml"
    bad.write_bytes(b"theme: \xff\xfe\n")
    with pytest.raises(ConfigError):
        load_config(bad)


@pytest.mark.parametrize("text", ["inventory-config: ''\n", "default-env: ''\n", "exclude: ['']\n"])
def test_empty_path_is_rejected(tmp_path, text):
    with pytest.raises(ConfigError, match="empty"):
        load_config(write(tmp_path / "c.yaml", text))
