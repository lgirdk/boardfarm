"""Inventory & Environments page (placeholder until Task 9)."""

from __future__ import annotations

from nicegui import ui

from boardfarm_ui import pages
from boardfarm_ui.app import frame


def page() -> None:
    """Build the Inventory & Environments page."""
    with frame(pages.INVENTORY):
        ui.label("Inventory & Environments").classes("text-h4")
        ui.button("Add inventory").props("disable")
