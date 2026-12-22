"""Test runner interface shared by the pytest and robot runners."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class TestItem:
    """A collected test, identified by its node id."""

    __test__ = False

    nodeid: str

    @property
    def file(self) -> str:
        """Return the part of the node id before the first ``::``."""
        return self.nodeid.split("::", 1)[0]


@dataclass
class RunSpec:
    """Everything needed to build a test run command."""

    board: str
    inventory_file: Path
    env_file: Path
    test_dir: Path
    selected: list[str]
    test_names: str = ""
    extra_args: list[str] = field(default_factory=list)
    skip_boot: bool = False
    skip_contingency_checks: bool = False


class CollectError(Exception):
    """Raised when test collection fails."""


class TestRunner(Protocol):
    """Interface implemented by every test runner."""

    __test__ = False

    name: str
    label: str

    def availability(self) -> str | None:
        """Return None if usable, else a human-readable reason."""
        ...

    def collect(self, test_dir: Path) -> list[TestItem]:
        """Collect tests (blocking)."""
        ...

    def build(self, spec: RunSpec, run_dir: Path) -> tuple[list[str], dict[str, str]]:
        """Return the argv and environment for a run."""
        ...

    def final_outcome(self, exit_code: int, *, cancelled: bool) -> str:
        """Map an exit code to a run outcome."""
        ...
