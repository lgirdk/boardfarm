"""Persistent UI settings stored as JSON in the user config directory."""

from __future__ import annotations

import json
import logging
import os
import shutil
from dataclasses import asdict, dataclass, fields
from pathlib import Path

_LOGGER = logging.getLogger(__name__)

THEMES: tuple[str, ...] = ("classic", "blueprint", "evergreen")


@dataclass
class Settings:
    """User settings."""

    inventories: list[str]
    envs: list[str]
    theme: str = "classic"
    results_dir: str = "./results"
    test_dir: str = ""
    last_board: str = ""
    last_env: str = ""


def config_dir() -> Path:
    """Return the config directory (env override, XDG, then ~/.config)."""
    override = os.environ.get("BOARDFARM_UI_CONFIG_DIR")
    if override:
        return Path(override)
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "boardfarm_ui"


def settings_path() -> Path:
    """Return the settings file path."""
    return config_dir() / "settings.json"


def _defaults() -> Settings:
    return Settings(inventories=[], envs=[])


def load_settings(path: Path | None = None) -> Settings:
    """Load settings; missing or corrupt files yield defaults."""
    path = path or settings_path()
    if not path.exists():
        return _defaults()
    try:
        data = json.loads(path.read_text())
        if not isinstance(data, dict):
            raise ValueError("settings root must be an object")
    except (OSError, ValueError) as exc:
        _LOGGER.warning("Corrupt settings file %s (%s); using defaults", path, exc)
        try:
            shutil.copyfile(path, path.with_name(path.name + ".bak"))
        except OSError:
            _LOGGER.warning("Could not back up %s", path)
        return _defaults()
    known = {f.name for f in fields(Settings)}
    settings = _defaults()
    for key, value in data.items():
        if key in known:
            setattr(settings, key, value)
    if settings.theme not in THEMES:
        settings.theme = "classic"
    return settings


def save_settings(settings: Settings, path: Path | None = None) -> None:
    """Atomically write settings to disk."""
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(settings), indent=2))
    os.replace(tmp, path)
