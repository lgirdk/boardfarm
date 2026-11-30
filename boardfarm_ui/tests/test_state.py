"""Application state: startup from settings and orderly shutdown."""

import asyncio

import pytest

from boardfarm_ui import cli
from boardfarm_ui import state as state_module
from boardfarm_ui.settings import Settings, load_settings, save_settings, settings_path
from boardfarm_ui.state import get_state, init_state


def test_init_state_survives_broken_remembered_files(tmp_path, example_inv):
    bad = tmp_path / "bad.json"; bad.write_text("{")
    gone = tmp_path / "gone.json"
    save_settings(Settings(inventories=[str(example_inv), str(bad)], envs=[str(gone)]))
    st = init_state(results_dir=tmp_path / "res")
    assert get_state() is st
    assert set(st.store.errors) == {bad.resolve(), gone.resolve()}
    assert st.store.selectable_boards() == ["prplos-docker-1"]
    assert st.results_dir == tmp_path / "res"


def test_init_state_remembers_cli_files(tmp_path, example_inv, example_env):
    st = init_state(inventories=[example_inv], envs=[example_env])
    assert st.store.envs == [example_env.resolve()]
    saved = load_settings(settings_path())
    assert saved.inventories == [str(example_inv.resolve())]
    assert saved.envs == [str(example_env.resolve())]


def test_results_dir_defaults_to_setting_resolved_against_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert init_state().results_dir == tmp_path / "results"


async def test_shutdown_stops_run_before_releasing_deployment(tmp_path, caplog):
    st = init_state(results_dir=tmp_path / "res")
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
    st = init_state(results_dir=tmp_path / "res")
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
    st = init_state(results_dir=tmp_path / "res")
    st.native = native
    st.executor, st.deployment = _RecordingExecutor(), _RecordingDeployment()
    await st.shutdown()
    assert (st.executor.grace, st.deployment.timeout) == (grace, timeout)


def test_native_budget_fits_nicegui_exit_wait():
    # NiceGUI's stop_and_exit() waits 30 s for on_shutdown before os._exit.
    assert state_module.NATIVE_STOP_BUDGET + state_module.NATIVE_RELEASE_TIMEOUT <= 28


async def test_native_shutdown_bounds_a_hanging_stop(tmp_path, monkeypatch):
    monkeypatch.setattr(state_module, "NATIVE_STOP_BUDGET", 0.05)
    st = init_state(results_dir=tmp_path / "res")
    st.native = True
    st.executor, st.deployment = _RecordingExecutor(hang=True), _RecordingDeployment()
    await asyncio.wait_for(st.shutdown(), 2)
    assert st.deployment.timeout == 20.0


def test_create_records_native_mode(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "build_app", lambda state: None)  # keep NiceGUI's app untouched
    assert cli.create(["--native", "--results-dir", str(tmp_path)]).native is True
    assert cli.create(["--results-dir", str(tmp_path)]).native is False
