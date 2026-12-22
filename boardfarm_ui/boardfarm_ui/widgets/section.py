"""Collapsible page sections whose open/closed state lasts for the session."""

from __future__ import annotations

from typing import Any

from nicegui import ui

from boardfarm_ui.settings import Settings


def collapsible(settings: Settings, key: str, title: str) -> ui.expansion:
    """Return an expansion titled *title*, open unless *key* was collapsed.

    Collapsing or opening it is recorded in ``settings.collapsed``, so the
    section keeps its state when the page is rebuilt or reopened.
    """
    collapsed = settings.collapsed

    def remember(event: Any) -> None:
        (collapsed.discard if event.value else collapsed.add)(key)

    return (
        ui.expansion(title, value=key not in collapsed, on_value_change=remember)
        .classes("w-full")
        .props('header-class="text-h6 px-0"')
    )
