"""App shell, Home and Settings pages."""

from nicegui import ui

from boardfarm_ui.state import get_state


async def test_home_shows_tiles(user):
    await user.open("/")
    for text in ("Inventory & Environments", "Interact", "Run Tests",
                 "No deployment", "No runs yet"):
        await user.should_see(text)


async def test_settings_theme_changes_session(user):
    await user.open("/settings")
    user.find(ui.select).click()
    user.find("evergreen").click()
    assert get_state().settings.theme == "evergreen"


async def test_nav_reaches_every_page(user):
    for route, text in [("/inventory", "Add inventory"), ("/interact", "Deploy"),
                        ("/run", "Collect"), ("/results", "Runs"), ("/settings", "Theme")]:
        await user.open(route)
        await user.should_see(text)


async def test_settings_shows_no_config_and_no_forget_button(user):
    await user.open("/settings")
    await user.should_see("No config file — empty configuration")
    await user.should_not_see("Forget remembered files")


async def test_home_shows_config_name(user, tmp_path):
    get_state().config_path = tmp_path / "lab-ams.yaml"
    await user.open("/")
    await user.should_see("Config: lab-ams.yaml")
