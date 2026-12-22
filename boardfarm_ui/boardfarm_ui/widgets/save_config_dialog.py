"""The "Save as config file…" dialog: write the session setup to a YAML file."""

from __future__ import annotations

from pathlib import Path

from nicegui import run, ui

from boardfarm_ui.config_ui import save_config
from boardfarm_ui.state import AppState
from boardfarm_ui.widgets.file_picker import LocalFilePicker

DEFAULT_NAME = "boardfarm-ui.yaml"


def _target(folder: str, name: str) -> Path:
    name = name.strip() or DEFAULT_NAME
    if not name.endswith((".yaml", ".yml")):
        name += ".yaml"
    return Path(folder.strip() or ".").expanduser().resolve() / name


async def _confirm_overwrite(name: str) -> bool:
    with ui.dialog() as dialog, ui.card():
        ui.label(f"Overwrite {name}?")
        with ui.row():
            ui.button("Overwrite", on_click=lambda: dialog.submit(True)).classes("btn-primary")
            ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("flat")
    confirmed = bool(await dialog)
    dialog.delete()
    return confirmed


async def save_config_dialog(state: AppState) -> Path | None:
    """Ask where to save, then write the session setup there.

    :return: the saved file, or None when cancelled or the write failed
    """
    start = state.config_path.parent if state.config_path else Path.cwd()
    default_name = state.config_path.name if state.config_path else DEFAULT_NAME
    with ui.dialog() as dialog, ui.card().classes("w-[36rem] gap-3"):
        ui.label("Save as config file").classes("text-h6")
        with ui.row().classes("w-full items-end no-wrap"):
            folder = ui.input("Folder", value=str(start)).classes("grow")

            async def browse() -> None:
                picked = await LocalFilePicker(Path(folder.value or "."), pick_dir=True)
                if picked is not None:
                    folder.set_value(str(picked))

            ui.button("Browse…", on_click=browse).props("outline")
        name = ui.input("File name", value=default_name).classes("w-full")
        with ui.row():
            ui.button("Save", on_click=lambda: dialog.submit(True)).classes("btn-primary").mark(
                "save-config-save"
            )
            ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("flat")
    accepted = bool(await dialog)
    target = _target(folder.value or "", name.value or "")
    dialog.delete()
    if not accepted:
        return None
    if target.exists() and not await _confirm_overwrite(target.name):
        return None
    settings = state.settings
    try:
        await run.io_bound(
            save_config,
            target,
            sources=state.sources,
            theme=settings.theme,
            results_dir=settings.results_dir,
            test_dir=settings.test_dir,
            default_board=settings.last_board,
            default_env=settings.last_env,
            plugin_args=settings.plugin_args,
        )
    except OSError as exc:
        ui.notify(f"Could not save {target}: {exc}", type="negative")
        return None
    ui.notify(f"Saved — launch with boardfarm-ui --config {target}", type="positive")
    return target
