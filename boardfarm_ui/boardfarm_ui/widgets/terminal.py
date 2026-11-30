"""Terminal widget: an xterm mirroring a console or the Python shell bridge."""

from __future__ import annotations

import asyncio
import functools
import re
from pathlib import Path
from typing import Any

from nicegui import background_tasks, ui

from boardfarm_ui.consoles import ConsoleBridge, ControlRefused, ShellBridge
from boardfarm_ui.state import get_state

_THEME_CSS = Path(__file__).parents[1] / "static" / "theme.css"
_THEME_SELECTORS = {
    "classic": ":root",
    "blueprint": '[data-theme="blueprint"]',
    "evergreen": '[data-theme="evergreen"]',
}
# xterm theme key -> --console-* token
_XTERM_COLOURS = {
    "background": "bg",
    "foreground": "fg",
    "cursor": "fg",
    "cursorAccent": "bg",
    "brightBlack": "ts",
    "blue": "src",
    "green": "ok",
    "yellow": "warn",
    "red": "err",
}
_UPDATE_INTERVAL = 0.5
# Fit the terminal to its box whenever the box changes size (first shown,
# tab switched, window resized); retried until the component is mounted.
_FIT_JS = """
(function attach(tries) {
  const term = getElement(%d);
  if (!term || !term.fit || !term.$el) {
    if (tries > 0) setTimeout(() => attach(tries - 1), 100);
    return;
  }
  new ResizeObserver(() => {
    if (term.$el.offsetWidth > 0 && term.$el.offsetHeight > 0) term.fit();
  }).observe(term.$el);
})(50);
"""


@functools.cache
def _console_tokens(theme: str) -> dict[str, str]:
    """Read the ``--console-*`` tokens of *theme* from ``theme.css``."""
    css = _THEME_CSS.read_text(encoding="utf-8")
    start = css.index(_THEME_SELECTORS.get(theme, ":root") + " {")
    block = css[start : css.index("\n}", start)]
    return {
        name: "#" + "".join(f"{int(part):02x}" for part in rgb.split())
        for name, rgb in re.findall(r"--console-(\w+):\s*(\d+ \d+ \d+);", block)
    }


def xterm_options(theme: str) -> dict[str, Any]:
    """Return xterm options coloured from *theme*'s console tokens."""
    tokens = _console_tokens(theme)
    return {
        "theme": {key: tokens[token] for key, token in _XTERM_COLOURS.items()},
        "fontFamily": "'JetBrains Mono', monospace",
        "fontSize": 13,
        "scrollback": 10_000,
        "cursorBlink": True,
    }


class _Terminal(ui.xterm):
    """An xterm fed from a bridge's subscriber queue until it is deleted.

    Deleting the element (a page refresh, or the client being deleted once
    its browser tab is gone for good) cancels the pump and unsubscribes.
    """

    def __init__(self, bridge: ConsoleBridge | ShellBridge, options: dict[str, Any]) -> None:
        super().__init__(options)
        self._bridge = bridge
        self._queue: asyncio.Queue[str | None] | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def attached(self) -> bool:
        """Tell whether output still flows into this terminal."""
        return self._task is not None and not self._task.done()

    def attach(self, *, reset: bool = False) -> None:
        """Subscribe afresh: write the scrollback, then pump what follows.

        :param reset: clear the terminal first (it shows an older snapshot)
        """
        self.detach()
        snapshot, queue = self._bridge.subscribe()
        self._queue = queue
        if reset:
            self.run_terminal_method("reset")
        if snapshot:
            self.write(snapshot)
        self._task = background_tasks.create(self._pump(queue), name=f"xterm pump {self.id}")

    def detach(self) -> None:
        """Stop the pump and unsubscribe."""
        task, self._task = self._task, None
        queue, self._queue = self._queue, None
        if task is not None:
            task.cancel()
        if queue is not None:
            self._bridge.unsubscribe(queue)

    async def _pump(self, queue: asyncio.Queue[str | None]) -> None:
        try:
            ended = False
            while not ended:
                parts: list[str] = []
                chunk = await queue.get()
                # Coalesce whatever else is queued into one write.
                while chunk is not None:
                    parts.append(chunk)
                    if queue.empty():
                        break
                    chunk = queue.get_nowait()
                ended = chunk is None
                if parts:
                    self.write("".join(parts))
        finally:
            self._bridge.unsubscribe(queue)

    def _handle_delete(self) -> None:
        self.detach()
        super()._handle_delete()


def _chip(text: str) -> ui.label:
    return ui.label(text).classes("status-pill font-mono").mark("terminal-mode")


def _console_toolbar(term: _Terminal, bridge: ConsoleBridge, *, controllable: bool) -> None:
    taking = [False]
    with ui.row().classes("w-full items-center gap-2"):
        ui.label(bridge.key).classes("font-mono font-medium")
        mode = _chip("view")
        ui.space()
        take = release = None
        if controllable:

            async def take_control() -> None:
                taking[0] = True
                update()
                try:
                    await bridge.take_control()
                except ControlRefused as exc:
                    ui.notify(str(exc), type="warning")
                finally:
                    taking[0] = False
                    update()

            async def release_control() -> None:
                await bridge.release_control()
                update()

            take = ui.button("Take control", on_click=take_control).props(
                "dense outline no-caps"
            )
            release = ui.button("Release control", on_click=release_control).props(
                "dense flat no-caps"
            )

    def update() -> None:
        gone = bridge.dead or bridge.closed
        blocked = not gone and not bridge.controlled and bridge.shell_open
        if gone:
            text = "console closed"
        elif bridge.controlled:
            text = "control"
        elif taking[0]:
            text = "waiting for the device"
        else:
            text = "held by Python shell" if blocked else "view"
        if mode.text != text:
            mode.set_text(text)
        if take is not None and release is not None:
            take.set_enabled(not (gone or blocked or bridge.controlled or taking[0]))
            release.set_enabled(bridge.controlled or taking[0])

    update()
    ui.timer(_UPDATE_INTERVAL, update)
    term.on_data(lambda e: bridge.send(e.data))


def _shell_toolbar(term: _Terminal, bridge: ShellBridge) -> None:
    size = {"cols": 80, "rows": 24}
    opening = [False]
    with ui.row().classes("w-full items-center gap-2"):
        ui.label("Python shell").classes("font-mono font-medium")
        mode = _chip("closed")
        ui.space()

        async def open_shell() -> None:
            if not term.attached:
                term.attach(reset=True)
            opening[0] = True
            update()
            try:
                await bridge.open(size["cols"], size["rows"])
            except ControlRefused as exc:
                ui.notify(str(exc), type="warning")
            finally:
                opening[0] = False
                update()

        async def close_shell() -> None:
            await bridge.close()
            update()

        open_button = ui.button("Open shell", on_click=open_shell).props(
            "dense outline no-caps"
        )
        close_button = ui.button("Close shell", on_click=close_shell).props(
            "dense flat no-caps"
        )
        interrupt = ui.button("Interrupt", on_click=bridge.interrupt).props(
            "dense flat no-caps"
        )

    def update() -> None:
        # Opened from another tab after this terminal's stream ended.
        if bridge.is_open and not term.attached:
            term.attach(reset=True)
        if bridge.retired:
            text = "released"
        elif bridge.is_open:
            text = "open"
        else:
            text = "opening" if opening[0] else "closed"
        if mode.text != text:
            mode.set_text(text)
        open_button.set_enabled(not (bridge.retired or bridge.is_open or opening[0]))
        close_button.set_enabled(bridge.is_open or opening[0])
        interrupt.set_enabled(bridge.is_open)

    def resize(e: Any) -> None:  # noqa: ANN401
        size.update(cols=e.cols, rows=e.rows)
        bridge.resize(e.rows, e.cols)

    update()
    ui.timer(_UPDATE_INTERVAL, update)
    term.on_data(lambda e: bridge.send(e.data))
    term.on_resize(resize)


def terminal_view(
    bridge: ConsoleBridge | ShellBridge, *, controllable: bool = True
) -> ui.xterm:
    """Show *bridge* in an xterm with its toolbar.

    The terminal starts with the bridge's scrollback, then streams its
    output until the stream ends or the element is deleted. Typing goes to
    the bridge (a console only takes it while in control).

    :param bridge: a device console or the Python shell
    :param controllable: offer Take/Release control (consoles only)
    :return: the xterm element (style its height as needed)
    """
    with ui.column().classes("w-full gap-2"):
        toolbar = ui.element("div").classes("w-full")
        term = _Terminal(bridge, xterm_options(get_state().settings.theme))
        term.classes("w-full console-panel rounded p-2").style("height: 420px")
    with toolbar:
        if isinstance(bridge, ShellBridge):
            _shell_toolbar(term, bridge)
        else:
            _console_toolbar(term, bridge, controllable=controllable)
    term.attach()
    ui.run_javascript(_FIT_JS % term.id)
    return term
