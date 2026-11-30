"""Run one test subprocess at a time, streaming its output and recording it."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import os
import signal
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from pytest_boardfarm3.api.results import junit_counts, read_progress

from boardfarm_ui.runners.base import RunSpec, TestRunner
from boardfarm_ui.runs import RunRecord, new_run_dir, write_record

_MAX_LINES = 5000


class RunBusy(RuntimeError):
    """A test run is already active."""


class RunStartError(RuntimeError):
    """The test run could not be started."""


@dataclass
class LaunchRequest:
    """Everything the user chose for a test run."""

    __test__ = False

    runner: str
    board: str
    inventory: dict
    env: dict
    env_path: str
    inventory_paths: list[str]
    test_dir: Path
    selected: list[str]
    test_names: str = ""
    extra_args: list[str] = field(default_factory=list)
    skip_boot: bool = False


@dataclass
class ActiveRun:
    """A test run in progress or just finished."""

    run_dir: Path
    record: RunRecord
    pgid: int = 0
    lines: collections.deque[str] = field(
        default_factory=lambda: collections.deque(maxlen=_MAX_LINES)
    )
    done: asyncio.Event = field(default_factory=asyncio.Event)


class TestRunExecutor:
    """Start, stream, stop and record test runs."""

    __test__ = False

    def __init__(self, results_dir: Path, runners: Mapping[str, TestRunner]) -> None:
        self._results_dir = results_dir
        self._runners = runners
        self.active: ActiveRun | None = None
        self.last: ActiveRun | None = None
        self._listeners: list[Callable[[str], None]] = []
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None

    def add_line_listener(self, cb: Callable[[str], None]) -> None:
        """Call ``cb`` with every output line."""
        self._listeners.append(cb)

    def remove_line_listener(self, cb: Callable[[str], None]) -> None:
        """Stop calling ``cb``."""
        with contextlib.suppress(ValueError):
            self._listeners.remove(cb)

    async def start(self, req: LaunchRequest) -> ActiveRun:
        """Start a run.

        :raises RunBusy: if a run is active
        :raises RunStartError: if the runner is unavailable or files can't be written
        """
        if self.active is not None:
            msg = "a test run is already active"
            raise RunBusy(msg)
        runner = self._runners.get(req.runner)
        if runner is None:
            msg = f"unknown runner {req.runner!r}"
            raise RunStartError(msg)
        if (reason := runner.availability()) is not None:
            msg = f"runner {req.runner!r} is {reason}"
            raise RunStartError(msg)
        try:
            run_dir = new_run_dir(self._results_dir, req.board)
        except OSError as exc:
            msg = f"cannot create results directory: {exc}"
            raise RunStartError(msg) from exc
        record = RunRecord(
            run_id=run_dir.name, runner=req.runner, board=req.board,
            env_path=req.env_path, inventory_paths=list(req.inventory_paths),
            test_dir=str(req.test_dir), selected=list(req.selected),
            test_names=req.test_names, extra_args=list(req.extra_args),
            skip_boot=req.skip_boot, started_at=time.time(),
        )
        try:
            inv_file, env_file = run_dir / "inventory.json", run_dir / "env.json"
            inv_file.write_text(json.dumps(req.inventory, indent=2), encoding="utf-8")
            env_file.write_text(json.dumps(req.env, indent=2), encoding="utf-8")
            write_record(run_dir, record)
            spec = RunSpec(
                board=req.board, inventory_file=inv_file, env_file=env_file,
                test_dir=req.test_dir, selected=list(req.selected),
                test_names=req.test_names, extra_args=list(req.extra_args),
                skip_boot=req.skip_boot,
            )
            argv, env = runner.build(spec, run_dir)
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=req.test_dir, env=env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            msg = f"cannot start test run: {exc}"
            raise RunStartError(msg) from exc
        run = ActiveRun(run_dir=run_dir, record=record, pgid=proc.pid)
        self.active, self._proc = run, proc
        self._task = asyncio.create_task(self._pump(run, proc, runner))
        return run

    async def _pump(
        self, run: ActiveRun, proc: asyncio.subprocess.Process, runner: TestRunner
    ) -> None:
        assert proc.stdout is not None  # noqa: S101
        try:
            with (run.run_dir / "stdout.log").open("w", encoding="utf-8") as log:
                async for raw in proc.stdout:
                    line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                    log.write(line + "\n")
                    log.flush()
                    run.lines.append(line)
                    for cb in list(self._listeners):
                        with contextlib.suppress(Exception):
                            cb(line)
            await proc.wait()
        finally:
            rec = run.record
            rec.exit_code = proc.returncode
            rec.finished_at = time.time()
            rec.outcome = runner.final_outcome(
                proc.returncode if proc.returncode is not None else -1,
                cancelled=rec.cancelled,
            )
            rec.counts = (
                junit_counts(run.run_dir / "junit.xml")
                or read_progress(run.run_dir / "progress.jsonl").counts
            )
            with contextlib.suppress(OSError):
                write_record(run.run_dir, rec)
            self.last, self.active, self._proc = run, None, None
            run.done.set()

    async def stop(self, grace: float = 10.0) -> None:
        """Terminate the active run's process group, SIGKILL after ``grace``."""
        run = self.active
        if run is None:
            return
        run.record.cancelled = True
        with contextlib.suppress(ProcessLookupError):
            os.killpg(run.pgid, signal.SIGTERM)
        try:
            await asyncio.wait_for(asyncio.shield(run.done.wait()), grace)
        except asyncio.TimeoutError:
            pass
        else:
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(run.pgid, signal.SIGKILL)
        await run.done.wait()

    async def wait(self) -> None:
        """Wait until the active run, if any, finishes."""
        if self.active is not None:
            await self.active.done.wait()
