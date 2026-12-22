"""Config sources: the files and folders a session loads inventories and envs from.

An entry is a file (always loaded; load errors are the store's to report) or
a folder (its direct ``*.json`` children, kept only when they are the right
kind of file; the rest are reported as skipped).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from boardfarm_ui.inventory import is_env_data, is_inventory_data

Kind = Literal["inventory", "env"]


@dataclass
class Sources:
    """Inventory and env entries (resolved files or folders) plus exclusions."""

    inventories: list[Path] = field(default_factory=list)
    envs: list[Path] = field(default_factory=list)
    exclude: set[Path] = field(default_factory=set)

    def _entries(self, kind: Kind) -> list[Path]:
        return self.inventories if kind == "inventory" else self.envs

    def add_file(self, kind: Kind, path: Path) -> None:
        """Load *path* explicitly for this session."""
        path = Path(path).resolve()
        entries = self._entries(kind)
        if path not in entries:
            entries.append(path)
        self.exclude.discard(path)

    def remove_file(self, kind: Kind, path: Path) -> None:
        """Stop loading *path*, excluding it if a listed folder still brings it in."""
        path = Path(path).resolve()
        entries = self._entries(kind)
        if path in entries:
            entries.remove(path)
        if self._in_listed_folder(path):
            self.exclude.add(path)

    def _in_listed_folder(self, path: Path) -> bool:
        """Tell whether a listed folder brings in *path* (also through a symlink)."""
        for entry in (*self.inventories, *self.envs):
            if entry.is_dir() and any(
                child.resolve() == path for child in entry.glob("*.json")
            ):
                return True
        return False


@dataclass
class Expanded:
    """The files a set of sources resolves to."""

    inventories: list[Path]
    envs: list[Path]
    skipped: dict[Path, str]
    missing: dict[Path, str]


def _classify(path: Path) -> tuple[set[Kind], str]:
    """Return the kinds *path* is valid as, or an empty set and the reason."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return set(), str(exc)
    if not isinstance(data, dict):
        return set(), "top level must be a JSON object"
    kinds: set[Kind] = set()
    if is_inventory_data(data):
        kinds.add("inventory")
    if is_env_data(data):
        kinds.add("env")
    return kinds, ""


def _expand_kind(
    entries: list[Path],
    kind: Kind,
    exclude: set[Path],
    skipped: dict[Path, str],
    missing: dict[Path, str],
) -> list[Path]:
    files: list[Path] = []
    for entry in entries:
        if entry.is_file():
            candidates = [entry]
        elif entry.is_dir():
            candidates = []
            for child in sorted(entry.glob("*.json")):
                if not child.is_file() or child in exclude or child.resolve() in exclude:
                    continue
                kinds, reason = _classify(child)
                if kind in kinds:
                    candidates.append(child)
                else:
                    skipped[child] = reason or f"not an {kind} file"
        else:
            missing[entry] = "not found"
            continue
        for candidate in candidates:
            resolved = candidate.resolve()
            if resolved not in files:
                files.append(resolved)
    return files


def expand(sources: Sources) -> Expanded:
    """Resolve *sources* into the inventory and env files to load."""
    skipped: dict[Path, str] = {}
    missing: dict[Path, str] = {}
    inventories = _expand_kind(sources.inventories, "inventory", sources.exclude, skipped, missing)
    envs = _expand_kind(sources.envs, "env", sources.exclude, skipped, missing)
    # A file one kind skipped but the other kind loaded is not "skipped".
    for path in [*inventories, *envs]:
        skipped.pop(path, None)
    return Expanded(inventories, envs, skipped, missing)
