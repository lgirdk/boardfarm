"""Settings page: theme and directories for this session."""

from __future__ import annotations

from nicegui import ui

from boardfarm_ui import pages
from boardfarm_ui.app import apply_theme, frame
from boardfarm_ui.settings import THEMES
from boardfarm_ui.state import get_state
from boardfarm_ui.widgets.save_config_dialog import save_config_dialog


def page() -> None:
    """Build the Settings page."""
    state = get_state()
    settings = state.settings

    def set_theme(theme: str) -> None:
        settings.theme = theme
        apply_theme(theme)

    def set_results_dir(value: str) -> None:
        settings.results_dir = value

    def set_test_dir(value: str) -> None:
        settings.test_dir = value

    with frame(pages.SETTINGS):
        ui.label("Settings").classes("text-h4")
        with ui.card().classes("w-full max-w-2xl p-6 gap-4"):
            if state.config_path is not None:
                ui.label(f"Config: {state.config_path.name}").tooltip(str(state.config_path))
            else:
                ui.label("No config file — empty configuration").classes("muted")
            ui.select(
                list(THEMES),
                label="Theme",
                value=settings.theme,
                on_change=lambda e: set_theme(e.value),
            ).classes("w-64")
            ui.input(
                "Results directory",
                value=settings.results_dir,
                on_change=lambda e: set_results_dir(e.value),
            ).classes("w-full")
            ui.label(f"Takes effect on restart. Current: {state.results_dir}").classes(
                "muted text-sm"
            )
            ui.input(
                "Default test directory",
                value=settings.test_dir,
                on_change=lambda e: set_test_dir(e.value),
            ).classes("w-full")
            ui.button(
                "Save as config file…", on_click=lambda: save_config_dialog(state)
            ).props("outline")
