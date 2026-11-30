"""Shared test fakes."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from boardfarm_ui.run_executor import ActiveRun, LaunchRequest
from boardfarm_ui.runners.base import RunSpec, TestItem


class FakeRunner:
    """A runner that executes a python script given at construction."""

    __test__ = False

    name = "fake"
    label = "fake"

    def __init__(self, script: str = "pass") -> None:
        self.script = script

    def availability(self) -> str | None:
        return None

    def collect(self, test_dir: Path) -> list[TestItem]:
        return []

    def build(self, spec: RunSpec, run_dir: Path) -> tuple[list[str], dict[str, str]]:
        return [sys.executable, "-c", self.script], {}

    def final_outcome(self, exit_code: int, *, cancelled: bool) -> str:
        if cancelled:
            return "cancelled"
        return "passed" if exit_code == 0 else "failed"


def req(tmp_path: Path, runner: str = "fake") -> LaunchRequest:
    """Build a small launch request."""
    return LaunchRequest(
        runner=runner,
        board="b1",
        inventory={"b1": {"devices": []}},
        env={"environment_def": {}},
        env_path="env.json",
        inventory_paths=["inv.json"],
        test_dir=tmp_path,
        selected=[],
    )


async def wait_for_line(run: ActiveRun, text: str, timeout: float = 5.0) -> None:
    """Wait until a line containing text was captured."""

    async def _poll() -> None:
        while not any(text in line for line in run.lines):
            await asyncio.sleep(0.02)

    await asyncio.wait_for(_poll(), timeout)
