"""Server-side file/directory picker dialog."""

from __future__ import annotations

from pathlib import Path

from nicegui import ui


def list_entries(
    directory: Path, *, suffix: str = ".json", pick_dir: bool = False
) -> list[tuple[str, Path]]:
    """Rows to display for ``directory``: ``..`` first (unless at the root),
    then visible subfolders, then (unless ``pick_dir``) files ending in ``suffix``.
    An unreadable directory yields only the ``..`` row.
    """
    rows: list[tuple[str, Path]] = []
    if directory.parent != directory:
        rows.append(("..", directory.parent))
    try:
        children = list(directory.iterdir())
        dirs = sorted(
            (p for p in children if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.name.lower(),
        )
        files = (
            []
            if pick_dir
            else sorted(
                (p for p in children if p.is_file() and p.name.endswith(suffix)),
                key=lambda p: p.name.lower(),
            )
        )
    except OSError:
        return rows
    return rows + [(p.name + ("/" if p.is_dir() else ""), p) for p in dirs + files]


class LocalFilePicker(ui.dialog):
    """Pick a file (or, with ``pick_dir``, a folder) from the local disk.

    Await the dialog: it returns the chosen ``Path`` or ``None`` if dismissed.
    """

    def __init__(
        self, start_dir: Path, *, suffix: str = ".json", pick_dir: bool = False
    ) -> None:
        super().__init__()
        self.suffix = suffix
        self.pick_dir = pick_dir
        start = Path(start_dir).expanduser()
        self.directory = (start if start.is_dir() else Path.home()).resolve()
        with self, ui.card().classes("w-[36rem] max-w-full gap-2"):
            self._title = ui.label().classes("text-sm muted break-all")
            self._list = ui.column().classes("w-full gap-0 max-h-96 overflow-auto")
            with ui.row().classes("w-full justify-end"):
                if pick_dir:
                    ui.button(
                        "Select this folder",
                        on_click=lambda: self.submit(self.directory),
                    )
                ui.button("Cancel", on_click=lambda: self.submit(None)).props("flat")
        self._refresh()

    def _refresh(self) -> None:
        self._title.set_text(str(self.directory))
        self._list.clear()
        rows = list_entries(self.directory, suffix=self.suffix, pick_dir=self.pick_dir)
        with self._list:
            for label, path in rows:
                item = ui.label(label).classes(
                    "w-full cursor-pointer px-2 py-1 hover:bg-[var(--accent-soft,#8884)]"
                )
                item.on("dblclick", lambda _, p=path: self._activate(p))

    def _activate(self, path: Path) -> None:
        if path.is_dir():
            self.directory = path.resolve()
            self._refresh()
        else:
            self.submit(path)
