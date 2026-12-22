"""Application state: startup from settings and orderly shutdown."""

import asyncio
import shutil

import pytest

from boardfarm_ui import cli
from boardfarm_ui import state as state_module
from boardfarm_ui.config_ui import empty_config
from boardfarm_ui.state import get_state, init_state


def test_init_state_survives_broken_config_files(tmp_path, example_inv):
    bad = tmp_path / "bad.json"; bad.write_text("{")
    gone = tmp_path / "gone.json"
    cfg = empty_config(tmp_path)
    cfg.sources.inventories += [example_inv.resolve(), bad.resolve()]
    cfg.sources.envs.append(gone.resolve())
    st = init_state(cfg, results_dir=tmp_path / "res")
    assert get_state() is st
    assert set(st.store.errors) == {bad.resolve()}
    assert st.missing == {gone.resolve(): "not found"}
    assert st.store.selectable_boards() == ["prplos-docker-1"]
    assert st.results_dir == tmp_path / "res"


def test_results_dir_defaults_to_launch_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert init_state(empty_config()).results_dir == tmp_path / "results"


def test_nothing_written_to_user_config_dir(tmp_path, example_inv):
    init_state(empty_config(tmp_path), inventories=[example_inv])
    assert not (tmp_path / "home" / ".config" / "boardfarm_ui").exists()


def test_reload_sources_picks_up_new_folder_files(tmp_path, example_inv):
    lab = tmp_path / "lab"; lab.mkdir()
    cfg = empty_config(tmp_path); cfg.sources.inventories.append(lab)
    state = init_state(cfg)
    assert state.store.inventories == []
    shutil.copy(example_inv, lab / "inv.json"); (lab / "junk.json").write_text("{}")
    state.reload_sources()
    assert state.store.inventories == [lab / "inv.json"] and lab / "junk.json" in state.skipped


async def test_shutdown_stops_run_before_releasing_deployment(tmp_path, caplog):
    st = init_state(empty_config(tmp_path), results_dir=tmp_path / "res")
    calls = []

    class FakeExecutor:
        active = object()

        async def stop(self, grace=10.0):
            calls.append("stop")

    class FakeDeployment:
        async def shutdown(self, timeout=120.0):
            calls.append("release")
            return ["board", "lan"]

    st.executor, st.deployment = FakeExecutor(), FakeDeployment()
    await st.shutdown()
    assert calls == ["stop", "release"]
    assert "board, lan" in caplog.text


async def test_shutdown_releases_even_if_stop_fails(tmp_path):
    st = init_state(empty_config(tmp_path), results_dir=tmp_path / "res")
    calls = []

    class FailingExecutor:
        active = object()

        async def stop(self, grace=10.0):
            raise RuntimeError("boom")

    class FakeDeployment:
        async def shutdown(self, timeout=120.0):
            calls.append("release")
            return []

    st.executor, st.deployment = FailingExecutor(), FakeDeployment()
    await st.shutdown()
    assert calls == ["release"]


class _RecordingExecutor:
    active = object()

    def __init__(self, hang=False):
        self.grace, self.hang = None, hang

    async def stop(self, grace=10.0):
        self.grace = grace
        if self.hang:
            await asyncio.Event().wait()


class _RecordingDeployment:
    timeout = None

    async def shutdown(self, timeout=120.0):
        self.timeout = timeout
        return []


@pytest.mark.parametrize(("native", "grace", "timeout"), [(False, 10.0, 120.0), (True, 5.0, 20.0)])
async def test_shutdown_budgets_per_mode(tmp_path, native, grace, timeout):
    st = init_state(empty_config(tmp_path), results_dir=tmp_path / "res")
    st.native = native
    st.executor, st.deployment = _RecordingExecutor(), _RecordingDeployment()
    await st.shutdown()
    assert (st.executor.grace, st.deployment.timeout) == (grace, timeout)


def test_native_budget_fits_nicegui_exit_wait():
    # NiceGUI's stop_and_exit() waits 30 s for on_shutdown before os._exit.
    assert state_module.NATIVE_STOP_BUDGET + state_module.NATIVE_RELEASE_TIMEOUT <= 28


async def test_native_shutdown_bounds_a_hanging_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(state_module, "NATIVE_STOP_BUDGET", 0.05)
    st = init_state(empty_config(tmp_path), results_dir=tmp_path / "res")
    st.native = True
    st.executor, st.deployment = _RecordingExecutor(hang=True), _RecordingDeployment()
    await asyncio.wait_for(st.shutdown(), 2)
    assert st.deployment.timeout == 20.0


def test_create_records_native_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "build_app", lambda state: None)  # keep NiceGUI's app untouched
    assert cli.create(["--native", "--results-dir", str(tmp_path)]).native is True
    assert cli.create(["--results-dir", str(tmp_path)]).native is False


async def test_browser_shutdown_timeout_does_not_name_native_budget(tmp_path, caplog):
    st = init_state(empty_config(tmp_path), results_dir=tmp_path / "res")

    class TimingOutExecutor:
        active = object()

        async def stop(self, grace=10.0):
            raise TimeoutError

    st.executor, st.deployment = TimingOutExecutor(), _RecordingDeployment()
    await st.shutdown()
    assert "did not stop" in caplog.text
    assert str(state_module.NATIVE_STOP_BUDGET) not in caplog.text


async def test_blocked_reasons(tmp_path):
    from boardfarm_ui.deployment import Deployment, DeployState  # noqa: PLC0415
    from tests.fakes import FakeRuntime, fake_deploy_request  # noqa: PLC0415

    st = init_state(empty_config(tmp_path), results_dir=tmp_path / "res")
    st.deployment = Deployment(lambda o: FakeRuntime())
    assert st.run_blocked_reason() is None and st.deploy_blocked_reason() is None
    st.executor._starting = True
    assert "test run" in st.run_blocked_reason()
    assert "test run" in st.deploy_blocked_reason()
    st.executor._starting = False
    await st.deployment.deploy(fake_deploy_request(tmp_path))
    assert st.deployment.state is not DeployState.IDLE
    assert "release it first" in st.run_blocked_reason()
    assert st.run_blocked_reason(deployment_ok=True) is None
    assert "release it first" in st.deploy_blocked_reason()
    await st.deployment.release()
    await st.deployment.wait_idle()
    assert st.run_blocked_reason() is None
