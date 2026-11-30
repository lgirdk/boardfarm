"""NiceGUI app wiring: static files, page registration, page shell and theme."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from nicegui import app, ui

from boardfarm_ui import pages
from boardfarm_ui.deployment import DeployState
from boardfarm_ui.state import AppState, get_state

_STATIC = Path(__file__).parent / "static"

NAV: tuple[tuple[str, str], ...] = (
    ("Home", pages.HOME),
    ("Inventory & Environments", pages.INVENTORY),
    ("Interact", pages.INTERACT),
    ("Run Tests", pages.RUN),
    ("Results", pages.RESULTS),
    ("Settings", pages.SETTINGS),
)


def build_app(state: AppState) -> None:
    """Register static files, pages and the shutdown hook."""
    # Page modules import frame() from here, hence the late import.
    from boardfarm_ui.pages import (  # noqa: PLC0415  # pylint: disable=import-outside-toplevel
        home,
        interact,
        inventory,
        results,
        run_tests,
        settings,
    )

    app.add_static_files("/static", _STATIC)
    # Media files are resolved per request (the directory may not exist yet)
    # and are not cached, so logs of a running test show their latest content.
    app.add_media_files("/results-files", state.results_dir)
    ui.add_head_html('<link rel="stylesheet" href="/static/theme.css">', shared=True)
    for route, builder in (
        (pages.HOME, home.page),
        (pages.INVENTORY, inventory.page),
        (pages.INTERACT, interact.page),
        (pages.TERMINAL, interact.terminal_page),
        (pages.SHELL, interact.shell_page),
        (pages.RUN, run_tests.page),
        (pages.RESULTS, results.page),
        (pages.RESULT, results.detail_page),
        (pages.SETTINGS, settings.page),
    ):
        ui.page(route)(builder)
    app.on_shutdown(state.shutdown)


def apply_theme(theme: str) -> None:
    """Switch the current page to *theme* (``classic`` is dark)."""
    ui.dark_mode(theme == "classic")
    data_theme = json.dumps("" if theme == "classic" else theme)
    ui.run_javascript(f"document.documentElement.dataset.theme = {data_theme}")


def deployment_status(state: AppState) -> str:
    """Return ``"<board> · <state>"``, or ``"no deployment"`` when idle."""
    deployment = state.deployment
    if deployment.state is DeployState.IDLE or not deployment.board:
        return "no deployment"
    return f"{deployment.board} · {deployment.state.value}"


@contextmanager
def frame(active: str) -> Iterator[None]:
    """Page shell: top dock with navigation and status pill, then content.

    :param active: route of the current page (a ``pages`` constant)
    """
    state = get_state()
    apply_theme(state.settings.theme)
    with ui.header().classes("dock items-center gap-2 px-6 py-3"):
        ui.label("boardfarm").classes("text-brand disp text-xl font-bold mr-6")
        for label, route in NAV:
            link = ui.link(label, route).classes("nav-link")
            if route == active:
                link.classes("nav-active")
        ui.space()
        pill = ui.label(deployment_status(state)).classes("status-pill")

        def refresh() -> None:
            text = deployment_status(get_state())
            if pill.text != text:
                pill.set_text(text)

        ui.timer(1.0, refresh)
    with ui.column().classes("w-full max-w-screen-xl mx-auto p-6 gap-6 animate-enter"):
        yield
