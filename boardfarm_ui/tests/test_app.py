"""App shell, Home and Settings pages."""

from nicegui import ui

from boardfarm_ui.settings import load_settings, settings_path


async def test_home_shows_tiles(user):
    await user.open("/")
    for text in ("Inventory & Environments", "Interact", "Run Tests",
                 "No deployment", "No runs yet"):
        await user.should_see(text)


async def test_settings_theme_persists(user):
    await user.open("/settings")
    user.find(ui.select).click()
    user.find("evergreen").click()
    assert load_settings(settings_path()).theme == "evergreen"


async def test_nav_reaches_every_page(user):
    for route, text in [("/inventory", "Add inventory"), ("/interact", "Deploy"),
                        ("/run", "Collect"), ("/results", "Runs"), ("/settings", "Theme")]:
        await user.open(route)
        await user.should_see(text)
