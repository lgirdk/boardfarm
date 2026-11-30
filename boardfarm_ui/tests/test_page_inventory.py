"""Inventory & Environments page."""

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
