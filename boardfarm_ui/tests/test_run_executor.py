import json
import subprocess

import pytest

from boardfarm_ui.run_executor import RunBusy, RunStartError, TestRunExecutor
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
