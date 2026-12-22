"""Process-wide application state shared by every page and browser tab."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path

from boardfarm_ui.config_ui import UiConfig
from boardfarm_ui.deployment import Deployment, DeployState
from boardfarm_ui.inventory import InventoryStore
from boardfarm_ui.run_executor import TestRunExecutor
from boardfarm_ui.runners import TestRunner, default_runners
from boardfarm_ui.settings import Settings
from boardfarm_ui.sources import Sources, expand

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
    results_dir: Path
    store: InventoryStore
    deployment: Deployment
    executor: TestRunExecutor
    runners: dict[str, TestRunner]
    native: bool = False
    config_path: Path | None = None
    sources: Sources = field(default_factory=Sources)
    skipped: dict[Path, str] = field(default_factory=dict)
    missing: dict[Path, str] = field(default_factory=dict)

    def reload_sources(self) -> dict[Path, str]:
        """Re-expand the sources and reload the store from what they give.

        :return: the store's load errors
        """
        expanded = expand(self.sources)
        self.skipped, self.missing = expanded.skipped, expanded.missing
        return self.store.replace(expanded.inventories, expanded.envs)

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
    config: UiConfig,
    *,
    results_dir: Path | None = None,
    inventories: Iterable[Path] = (),
    envs: Iterable[Path] = (),
) -> AppState:
    """Build the session state from a config (nothing is read from disk settings).

    Files that fail to load stay listed with their error in ``store.errors``.

    :param config: the loaded (or empty) config
    :param results_dir: overrides the config's results directory
    :param inventories: inventory files added for this session
    :param envs: environment files added for this session
    :return: the new state, also returned by :func:`get_state`
    """
    global _STATE  # pylint: disable=global-statement
    sources = replace(
        config.sources,
        inventories=list(config.sources.inventories),
        envs=list(config.sources.envs),
        exclude=set(config.sources.exclude),
    )
    for path in inventories:
        sources.add_file("inventory", path)
    for path in envs:
        sources.add_file("env", path)
    results = (results_dir or config.results_dir).resolve()
    settings = Settings(
        theme=config.theme,
        results_dir=str(results),
        test_dir=config.test_dir,
        last_board=config.default_board,
        last_env=config.default_env,
        plugin_args=dict(config.plugin_args),
    )
    runners = default_runners()
    _STATE = AppState(
        settings=settings,
        results_dir=results,
        store=InventoryStore(),
        deployment=Deployment(),
        executor=TestRunExecutor(results, runners),
        runners=runners,
        config_path=config.path,
        sources=sources,
    )
    for path, reason in _STATE.reload_sources().items():
        _LOGGER.warning("could not load %s: %s", path, reason)
    return _STATE


def get_state() -> AppState:
    """Return the state built by :func:`init_state`."""
    if _STATE is None:
        msg = "init_state() has not been called"
        raise RuntimeError(msg)
    return _STATE
