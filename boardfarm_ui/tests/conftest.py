"""Shared test fixtures."""

import shutil
import sys
from pathlib import Path

import pytest
from boardfarm3.lib import device_manager as device_manager_module


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch, tmp_path):
    """Point HOME and XDG_CONFIG_HOME at the test's tmp dir."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "home" / ".config"))


@pytest.fixture(autouse=True)
def _keep_boardfarm_ui_modules():
    """Undo NiceGUI's module purge after user-simulation tests.

    Its teardown drops the modules of registered page functions and their
    parent packages (``boardfarm_ui`` itself) from ``sys.modules``; put them
    back so every test sees one module graph (string-path monkeypatching and
    ``isinstance`` checks rely on it).

    So pages must be registered with ``ui.page(route)(fn)`` inside
    ``build_app``, never with ``@ui.page`` at import time: a restored module
    is not re-imported, so its decorators would not run again.
    """
    saved = {
        name: module
        for name, module in sys.modules.items()
        if name == "boardfarm_ui" or name.startswith("boardfarm_ui.")
    }
    yield
    for name, module in saved.items():
        sys.modules.setdefault(name, module)


@pytest.fixture(autouse=True)
def _ui_test_results_dir(monkeypatch, tmp_path):
    """Results directory used by ``tests/ui_main.py``."""
    monkeypatch.setenv("BOARDFARM_UI_TEST_RESULTS", str(tmp_path / "results"))


@pytest.fixture(autouse=True)
def _reset_device_manager_singleton():
    """Clear the DeviceManager process global around every test."""
    device_manager_module._DEVICE_MANAGER_INSTANCE = None
    yield
    device_manager_module._DEVICE_MANAGER_INSTANCE = None


_CONFIGS = Path(__file__).parents[2] / "boardfarm3" / "configs"


@pytest.fixture
def example_inv(tmp_path):
    dest = tmp_path / "boardfarm_config_example.json"
    shutil.copy(_CONFIGS / "boardfarm_config_example.json", dest)
    return dest


@pytest.fixture
def example_env(tmp_path):
    dest = tmp_path / "boardfarm_env_example.json"
    shutil.copy(_CONFIGS / "boardfarm_env_example.json", dest)
    return dest


@pytest.fixture
def loaded_store(user, example_inv, example_env):
    """The example inventory and env loaded into the app state's store (needs ``user``)."""
    from boardfarm_ui.state import get_state  # noqa: PLC0415

    store = get_state().store
    store.add_inventory(example_inv)
    store.add_env(example_env)
    return store
