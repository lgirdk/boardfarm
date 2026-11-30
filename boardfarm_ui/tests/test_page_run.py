"""Run Tests page: suite, collect, launch, live view."""

import asyncio
import time

import pytest

from boardfarm_ui.deployment import Deployment, DeployState
from boardfarm_ui.run_executor import TestRunExecutor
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
