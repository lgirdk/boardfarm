"""Results page (placeholder until Task 12)."""

from __future__ import annotations

from nicegui import ui

from boardfarm_ui import pages
from boardfarm_ui.app import frame


def page() -> None:
    """Build the Results page."""
    with frame(pages.RESULTS):
        ui.label("Results").classes("text-h4")
        ui.label("Runs").classes("text-h6")
