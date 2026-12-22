"""Run one test subprocess at a time, streaming its output and recording it."""

from __future__ import annotations

import asyncio
import collections
import contextlib
import json
import os
import signal
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from pytest_boardfarm3.api.results import junit_counts, read_progress

from boardfarm_ui.runners.base import RunSpec, TestRunner
from boardfarm_ui.runs import RunRecord, new_run_dir, write_record

_MAX_LINES = 5000
_DRAIN_SECONDS = 1.5

logger = logging.getLogger(__name__)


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
    skip_contingency_checks: bool = False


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
        self._starting = False

    @property
    def busy(self) -> bool:
        """True while a run is active or being started."""
        return self.active is not None or self._starting

    @property
    def active_run_id(self) -> str | None:
        """The active run's id (its directory name), or None."""
        return self.active.run_dir.name if self.active is not None else None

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
        :raises RunStartError: if the runner is unavailable, files can't be
            written or the process can't be spawned; once the run directory
            exists its record is then written with outcome ``error``
        """
        if self.busy:
            msg = "a test run is already active"
            raise RunBusy(msg)
        self._starting = True
        try:
            return await self._start(req)
        finally:
            self._starting = False

    async def _start(self, req: LaunchRequest) -> ActiveRun:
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
            skip_boot=req.skip_boot, skip_contingency_checks=req.skip_contingency_checks,
            started_at=time.time(),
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
                skip_contingency_checks=req.skip_contingency_checks,
            )
            argv, env = runner.build(spec, run_dir)
            proc = await asyncio.create_subprocess_exec(
                *argv, cwd=req.test_dir, env=env,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                start_new_session=True,
            )
        except Exception as exc:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            record.outcome, record.finished_at = "error", time.time()
            try:
                write_record(run_dir, record)
            except OSError:
                logger.exception("cannot write %s", run_dir / "run.json")
            msg = f"cannot start test run: {exc}"
            raise RunStartError(msg) from exc
        run = ActiveRun(run_dir=run_dir, record=record, pgid=proc.pid)
        self.active, self._proc = run, proc
        self._task = asyncio.create_task(self._pump(run, proc, runner))
        return run

    async def _read(self, run: ActiveRun, proc: asyncio.subprocess.Process) -> None:
        """Copy output to the log, the line buffer and the listeners until EOF."""
        assert proc.stdout is not None  # noqa: S101
        log = None
        try:
            log = (run.run_dir / "stdout.log").open("w", encoding="utf-8")  # noqa: SIM115
        except OSError:
            logger.exception("cannot open stdout.log; output will not be saved")
        pending = b""
        try:
            while chunk := await proc.stdout.read(65536):
                *lines, pending = (pending + chunk).split(b"\n")
                for raw in lines:
                    log = self._emit(run, log, raw)
            if pending:
                log = self._emit(run, log, pending)
        finally:
            if log is not None:
                log.close()

    def _emit(self, run: ActiveRun, log: TextIO | None, raw: bytes) -> TextIO | None:
        line = raw.decode("utf-8", errors="replace").rstrip("\r")
        if log is not None:
            try:
                log.write(line + "\n")
                log.flush()
            except OSError:
                logger.exception("cannot write stdout.log; dropping further log output")
                log = None
        run.lines.append(line)
        for cb in list(self._listeners):
            try:
                cb(line)
            except Exception:
                logger.exception("line listener failed; removing it")
                self.remove_line_listener(cb)
        return log

    @staticmethod
    def _killpg(pgid: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)

    async def _pump(
        self, run: ActiveRun, proc: asyncio.subprocess.Process, runner: TestRunner
    ) -> None:
        reader = asyncio.create_task(self._read(run, proc))
        try:
            reader.add_done_callback(
                lambda t: self._killpg(run.pgid)
                if not t.cancelled() and t.exception() is not None
                else None
            )
            await proc.wait()
            # Bounded drain: a descendant may hold the pipe open after the exit.
            await asyncio.wait({reader}, timeout=_DRAIN_SECONDS)
            if not reader.done():
                self._killpg(run.pgid)
                await asyncio.wait({reader}, timeout=_DRAIN_SECONDS)
            if not reader.done():
                reader.cancel()
                await asyncio.wait({reader}, timeout=_DRAIN_SECONDS)
            if not reader.cancelled() and reader.done() and reader.exception():
                logger.error("output reader failed", exc_info=reader.exception())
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
            try:
                write_record(run.run_dir, rec)
            except OSError:
                logger.exception("cannot write %s", run.run_dir / "run.json")
            self.last = run
            if self.active is run:
                self.active, self._proc = None, None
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
        await asyncio.wait_for(run.done.wait(), 10)

    async def wait(self) -> None:
        """Wait until the active run, if any, finishes."""
        if self.active is not None:
            await self.active.done.wait()
