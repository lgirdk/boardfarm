"""Run Tests page: suite, collect, launch, live view."""

import asyncio
import threading
import time

import pytest
from nicegui import ui

from boardfarm_ui.deployment import Deployment, DeployState
from boardfarm_ui.run_executor import TestRunExecutor
from boardfarm_ui.pages.run_tests import selection
from boardfarm_ui.runners.base import CollectError
from boardfarm_ui.state import get_state
from tests.fakes import FakeRunner, FakeRuntime, fake_deploy_request


_RETRIES = 100  # the 1 s tick and subprocesses need real time


async def wait_until(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail("condition not met within the timeout")
        await asyncio.sleep(0.02)


def _use_fake(script="pass"):
    st = get_state()
    st.runners["pytest"] = FakeRunner(script)
    st.executor = TestRunExecutor(st.results_dir, st.runners)
    return st


async def test_robot_shown_disabled(user):
    await user.open("/run")
    await user.should_see("not available yet")


async def test_collect_real_suite_lists_tests(user, tmp_path):
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "test_a.py").write_text("def test_one(): pass\n")
    await user.open("/run")
    user.find("Test directory").type(str(suite))
    user.find("Collect").click()
    await user.should_see("test_one", retries=_RETRIES)


async def test_collect_error_shown(user, tmp_path):
    class Bad(FakeRunner):
        def collect(self, test_dir):
            raise CollectError("boom collecting")

    get_state().runners["pytest"] = Bad()
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Collect").click()
    await user.should_see("boom collecting", retries=_RETRIES)


async def test_collect_timeout_shown(user, tmp_path):
    import subprocess

    class Slow(FakeRunner):
        def collect(self, test_dir):
            raise subprocess.TimeoutExpired("pytest", 120)

    get_state().runners["pytest"] = Slow()
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Collect").click()
    await user.should_see("timed out", retries=_RETRIES)


async def test_launch_streams_and_links_result(user, loaded_store, tmp_path):
    _use_fake("print('hello from run')")
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("hello from run", retries=_RETRIES)
    await user.should_see("passed", retries=_RETRIES)
    await user.should_see("Open result", retries=_RETRIES)


async def test_launch_while_deployed_asks_to_release(user, loaded_store, tmp_path):
    st = _use_fake()
    st.deployment = Deployment(lambda o: FakeRuntime())
    await st.deployment.deploy(fake_deploy_request(tmp_path))
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("Release and run")
    user.find("Release and run").click()
    await user.should_see("passed", retries=_RETRIES)
    assert st.deployment.state is DeployState.IDLE


async def test_cancel_release_dialog_does_not_launch(user, loaded_store, tmp_path):
    st = _use_fake()
    st.deployment = Deployment(lambda o: FakeRuntime())
    await st.deployment.deploy(fake_deploy_request(tmp_path))
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("Release and run")
    user.find("Cancel").click()
    await asyncio.sleep(0.2)
    assert st.executor.active is None and st.executor.last is None
    assert st.deployment.state is not DeployState.IDLE


async def test_reopen_shows_existing_lines_and_stop(user, loaded_store, tmp_path):
    st = _use_fake("import time; print('early line', flush=True); time.sleep(60)")
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("early line", retries=_RETRIES)
    await user.open("/run")
    await user.should_see("early line", retries=_RETRIES)
    user.find("Stop").click()
    await wait_until(lambda: st.executor.active is None)
    await user.should_see("cancelled", retries=_RETRIES)


async def test_line_listener_removed_with_client(user, loaded_store, tmp_path):
    st = _use_fake()
    await user.open("/run")
    assert len(st.executor._listeners) == 1
    user.client.delete()  # what a closed tab does
    assert not st.executor._listeners


def test_selection_dedups_and_whole_files():
    files = {"a.py", "b.py"}
    assert selection([], files) == []  # nothing ticked: whole suite
    assert selection(["a.py"], files) == ["a.py"]
    assert selection(["a.py::t1", "a.py", "a.py::t2"], files) == ["a.py"]
    assert selection(["a.py::t1", "b.py::t2"], files) == ["a.py::t1", "b.py::t2"]
    assert selection(["a.py::t1", "b.py"], files) == ["b.py", "a.py::t1"]


class _Spy(TestRunExecutor):
    requests: list = []

    async def start(self, req):
        self.requests.append(req)
        return await super().start(req)


async def test_launch_passes_options_and_selection(user, loaded_store, tmp_path):
    st = get_state()
    st.runners["pytest"] = FakeRunner()
    st.executor = _Spy(st.results_dir, st.runners)
    st.executor.requests = []
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Collect").click()
    await user.should_see("2 tests", retries=_RETRIES)
    tree = user.find(ui.tree).elements.pop()
    tree.tick(["test_fake.py::test_beta"])
    user.find("Extra pytest args").type("-k 'a b' -x")
    user.find("Boardfarm test names").type(" t1 ")
    user.find("Skip boot").click()
    user.find("Skip contingency checks").click()
    user.find("Launch").click()
    await user.should_see("passed", retries=_RETRIES)
    (req,) = st.executor.requests
    assert req.skip_contingency_checks is True
    assert req.selected == ["test_fake.py::test_beta"]
    assert req.extra_args == ["-k", "a b", "-x"]
    assert req.test_names == "t1"
    assert req.skip_boot is True
    assert req.runner == "pytest"


async def test_launch_whole_suite_when_nothing_ticked(user, loaded_store, tmp_path):
    st = get_state()
    st.runners["pytest"] = FakeRunner()
    st.executor = _Spy(st.results_dir, st.runners)
    st.executor.requests = []
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("passed", retries=_RETRIES)
    assert st.executor.requests[0].selected == []


async def test_launch_while_run_active_does_not_release(user, loaded_store, tmp_path):
    st = _use_fake("import time; time.sleep(60)")
    st.deployment = Deployment(lambda o: FakeRuntime())
    await st.deployment.deploy(fake_deploy_request(tmp_path))
    from tests.fakes import req

    await st.executor.start(req(tmp_path, "pytest"))
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("already active", retries=_RETRIES)
    assert st.deployment.state is not DeployState.IDLE
    await st.executor.stop(grace=1)


async def test_release_failure_notifies(user, loaded_store, tmp_path):
    st = _use_fake()
    st.deployment = Deployment(lambda o: FakeRuntime())
    await st.deployment.deploy(fake_deploy_request(tmp_path))

    async def boom():
        raise RuntimeError("cannot release")

    st.deployment.release = boom
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("Release and run", retries=_RETRIES)
    user.find("Release and run").click()
    await user.should_see("cannot release", retries=_RETRIES)
    assert st.executor.last is None
    del st.deployment.release  # let the teardown release it for real


async def test_launch_without_available_runner_notifies(user, loaded_store, tmp_path):
    st = get_state()
    del st.runners["pytest"]
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("No test runner is available", retries=_RETRIES)
    assert st.executor.active is None


async def test_launch_without_board_notifies(user, tmp_path):
    await user.open("/run")  # no inventory loaded
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("Pick a board and an environment", retries=_RETRIES)


async def test_run_start_error_notifies(user, loaded_store, tmp_path):
    st = _use_fake()
    await user.open("/run")
    st.runners["pytest"].availability = lambda: "broken"  # after the page chose it
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("is broken", retries=_RETRIES)
    assert st.executor.active is None


async def test_release_and_run_waits_for_boot(user, loaded_store, tmp_path):
    st = _use_fake()
    gate = threading.Event()
    st.deployment = Deployment(lambda o: FakeRuntime(boot_gate=gate))
    try:
        await st.deployment.deploy(fake_deploy_request(tmp_path))
        assert st.deployment.state is DeployState.BOOTING
        await user.open("/run")
        user.find("Test directory").type(str(tmp_path))
        user.find("Launch").click()
        await user.should_see("Release and run")
        user.find("Release and run").click()
        await user.should_see("Waiting for the current boot step to finish")
        await asyncio.sleep(0.5)
        assert st.executor.active is None and st.executor.last is None
        assert st.deployment.state is DeployState.RELEASING
    finally:
        gate.set()
    await user.should_see("passed", retries=_RETRIES)
    assert st.deployment.state is DeployState.IDLE
    await user.should_not_see("Waiting for the current boot step to finish")


async def test_release_and_run_rechecks_after_waiting(user, loaded_store, tmp_path):
    st = _use_fake()
    st.deployment = Deployment(lambda o: FakeRuntime())
    await st.deployment.deploy(fake_deploy_request(tmp_path))
    wait_idle = st.deployment.wait_idle

    async def wait_then_redeploy():  # another tab deploys while this one waits
        await wait_idle()
        await st.deployment.deploy(fake_deploy_request(tmp_path))

    st.deployment.wait_idle = wait_then_redeploy
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("Release and run")
    user.find("Release and run").click()
    await user.should_see("release it first", retries=_RETRIES)
    assert st.executor.active is None and st.executor.last is None
    del st.deployment.wait_idle


async def test_stop_failure_notifies(user, loaded_store, tmp_path):
    st = _use_fake("import time; print('started', flush=True); time.sleep(60)")
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("started", retries=_RETRIES)
    stop = st.executor.stop

    async def boom(grace=10.0):
        raise RuntimeError("cannot signal")

    st.executor.stop = boom
    user.find("Stop").click()
    await user.should_see("Could not stop the run: cannot signal", retries=_RETRIES)
    del st.executor.stop
    await stop(grace=1)


async def test_spawn_failure_notifies_and_records_error(user, loaded_store, tmp_path):
    from boardfarm_ui.runs import list_runs  # noqa: PLC0415

    class Broken(FakeRunner):
        def build(self, spec, run_dir):
            raise RuntimeError("bad argv")

    st = get_state()
    st.runners["pytest"] = Broken()
    st.executor = TestRunExecutor(st.results_dir, st.runners)
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("bad argv", retries=_RETRIES)
    assert st.executor.active is None
    ((_, record),) = list_runs(st.results_dir)
    assert record.outcome == "error"


async def test_live_log_is_collapsible_and_remembered(user, loaded_store, tmp_path):
    st = _use_fake("print('hello from run')")
    await user.open("/run")
    user.find("Test directory").type(str(tmp_path))
    user.find("Launch").click()
    await user.should_see("hello from run", retries=_RETRIES)
    (output,) = [e for e in user.find(ui.expansion).elements if e.props.get("label") == "Output"]
    assert output.value is True
    assert any(isinstance(c, ui.log) for c in output.descendants())
    output.set_value(False)
    assert "run-log" in st.settings.collapsed
    await user.should_see("passed", retries=_RETRIES)
    await user.open("/run")
    await user.should_see("passed", retries=_RETRIES)
    (output,) = [e for e in user.find(ui.expansion).elements if e.props.get("label") == "Output"]
    assert output.value is False
