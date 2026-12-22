"""Inventory & Environments page."""

import shutil

from nicegui import ui

from boardfarm_ui.state import get_state


async def test_add_inventory_by_path_shows_board(user, example_inv):
    await user.open("/inventory")
    user.find("Path to inventory.json").type(str(example_inv))
    user.find("Add inventory").click()
    await user.should_see("prplos-docker-1")
    assert example_inv.resolve() in get_state().sources.inventories


async def test_conflict_is_shown(user, example_inv, tmp_path):
    other = tmp_path / "copy.json"
    other.write_text(example_inv.read_text())
    get_state().store.add_inventory(example_inv)
    get_state().store.add_inventory(other)
    await user.open("/inventory")
    await user.should_see("conflict")


async def test_bad_file_notifies(user, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    await user.open("/inventory")
    user.find("Path to inventory.json").type(str(bad))
    user.find("Add inventory").click()
    await user.should_see("bad.json")


async def test_env_json_viewer(user, example_env):
    get_state().store.add_env(example_env)
    await user.open("/inventory")
    user.find(example_env.name).click()
    await user.should_see("environment_def")


async def test_bad_file_not_remembered(user, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{")
    await user.open("/inventory")
    user.find("Path to inventory.json").type(str(bad))
    user.find("Add inventory").click()
    await user.should_see("bad.json")
    assert get_state().sources.inventories == []
    assert get_state().store.inventories == []


async def test_remove_inventory(user, example_inv):
    get_state().sources.add_file("inventory", example_inv)
    get_state().reload_sources()
    await user.open("/inventory")
    await user.should_see("Boards: prplos-docker-1")
    user.find(kind=ui.button, content="close").click()
    await user.should_not_see("Boards: prplos-docker-1")
    assert get_state().sources.inventories == []


async def test_remove_env_clears_viewer(user, example_env):
    get_state().sources.add_file("env", example_env)
    get_state().reload_sources()
    await user.open("/inventory")
    user.find(example_env.name).click()
    await user.should_see("environment_def")
    user.find(kind=ui.button, content="close").click()
    await user.should_not_see("environment_def")
    assert get_state().sources.envs == []


async def test_reload_after_delete_shows_error(user, example_inv):
    get_state().sources.add_file("inventory", example_inv)
    get_state().reload_sources()
    await user.open("/inventory")
    await user.should_see("Boards: prplos-docker-1")
    example_inv.unlink()
    user.find("Reload from disk").click()
    await user.should_not_see("Boards: prplos-docker-1")
    assert get_state().missing == {example_inv.resolve(): "not found"}
    await user.should_see(f"{example_inv.resolve()} — not found")


async def test_browse_picks_file(user, tmp_path, monkeypatch):
    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "inv.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    await user.open("/inventory")
    user.find("Browse…").click()
    await user.should_see("sub/")
    user.find("sub/").trigger("dblclick")
    await user.should_see("inv.json")
    user.find("inv.json").trigger("dblclick")
    await user.should_see(str(sub / "inv.json"))


async def test_removing_folder_file_excludes_it(user, tmp_path, example_inv):
    lab = tmp_path / "lab"
    lab.mkdir()
    f = lab / "inv.json"
    shutil.copy(example_inv, f)
    st = get_state()
    st.sources.inventories.append(lab)
    st.reload_sources()
    await user.open("/inventory")
    await user.should_see("prplos-docker-1")
    user.find(kind=ui.button, content="close").click()
    await user.should_not_see("prplos-docker-1")
    assert f in st.sources.exclude


async def test_skipped_and_missing_listed(user, tmp_path):
    lab = tmp_path / "lab"
    lab.mkdir()
    (lab / "junk.json").write_text("{}")
    st = get_state()
    st.sources.envs += [lab, tmp_path / "gone"]
    st.reload_sources()
    await user.open("/inventory")
    await user.should_see("junk.json — skipped (not an env file)")
    await user.should_see("gone — not found")


async def test_add_does_not_touch_disk_settings(user, example_inv, tmp_path):
    await user.open("/inventory")
    user.find("Path to inventory.json").type(str(example_inv))
    user.find("Add inventory").click()
    await user.should_see("prplos-docker-1")
    assert example_inv.resolve() in get_state().sources.inventories
    assert not (tmp_path / "home" / ".config" / "boardfarm_ui").exists()


async def test_boards_table_is_collapsible_and_remembered(user, example_inv, example_env):
    st = get_state()
    st.sources.add_file("inventory", example_inv)
    st.reload_sources()
    await user.open("/inventory")
    (boards,) = [e for e in user.find(ui.expansion).elements if e.props.get("label") == "Boards"]
    assert boards.value is True
    assert any(isinstance(c, ui.table) for c in boards.descendants())
    boards.set_value(False)
    assert "boards" in st.settings.collapsed
    user.find("Path to env.json").type(str(example_env))
    user.find("Add environment").click()  # rebuilds the page content
    await user.should_see(example_env.name)
    (boards,) = [e for e in user.find(ui.expansion).elements if e.props.get("label") == "Boards"]
    assert boards.value is False
