"""Shared test fixtures."""

import shutil
from pathlib import Path

import pytest
from boardfarm3.lib import device_manager as device_manager_module


@pytest.fixture(autouse=True)
def _isolated_config_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARDFARM_UI_CONFIG_DIR", str(tmp_path / "cfg"))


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
