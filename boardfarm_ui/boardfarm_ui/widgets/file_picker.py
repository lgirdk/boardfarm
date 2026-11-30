"""Server-side file/directory picker dialog."""

from __future__ import annotations

from pathlib import Path

from nicegui import ui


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

    def _entries(self) -> list[Path]:
        try:
            children = list(self.directory.iterdir())
        except OSError:
            return []
        dirs = sorted(
            (p for p in children if p.is_dir() and not p.name.startswith(".")),
            key=lambda p: p.name.lower(),
        )
        files = (
            []
            if self.pick_dir
            else sorted(
                (p for p in children if p.is_file() and p.name.endswith(self.suffix)),
                key=lambda p: p.name.lower(),
            )
        )
        return dirs + files

    def _refresh(self) -> None:
        self._title.set_text(str(self.directory))
        self._list.clear()
        rows: list[tuple[str, Path]] = []
        if self.directory.parent != self.directory:
            rows.append(("..", self.directory.parent))
        rows += [(p.name + ("/" if p.is_dir() else ""), p) for p in self._entries()]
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
