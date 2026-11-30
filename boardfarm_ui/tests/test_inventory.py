import json

import pytest

from boardfarm_ui.inventory import ConfigFileError, InventoryStore


def test_add_inventory_lists_boards(example_inv):
    st = InventoryStore(); st.add_inventory(example_inv)
    [b] = st.boards()
    assert b.name == "prplos-docker-1" and not b.conflict
    assert ("board", "bf_cpe") in b.devices
    assert st.selectable_boards() == ["prplos-docker-1"]


def test_same_file_twice_is_not_a_conflict(example_inv):
    st = InventoryStore(); st.add_inventory(example_inv); st.add_inventory(example_inv)
    assert len(st.inventories) == 1 and not st.boards()[0].conflict


def test_duplicate_board_across_files_conflicts(example_inv, tmp_path):
    copy = tmp_path / "other.json"; copy.write_text(example_inv.read_text())
    st = InventoryStore(); st.add_inventory(example_inv); st.add_inventory(copy)
    assert [b.conflict for b in st.boards()] == [True, True]
    assert st.selectable_boards() == []
    with pytest.raises(ValueError): st.inventory_payload("prplos-docker-1")


def test_location_devices_resolved_without_mutation(tmp_path):
    inv = {"b1": {"location": "lab1", "devices": [{"name": "board", "type": "bf_cpe"}]},
           "locations": {"lab1": {"devices": [{"name": "wan", "type": "bf_wan"}]}}}
    p = tmp_path / "i.json"; p.write_text(json.dumps(inv))
    st = InventoryStore(); st.add_inventory(p)
    assert [d["name"] for d in st.board_devices("b1")] == ["board", "wan"]
    assert [d["name"] for d in st.board_devices("b1")] == ["board", "wan"]   # second call identical
    assert st.inventory_payload("b1")["b1"]["location"] == "lab1"


def test_invalid_json_raises(tmp_path):
    p = tmp_path / "bad.json"; p.write_text("{")
    with pytest.raises(ConfigFileError): InventoryStore().add_inventory(p)


def test_env_requires_environment_def(tmp_path, example_env):
    st = InventoryStore(); st.add_env(example_env)
    assert "environment_def" in st.env_data(example_env)
    p = tmp_path / "e.json"; p.write_text("{}")
    with pytest.raises(ConfigFileError): st.add_env(p)


def test_reload_reports_deleted_file(example_inv):
    st = InventoryStore(); st.add_inventory(example_inv)
    example_inv.unlink()
    errors = st.reload()
    assert example_inv.resolve() in errors and st.boards() == []
    assert st.inventories == [example_inv.resolve()]


def test_location_conflict_marks_boards(tmp_path):
    def mk(name, loc_dev):
        p = tmp_path / f"{name}.json"
        p.write_text(json.dumps({
            name: {"location": "lab", "devices": [{"name": "board", "type": "t"}]},
            "locations": {"lab": {"devices": [{"name": loc_dev, "type": "t"}]}}}))
        return p
    st = InventoryStore(); st.add_inventory(mk("a", "x")); st.add_inventory(mk("b", "y"))
    assert [b.conflict for b in st.boards()] == [True, True]
    with pytest.raises(KeyError): st.board_devices("nope")


def test_restore_keeps_unloadable_file_listed_with_error(example_inv, tmp_path):
    missing = tmp_path / "gone.json"
    st = InventoryStore(); st.restore([example_inv, missing, example_inv], [missing])
    assert st.inventories == [example_inv.resolve(), missing.resolve()]
    assert st.envs == [missing.resolve()]
    assert set(st.errors) == {missing.resolve()}
    assert [b.name for b in st.boards()] == ["prplos-docker-1"]
