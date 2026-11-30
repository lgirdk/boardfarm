"""Placeholder runner for Robot Framework suites."""

from __future__ import annotations

from pathlib import Path

from boardfarm_ui.runners.base import RunSpec, TestItem


class RobotRunner:
    """Not implemented yet."""

    __test__ = False

    name = "robot"
    label = "robot"

    def availability(self) -> str | None:
        """Report that robot support is missing."""
        return "not available yet — robotframework-boardfarm not implemented"

    def collect(self, test_dir: Path) -> list[TestItem]:
        """Not implemented."""
        raise NotImplementedError

    def build(self, spec: RunSpec, run_dir: Path) -> tuple[list[str], dict[str, str]]:
        """Not implemented."""
        raise NotImplementedError

    def final_outcome(self, exit_code: int, *, cancelled: bool) -> str:
        """Not implemented."""
        raise NotImplementedError
