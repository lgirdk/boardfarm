"""Run Tests page: pick a suite, collect, launch a run and follow it live."""

from __future__ import annotations

import shlex
import subprocess
import time
from collections import Counter
from pathlib import Path

from nicegui import run, ui

from boardfarm_ui import pages
from boardfarm_ui.app import frame
from boardfarm_ui.deployment import Deployment, DeployState
from boardfarm_ui.run_executor import ActiveRun, LaunchRequest, RunBusy, RunStartError
from boardfarm_ui.runners.base import CollectError, TestItem
from boardfarm_ui.runs import test_states
from boardfarm_ui.state import AppState, get_state
from boardfarm_ui.widgets.file_picker import LocalFilePicker
from boardfarm_ui.widgets.section import collapsible

_LOG_LINES = 5000
_TICK = 1.0
_STATE_ORDER = ("passed", "failed", "error", "skipped", "running")
_TABLE_COLUMNS = [
    {"name": "test", "label": "Test", "field": "test", "align": "left"},
    {"name": "state", "label": "State", "field": "state", "align": "left"},
]
_OUTCOME_TOKENS = {"passed": "ok", "failed": "danger", "error": "danger", "cancelled": "warning"}


def tree_nodes(items: list[TestItem]) -> list[dict]:
    """Group collected tests by file: file nodes (id = path) with test children."""
    files: dict[str, list[dict]] = {}
    for item in items:
        label = item.nodeid.removeprefix(item.file + "::")
        files.setdefault(item.file, []).append({"id": item.nodeid, "label": label})
    return [
        {"id": file, "label": file, "children": children}
        for file, children in files.items()
    ]


def selection(ticked: list[str], files: set[str]) -> list[str]:
    """Ticked files, plus ticked tests whose file is not itself ticked."""
    chosen = [k for k in ticked if k in files]
    return chosen + [k for k in ticked if k not in files and k.split("::", 1)[0] not in chosen]


def _outcome_chip(outcome: str) -> None:
    token = _OUTCOME_TOKENS.get(outcome, "idle")
    ui.label(outcome).classes("status-pill font-medium").style(
        f"color: rgb(var(--{token})); border-color: rgb(var(--{token}) / 0.6);"
        f" background: rgb(var(--{token}) / 0.12)"
    )


class _RunView:
    """The Run Tests page of one client."""

    def __init__(self, state: AppState) -> None:
        self.state = state
        self.client = ui.context.client
        self.items: list[TestItem] = []
        self.files: set[str] = set()
        self._reading = False
        self.tree: ui.tree | None = None
        self.shown: ActiveRun | None = None
        self.log: ui.log | None = None
        self.elapsed: ui.label | None = None
        self.counts: ui.label | None = None
        self.table: ui.table | None = None
        self.finish: ui.row | None = None
        self.finished_shown = False
        self._suite()
        self._target()
        with ui.row().classes("w-full items-center gap-3"):
            self.launch = ui.button("Launch", on_click=self._launch).classes("btn-primary")
            self.waiting = ui.row().classes("items-center gap-2")
        self.live = ui.column().classes("w-full gap-3")
        state.executor.add_line_listener(self._on_line)
        self.client.on_delete(lambda: state.executor.remove_line_listener(self._on_line))
        self._sync_live()
        ui.timer(_TICK, self._tick)

    # --- suite ------------------------------------------------------------

    def _suite(self) -> None:
        state = self.state
        with ui.card().classes("w-full p-4 gap-3"):
            ui.label("Suite").classes("text-h6")
            with ui.row().classes("w-full items-center gap-2 no-wrap"):
                self.test_dir = ui.input(
                    "Test directory", value=state.settings.test_dir
                ).classes("grow")
                self.test_dir.on_value_change(self._dir_changed)
                ui.button("Browse…", on_click=self._browse).props("outline no-caps")
            available = {n: r.availability() for n, r in state.runners.items()}
            first = next((n for n, why in available.items() if why is None), None)
            options = {n: r.label for n, r in state.runners.items()}
            self.runner = ui.radio(options, value=first).props("inline")
            for option, name in zip(self.runner._props["options"], options):  # noqa: SLF001
                option["disable"] = available[name] is not None
            for n, why in available.items():
                if why is not None:
                    ui.label(f"{state.runners[n].label}: {why}").classes("text-xs muted")
            with ui.row().classes("items-center gap-2"):
                ui.button("Collect", on_click=self._collect).props("outline no-caps")
            self.collected = ui.column().classes("w-full gap-2")

    def _dir_changed(self) -> None:
        self.state.settings.test_dir = self.test_dir.value or ""

    async def _browse(self) -> None:
        start = Path(self.test_dir.value or Path.cwd())
        picker = LocalFilePicker(start, pick_dir=True)
        picked = await picker
        if not picker.is_deleted:
            picker.delete()
        if picked is not None:
            self.test_dir.set_value(str(picked))

    async def _collect(self) -> None:
        runner = self.state.runners.get(self.runner.value)
        test_dir = Path(self.test_dir.value or "").expanduser()
        if runner is None:
            ui.notify("Pick an available runner", type="warning")
            return
        if not test_dir.is_dir():
            ui.notify(f"{test_dir} is not a directory", type="warning")
            return
        self.collected.clear()
        self.tree = None
        try:
            items = await run.io_bound(runner.collect, test_dir)
        except CollectError as exc:
            message = str(exc)
        except subprocess.TimeoutExpired:
            message = "Collection timed out"
        except Exception as exc:  # noqa: BLE001
            message = f"Collection failed: {exc}"
        else:
            message = None
        if self.collected.is_deleted:
            return
        with self.collected:
            if message is not None:
                ui.code(message, language="text").classes("w-full")
            else:
                self._show_tree(items)

    def _show_tree(self, items: list[TestItem]) -> None:
        self.items = items
        if not items:
            ui.label("No tests collected").classes("muted")
            return
        nodes = tree_nodes(items)
        self.files = {n["id"] for n in nodes}
        ui.label(f"{len(items)} tests in {len(nodes)} files").classes("text-sm muted")
        preview = ", ".join(i.nodeid.rsplit("::", 1)[-1] for i in items[:3])
        ui.label(preview + (" …" if len(items) > 3 else "")).classes("text-xs muted")
        with ui.row().classes("items-center gap-2"):
            ui.button("Select all", on_click=lambda: self.tree.tick(sorted(self.files))).props(
                "flat no-caps"
            )
            ui.button("Select none", on_click=lambda: self.tree.untick()).props("flat no-caps")
            ui.input("Filter", on_change=self._filter).props("dense clearable")
        self.tree = ui.tree(nodes, tick_strategy="strict").classes("w-full")
        self.tree.expand()

    def _filter(self, event) -> None:
        if self.tree is not None:
            self.tree.filter = event.value or None

    # --- target -----------------------------------------------------------

    def _target(self) -> None:
        store, settings = self.state.store, self.state.settings
        boards = store.selectable_boards()
        envs = {str(p): p.name for p in store.envs if p not in store.errors}
        board = settings.last_board if settings.last_board in boards else next(iter(boards), None)
        env = settings.last_env if settings.last_env in envs else next(iter(envs), None)
        with ui.card().classes("w-full p-4 gap-3"):
            ui.label("Target").classes("text-h6")
            with ui.row().classes("w-full gap-4"):
                self.board = ui.select(boards, value=board, label="Board").classes("min-w-64")
                self.env = ui.select(envs, value=env, label="Environment").classes("min-w-64")
            with ui.row().classes("gap-4"):
                self.skip_boot = ui.switch("Skip boot")
                self.skip_checks = ui.switch("Skip contingency checks")
            self.extra = ui.input("Extra pytest args").classes("w-full")
            self.names = ui.input("Boardfarm test names").classes("w-full")

    # --- launch -----------------------------------------------------------

    async def _launch(self) -> None:
        state = self.state
        if (reason := state.run_blocked_reason(deployment_ok=True)) is not None:
            ui.notify(reason, type="warning")
            return
        req = self._request()
        if req is None:
            return
        deployment = state.deployment
        if deployment.state is not DeployState.IDLE:
            if not await self._confirm_release(deployment.board or "?"):
                return
            if not await self._release(deployment):
                return
        # Re-checked: another tab may have deployed or launched meanwhile.
        if (reason := state.run_blocked_reason()) is not None:
            ui.notify(reason, type="warning")
            return
        try:
            run_ = await state.executor.start(req)
        except RunBusy:
            ui.notify("A test run is already active", type="warning")
            return
        except RunStartError as exc:
            ui.notify(str(exc), type="negative")
            return
        state.settings.last_board, state.settings.last_env = req.board, req.env_path
        if not self.client.is_deleted:
            self._show(run_)

    def _request(self) -> LaunchRequest | None:
        state = self.state
        if self.runner.value is None:
            ui.notify("No test runner is available", type="warning")
            return None
        board, env = self.board.value, self.env.value
        if not board or not env:
            ui.notify("Pick a board and an environment", type="warning")
            return None
        test_dir = Path(self.test_dir.value or "").expanduser()
        if not test_dir.is_dir():
            ui.notify(f"{test_dir} is not a directory", type="warning")
            return None
        try:
            extra = shlex.split(self.extra.value or "")
        except ValueError as exc:
            ui.notify(f"Extra pytest args: {exc}", type="negative")
            return None
        try:
            inventory = state.store.inventory_payload(board)
            env_data = state.store.env_data(Path(env))
        except (KeyError, ValueError) as exc:
            ui.notify(f"Cannot run {board}: {exc}", type="negative")
            return None
        ticked = list(self.tree.props.get("ticked", [])) if self.tree is not None else []
        return LaunchRequest(
            runner=self.runner.value,
            board=board,
            inventory=inventory,
            env=env_data,
            env_path=env,
            inventory_paths=[str(p) for p in state.store.inventories],
            test_dir=test_dir,
            selected=selection(ticked, self.files),
            test_names=(self.names.value or "").strip(),
            extra_args=extra,
            skip_boot=bool(self.skip_boot.value),
            skip_contingency_checks=bool(self.skip_checks.value),
        )

    async def _release(self, deployment: Deployment) -> bool:
        """Release the deployment and wait until it is gone.

        A boot step in progress is never interrupted: the release waits for it.

        :return: False, after notifying, when the release failed
        """
        booting = deployment.state is DeployState.BOOTING or deployment.release_pending
        self.launch.disable()
        with self.waiting:
            ui.spinner(size="sm")
            ui.label(
                "Waiting for the current boot step to finish…"
                if booting
                else "Releasing the board…"
            ).classes("muted")
        try:
            await deployment.release()
            await deployment.wait_idle()
        except Exception as exc:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            ui.notify(f"Could not release the board: {exc}", type="negative")
            return False
        finally:
            if not self.client.is_deleted:
                self.waiting.clear()
                self.launch.enable()
        return True

    async def _stop(self) -> None:
        try:
            await self.state.executor.stop()
        except Exception as exc:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            ui.notify(f"Could not stop the run: {exc}", type="negative")

    async def _confirm_release(self, board: str) -> bool:
        with ui.dialog() as dialog, ui.card().classes("p-5 gap-3"):
            ui.label(f"Board {board} is deployed in Interact. Release it and run?")
            with ui.row().classes("w-full justify-end gap-2"):
                ui.button("Cancel", on_click=lambda: dialog.submit(False)).props("flat")
                ui.button("Release and run", on_click=lambda: dialog.submit(True))
        answer = await dialog
        if not dialog.is_deleted:
            dialog.delete()
        return bool(answer)

    # --- live view --------------------------------------------------------

    def _current(self) -> ActiveRun | None:
        return self.state.executor.active or self.state.executor.last

    def _sync_live(self) -> None:
        run_ = self._current()
        if run_ is not self.shown:
            self._show(run_)

    def _on_line(self, line: str) -> None:
        if self.client.is_deleted:
            self.state.executor.remove_line_listener(self._on_line)
            return
        if self.log is not None and self.shown is self.state.executor.active:
            self.log.push(line)

    def _show(self, run_: ActiveRun | None) -> None:
        """(Re)build the live section for ``run_``: buffered lines, then the listener."""
        self.shown = run_
        self.log = self.table = self.finish = self.elapsed = self.counts = None
        self.finished_shown = False
        self.live.clear()
        if run_ is None:
            return
        with self.live, ui.card().classes("w-full p-4 gap-3"):
            with ui.row().classes("w-full items-center gap-3"):
                ui.label(f"Run {run_.record.run_id}").classes("text-h6")
                self.elapsed = ui.label().classes("muted")
                self.counts = ui.label().classes("muted")
                ui.space()
                stop = ui.button("Stop", on_click=self._stop).props("outline no-caps")
                stop.bind_visibility_from(self, "finished_shown", backward=lambda v: not v)
            self.finish = ui.row().classes("items-center gap-3")
            self.table = ui.table(
                columns=_TABLE_COLUMNS, rows=[], row_key="test"
            ).classes("w-full")
            with collapsible(self.state.settings, "run-log", "Output"):
                self.log = ui.log(max_lines=_LOG_LINES).classes(
                    "w-full h-64 console-panel font-mono text-xs rounded p-2"
                )
            for line in run_.lines:
                self.log.push(line)
        self._update(run_)

    def _update(self, run_: ActiveRun) -> None:
        rec = run_.record
        end = rec.finished_at if rec.finished_at is not None else time.time()
        if self.elapsed is not None:
            self.elapsed.set_text(f"{max(end - rec.started_at, 0):.0f} s")
        if rec.outcome is not None and not self.finished_shown and self.finish is not None:
            self.finished_shown = True
            self.finish.clear()
            with self.finish:
                _outcome_chip(rec.outcome)
                ui.link("Open result", pages.RESULT.format(run_id=rec.run_id))

    async def _refresh_states(self, run_: ActiveRun) -> None:
        """Re-read the progress file off the loop; skipped while a read is pending."""
        if self._reading:
            return
        self._reading = True
        try:
            states = await run.io_bound(test_states, run_.run_dir / "progress.jsonl")
        finally:
            self._reading = False
        if self.shown is not run_ or self.client.is_deleted:
            return
        if self.counts is not None:
            counted = Counter(states.values())
            self.counts.set_text(
                ", ".join(f"{counted[s]} {s}" for s in _STATE_ORDER if counted[s]) or "no tests yet"
            )
        if self.table is not None:
            rows = [{"test": n, "state": s} for n, s in states.items()]
            if rows != self.table.rows:
                self.table.rows = rows

    async def _tick(self) -> None:
        run_ = self._current()
        if run_ is not self.shown:
            self._show(run_)
            run_ = self.shown
        elif run_ is not None:
            self._update(run_)
        if run_ is not None:
            await self._refresh_states(run_)


def page() -> None:
    """Build the Run Tests page."""
    with frame(pages.RUN):
        ui.label("Run Tests").classes("text-h4")
        _RunView(get_state())
