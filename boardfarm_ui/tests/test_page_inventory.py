"""Inventory & Environments page."""

from nicegui import ui

from boardfarm_ui.settings import load_settings, settings_path
from boardfarm_ui.state import get_state


async def test_add_inventory_by_path_shows_board(user, example_inv):
    await user.open("/inventory")
    user.find("Path to inventory.json").type(str(example_inv))
    user.find("Add inventory").click()
    await user.should_see("prplos-docker-1")
    assert str(example_inv.resolve()) in load_settings(settings_path()).inventories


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
    assert load_settings(settings_path()).inventories == []
    assert get_state().store.inventories == []


async def test_remove_inventory(user, example_inv):
    get_state().store.add_inventory(example_inv)
    get_state().settings.inventories.append(str(example_inv.resolve()))
    get_state().save()
    await user.open("/inventory")
    await user.should_see("Boards: prplos-docker-1")
    user.find(kind=ui.button, content="close").click()
    await user.should_not_see("Boards: prplos-docker-1")
    assert load_settings(settings_path()).inventories == []


async def test_remove_env_clears_viewer(user, example_env):
    get_state().store.add_env(example_env)
    get_state().settings.envs.append(str(example_env.resolve()))
    get_state().save()
    await user.open("/inventory")
    user.find(example_env.name).click()
    await user.should_see("environment_def")
    user.find(kind=ui.button, content="close").click()
    await user.should_not_see("environment_def")
    assert load_settings(settings_path()).envs == []


async def test_reload_after_delete_shows_error(user, example_inv):
    get_state().store.add_inventory(example_inv)
    await user.open("/inventory")
    await user.should_see("Boards: prplos-docker-1")
    example_inv.unlink()
    user.find("Reload from disk").click()
    await user.should_see("No such file")
    await user.should_not_see("Boards: prplos-docker-1")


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


async def test_remove_clears_unresolved_settings_entry(user, example_inv):
    get_state().store.add_inventory(example_inv)
    odd = example_inv.parent / "sub" / ".." / example_inv.name
    get_state().settings.inventories.append(str(odd))
    get_state().save()
    await user.open("/inventory")
    user.find(kind=ui.button, content="close").click()
    await user.should_not_see("Boards: prplos-docker-1")
    assert load_settings(settings_path()).inventories == []
