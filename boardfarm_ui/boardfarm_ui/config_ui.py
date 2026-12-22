"""YAML config files describing a lab setup: load, validate and save.

Relative paths resolve against the config file's folder; ``~`` is expanded.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from boardfarm_ui.settings import THEMES
from boardfarm_ui.sources import Sources

_LIST_KEYS = ("inventory-config", "env-config", "exclude")
_PATH_KEYS = ("results-dir", "test-dir", "default-env")
_KNOWN_KEYS = (*_LIST_KEYS, *_PATH_KEYS, "default-board", "theme", "plugin-args")


class ConfigError(Exception):
    """The config file cannot be used; the message is one line."""


@dataclass
class UiConfig:  # pylint: disable=too-many-instance-attributes
    """A loaded lab setup."""

    path: Path | None
    sources: Sources
    results_dir: Path
    test_dir: str = ""
    default_board: str = ""
    default_env: str = ""
    theme: str = "classic"
    plugin_args: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


def empty_config(cwd: Path | None = None) -> UiConfig:
    """Return the configuration used when no config file is given."""
    return UiConfig(
        path=None,
        sources=Sources(),
        results_dir=((cwd or Path.cwd()) / "results").resolve(),
    )


def _resolve(base: Path, value: str, key: str = "") -> Path:
    if not value.strip():
        raise ConfigError(f"{key}: empty path")
    path = Path(value).expanduser()
    return (path if path.is_absolute() else base / path).resolve()


def _path_list(key: str, value: Any, base: Path) -> list[Path]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(i, str) for i in items):
        raise ConfigError(f"{key}: expected a path or a list of paths")
    return [_resolve(base, item, key) for item in items]


def _plugin_args(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ConfigError("plugin-args: expected a mapping of name: value")
    args = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise ConfigError(f"plugin-args: name {key!r} must be a string (quote it)")
        if not isinstance(item, str):
            raise ConfigError(f"plugin-args: value of {key!r} must be a string (quote it)")
        args[key] = item
    return args


def load_config(path: Path) -> UiConfig:
    """Load and validate the config file at *path*.

    :raises ConfigError: when the file is missing, unreadable or invalid
    """
    path = Path(path).expanduser().resolve()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ConfigError(f"cannot read: {exc.strerror or exc}") from exc
    except UnicodeDecodeError as exc:
        raise ConfigError(f"not UTF-8 text: {exc.reason}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML: {' '.join(str(exc).split())}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError("top level must be a mapping of key: value")
    base = path.parent
    config = empty_config()
    config.path = path
    for key, value in data.items():
        if key not in _KNOWN_KEYS:
            config.warnings.append(f"unknown key '{key}' ignored")
    lists = {key: _path_list(key, data[key], base) for key in _LIST_KEYS if key in data}
    config.sources = Sources(
        inventories=lists.get("inventory-config", []),
        envs=lists.get("env-config", []),
        exclude=set(lists.get("exclude", [])),
    )
    for key in _PATH_KEYS:
        if key in data and not isinstance(data[key], str):
            raise ConfigError(f"{key}: expected a path")
    if "results-dir" in data:
        config.results_dir = _resolve(base, data["results-dir"], "results-dir")
    if "test-dir" in data:
        config.test_dir = str(_resolve(base, data["test-dir"], "test-dir"))
    if "default-env" in data:
        config.default_env = str(_resolve(base, data["default-env"], "default-env"))
    if "default-board" in data:
        if not isinstance(data["default-board"], str):
            raise ConfigError("default-board: expected a board name")
        config.default_board = data["default-board"]
    if "theme" in data:
        if data["theme"] not in THEMES:
            raise ConfigError(f"theme: expected one of {', '.join(THEMES)}")
        config.theme = data["theme"]
    if "plugin-args" in data:
        config.plugin_args = _plugin_args(data["plugin-args"])
    return config


def _portable(path: Path | str, base: Path) -> str:
    path = Path(path).expanduser().resolve()
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return str(path)


def save_config(  # pylint: disable=too-many-arguments
    target: Path,
    *,
    sources: Sources,
    theme: str,
    results_dir: str,
    test_dir: str,
    default_board: str,
    default_env: str,
    plugin_args: dict[str, str],
    now: datetime | None = None,
) -> None:
    """Write a config file that :func:`load_config` turns back into this setup.

    Paths under the target's folder are written relative to it.
    """
    target = Path(target)
    base = target.parent.resolve()
    data: dict[str, Any] = {
        "inventory-config": [_portable(p, base) for p in sources.inventories],
        "env-config": [_portable(p, base) for p in sources.envs],
        "exclude": sorted(_portable(p, base) for p in sources.exclude),
        "results-dir": _portable(results_dir, base) if results_dir else "",
        "test-dir": _portable(test_dir, base) if test_dir else "",
        "default-board": default_board,
        "default-env": _portable(default_env, base) if default_env else "",
        "theme": theme,
        "plugin-args": dict(plugin_args),
    }
    data = {key: value for key, value in data.items() if value}
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    text = f"# written by boardfarm-ui on {stamp}\n" + yaml.safe_dump(
        data, sort_keys=False, default_flow_style=False
    )
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)
