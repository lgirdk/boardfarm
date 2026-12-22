"""Tests for config sources: folder expansion, classification and session edits."""

import json

from boardfarm_ui.sources import Sources, expand

INV = {"b1": {"devices": []}}
ENV = {"environment_def": {}}


def test_file_and_folder_entries(tmp_path):
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / "b.json").write_text(json.dumps(INV))
    (lab / "a.json").write_text(json.dumps(INV))
    single = tmp_path / "x.json"
    single.write_text(json.dumps(INV))
    ex = expand(Sources(inventories=[single, lab]))
    assert ex.inventories == [single, lab / "a.json", lab / "b.json"]


def test_folder_classification_skips_and_reasons(tmp_path):
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / "env.json").write_text(json.dumps(ENV))
    (lab / "inv.json").write_text(json.dumps(INV))
    (lab / "broken.json").write_text("{")
    (lab / "list.json").write_text("[]")
    (lab / "old.json.bkp").write_text(json.dumps(ENV))
    (lab / "sub").mkdir()
    ex = expand(Sources(envs=[lab]))
    assert ex.envs == [lab / "env.json"]
    assert set(ex.skipped) == {lab / "inv.json", lab / "broken.json", lab / "list.json"}
    assert ex.skipped[lab / "inv.json"] == "not an env file"


def test_missing_entry_is_reported(tmp_path):
    ex = expand(Sources(inventories=[tmp_path / "nope"], envs=[tmp_path / "gone.json"]))
    assert ex.missing == {tmp_path / "nope": "not found", tmp_path / "gone.json": "not found"}
    assert ex.inventories == [] and ex.envs == []


def test_explicit_entry_beats_exclude_and_dedups(tmp_path):
    lab = tmp_path / "lab"
    lab.mkdir()
    f = lab / "inv.json"
    f.write_text(json.dumps(INV))
    ex = expand(Sources(inventories=[lab, f], exclude={f}))
    assert ex.inventories == [f]
    assert expand(Sources(inventories=[lab], exclude={f})).inventories == []


def test_file_valid_as_both_kinds(tmp_path):
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / "both.json").write_text(json.dumps({**INV, **ENV}))
    ex = expand(Sources(inventories=[lab], envs=[lab]))
    assert ex.inventories == ex.envs == [lab / "both.json"]


def test_session_add_and_remove(tmp_path):
    lab = tmp_path / "lab"
    lab.mkdir()
    f = lab / "inv.json"
    f.write_text(json.dumps(INV))
    other = tmp_path / "o.json"
    other.write_text(json.dumps(INV))
    s = Sources(inventories=[lab])
    s.remove_file("inventory", f)
    assert f in s.exclude and expand(s).inventories == []
    s.add_file("inventory", f)
    assert f not in s.exclude and expand(s).inventories == [f]
    s.add_file("inventory", other)
    s.remove_file("inventory", other)
    assert other not in s.inventories and other not in s.exclude


def test_exclude_and_remove_work_for_symlinked_folder_files(tmp_path):
    ext = tmp_path / "ext"
    ext.mkdir()
    real = ext / "real.json"
    real.write_text(json.dumps(INV))
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / "link.json").symlink_to(real)
    (lab / "alias.json").symlink_to(real)
    assert expand(Sources(inventories=[lab])).inventories == [real]
    # exclude entries are resolved by the config loader, so one entry covers every alias
    excluded = Sources(inventories=[lab], exclude={(lab / "link.json").resolve()})
    assert expand(excluded).inventories == []
    s = Sources(inventories=[lab])
    s.remove_file("inventory", real)
    assert expand(s).inventories == []
