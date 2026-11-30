"""Shared test fixtures."""

import shutil
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolated_config_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARDFARM_UI_CONFIG_DIR", str(tmp_path / "cfg"))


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
