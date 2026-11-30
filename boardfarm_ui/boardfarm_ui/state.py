"""Process-wide application state shared by every page and browser tab."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from boardfarm_ui.deployment import Deployment, DeployState
from boardfarm_ui.inventory import InventoryStore
from boardfarm_ui.run_executor import TestRunExecutor
from boardfarm_ui.runners import TestRunner, default_runners
from boardfarm_ui.settings import Settings, load_settings, save_settings, settings_path

_LOGGER = logging.getLogger(__name__)

_STATE: AppState | None = None

# Closing the native window ends in NiceGUI's stop_and_exit(), which waits
# at most 30 s for the on_shutdown handlers before os._exit(); the whole
# shutdown must fit in that. executor.stop() itself is only bounded at
# grace + 10 s, hence the outer budget.
NATIVE_STOP_GRACE = 5.0
NATIVE_STOP_BUDGET = 7.0
NATIVE_RELEASE_TIMEOUT = 20.0


@dataclass
class AppState:  # pylint: disable=too-many-instance-attributes
    """Everything the UI keeps between page loads."""

    settings: Settings
    settings_file: Path
    results_dir: Path
    store: InventoryStore
    deployment: Deployment
    executor: TestRunExecutor
    runners: dict[str, TestRunner]
    native: bool = False

    def save(self) -> None:
        """Write the settings to disk."""
        save_settings(self.settings, self.settings_file)

    # Interact and Run Tests are mutually exclusive; both pages ask here.

    def run_blocked_reason(self, *, deployment_ok: bool = False) -> str | None:
        """Why a test run cannot start now.

        :param deployment_ok: ignore a deployment (the caller offers to
            release it first)
        :return: a message for the user, or None when a run may start
        """
        if self.executor.busy:
            return "A test run is already active"
        deployment = self.deployment
        if not deployment_ok and deployment.state is not DeployState.IDLE:
            return (
                f"Board {deployment.board or '?'} is {deployment.state.value} in "
                "Interact; release it first"
            )
        return None

    def deploy_blocked_reason(self) -> str | None:
        """Why a board cannot be deployed now.

        :return: a message for the user, or None when a deploy may start
        """
        if self.executor.busy:
            return "A test run is active"
        state = self.deployment.state
        if state is not DeployState.IDLE:
            return f"A deployment is {state.value}; release it first"
        return None

    async def shutdown(self) -> None:
        """Stop an active test run, then release the deployment.

        In native mode both steps are bounded to fit NiceGUI's 30 s exit wait.
        """
        try:
            if self.executor.active is not None:
                if self.native:
                    async with asyncio.timeout(NATIVE_STOP_BUDGET):
                        await self.executor.stop(grace=NATIVE_STOP_GRACE)
                else:
                    await self.executor.stop()
        except TimeoutError:
            if self.native:
                _LOGGER.warning("test run did not stop within %ss", NATIVE_STOP_BUDGET)
            else:
                _LOGGER.warning("test run did not stop, even after SIGKILL")
        except Exception:  # pylint: disable=broad-exception-caught
            _LOGGER.exception("stopping the active test run failed")
        if self.native:
            held = await self.deployment.shutdown(timeout=NATIVE_RELEASE_TIMEOUT)
        else:
            held = await self.deployment.shutdown()
        if held:
            _LOGGER.warning("shut down; devices may still be held: %s", ", ".join(held))


def init_state(
    *,
    results_dir: Path | None = None,
    inventories: Iterable[Path] = (),
    envs: Iterable[Path] = (),
) -> AppState:
    """Build the application state from the settings file and CLI files.

    Remembered files that fail to load stay listed with their error in
    ``store.errors``; files given here are added and remembered.

    :param results_dir: overrides ``settings.results_dir`` (not remembered)
    :param inventories: inventory files to add
    :param envs: environment files to add
    :return: the new state, also returned by :func:`get_state`
    """
    global _STATE  # pylint: disable=global-statement
    settings_file = settings_path()
    settings = load_settings(settings_file)
    store = InventoryStore()
    store.restore(
        [*map(Path, settings.inventories), *inventories],
        [*map(Path, settings.envs), *envs],
    )
    remembered = ([str(p) for p in store.inventories], [str(p) for p in store.envs])
    runners = default_runners()
    results = (results_dir or Path(settings.results_dir)).resolve()
    _STATE = AppState(
        settings=settings,
        settings_file=settings_file,
        results_dir=results,
        store=store,
        deployment=Deployment(),
        executor=TestRunExecutor(results, runners),
        runners=runners,
    )
    if remembered != (settings.inventories, settings.envs):
        settings.inventories, settings.envs = remembered
        try:
            _STATE.save()
        except OSError as exc:
            _LOGGER.warning("could not save %s: %s", settings_file, exc)
    for path, reason in store.errors.items():
        _LOGGER.warning("could not load %s: %s", path, reason)
    return _STATE


def get_state() -> AppState:
    """Return the state built by :func:`init_state`."""
    if _STATE is None:
        msg = "init_state() has not been called"
        raise RuntimeError(msg)
    return _STATE
