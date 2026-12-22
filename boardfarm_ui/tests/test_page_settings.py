"""Settings page: "Save as config file…"."""

from nicegui import ui

from boardfarm_ui.config_ui import load_config
from boardfarm_ui.state import get_state


async def open_dialog(user, folder, name=None):
    await user.open("/settings")
    user.find("Save as config file…").click()
    await user.should_see("File name")
    user.find("Folder").clear()
    user.find("Folder").type(str(folder))
    if name is not None:
        user.find("File name").clear()
        user.find("File name").type(name)


async def test_save_as_writes_loadable_config(user, tmp_path, example_inv):
    st = get_state()
    st.sources.add_file("inventory", example_inv)
    st.reload_sources()
    st.settings.theme = "blueprint"
    await open_dialog(user, tmp_path, "lab")
    user.find(marker="save-config-save").click()
    await user.should_see(f"Saved — launch with boardfarm-ui --config {tmp_path / 'lab.yaml'}")
    c = load_config(tmp_path / "lab.yaml")
    assert c.sources.inventories == [example_inv.resolve()] and c.theme == "blueprint"
    assert get_state().config_path is None


async def test_save_as_asks_before_overwrite(user, tmp_path):
    (tmp_path / "lab.yaml").write_text("theme: classic\n")
    await open_dialog(user, tmp_path, "lab.yaml")
    user.find(marker="save-config-save").click()
    await user.should_see("Overwrite lab.yaml?")
    user.find(kind=ui.button, content="Cancel").click()
    assert (tmp_path / "lab.yaml").read_text() == "theme: classic\n"


async def test_save_as_overwrite_confirmed(user, tmp_path):
    (tmp_path / "lab.yaml").write_text("theme: classic\n")
    get_state().settings.theme = "evergreen"
    await open_dialog(user, tmp_path, "lab.yaml")
    user.find(marker="save-config-save").click()
    await user.should_see("Overwrite lab.yaml?")
    user.find(kind=ui.button, content="Overwrite").click()
    await user.should_see("Saved — launch with")
    assert load_config(tmp_path / "lab.yaml").theme == "evergreen"


async def test_save_as_failure_notifies(user, tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr("boardfarm_ui.widgets.save_config_dialog.save_config", boom)
    await open_dialog(user, tmp_path)
    user.find(marker="save-config-save").click()
    await user.should_see("Could not save")
