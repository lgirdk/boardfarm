"""Interact page (placeholder until Task 10)."""

from __future__ import annotations

from nicegui import ui

from boardfarm_ui import pages
from boardfarm_ui.app import frame


def page() -> None:
    """Build the Interact page."""
    with frame(pages.INTERACT):
        ui.label("Interact").classes("text-h4")
        ui.button("Deploy").props("disable")
