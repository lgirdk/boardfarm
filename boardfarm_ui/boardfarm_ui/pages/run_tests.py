"""Run Tests page (placeholder until Task 11)."""

from __future__ import annotations

from nicegui import ui

from boardfarm_ui import pages
from boardfarm_ui.app import frame


def page() -> None:
    """Build the Run Tests page."""
    with frame(pages.RUN):
        ui.label("Run Tests").classes("text-h4")
        ui.button("Collect").props("disable")
