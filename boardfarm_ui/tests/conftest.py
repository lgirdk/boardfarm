"""Shared test fixtures."""

import pytest


@pytest.fixture(autouse=True)
def _isolated_config_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("BOARDFARM_UI_CONFIG_DIR", str(tmp_path / "cfg"))
