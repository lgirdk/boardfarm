"""Shared test fakes."""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
from argparse import Namespace
from pathlib import Path
from typing import Any

from boardfarm3.api.runtime import RuntimeOptions

from boardfarm_ui.deployment import DeployRequest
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
        return [TestItem("test_fake.py::test_alpha"), TestItem("test_fake.py::test_beta")]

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


class FakeDeviceManager:
    """DeviceManager stand-in: ``get_devices_by_type`` returns fixed devices."""

    def __init__(self, devices: dict[str, Any] | None = None) -> None:
        self.devices = dict(devices or {})

    def get_devices_by_type(self, device_type: type) -> dict[str, Any]:
        return dict(self.devices)

    def get_device_by_name(self, name: str) -> Any:
        return self.devices[name]


class FakeConsoleDevice:
    """Device stand-in exposing the given consoles as interactive consoles."""

    def __init__(self, **consoles: Any) -> None:
        self.consoles = consoles

    def get_interactive_consoles(self) -> dict[str, Any]:
        return dict(self.consoles)


class FakeRuntime:
    """RuntimeContext stand-in that records calls instead of touching devices.

    Modelled on ``boardfarm/unittests/api/conftest.py``. Pass ``fake.factory``
    as the deployment's runtime factory to record the options it is built with.
    """

    def __init__(  # noqa: PLR0913
        self,
        *,
        resolve_error: Exception | None = None,
        boot_error: Exception | None = None,
        release_error: Exception | None = None,
        boot_gate: threading.Event | None = None,
        log_on_boot: str | None = None,
        devices: dict[str, Any] | None = None,
    ) -> None:
        self.resolve_error = resolve_error
        self.boot_error = boot_error
        self.release_error = release_error
        self.boot_gate = boot_gate
        self.log_on_boot = log_on_boot
        self.devices = devices
        self.calls: list[str] = []
        self.payload: dict[str, Any] | None = None
        self.config: object | None = None
        self.device_manager: FakeDeviceManager | None = None
        self.options = RuntimeOptions(board_name="b1")
        self.cmdline_args = Namespace(board_name="b1")

    def factory(self, options: RuntimeOptions) -> FakeRuntime:
        """Record *options* (as ``RuntimeContext(options)`` would) and return self."""
        self.options = options
        self.cmdline_args = Namespace(
            board_name=options.board_name,
            skip_boot=options.skip_boot,
            legacy=options.legacy,
            **options.plugin_args,
        )
        return self

    def refresh_cmdline_args(self) -> None:
        self.calls.append("refresh_cmdline_args")

    def resolve(self, payload: dict[str, Any]) -> object:
        self.calls.append("resolve")
        self.payload = payload
        if self.resolve_error:
            raise self.resolve_error
        self.config = object()
        return self.config

    def register_devices(self) -> FakeDeviceManager:
        self.calls.append("register_devices")
        self.device_manager = FakeDeviceManager(self.devices)
        return self.device_manager

    def boot_blocking(self) -> None:
        self.calls.append("boot")
        if self.log_on_boot:
            logging.getLogger("boardfarm3.fake").info(self.log_on_boot)
        if self.boot_gate is not None:
            # Bounded, so a failing test cannot hang the worker thread forever.
            self.boot_gate.wait(timeout=30)
        if self.boot_error:
            raise self.boot_error

    def release(self, deployment_status: dict[str, Any]) -> None:
        self.calls.append(f"release:{deployment_status['status']}")
        if self.release_error:
            raise self.release_error


def fake_deploy_request(tmp_path: Path, **overrides: Any) -> DeployRequest:
    """Build a small deploy request for board ``b1`` with one device ``dut``."""
    fields: dict[str, Any] = {
        "board": "b1",
        "inventory": {
            "b1": {"devices": [{"name": "dut", "type": "debian_cpe"}]},
            "locations": {},
        },
        "env": {"environment_def": {}},
        "env_path": "env.json",
        "console_log_dir": tmp_path / "console",
    }
    fields.update(overrides)
    return DeployRequest(**fields)


def make_run(results_dir: Path, board: str = "b1", outcome: str | None = "passed",
             junit: str | None = None, started_at: float = 1000.0,
             **overrides: Any) -> Path:
    """Write a run directory with ``run.json`` and optionally ``junit.xml``."""
    from boardfarm_ui.runs import RunRecord, new_run_dir, write_record  # noqa: PLC0415

    run_dir = new_run_dir(results_dir, board)
    fields: dict[str, Any] = {
        "run_id": run_dir.name, "runner": "pytest", "board": board, "env_path": "env.json",
        "inventory_paths": ["inv.json"], "test_dir": "tests", "selected": [],
        "started_at": started_at, "finished_at": started_at + 5, "exit_code": 0,
        "outcome": outcome,
    }
    fields.update(overrides)
    write_record(run_dir, RunRecord(**fields))
    if junit is not None:
        (run_dir / "junit.xml").write_text(junit, encoding="utf-8")
    return run_dir
