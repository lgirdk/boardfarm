import asyncio
import contextlib
import json
import os
import signal
import subprocess

import pytest

from boardfarm_ui.run_executor import ActiveRun, RunBusy, RunStartError, TestRunExecutor
from boardfarm_ui.runners import default_runners
from boardfarm_ui.runs import read_record
from tests.fakes import FakeRunner, req, wait_for_line

TestRunExecutor.__test__ = False


async def test_run_streams_and_records(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner("print('hello'); print('world')")})
    seen = []
    ex.add_line_listener(seen.append)
    run = await ex.start(req(tmp_path, runner="fake"))
    await ex.wait()
    assert seen == ["hello", "world"]
    assert (run.run_dir / "stdout.log").read_text().splitlines() == ["hello", "world"]
    rec = read_record(run.run_dir)
    assert rec.exit_code == 0 and rec.outcome == "passed" and rec.finished_at
    assert json.loads((run.run_dir / "inventory.json").read_text()) == req(tmp_path).inventory
    assert ex.active is None
    assert ex.last is run


async def test_second_start_is_busy(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner("import time; time.sleep(5)")})
    await ex.start(req(tmp_path, runner="fake"))
    with pytest.raises(RunBusy):
        await ex.start(req(tmp_path, runner="fake"))
    await ex.stop(grace=1)


async def test_stop_kills_process_group_ignoring_sigterm(tmp_path):
    script = ("import signal,subprocess,time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
              "subprocess.Popen(['sleep','60']); print('ready', flush=True); time.sleep(60)")
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner(script)})
    run = await ex.start(req(tmp_path, runner="fake"))
    await wait_for_line(run, "ready")
    await ex.stop(grace=0.5)
    rec = read_record(run.run_dir)
    assert rec.cancelled and rec.outcome == "cancelled"
    assert subprocess.run(["pgrep", "-g", str(run.pgid)], capture_output=True).stdout == b""


async def test_unavailable_runner_refused(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", default_runners())
    with pytest.raises(RunStartError, match="not available"):
        await ex.start(req(tmp_path, runner="robot"))


async def test_start_unwritable_results_dir(tmp_path):
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        ex = TestRunExecutor(ro / "res", {"fake": FakeRunner("pass")})
        with pytest.raises(RunStartError):
            await ex.start(req(tmp_path, runner="fake"))
    finally:
        ro.chmod(0o700)


async def test_huge_line_is_streamed_and_run_finishes(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner("print('x' * 70000); print('end')")})
    run = await ex.start(req(tmp_path, runner="fake"))
    await asyncio.wait_for(ex.wait(), 10)
    assert [len(x) for x in run.lines] == [70000, 3]
    assert read_record(run.run_dir).outcome == "passed"


async def test_concurrent_starts_exactly_one_wins(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner("import time; time.sleep(5)")})
    try:
        results = await asyncio.gather(
            ex.start(req(tmp_path, runner="fake")),
            ex.start(req(tmp_path, runner="fake")),
            return_exceptions=True,
        )
        assert sum(isinstance(r, RunBusy) for r in results) == 1
        assert sum(isinstance(r, ActiveRun) for r in results) == 1
    finally:
        await ex.stop(grace=1)


async def test_grandchild_holding_stdout_does_not_block_finish(tmp_path):
    script = "import subprocess; subprocess.Popen(['sleep','60']); print('bye')"
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner(script)})
    run = await ex.start(req(tmp_path, runner="fake"))
    await asyncio.wait_for(ex.wait(), 8)
    assert read_record(run.run_dir).outcome == "passed"
    assert subprocess.run(["pgrep", "-g", str(run.pgid)], capture_output=True).stdout == b""


async def test_stop_is_bounded_with_setsid_straggler_holding_pipe(tmp_path):
    script = ("import subprocess,time;"
              "p = subprocess.Popen(['sleep','60'], start_new_session=True);"
              "print('straggler', p.pid, flush=True); print('ready', flush=True); time.sleep(60)")
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner(script)})
    run = await ex.start(req(tmp_path, runner="fake"))
    straggler = None
    try:
        await wait_for_line(run, "ready")
        straggler = next(int(x.split()[1]) for x in run.lines if x.startswith("straggler "))
        await asyncio.wait_for(ex.stop(grace=0.5), 8)
        assert read_record(run.run_dir).outcome == "cancelled"
    finally:
        if straggler is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(straggler, signal.SIGKILL)
        else:
            await ex.stop(grace=0.5)


class _BrokenBuild(FakeRunner):
    def build(self, spec, run_dir):
        raise RuntimeError("bad argv")


class _MissingBinary(FakeRunner):
    def build(self, spec, run_dir):
        return [str(run_dir / "no-such-binary")], {}


@pytest.mark.parametrize("runner", [_BrokenBuild(), _MissingBinary()])
async def test_start_failure_records_error(tmp_path, runner):
    ex = TestRunExecutor(tmp_path / "res", {"fake": runner})
    with pytest.raises(RunStartError, match="cannot start test run"):
        await ex.start(req(tmp_path, runner="fake"))
    (run_dir,) = list((tmp_path / "res").iterdir())
    rec = read_record(run_dir)
    assert rec.outcome == "error" and rec.finished_at
    assert ex.active is None and not ex.busy


async def test_busy_while_starting_and_running(tmp_path):
    seen = []

    class Spy(FakeRunner):
        def build(self, spec, run_dir):
            seen.append(ex.busy)
            return super().build(spec, run_dir)

    ex = TestRunExecutor(tmp_path / "res", {"fake": Spy("import time; time.sleep(5)")})
    assert not ex.busy and ex.active_run_id is None
    run = await ex.start(req(tmp_path, runner="fake"))
    assert seen == [True] and ex.busy and ex.active_run_id == run.run_dir.name
    await ex.stop(grace=1)
    assert not ex.busy and ex.active_run_id is None


async def test_record_keeps_skip_contingency_checks(tmp_path):
    ex = TestRunExecutor(tmp_path / "res", {"fake": FakeRunner("pass")})
    request = req(tmp_path, runner="fake")
    request.skip_contingency_checks = True
    run = await ex.start(request)
    await ex.wait()
    assert read_record(run.run_dir).skip_contingency_checks is True
