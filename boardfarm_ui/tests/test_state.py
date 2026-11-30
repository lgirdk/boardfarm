"""Application state: startup from settings and orderly shutdown."""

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

        async def stop(self):
            calls.append("stop")

    class FakeDeployment:
        async def shutdown(self):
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

        async def stop(self):
            raise TimeoutError

    class FakeDeployment:
        async def shutdown(self):
            calls.append("release")
            return []

    st.executor, st.deployment = FailingExecutor(), FakeDeployment()
    await st.shutdown()
    assert calls == ["release"]
