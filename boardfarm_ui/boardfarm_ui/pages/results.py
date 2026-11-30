"""Results pages: the list of runs and one run's detail."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from nicegui import run, ui

from boardfarm_ui import pages
from boardfarm_ui.app import frame
from boardfarm_ui.runs import (
    RunRecord,
    delete_run,
    junit_cases,
    list_runs,
    read_record,
    shown_outcome,
)
from boardfarm_ui.state import get_state

STDOUT_TAIL_LINES = 2000
STDOUT_TAIL_BYTES = 1_000_000  # read at most this much from the end of stdout.log
CONSOLE_LOG_BYTES = 200_000  # a console log is shown as its last 200 KB
_COUNTS = ("passed", "failed", "error", "skipped")
_OUTCOME_COLOR = {"passed": "positive", "failed": "negative", "error": "negative",
                  "cancelled": "warning", "interrupted": "warning", "skipped": "grey"}


def _when(ts: object) -> str:
    if not isinstance(ts, (int, float)) or isinstance(ts, bool) or not ts:
        return "-"
    try:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")  # noqa: DTZ006
    except (OverflowError, OSError, ValueError):
        return "-"


def _count(record: RunRecord, key: str) -> int:
    counts = record.counts if isinstance(record.counts, dict) else {}
    value = counts.get(key, 0)
    return value if isinstance(value, int) else 0


def _tail_text(path: Path, max_bytes: int, max_lines: int | None = None) -> str | None:
    """Last ``max_bytes`` of a text file (and at most ``max_lines`` lines); None if unreadable."""
    try:
        with path.open("rb") as handle:
            size = handle.seek(0, 2)
            handle.seek(max(0, size - max_bytes))
            data = handle.read(max_bytes)
            truncated = size > max_bytes
    except OSError:
        return None
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if truncated and lines:
        lines = lines[1:]  # the first line is probably cut in the middle
    if max_lines is not None:
        lines = lines[-max_lines:]
    return "\n".join(lines)


def _run_dir(results_dir: Path, run_id: str) -> Path | None:
    """The run directory for ``run_id``, or None unless it is a direct child."""
    candidate = (results_dir / run_id).resolve()
    if candidate.parent != results_dir.resolve() or not candidate.is_dir():
        return None
    return candidate


def _load_detail(results_dir: Path, run_id: str) -> dict | None:
    run_dir = _run_dir(results_dir, run_id)
    record = read_record(run_dir) if run_dir else None
    if run_dir is None or record is None:
        return None
    logs_dir = run_dir / "console-logs"
    try:
        console = sorted(p.name for p in logs_dir.iterdir() if p.is_file())
    except OSError:
        console = []
    return {
        "record": record,
        "cases": junit_cases(run_dir / "junit.xml"),
        "stdout": _tail_text(run_dir / "stdout.log", STDOUT_TAIL_BYTES, STDOUT_TAIL_LINES),
        "console": console,
        "has_report": (run_dir / "report.html").is_file(),
    }


def _console_tail(results_dir: Path, run_id: str, name: str) -> str | None:
    """Last bytes of one console log; the name must be a plain file name in the run."""
    run_dir = _run_dir(results_dir, run_id)
    if run_dir is None or Path(name).name != name:
        return None
    return _tail_text(run_dir / "console-logs" / name, CONSOLE_LOG_BYTES)


@contextmanager
def _table(headers: tuple[str, ...]) -> Iterator[None]:
    """An HTML table (cells are real elements so they are visible to UI tests)."""
    with ui.element("table").classes("w-full text-left results-table"):
        with ui.element("thead"), ui.element("tr"):
            for header in headers:
                with ui.element("th").classes("text-left muted p-2"):
                    ui.label(header)
        with ui.element("tbody"):
            yield


def _short(text: str, limit: int = 500) -> str:
    return text if len(text) <= limit else text[:limit] + "..."


def _cell(text: object) -> None:
    with ui.element("td").classes("p-2"):
        ui.label(str(text))


def _outcome_chip(text: str) -> None:
    ui.chip(text, color=_OUTCOME_COLOR.get(text, "primary")).props("dense")


async def page() -> None:
    """Build the Results list page."""
    state = get_state()
    runs = await run.io_bound(list_runs, state.results_dir)
    active = state.executor.active_run_id
    with frame(pages.RESULTS):
        with ui.row().classes("w-full items-center"):
            ui.label("Runs").classes("text-h4")
            ui.space()
            ui.button("Refresh", icon="refresh", on_click=ui.navigate.reload).props("flat")
        if not runs:
            ui.label("No runs yet").classes("muted")
            return
        headers = ("Date", "Runner", "Board", "Test dir", "Outcome",
                   "Passed", "Failed", "Error", "Skipped")
        with _table(headers):
            for path, rec in runs:
                href = pages.RESULT.format(run_id=path.name)
                with ui.element("tr").classes("cursor-pointer").on(
                        "click", lambda _=None, h=href: ui.navigate.to(h)):
                    for text in (_when(rec.started_at), rec.runner, rec.board, rec.test_dir):
                        _cell(text)
                    with ui.element("td"):
                        _outcome_chip(shown_outcome(rec.outcome, running=path.name == active))
                    for key in _COUNTS:
                        _cell(_count(rec, key))


def _header(record: RunRecord, outcome: str) -> None:
    with ui.row().classes("items-center gap-3"):
        ui.label(record.board).classes("text-h4")
        _outcome_chip(outcome)
    facts = [
        ("Runner", record.runner),
        ("Started", _when(record.started_at)),
        ("Finished", _when(record.finished_at)),
        ("Test dir", record.test_dir),
        ("Tests", ", ".join(record.selected) or "all"),
        ("Test names", record.test_names or "-"),
        ("Extra args", " ".join(record.extra_args) or "-"),
        ("Counts", " · ".join(f"{k} {_count(record, k)}" for k in _COUNTS)),
    ]
    with ui.card().classes("w-full p-5 gap-1"):
        for key, value in facts:
            with ui.row().classes("gap-3 no-wrap"):
                ui.label(key).classes("muted w-28")
                ui.label(str(value)).classes("break-all")


async def detail_page(run_id: str) -> None:
    """Build the detail page of one run."""
    state = get_state()
    results_dir = state.results_dir
    detail = await run.io_bound(_load_detail, results_dir, run_id)
    with frame(pages.RESULTS):
        if detail is None:
            ui.label("Run not found").classes("text-h5")
            ui.link("Back to runs", pages.RESULTS)
            return
        record: RunRecord = detail["record"]
        ui.link("Back to runs", pages.RESULTS)
        running = state.executor.active_run_id == run_id
        _header(record, shown_outcome(record.outcome, running=running))

        def is_active() -> bool:
            if state.executor.active_run_id == run_id:
                ui.notify("Stop the run first", type="warning")
                return True
            return False

        def ask_delete() -> None:
            if not is_active():
                confirm.open()

        with ui.row().classes("gap-3"):
            if detail["has_report"]:
                ui.link("Open HTML report", f"/results-files/{run_id}/report.html",
                        new_tab=True)
            ui.button("Delete run", icon="delete", color="negative",
                      on_click=ask_delete).props("flat")
        with ui.dialog() as confirm, ui.card():
            ui.label(f"Delete run {run_id}?")
            with ui.row():
                ui.button("Cancel", on_click=confirm.close).props("flat")

                async def do_delete() -> None:
                    if is_active():
                        confirm.close()
                        return
                    try:
                        await run.io_bound(delete_run, results_dir, run_id)
                    except (OSError, ValueError) as exc:
                        confirm.close()
                        ui.notify(f"Could not delete run: {exc}", type="negative")
                        return
                    ui.navigate.to(pages.RESULTS)

                ui.button("Confirm delete", color="negative", on_click=do_delete)

        ui.label("Tests").classes("text-h6")
        if detail["cases"]:
            with _table(("Class", "Name", "Outcome", "Duration", "Message")):
                for c in detail["cases"]:
                    with ui.element("tr"):
                        _cell(c.classname)
                        _cell(c.name)
                        with ui.element("td"):
                            _outcome_chip(c.outcome)
                        _cell(f"{c.duration:.2f}s")
                        _cell(_short(c.message))
        else:
            ui.label("No test results (junit.xml missing or unreadable)").classes("muted")

        with ui.expansion("stdout.log", icon="article").classes("w-full"):
            if detail["stdout"] is None:
                ui.label("No stdout.log").classes("muted")
            else:
                ui.label(f"Last {STDOUT_TAIL_LINES} lines").classes("muted text-xs")
                log = ui.log(max_lines=STDOUT_TAIL_LINES).classes("w-full h-96")
                for line in detail["stdout"].splitlines():
                    log.push(line)

        ui.label("Console logs").classes("text-h6")
        if not detail["console"]:
            ui.label("No console logs").classes("muted")
        with ui.dialog() as viewer, ui.card().classes("w-full max-w-screen-lg"):
            viewer_title = ui.label().classes("text-h6")
            ui.label(f"Showing at most the last {CONSOLE_LOG_BYTES // 1000} KB"
                     ).classes("muted text-xs")
            viewer_log = ui.log(max_lines=5000).classes("w-full h-96")
            ui.button("Close", on_click=viewer.close).props("flat")

        async def view(name: str) -> None:
            text = await run.io_bound(_console_tail, results_dir, run_id, name)
            viewer_title.set_text(name)
            viewer_log.clear()
            for line in (text if text is not None else "Cannot read this file").splitlines():
                viewer_log.push(line)
            viewer.open()

        for name in detail["console"]:
            ui.button(name, icon="description",
                      on_click=lambda _=None, n=name: view(n)).props("flat no-caps")
