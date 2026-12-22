"""Inventory & Environments page."""

from __future__ import annotations

import json
from pathlib import Path

from nicegui import ui

from boardfarm_ui import pages
from boardfarm_ui.app import frame
from boardfarm_ui.inventory import ConfigFileError
from boardfarm_ui.state import AppState, get_state
from boardfarm_ui.widgets.file_picker import LocalFilePicker
from boardfarm_ui.widgets.section import collapsible

_BOARD_COLUMNS = [
    {"name": n, "label": n.capitalize() if n != "source" else "Source file",
     "field": n, "align": "left"}
    for n in ("board", "source", "location", "devices", "status")
]

_BOARD_BODY = r"""
<q-tr :props="props">
  <q-td auto-width>
    <q-btn size="sm" flat round dense @click="props.expand = !props.expand"
           :icon="props.expand ? 'remove' : 'add'" />
  </q-td>
  <q-td v-for="col in props.cols.filter(c => !['status', 'expand'].includes(c.name))" :key="col.name"
        :props="props">{{ col.value }}</q-td>
  <q-td key="status" :props="props">
    <q-chip dense :color="props.row.status === 'ok' ? 'positive' : 'negative'"
            text-color="white">{{ props.row.status }}</q-chip>
  </q-td>
</q-tr>
<q-tr v-show="props.expand" :props="props">
  <q-td colspan="100%">
    <div v-if="props.row.error" style="color: var(--danger)">{{ props.row.error }}</div>
    <q-markup-table v-else dense flat>
      <thead><tr><th class="text-left">Name</th><th class="text-left">Type</th>
        <th class="text-left">Connection type</th></tr></thead>
      <tbody><tr v-for="d in props.row.detail" :key="d.name">
        <td>{{ d.name }}</td><td>{{ d.type }}</td><td>{{ d.connection_type }}</td>
      </tr></tbody>
    </q-markup-table>
  </q-td>
</q-tr>
"""


def _board_rows(state: AppState) -> list[dict]:
    rows = []
    for board in state.store.boards():
        detail, error = [], ""
        try:
            detail = state.store.board_devices(board.name)
        except (ValueError, KeyError) as exc:
            error = str(exc)
        rows.append(
            {
                "key": f"{board.name}|{board.source}",
                "board": board.name,
                "source": str(board.source),
                "location": board.location or "",
                "devices": ", ".join(f"{n} ({t})" for n, t in board.devices),
                "status": "conflict" if board.conflict else "ok",
                "detail": detail,
                "error": error,
            }
        )
    return rows


def page() -> None:
    """Build the Inventory & Environments page."""
    state = get_state()
    store = state.store
    selected_env: list[Path | None] = [None]

    def notify_error(exc: ConfigFileError) -> None:
        ui.notify(f"{exc.path}: {exc.reason}", type="negative")

    def add(kind: str, raw: str) -> None:
        raw = raw.strip()
        if not raw:
            return
        path = Path(raw).expanduser()
        try:
            (store.add_inventory if kind == "inventory" else store.add_env)(path)
        except ConfigFileError as exc:
            notify_error(exc)
            return
        state.sources.add_file(kind, path)
        state.reload_sources()
        content.refresh()

    def remove(kind: str, path: Path) -> None:
        path = path.resolve()
        if kind == "env" and selected_env[0] == path:
            selected_env[0] = None
        state.sources.remove_file(kind, path)
        state.reload_sources()
        content.refresh()

    async def browse(kind: str, field: ui.input) -> None:
        picked = await LocalFilePicker(Path(field.value).parent if field.value else Path.cwd())
        if picked is not None:
            field.set_value(str(picked))

    def reload() -> None:
        errors = state.reload_sources()
        if errors:
            ui.notify(f"{len(errors)} file(s) failed to reload", type="warning")
        content.refresh()

    def select_env(path: Path) -> None:
        selected_env[0] = path
        content.refresh()

    def controls(kind: str, placeholder: str, button: str) -> None:
        with ui.row().classes("w-full items-center gap-2 no-wrap"):
            field = ui.input(placeholder=placeholder).classes("flex-1").props("dense outlined")
            ui.button(button, on_click=lambda: add(kind, field.value))
            ui.button(
                "Browse…", on_click=lambda: browse(kind, field)
            ).props("outline")
            if kind == "inventory":
                ui.button("Reload from disk", on_click=reload).props("flat")

    def file_list(kind: str, paths: list[Path]) -> None:
        for path in paths:
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                if kind == "env":
                    ui.button(
                        path.name, on_click=lambda p=path: select_env(p)
                    ).props("flat no-caps")
                else:
                    ui.label(path.name).classes("font-medium")
                ui.label(str(path)).classes("muted text-xs flex-1 break-all")
                ui.button(
                    icon="close", on_click=lambda p=path, k=kind: remove(k, p)
                ).props("flat round dense").tooltip("Remove")
            if path in store.errors:
                ui.label(store.errors[path]).style("color: var(--danger)")
            elif kind == "inventory":
                boards = [b for b in store.boards() if b.source == path]
                if boards:
                    ui.label(
                        "Boards: "
                        + ", ".join(
                            f"{b.name} (conflict)" if b.conflict else b.name
                            for b in boards
                        )
                    ).classes("muted text-xs")

    @ui.refreshable
    def content() -> None:
        with ui.card().classes("w-full p-5 gap-3"):
            ui.label("Inventories").classes("text-h5")
            controls("inventory", "Path to inventory.json", "Add inventory")
            file_list("inventory", store.inventories)
            with collapsible(state.settings, "boards", "Boards"):
                table = ui.table(
                    columns=[{"name": "expand", "label": "", "field": "expand"}, *_BOARD_COLUMNS],
                    rows=_board_rows(state),
                    row_key="key",
                ).classes("w-full")
                table.add_slot("body", _BOARD_BODY)
        with ui.card().classes("w-full p-5 gap-3"):
            ui.label("Environments").classes("text-h5")
            controls("env", "Path to env.json", "Add environment")
            file_list("env", store.envs)
            env = selected_env[0]
            if env is not None and env in store.envs and env not in store.errors:
                ui.code(json.dumps(store.env_data(env), indent=2), language="json")
        if state.skipped or state.missing:
            with ui.card().classes("w-full p-5 gap-2"):
                ui.label("Skipped and missing").classes("text-h5")
                for path, reason in sorted(state.skipped.items()):
                    ui.label(f"{path} — skipped ({reason})").classes("muted")
                for path in sorted(state.missing):
                    ui.label(f"{path} — not found").style("color: var(--danger)")

    with frame(pages.INVENTORY):
        ui.label("Inventory & Environments").classes("text-h4")
        content()
