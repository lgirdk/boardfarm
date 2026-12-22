"""Runner for pytest-based boardfarm test suites."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from pytest_boardfarm3.api.results import outcome

from boardfarm_ui.runners.base import CollectError, RunSpec, TestItem

_NO_TESTS_COLLECTED = 5


def _subprocess_env() -> dict[str, str]:
    """The current environment without the user's pytest options and plugins."""
    return {
        k: v
        for k, v in os.environ.items()
        if k not in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS")
    }


class PytestRunner:
    """Collect and run tests with pytest."""

    __test__ = False

    name = "pytest"
    label = "pytest"

    def availability(self) -> str | None:
        """Always available."""
        return None

    def collect(self, test_dir: Path) -> list[TestItem]:
        """Collect tests under test_dir (blocking).

        Uses the same ``--rootdir``, cwd and environment as :meth:`build`, so
        the node ids are the ones the run accepts.
        """
        proc = subprocess.run(  # noqa: S603
            [
                sys.executable, "-m", "pytest", "--collect-only", "-q",
                "-p", "no:cacheprovider", "-p", "no:randomly",
                f"--rootdir={test_dir}",
            ],
            cwd=test_dir,
            env=_subprocess_env(),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode == _NO_TESTS_COLLECTED:
            return []
        if proc.returncode != 0:
            tail = "\n".join((proc.stdout + proc.stderr).splitlines()[-20:])
            raise CollectError(
                f"pytest collection failed (exit {proc.returncode}):\n{tail}"
            )
        return [
            TestItem(line.strip())
            for line in proc.stdout.splitlines()
            if "::" in line and not line[:1].isspace()
        ]

    def build(self, spec: RunSpec, run_dir: Path) -> tuple[list[str], dict[str, str]]:
        """Build the pytest argv and environment."""
        argv = [
            sys.executable, "-m", "pytest",
            "-p", "no:cacheprovider",
            "-p", "pytest_boardfarm3.api.progress",
            f"--board-name={spec.board}",
            f"--env-config={spec.env_file}",
            f"--inventory-config={spec.inventory_file}",
            f"--junitxml={run_dir}/junit.xml",
            f"--html={run_dir}/report.html",
            "--self-contained-html",
            f"--save-console-logs={run_dir}/console-logs",
            "--capture=tee-sys",
            f"--rootdir={spec.test_dir}",
        ]
        if spec.skip_boot:
            argv.append("--skip-boot")
        if spec.skip_contingency_checks:
            argv.append("--skip-contingency-checks")
        argv.extend(spec.extra_args)
        if spec.test_names:
            argv.append(f"--test-names={spec.test_names}")
        argv.extend(spec.selected)
        env = _subprocess_env()
        env["PYTHONUNBUFFERED"] = "1"
        env["BOARDFARM_RUN_PROGRESS"] = str(run_dir / "progress.jsonl")
        return argv, env

    def final_outcome(self, exit_code: int, *, cancelled: bool) -> str:
        """Map an exit code to a run outcome."""
        return outcome(exit_code, cancelled=cancelled)
