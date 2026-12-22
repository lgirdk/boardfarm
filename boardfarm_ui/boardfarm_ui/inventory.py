"""Inventory and environment file store with merge and conflict detection."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from boardfarm3.lib.boardfarm_config import select_inventory


class ConfigFileError(Exception):
    """A config file could not be read or is invalid."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class BoardInfo:
    name: str
    source: Path
    location: str | None
    devices: tuple[tuple[str, str], ...]  # (name, type)
    conflict: bool


def _load_json_object(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigFileError(path, str(exc)) from exc
    if not isinstance(data, dict):
        raise ConfigFileError(path, "top level must be a JSON object")
    return data


def _is_board(key: str, value: Any) -> bool:
    return (
        key != "locations"
        and isinstance(value, dict)
        and isinstance(value.get("devices"), list)
    )


def is_inventory_data(data: dict[str, Any]) -> bool:
    """Tell whether a JSON object holds at least one board."""
    return any(_is_board(key, value) for key, value in data.items())


def is_env_data(data: dict[str, Any]) -> bool:
    """Tell whether a JSON object is an environment file."""
    return isinstance(data.get("environment_def"), dict)


class InventoryStore:
    def __init__(self) -> None:
        self._inv_paths: list[Path] = []
        self._env_paths: list[Path] = []
        self._inv_data: dict[Path, dict[str, Any]] = {}
        self._env_data: dict[Path, dict[str, Any]] = {}
        self._errors: dict[Path, str] = {}

    # -- loading ---------------------------------------------------------
    def _load_inv(self, path: Path) -> dict[str, Any]:
        data = _load_json_object(path)
        locs = data.get("locations", {})
        if not isinstance(locs, dict):
            raise ConfigFileError(path, '"locations" must be an object')
        return data

    def _load_env(self, path: Path) -> dict[str, Any]:
        data = _load_json_object(path)
        if not is_env_data(data):
            raise ConfigFileError(path, 'missing "environment_def" object')
        return data

    def add_inventory(self, path: Path) -> None:
        path = Path(path).resolve()
        if path in self._inv_paths:
            return
        self._inv_data[path] = self._load_inv(path)
        self._inv_paths.append(path)

    def remove_inventory(self, path: Path) -> None:
        path = Path(path).resolve()
        if path in self._inv_paths:
            self._inv_paths.remove(path)
        self._inv_data.pop(path, None)
        self._errors.pop(path, None)

    def add_env(self, path: Path) -> None:
        path = Path(path).resolve()
        if path in self._env_paths:
            return
        self._env_data[path] = self._load_env(path)
        self._env_paths.append(path)

    def remove_env(self, path: Path) -> None:
        path = Path(path).resolve()
        if path in self._env_paths:
            self._env_paths.remove(path)
        self._env_data.pop(path, None)
        self._errors.pop(path, None)

    def restore(self, inventories: Iterable[Path], envs: Iterable[Path]) -> dict[Path, str]:
        """Track files without raising: a file that fails to load stays
        listed with its error in :attr:`errors`, as after :meth:`reload`.
        """
        for paths, new in ((self._inv_paths, inventories), (self._env_paths, envs)):
            for path in (Path(p).resolve() for p in new):
                if path not in paths:
                    paths.append(path)
        return self.reload()

    def replace(self, inventories: Iterable[Path], envs: Iterable[Path]) -> dict[Path, str]:
        """Track exactly these files (in order), then reload them.

        Files no longer listed are dropped with their data and errors.
        """
        self._inv_paths = list(dict.fromkeys(Path(p).resolve() for p in inventories))
        self._env_paths = list(dict.fromkeys(Path(p).resolve() for p in envs))
        for paths, data in ((self._inv_paths, self._inv_data), (self._env_paths, self._env_data)):
            for stale in set(data) - set(paths):
                del data[stale]
        return self.reload()

    def reload(self) -> dict[Path, str]:
        self._errors = {}
        for paths, store, loader in (
            (self._inv_paths, self._inv_data, self._load_inv),
            (self._env_paths, self._env_data, self._load_env),
        ):
            for path in paths:
                try:
                    store[path] = loader(path)
                except ConfigFileError as exc:
                    store.pop(path, None)
                    self._errors[path] = exc.reason
        return dict(self._errors)

    @property
    def inventories(self) -> list[Path]:
        return list(self._inv_paths)

    @property
    def envs(self) -> list[Path]:
        return list(self._env_paths)

    @property
    def errors(self) -> dict[Path, str]:
        return dict(self._errors)

    # -- queries ---------------------------------------------------------
    def _entries(self) -> list[tuple[str, Path, dict[str, Any]]]:
        return [
            (key, path, value)
            for path in self._inv_paths
            if path in self._inv_data
            for key, value in self._inv_data[path].items()
            if _is_board(key, value)
        ]

    def _conflicting_locations(self) -> set[str]:
        seen: dict[str, Any] = {}
        bad: set[str] = set()
        for path in self._inv_paths:
            for name, loc in self._inv_data.get(path, {}).get("locations", {}).items():
                if name in seen and seen[name] != loc:
                    bad.add(name)
                seen.setdefault(name, loc)
        return bad

    def boards(self) -> list[BoardInfo]:
        entries = self._entries()
        counts: dict[str, int] = {}
        for name, _, _ in entries:
            counts[name] = counts.get(name, 0) + 1
        bad_locs = self._conflicting_locations()
        locations = self._merged_locations()
        result = []
        for name, path, value in entries:
            loc = value.get("location")
            devices = list(value["devices"])
            if loc is not None:
                devices += locations.get(loc, {}).get("devices", [])
            result.append(
                BoardInfo(
                    name=name,
                    source=path,
                    location=loc,
                    devices=tuple(
                        (str(d.get("name")), str(d.get("type"))) for d in devices
                    ),
                    conflict=counts[name] > 1 or loc in bad_locs,
                )
            )
        return sorted(result, key=lambda b: (b.name, str(b.source)))

    def selectable_boards(self) -> list[str]:
        return [b.name for b in self.boards() if not b.conflict]

    def _merged_locations(self) -> dict[str, Any]:
        merged: dict[str, Any] = {}
        for path in self._inv_paths:
            for name, loc in self._inv_data.get(path, {}).get("locations", {}).items():
                merged.setdefault(name, loc)
        return merged

    def _board_entry(self, name: str) -> dict[str, Any]:
        matches = [b for b in self.boards() if b.name == name]
        if not matches:
            raise KeyError(name)
        if any(b.conflict for b in matches):
            raise ValueError(f"board {name!r} has conflicting definitions")
        entry = next(v for n, _, v in self._entries() if n == name)
        return copy.deepcopy(entry)

    def inventory_payload(self, name: str) -> dict[str, Any]:
        entry = self._board_entry(name)
        return {name: entry, "locations": copy.deepcopy(self._merged_locations())}

    def board_devices(self, name: str) -> list[dict[str, Any]]:
        payload = self.inventory_payload(name)
        try:
            resolved = select_inventory(payload, name)
        except Exception as exc:  # EnvConfigError, KeyError for bad location
            raise ValueError(str(exc)) from exc
        return list(resolved.get("devices", []))

    def env_data(self, path: Path) -> dict[str, Any]:
        return copy.deepcopy(self._env_data[Path(path).resolve()])
