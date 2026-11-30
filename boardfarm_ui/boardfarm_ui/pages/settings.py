"""Settings page: theme, directories and remembered files."""

from __future__ import annotations

from nicegui import ui

from boardfarm_ui import pages
from boardfarm_ui.app import apply_theme, frame
from boardfarm_ui.settings import THEMES
from boardfarm_ui.state import AppState, get_state


def _save(state: AppState) -> None:
    try:
        state.save()
    except OSError as exc:
        ui.notify(f"Could not save settings: {exc}", type="negative")


def page() -> None:
    """Build the Settings page."""
    state = get_state()
    settings = state.settings

    def set_theme(theme: str) -> None:
        settings.theme = theme
        _save(state)
        apply_theme(theme)

    def set_results_dir(value: str) -> None:
        settings.results_dir = value
        _save(state)

    def set_test_dir(value: str) -> None:
        settings.test_dir = value
        _save(state)

    def forget_files() -> None:
        settings.inventories, settings.envs = [], []
        _save(state)
        ui.notify("Remembered files forgotten; they stay loaded until restart")

    with frame(pages.SETTINGS):
        ui.label("Settings").classes("text-h4")
        with ui.card().classes("w-full max-w-2xl p-6 gap-4"):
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
            ui.button("Forget remembered files", on_click=forget_files).props("outline")
