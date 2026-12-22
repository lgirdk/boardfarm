"""Home page: entry tiles and a summary of loaded files, deployment and last run."""

from __future__ import annotations

from nicegui import run, ui

from boardfarm_ui import pages
from boardfarm_ui.app import deployment_status, frame
from boardfarm_ui.runs import list_runs, shown_outcome
from boardfarm_ui.state import get_state

_TILES = (
    ("Inventory & Environments", pages.INVENTORY, "inventory_2", "Load inventory and env files"),
    ("Interact", pages.INTERACT, "terminal", "Deploy a board and work on its consoles"),
    ("Run Tests", pages.RUN, "play_circle", "Pick tests and run them against a board"),
)


def _summary(title: str, text: str) -> None:
    with ui.card().classes("flex-1 min-w-64 p-5"):
        ui.label(title).classes("muted text-xs uppercase tracking-wider")
        ui.label(text).classes("text-lg font-medium")


async def page() -> None:
    """Build the Home page."""
    state = get_state()
    runs = await run.io_bound(list_runs, state.results_dir)
    with frame(pages.HOME):
        with ui.row().classes("w-full gap-6 no-wrap max-md:flex-wrap"):
            for title, route, icon, blurb in _TILES:
                with ui.link(target=route).classes("tile flex-1 min-w-64"):
                    with ui.card().classes("w-full p-8 gap-3 glow-accent"):
                        ui.icon(icon, size="2.5rem").classes("text-primary")
                        ui.label(title).classes("text-h5")
                        ui.label(blurb).classes("muted")
        with ui.row().classes("w-full gap-6"):
            store = state.store
            _summary(
                "Loaded files",
                f"{len(store.inventories)} inventories · {len(store.envs)} environments",
            )
            _summary(
                "Lab setup",
                f"Config: {state.config_path.name}" if state.config_path else "No config file",
            )
            status = deployment_status(state)
            _summary("Deployment", "No deployment" if status == "no deployment" else status)
            if runs:
                path, record = runs[0]
                running = path.name == state.executor.active_run_id
                outcome = shown_outcome(record.outcome, running=running)
                _summary("Last run", f"{outcome} · {record.board}")
            else:
                _summary("Last run", "No runs yet")
