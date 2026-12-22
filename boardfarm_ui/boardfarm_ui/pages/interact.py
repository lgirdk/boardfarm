"""Interact page: deploy a board, follow its boot, use its consoles and a Python shell."""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from nicegui import ui

from boardfarm_ui import pages
from boardfarm_ui.app import apply_theme, frame
from boardfarm_ui.consoles import ShellBridge
from boardfarm_ui.deployment import (
    DeploymentBusy,
    DeployRequest,
    DeployState,
    RedeployUnavailable,
)
from boardfarm_ui.state import AppState, get_state
from boardfarm_ui.widgets.terminal import terminal_view

if TYPE_CHECKING:
    from boardfarm3.api.console import ConsoleEvent

    from boardfarm_ui.consoles import ConsoleBridge
    from boardfarm_ui.deployment import Deployment

_STATE_TOKENS = {
    DeployState.BOOTING: "running",
    DeployState.READY: "ok",
    DeployState.FAILED: "danger",
    DeployState.RELEASING: "warning",
}
_LOG_LINES = 2000
_LOG_INTERVAL = 0.5
_SHELL_BANNER = "Python shell is open — terminals are view-only"
_RELEASED_BANNER = "Deployment released — reopen from the Interact page"
_REDIRECT_DELAY = 1.5
_FULLSCREEN_HEIGHT = "height: calc(100vh - 5rem)"
_DEVICE_COLUMNS = [
    {"name": n, "label": label, "field": n, "align": "left"}
    for n, label in (("name", "Name"), ("type", "Type"), ("cls", "Class"))
]


def parse_plugin_args(text: str) -> dict[str, str]:
    """Parse one ``key=value`` per line; blank lines are skipped.

    :param text: the Plugin args field
    :return: key -> value
    :raises ValueError: on a line without ``=`` or with an empty key
    """
    args: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        key, sep, value = line.partition("=")
        if not sep or not key.strip():
            msg = f"Plugin args line {number} ({line!r}) is not key=value"
            raise ValueError(msg)
        args[key.strip()] = value.strip()
    return args


def _state_chip(state: DeployState) -> None:
    token = _STATE_TOKENS.get(state, "idle")
    ui.label(state.value).classes("status-pill font-medium").style(
        f"color: rgb(var(--{token})); border-color: rgb(var(--{token}) / 0.6);"
        f" background: rgb(var(--{token}) / 0.12)"
    )


def _format_event(event: ConsoleEvent) -> str:
    return f"[{event.device}] {event.line}" if event.device else event.line


def _console_bridges(deployment: Deployment) -> list[ConsoleBridge]:
    device_manager = getattr(deployment.runtime, "device_manager", None)
    consoles = deployment.consoles
    if consoles is None or device_manager is None:
        return []
    return [
        consoles.get(device_manager, device, name)
        for device, names in consoles.list_consoles(device_manager).items()
        for name in names
    ]


def _deployed(deployment: Deployment) -> bool:
    return (
        deployment.state in (DeployState.READY, DeployState.FAILED)
        and deployment.consoles is not None
        and getattr(deployment.runtime, "device_manager", None) is not None
    )


class _InteractView:
    """The Interact page of one client, rebuilt on every deployment change."""

    def __init__(self, state: AppState) -> None:
        self.state = state
        self.deployment = state.deployment
        self.client = ui.context.client
        self.log: ui.log | None = None
        self.cursor = 0
        self.shell: ShellBridge | None = None
        self.shell_banner: ui.element | None = None
        self.signature = self._signature()
        self.body = ui.refreshable(self._build)
        self.body()
        ui.timer(_LOG_INTERVAL, self._tick)
        self.deployment.on_change(self._changed)
        self.client.on_delete(lambda: self.deployment.remove_on_change(self._changed))

    # --- refresh ----------------------------------------------------------

    def _signature(self) -> tuple[Any, ...]:
        d = self.deployment
        return (d.state, d.release_pending, d.release_error, d.board)

    def _changed(self) -> None:
        if self.client.is_deleted:
            self.deployment.remove_on_change(self._changed)
            return
        self._refresh()

    def _refresh(self) -> None:
        self.signature = self._signature()
        self.body.refresh()

    def _tick(self) -> None:
        if self._signature() != self.signature:
            self._refresh()
            return
        self._read_log()
        if self.shell_banner is not None:
            self.shell_banner.set_visibility(self.shell is not None and self.shell.is_open)

    def _build(self) -> None:
        d = self.deployment
        self.log = None
        self.shell = None
        self.shell_banner = None
        if d.release_error:
            self._release_error()
        if d.state is DeployState.IDLE:
            self._deploy_form()
            return
        self._status_bar()
        if d.state is DeployState.FAILED and d.error:
            self._failure(d.error, d.error_hint)
        self._boot_log()
        if _deployed(d):
            self._devices()

    # --- sections ---------------------------------------------------------

    def _section(self, key: str, title: str) -> ui.expansion:
        """A collapsible section whose open/closed state lasts for the session."""
        collapsed = self.state.settings.collapsed

        def remember(event: Any) -> None:
            (collapsed.discard if event.value else collapsed.add)(key)

        return (
            ui.expansion(title, value=key not in collapsed, on_value_change=remember)
            .classes("w-full")
            .props('header-class="text-h6 px-0"')
        )

    def _release_error(self) -> None:
        d = self.deployment
        held = ", ".join(d.held_devices) or "unknown"
        with ui.card().classes("w-full p-4 gap-2").style(
            "border-color: rgb(var(--danger)); background: rgb(var(--danger) / 0.1)"
        ):
            ui.label(f"Release failed — devices may still be held: {held}").classes(
                "font-medium"
            ).style("color: rgb(var(--danger))")
            with ui.expansion("Error").classes("w-full"):
                ui.code(d.release_error or "", language="text").classes("w-full")

    def _deploy_form(self) -> None:
        state = self.state
        store, settings = state.store, state.settings
        boards = store.selectable_boards()
        envs = {str(p): p.name for p in store.envs if p not in store.errors}
        board = settings.last_board if settings.last_board in boards else next(iter(boards), None)
        env = settings.last_env if settings.last_env in envs else next(iter(envs), None)
        with ui.card().classes("w-full p-5 gap-4"):
            ui.label("Choose a board").classes("text-h5")
            if not boards or not envs:
                ui.label(
                    "Load an inventory and an environment on Inventory & Environments first."
                ).classes("muted")
            with ui.row().classes("w-full gap-4"):
                board_select = ui.select(boards, value=board, label="Board").classes(
                    "min-w-64"
                )
                env_select = ui.select(envs, value=env, label="Environment").classes(
                    "min-w-64"
                )
            with ui.row().classes("gap-6"):
                skip_boot = ui.switch("Skip boot")
                legacy = ui.switch("Legacy")
            # Hints show under the field only while it has focus.
            ignore = ui.input("Ignore devices").classes("w-full")
            ignore.props["hint"], ignore.props["hide-hint"] = "comma separated", True
            plugin_args = ui.textarea(
                "Plugin args",
                value="\n".join(f"{k}={v}" for k, v in settings.plugin_args.items()),
            ).classes("w-full")
            plugin_args.props["hint"] = "one key=value per line"
            plugin_args.props["hide-hint"] = True

            async def deploy() -> None:
                await self._deploy(
                    board_select.value,
                    env_select.value,
                    {
                        "skip_boot": skip_boot.value,
                        "legacy": legacy.value,
                        "ignore_devices": ",".join(
                            p.strip() for p in (ignore.value or "").split(",") if p.strip()
                        ),
                    },
                    plugin_args.value or "",
                )

            ui.button("Deploy", on_click=deploy).classes("btn-primary")

    async def _deploy(
        self, board: str | None, env: str | None, options: dict[str, Any], plugin_text: str
    ) -> None:
        state = self.state
        if (reason := state.deploy_blocked_reason()) is not None:
            ui.notify(reason, type="warning")
            return
        if not board or not env:
            ui.notify("Pick a board and an environment", type="warning")
            return
        try:
            plugin_args = parse_plugin_args(plugin_text)
        except ValueError as exc:
            ui.notify(str(exc), type="negative")
            return
        try:
            inventory = state.store.inventory_payload(board)
            env_data = state.store.env_data(Path(env))
        except (KeyError, ValueError) as exc:
            ui.notify(f"Cannot deploy {board}: {exc}", type="negative")
            return
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", board)
        run_name = f"{datetime.now():%Y%m%d-%H%M%S}-{safe}"
        req = DeployRequest(
            board=board,
            inventory=inventory,
            env=env_data,
            env_path=env,
            console_log_dir=state.results_dir / "interact" / run_name / "console-logs",
            plugin_args=plugin_args,
            **options,
        )
        state.settings.last_board, state.settings.last_env = board, env
        try:
            await self.deployment.deploy(req)
        except RedeployUnavailable:
            ui.notify("Restart boardfarm-ui to deploy again", type="negative")
            return
        except DeploymentBusy as exc:
            ui.notify(str(exc), type="warning")
            return
        state.settings.plugin_args = plugin_args

    def _status_bar(self) -> None:
        d = self.deployment
        with ui.card().classes("w-full p-4"), ui.row().classes("w-full items-center gap-3"):
            _state_chip(d.state)
            ui.label(d.board or "").classes("text-lg font-medium")
            if d.release_pending:
                ui.label("releasing after current step").classes("muted")
            ui.space()
            ui.button("Add marker", on_click=self._add_marker).props("outline no-caps")
            release = ui.button("Release board", on_click=self.deployment.release).classes(
                "btn-primary"
            )
            release.set_enabled(d.state is not DeployState.RELEASING)

    async def _add_marker(self) -> None:
        with ui.dialog() as dialog, ui.card().classes("p-5 gap-3"):
            text = ui.input("Marker text", value="---").classes("min-w-64")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Cancel", on_click=dialog.close).props("flat")
                ui.button("Write marker", on_click=lambda: dialog.submit(text.value))
        message = await dialog
        if not dialog.is_deleted:  # a page refresh meanwhile deletes it
            dialog.delete()
        if message:
            await self.deployment.add_marker(message)
            ui.notify("Marker written to the console logs")

    def _failure(self, error: str, hint: str | None = None) -> None:
        summary = error.strip().splitlines()[-1] if error.strip() else "boot failed"
        with ui.card().classes("w-full p-4 gap-2"):
            ui.label(summary).classes("font-medium").style("color: rgb(var(--danger))")
            if hint:
                ui.label(hint).classes("muted")
            with ui.expansion("Traceback").classes("w-full"):
                ui.code(error, language="text").classes("w-full")

    def _boot_log(self) -> None:
        with ui.card().classes("w-full p-4 gap-2"), self._section("boot-log", "Boot log"):
            self.log = ui.log(max_lines=_LOG_LINES).classes(
                "w-full h-64 console-panel font-mono text-xs rounded p-2"
            )
        self.cursor = -_LOG_LINES  # the latest lines so far, then what follows
        self._read_log()

    def _read_log(self) -> None:
        buffer = self.deployment.log
        if self.log is None or buffer is None:
            return
        events, self.cursor = buffer.read(self.cursor, limit=_LOG_LINES)
        for event in events:
            self.log.push(_format_event(event))

    def _devices(self) -> None:
        d = self.deployment
        rows = [{"name": n, "type": t, "cls": c} for n, t, c in d.devices()]
        with ui.card().classes("w-full p-4 gap-3"):
            with self._section("devices", "Devices"):
                ui.table(columns=_DEVICE_COLUMNS, rows=rows, row_key="name").classes("w-full")
            self.shell = d.shell()
            self.shell_banner = ui.label(_SHELL_BANNER).classes("font-medium").style(
                "color: rgb(var(--warning))"
            )
            self.shell_banner.set_visibility(self.shell.is_open)
            bridges = _console_bridges(d)
            names = [b.key for b in bridges] + ["Python shell"]
            with ui.tabs(value=names[0]).classes("w-full").props(
                "align=left no-caps"
            ) as tabs:
                for name in names:
                    ui.tab(name)
            for bridge in bridges:
                with ui.column().classes("w-full gap-1").bind_visibility_from(
                    tabs, "value", value=bridge.key
                ):
                    terminal_view(bridge)
                    ui.link(
                        "pop out",
                        pages.TERMINAL.format(
                            device=bridge.device, console=bridge.console_name
                        ),
                        new_tab=True,
                    ).classes("text-xs")
            with ui.column().classes("w-full gap-1").bind_visibility_from(
                tabs, "value", value="Python shell"
            ):
                terminal_view(self.shell)
                ui.link("pop out", pages.SHELL, new_tab=True).classes("text-xs")


def page() -> None:
    """Build the Interact page."""
    with frame(pages.INTERACT):
        ui.label("Interact").classes("text-h4")
        _InteractView(get_state())


def _not_deployed(message: str) -> None:
    ui.label(message).classes("text-h6 p-6")
    ui.notify(message, type="warning")
    ui.timer(_REDIRECT_DELAY, lambda: ui.navigate.to(pages.INTERACT), once=True)


def _fullscreen(bridge: ConsoleBridge | ShellBridge) -> None:
    """Show *bridge* alone; say so once the deployment that owns it is released."""

    def released() -> bool:
        return bridge.retired if isinstance(bridge, ShellBridge) else bridge.closed

    with ui.column().classes("w-full p-2 gap-2"):
        banner = ui.label(_RELEASED_BANNER).classes("font-medium").style(
            "color: rgb(var(--warning))"
        )
        banner.set_visibility(released())
        terminal_view(bridge).style(_FULLSCREEN_HEIGHT)
    # The widget disables its own controls; this only shows why.
    ui.timer(_LOG_INTERVAL, lambda: banner.set_visibility(released()))


def terminal_page(device: str, console: str) -> None:
    """Show one device console full-screen (the Interact page's pop-out)."""
    deployment = get_state().deployment
    apply_theme(get_state().settings.theme)
    if not _deployed(deployment):
        _not_deployed("Nothing is deployed")
        return
    assert deployment.consoles is not None  # noqa: S101
    try:
        bridge = deployment.consoles.get(deployment.runtime.device_manager, device, console)
    except Exception:  # noqa: BLE001  # KeyError, boardfarm's DeviceNotFound
        _not_deployed(f"No console {device}/{console}")
        return
    _fullscreen(bridge)


def shell_page() -> None:
    """Show the Python shell full-screen (the Interact page's pop-out)."""
    deployment = get_state().deployment
    apply_theme(get_state().settings.theme)
    if not _deployed(deployment):
        _not_deployed("Nothing is deployed")
        return
    _fullscreen(deployment.shell())
