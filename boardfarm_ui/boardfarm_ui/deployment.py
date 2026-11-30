"""In-process deployment of one board: boot, interact, release.

A :class:`Deployment` owns one boardfarm runtime at a time, its execution
queue (every blocking boardfarm call runs on the queue's single worker), its
console capture and its console/shell bridges. The lifecycle mirrors
``boardfarm3.api.session.Session``, without modes, runs or a private dir::

    IDLE -> BOOTING -> READY | FAILED -> RELEASING -> IDLE

A release requested while booting is recorded (``release_pending``) and runs
as soon as the boot job ends; nothing interrupts a running boot.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import traceback
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any

from boardfarm3.api.console import ConsoleCapture, EventBuffer
from boardfarm3.api.execution import ExecutionQueue, Job, JobState
from boardfarm3.api.holds import Holds
from boardfarm3.api.runtime import RuntimeContext, RuntimeOptions
from boardfarm3.devices.base_devices.boardfarm_device import BoardfarmDevice
from boardfarm3.lib import device_manager as device_manager_module

from boardfarm_ui.consoles import ConsoleRegistry, ShellBridge, build_shell_namespace

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

_log = logging.getLogger(__name__)

# boardfarm keeps process-wide state (plugins, singletons) that a release may
# not fully reset; a redeploy that fails to configure may need a fresh process.
RESTART_HINT = "Restart boardfarm-ui to deploy again if this persists"


class DeployState(str, Enum):
    """Lifecycle states of the deployment."""

    IDLE = "idle"
    BOOTING = "booting"
    READY = "ready"
    FAILED = "failed"
    RELEASING = "releasing"


class DeploymentBusy(RuntimeError):
    """A deployment exists already; release it first."""


class RedeployUnavailable(RuntimeError):
    """boardfarm's DeviceManager singleton is still set; restart the UI."""


@dataclass
class DeployRequest:  # pylint: disable=too-many-instance-attributes
    """Everything the user chose for a deployment."""

    board: str
    inventory: dict
    env: dict
    env_path: str
    console_log_dir: Path
    skip_boot: bool = False
    skip_contingency_checks: bool = False
    ignore_devices: str = ""
    legacy: bool = False
    plugin_args: dict[str, str] = field(default_factory=dict)


def reset_device_manager() -> None:
    """Forget boardfarm's DeviceManager singleton so a new one can be built."""
    device_manager_module._DEVICE_MANAGER_INSTANCE = None  # noqa: SLF001


def _format_error(err: BaseException) -> str:
    return "".join(traceback.format_exception(err))


def _log_marker(message: str) -> None:
    # As boardfarm3/lib/interactive_shell.py _add_session_marker_in_console_logs.
    text = f"#{message.upper(): ^78}#"
    for name, logger in list(logging.root.manager.loggerDict.items()):
        if isinstance(logger, logging.Logger) and "pexpect." in name:
            logger.debug("#" * 80)
            logger.debug("%s", text)
            logger.debug("#" * 80)


class Deployment:  # pylint: disable=too-many-instance-attributes
    """At most one deployed board, driven from the UI event loop."""

    def __init__(
        self,
        runtime_factory: Callable[[RuntimeOptions], Any] = RuntimeContext,
    ) -> None:
        """Initialise an idle deployment.

        :param runtime_factory: builds the runtime from its options; it runs
            on the queue's worker thread (building a real runtime loads every
            boardfarm plugin)
        """
        self.state = DeployState.IDLE
        self.board: str | None = None
        self.error: str | None = None
        # A hint shown with ``error`` (RESTART_HINT when a redeploy failed to
        # resolve its config or register its devices).
        self.error_hint: str | None = None
        # Set when the last release's device teardown raised (formatted
        # traceback), with the devices that may therefore still be held.
        self.release_error: str | None = None
        self.held_devices: list[str] = []
        self.log: EventBuffer | None = None
        self.consoles: ConsoleRegistry | None = None
        self.queue: ExecutionQueue | None = None
        self.runtime: Any = None
        self.release_pending = False
        self._factory = runtime_factory
        self._callbacks: list[Callable[[], None]] = []
        self._request: DeployRequest | None = None
        self._capture: ConsoleCapture | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._booted = False
        self._deploys = 0
        self._start_task: asyncio.Task[None] | None = None
        self._release_task: asyncio.Task[None] | None = None
        self._idle = asyncio.Event()
        self._idle.set()

    def on_change(self, cb: Callable[[], None]) -> None:
        """Call *cb* (on the event loop) after every state change."""
        self._callbacks.append(cb)

    def remove_on_change(self, cb: Callable[[], None]) -> None:
        """Stop calling *cb*; unknown callbacks are ignored."""
        with contextlib.suppress(ValueError):
            self._callbacks.remove(cb)

    def _set_state(self, state: DeployState) -> None:
        self.state = state
        for cb in list(self._callbacks):
            try:
                cb()
            except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                _log.exception("deployment on_change callback failed")

    async def deploy(self, req: DeployRequest) -> None:
        """Build the runtime and its devices, then start booting.

        Returns once the boot job is queued (or resolving the config or
        registering the devices failed, leaving the state ``FAILED``).
        Cancelling the caller does not stop the deployment.

        :param req: what to deploy
        :raises DeploymentBusy: unless the state is ``IDLE``
        :raises RedeployUnavailable: when boardfarm's DeviceManager singleton
            is still set
        """
        if self.state is not DeployState.IDLE:
            msg = f"a deployment is {self.state.value}; release it first"
            raise DeploymentBusy(msg)
        if device_manager_module._DEVICE_MANAGER_INSTANCE is not None:  # noqa: SLF001
            msg = "boardfarm's DeviceManager is still set; restart the UI to deploy"
            raise RedeployUnavailable(msg)
        self._loop = asyncio.get_running_loop()
        self.queue = ExecutionQueue(holds=Holds())
        self.log = EventBuffer()
        self._capture = ConsoleCapture(self.log, log_dir=req.console_log_dir)
        self._capture.install()
        self._request = req
        self.board = req.board
        self.error = None
        self.error_hint = None
        self.release_error = None
        self.held_devices = []
        self.release_pending = False
        self._booted = False
        self._deploys += 1
        self._idle.clear()
        options = RuntimeOptions(
            board_name=req.board,
            skip_boot=req.skip_boot,
            skip_contingency_checks=req.skip_contingency_checks,
            ignore_devices=req.ignore_devices,
            legacy=req.legacy,
            save_console_logs=str(req.console_log_dir),
            plugin_args=dict(req.plugin_args),
        )
        self._set_state(DeployState.BOOTING)
        self._start_task = self._loop.create_task(self._start(req, options))
        await asyncio.shield(self._start_task)

    async def _start(self, req: DeployRequest, options: RuntimeOptions) -> None:
        queue = self.queue
        assert queue is not None  # noqa: S101
        payload = {"inventory": req.inventory, "env": req.env}

        def configure() -> None:
            self.runtime = self._factory(options)
            self.runtime.resolve(payload)
            self.runtime.register_devices()

        configured = False
        try:
            await queue.submit(configure, mode="sync")
            configured = True
            # Released while the devices were being built: no point booting.
            if not self.release_pending:
                self.consoles = ConsoleRegistry(queue, asyncio.get_running_loop())
                await queue.submit(
                    self.runtime.boot_blocking, mode="async", on_done=self._boot_done
                )
                return
        except Exception as exc:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            self.error = _format_error(exc)
            if not configured and self._deploys > 1:
                self.error_hint = RESTART_HINT
        self._boot_ended()

    def _boot_done(self, job: Job) -> None:
        # On the event loop, once the boot job finished, failed or was cancelled.
        if job.state is JobState.DONE:
            self._booted = True
        else:
            failure = job.error or RuntimeError(
                f"boot job {job.id} was cancelled before it started"
            )
            self.error = _format_error(failure)
        self._boot_ended()

    def _boot_ended(self) -> None:
        if self.release_pending:
            self._begin_release()
        else:
            self._set_state(DeployState.READY if self._booted else DeployState.FAILED)

    def devices(self) -> list[tuple[str, str, str]]:
        """List the registered devices.

        :return: ``(name, inventory type, class name)`` per device; empty
            before the devices are registered
        """
        device_manager = getattr(self.runtime, "device_manager", None)
        if device_manager is None:
            return []
        types = {
            entry.get("name"): entry.get("type", "")
            for entry in self._inventory_devices()
        }
        return [
            (name, types.get(name, ""), type(device).__name__)
            for name, device in device_manager.get_devices_by_type(
                BoardfarmDevice
            ).items()
        ]

    def _inventory_devices(self) -> list[dict[str, Any]]:
        req = self._request
        if req is None:
            return []
        entry = req.inventory.get(req.board) or {}
        return [d for d in entry.get("devices", []) if isinstance(d, dict)]

    def shell(self) -> ShellBridge:
        """Return the Python shell bridge over the deployed runtime.

        :return: the shell bridge, created on first use
        :raises RuntimeError: unless the state is ``READY`` or ``FAILED`` with
            devices registered (a shell created while releasing would
            outlive the release)
        """
        consoles, runtime = self.consoles, self.runtime
        ready = self.state in (DeployState.READY, DeployState.FAILED)
        if not ready or consoles is None or runtime is None:
            msg = "nothing is deployed"
            raise RuntimeError(msg)
        return consoles.shell(lambda: build_shell_namespace(runtime))

    async def add_marker(self, message: str) -> None:
        """Write a session marker into every device console log.

        Pure logging (off the event loop, not on the queue), so holds never
        refuse it.

        :param message: marker text, upper-cased and centred
        """
        await asyncio.get_running_loop().run_in_executor(None, _log_marker, message)

    async def release(self) -> None:
        """Tear the deployment down, or schedule that for the end of the boot.

        While booting this only records ``release_pending`` (state
        ``RELEASING``) and returns; await :meth:`wait_idle` to wait for the
        release itself. Otherwise it closes every console and the
        shell, drops queued jobs, releases the devices (bypassing holds) and
        always ends capture and the queue, back to ``IDLE``. A failing
        teardown is logged, never raised; a failing device release is also
        recorded in ``release_error`` and ``held_devices`` (before the
        ``IDLE`` change is announced). Concurrent calls share one release;
        cancelling the caller does not cut it short.
        """
        if self.state is DeployState.IDLE:
            return
        if self.state is DeployState.BOOTING:
            self.release_pending = True
            self._set_state(DeployState.RELEASING)
            return
        task = self._release_task
        if task is None:
            if self.release_pending:
                return  # runs once the boot ends
            task = self._begin_release()
        await asyncio.shield(task)

    async def wait_idle(self) -> None:
        """Wait until nothing is deployed (returns at once when ``IDLE``).

        After :meth:`release` during a boot, this is what waits for the boot
        job to end and the deferred release to finish.
        """
        await self._idle.wait()

    def _begin_release(self) -> asyncio.Task[None]:
        if self._release_task is None:
            assert self._loop is not None  # noqa: S101
            self._release_task = self._loop.create_task(self._teardown())
        return self._release_task

    async def _teardown(self) -> None:
        if self.state is not DeployState.RELEASING:
            self._set_state(DeployState.RELEASING)
        status = (
            {"status": "success"}
            if self._booted
            else {"status": "failed", "exception": self.error}
        )
        queue, capture, runtime = self.queue, self._capture, self.runtime
        try:
            if self.consoles is not None:
                try:
                    await self.consoles.close_all()
                except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                    _log.exception("closing the consoles of %s failed", self.board)
            if queue is not None:
                queue.cancel_pending()
                if runtime is not None:
                    try:
                        await queue.submit(
                            lambda: runtime.release(status),
                            mode="sync",
                            bypass_holds=True,
                        )
                    except Exception as exc:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                        _log.exception("releasing %s failed", self.board)
                        self.release_error = _format_error(exc)
                        self.held_devices = self._inventory_device_names()
        finally:
            if capture is not None:
                capture.uninstall()
            if queue is not None:
                queue.shutdown()
            reset_device_manager()
            self.runtime = None
            self.consoles = None
            self.queue = None
            self._capture = None
            self._start_task = None
            self._release_task = None
            self.release_pending = False
            self._set_state(DeployState.IDLE)
            self._idle.set()

    async def shutdown(self, timeout: float = 120.0) -> list[str]:
        """Release whatever is deployed, waiting at most *timeout* seconds.

        :param timeout: seconds to wait for the deployment to reach ``IDLE``
        :return: device names that may still be held (empty on success):
            on a timeout, or when the (last) release's teardown failed
        """
        if self.state is not DeployState.IDLE:
            try:
                async with asyncio.timeout(timeout):
                    await self.release()
                    await self.wait_idle()
            except TimeoutError:
                held = self._inventory_device_names()
                _log.warning(
                    "deployment of %s not released after %ss; "
                    "devices may still be held: %s",
                    self.board,
                    timeout,
                    ", ".join(held),
                )
                return held
        if self.held_devices:
            _log.warning(
                "releasing %s failed; devices may still be held: %s",
                self.board,
                ", ".join(self.held_devices),
            )
        return list(self.held_devices)

    def _inventory_device_names(self) -> list[str]:
        names = [d.get("name", "") for d in self._inventory_devices()]
        return [name for name in names if name] or [self.board or "?"]
