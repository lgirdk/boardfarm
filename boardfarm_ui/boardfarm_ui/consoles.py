"""Bridges from device consoles and the Python shell to UI terminals.

A :class:`ConsoleBridge` tees one boardfarm pexpect console into a scrollback
buffer and a fan-out of asyncio queues. Anyone may view; taking control holds
the device (so boardfarm jobs on it are refused), waits for the running job on
it to finish, then starts a reader thread that drains the console and a writer
thread that types the user's input. Output only flows while something reads
the console: boardfarm itself, or the reader while in control.

A :class:`ShellBridge` runs boardfarm's ptpython REPL (:class:`PyShell`) on a
copy of the session namespace. While open it holds the whole session
(``ALL``), so no job runs and no console can be taken over.

Threads (pexpect raw listeners, the reader, the REPL output thread) only touch
the lock-protected scrollback and the thread-safe fan-out, or hand work to the
event loop with ``call_soon_threadsafe``.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import re
import threading
from typing import TYPE_CHECKING, Any

from boardfarm3.api.holds import ALL
from boardfarm3.api.pyshell import PyShell, build_namespace
from boardfarm3.api.terminal_io import Fanout
from boardfarm3.devices.base_devices.boardfarm_device import BoardfarmDevice

from boardfarm_ui._console_threads import _Reader, _Writer, wait_ended

if TYPE_CHECKING:
    from collections.abc import Callable

    from boardfarm3.api.execution import ExecutionQueue

_log = logging.getLogger(__name__)

SCROLLBACK_CHARS = 200_000
_SHELL_HOLD_REASON = "Python shell is open"


class ControlRefused(RuntimeError):
    """Control was refused; the message is the conflicting hold's reason."""


class _Output:
    """Scrollback plus fan-out; ``append`` may be called from any thread."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self._lock = threading.Lock()
        self._text = ""
        self._fanout = Fanout(loop)

    def append(self, chunk: str) -> None:
        # Publishing under the lock keeps subscribe() gap- and duplicate-free:
        # a chunk is either in a new subscriber's snapshot or on its queue.
        with self._lock:
            self._text = (self._text + chunk)[-SCROLLBACK_CHARS:]
            self._fanout.publish(chunk)

    def subscribe(self) -> tuple[str, asyncio.Queue[str | None]]:
        with self._lock:
            return self._text, self._fanout.subscribe()

    def unsubscribe(self, queue: asyncio.Queue[str | None]) -> None:
        self._fanout.unsubscribe(queue)

    def end(self) -> None:
        """Put the ``None`` sentinel on every subscriber queue."""
        self._fanout.close()


async def _await_pending(task: asyncio.Task[None], abort: Callable[[], Any]) -> None:
    """Wait for a take/open shared by every caller; abort it if *we* give up.

    :param task: the pending take or open
    :param abort: coroutine function undoing it (release or close)
    :raises asyncio.CancelledError: when the caller is cancelled (after the
        take or open has been aborted)
    """
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        if task.cancelled():
            return  # aborted by a release or close: not an error
        await abort()
        raise


class ConsoleBridge:  # pylint: disable=too-many-instance-attributes
    """One device console shared by any number of UI terminals."""

    def __init__(  # noqa: PLR0913  # pylint: disable=too-many-arguments
        self,
        device: str,
        console_name: str,
        console: Any,  # noqa: ANN401
        queue: ExecutionQueue,
        loop: asyncio.AbstractEventLoop,
        *,
        release_hold: Callable[[str], None] | None = None,
    ) -> None:
        """Tee *console* into this bridge's scrollback and subscribers.

        :param device: device name, the hold key
        :param console_name: console name on that device
        :param console: the device's ``BoardfarmPexpect`` console
        :param queue: the execution queue whose holds control takes
        :param loop: event loop that owns the subscriber queues
        :param release_hold: drops the device hold on release; defaults to
            ``queue.holds.release`` (the registry passes one that keeps the
            hold while another console of the device is controlled)
        """
        self.device = device
        self.console_name = console_name
        self.key = f"{device}/{console_name}"
        self.dead = False
        self._console = console
        self._queue = queue
        self._loop = loop
        self._release_hold = release_hold or queue.holds.release
        self._output = _Output(loop)
        self._lock = asyncio.Lock()
        self._holds_device = False
        self._closed = False
        self._reader: _Reader | None = None
        self._writer: _Writer | None = None
        # The take waiting for the device's running job, while there is one.
        self._taking: asyncio.Task[None] | None = None
        self._eof_task: asyncio.Task[None] | None = None
        console.add_raw_listener(self._output.append)

    @property
    def controlled(self) -> bool:
        """Tell whether input typed into this bridge reaches the console."""
        return self._writer is not None

    @property
    def closed(self) -> bool:
        """Tell whether :meth:`close` was called (the deployment let go)."""
        return self._closed

    @property
    def shell_open(self) -> bool:
        """Tell whether the Python shell holds the session (control is refused)."""
        return self._queue.holds.reason(ALL) == _SHELL_HOLD_REASON

    def subscribe(self) -> tuple[str, asyncio.Queue[str | None]]:
        """Return the scrollback so far and a queue of what follows.

        :return: ``(snapshot, queue)``; the queue yields ``None`` once the
            console has ended or the bridge is closed
        """
        return self._output.subscribe()

    def unsubscribe(self, queue: asyncio.Queue[str | None]) -> None:
        """Stop feeding *queue*; unknown queues are ignored."""
        self._output.unsubscribe(queue)

    async def take_control(self) -> None:
        """Hold the device, wait for its running job, then attach.

        Concurrent callers share one take. A :meth:`release_control` or
        :meth:`close` while it waits aborts it at once: the hold goes, no
        thread starts, and this returns with :attr:`controlled` False.
        Cancelling the caller aborts it the same way.

        :raises ControlRefused: when the console is gone or a conflicting hold
            (the Python shell's) exists
        """
        async with self._lock:
            if self._taking is None and not self.controlled:
                if self.dead or self._closed:
                    msg = f"console {self.key} is closed"
                    raise ControlRefused(msg)
                conflict = self._queue.holds.try_hold(
                    self.device, f"device {self.device} held by a UI terminal"
                )
                if conflict is not None:
                    raise ControlRefused(conflict)
                self._holds_device = True
                self._taking = self._loop.create_task(self._attach_when_idle())
            taking = self._taking
        if taking is not None:
            await _await_pending(taking, self.release_control)

    async def _attach_when_idle(self) -> None:
        try:
            await self._queue.wait_idle(frozenset({self.device}))
        except asyncio.CancelledError:
            raise  # whoever cancelled the take drops the hold
        except Exception:
            self._taking = None
            self._holds_device = False
            self._release_hold(self.device)
            raise
        # No await from here on: a release cannot slip in before the threads
        # exist, and once cancelled this never gets here.
        self._taking = None
        self._reader = _Reader(self._console, on_eof=self._on_eof)
        self._writer = _Writer(self._console)

    async def release_control(self) -> None:
        """Abort a pending take, or stop the writer then the reader; drop the hold.

        Never blocks the loop and never waits for a job. Cancelling the
        caller does not cut it short: nothing may read or write the console
        once a job may run on it.
        """
        await asyncio.shield(self._release())

    async def _release(self) -> None:
        # Under the lock: a take queued ahead of this release on the lock
        # must be seen (and aborted) too. The take's locked section has no
        # await and the pending task never takes the lock, so this is quick.
        async with self._lock:
            taking, self._taking = self._taking, None
            if taking is not None:
                taking.cancel()
            await self._detach()

    async def _detach(self) -> None:
        writer, self._writer = self._writer, None
        reader, self._reader = self._reader, None
        try:
            if writer is not None:
                writer.stop()
                await wait_ended(writer, "writer")
            if reader is not None:
                reader.stop()
                await wait_ended(reader, "reader")
        finally:
            if self._holds_device:
                self._holds_device = False
                self._release_hold(self.device)

    def send(self, data: str) -> None:
        """Type *data* into the console; dropped unless in control."""
        writer = self._writer
        if writer is not None:
            writer.put(data.encode("utf-8"))

    async def close(self) -> None:
        """Release control, stop teeing the console and end every subscriber."""
        self._closed = True
        await self.release_control()
        self._console.remove_raw_listener(self._output.append)
        self._output.end()

    def _on_eof(self) -> None:
        # Reader thread: the console reached EOF.
        self.dead = True
        self._output.end()
        with contextlib.suppress(RuntimeError):  # the loop has closed
            self._loop.call_soon_threadsafe(self._release_after_eof)

    def _release_after_eof(self) -> None:
        self._eof_task = self._loop.create_task(self.release_control())


class ShellBridge:
    """The in-process Python shell, shared by any number of UI terminals."""

    def __init__(
        self,
        namespace: dict[str, Any],
        queue: ExecutionQueue,
        loop: asyncio.AbstractEventLoop,
    ) -> None:
        """Prepare a shell over *namespace*; no REPL runs until :meth:`open`.

        :param namespace: globals each REPL starts from (copied per open,
            since closing a ``PyShell`` clears its namespace)
        :param queue: the execution queue whose ``ALL`` hold the shell takes
        :param loop: event loop that owns the subscriber queues
        """
        self.is_open = False
        # Set for good by retire(): the deployment released this shell.
        self.retired = False
        self._namespace = namespace
        self._queue = queue
        self._loop = loop
        self._output = _Output(loop)
        self._lock = asyncio.Lock()
        self._shell: PyShell | None = None
        self._holds_all = False
        # The open waiting for the running job, or attaching, while there is one.
        self._opening: asyncio.Task[None] | None = None

    def subscribe(self) -> tuple[str, asyncio.Queue[str | None]]:
        """Return the scrollback so far and a queue of what follows.

        :return: ``(snapshot, queue)``; the queue yields ``None`` when the
            REPL exits or the shell is closed
        """
        return self._output.subscribe()

    def unsubscribe(self, queue: asyncio.Queue[str | None]) -> None:
        """Stop feeding *queue*; unknown queues are ignored."""
        self._output.unsubscribe(queue)

    async def open(self, cols: int = 80, rows: int = 24) -> None:
        """Hold everything, wait for the running job, then start the REPL.

        Concurrent callers share one open. A :meth:`close` while it waits
        aborts it at once: ``ALL`` is released, no REPL starts, and this
        returns with :attr:`is_open` False. Cancelling the caller closes too.

        :param cols: terminal columns
        :param rows: terminal rows
        :raises ControlRefused: when the shell was retired or anything is
            already held
        """
        async with self._lock:
            if self._opening is None and not self.is_open:
                if self.retired:
                    msg = "the deployment was released; this shell cannot open"
                    raise ControlRefused(msg)
                conflict = self._queue.holds.try_hold(ALL, _SHELL_HOLD_REASON)
                if conflict is not None:
                    raise ControlRefused(conflict)
                self._holds_all = True
                self._opening = self._loop.create_task(self._start(cols, rows))
            opening = self._opening
        if opening is not None:
            await _await_pending(opening, self.close)

    async def _start(self, cols: int, rows: int) -> None:
        try:
            await self._queue.wait_idle(frozenset({ALL}))
        except asyncio.CancelledError:
            raise  # close() releases the hold
        except Exception:
            self._opening = None
            self._release()
            raise
        shell = PyShell(dict(self._namespace), self._queue)
        self._shell = shell
        attach = self._loop.run_in_executor(
            None,
            functools.partial(
                shell.attach,
                cols,
                rows,
                on_output=self._output.append,
                on_exit=functools.partial(self._on_exit, shell),
            ),
        )
        try:
            await asyncio.shield(attach)
        except asyncio.CancelledError:
            # close() came mid-attach: let the REPL finish starting so that
            # close() (which waits for this task) can end it.
            await attach
            raise
        except Exception:
            self._shell = None
            self._opening = None
            self._release()
            raise
        self._opening = None
        # The REPL may already have exited (and released) meanwhile.
        self.is_open = self._shell is shell

    def send(self, data: str) -> None:
        """Type *data* into the REPL; Ctrl+C interrupts a running statement."""
        shell = self._shell
        if shell is None:
            return
        if data == "\x03" and shell.running_statement:
            shell.interrupt()
            return
        shell.write(data.encode("utf-8"))

    def resize(self, rows: int, cols: int) -> None:
        """Resize the REPL's terminal."""
        if self._shell is not None:
            self._shell.resize(rows, cols)

    def interrupt(self) -> None:
        """Raise KeyboardInterrupt in a running statement (best effort)."""
        if self._shell is not None:
            self._shell.interrupt()

    async def close(self) -> None:
        """Abort a pending open or end the REPL; release ``ALL``; end subscribers.

        Never waits for a job. Cancelling the caller does not cut it short.
        """
        await asyncio.shield(self._close())

    async def _close(self) -> None:
        # Under the lock: an open queued ahead of this close on the lock must
        # be seen (and aborted) too. The pending open never takes the lock,
        # so awaiting it here cannot deadlock.
        async with self._lock:
            opening, self._opening = self._opening, None
            if opening is not None:
                opening.cancel()
                # Its outcome was the opener's to report.
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await opening
            shell, self._shell = self._shell, None
            self.is_open = False
            try:
                if shell is not None:
                    await self._loop.run_in_executor(None, shell.close)
            finally:
                self._release()
                self._output.end()

    async def retire(self) -> None:
        """Close the shell for good: every later :meth:`open` is refused.

        A plain :meth:`close` lets the shell be opened again; the registry
        retires it when the deployment is released, so a stale page cannot
        start a REPL over a released session.
        """
        self.retired = True
        await self.close()

    def _on_exit(self, shell: PyShell) -> None:
        # REPL output thread: the REPL ended by itself (exit(), Ctrl+D).
        with contextlib.suppress(RuntimeError):  # the loop has closed
            self._loop.call_soon_threadsafe(self._exited, shell)

    def _exited(self, shell: PyShell) -> None:
        if self._shell is not shell:
            return
        self._shell = None
        self.is_open = False
        self._release()
        self._output.end()

    def _release(self) -> None:
        if self._holds_all:
            self._holds_all = False
            self._queue.holds.release(ALL)


class ConsoleRegistry:
    """Every console bridge and the shell bridge of one deployment."""

    def __init__(
        self, queue: ExecutionQueue, loop: asyncio.AbstractEventLoop
    ) -> None:
        """Initialise an empty registry.

        :param queue: the deployment's execution queue
        :param loop: the UI event loop
        """
        self._queue = queue
        self._loop = loop
        self._consoles: dict[str, ConsoleBridge] = {}
        self._shell: ShellBridge | None = None

    def list_consoles(self, device_manager: Any) -> dict[str, list[str]]:  # noqa: ANN401
        """Map each device with interactive consoles to their names.

        :param device_manager: boardfarm device manager
        :return: device name -> console names
        """
        found: dict[str, list[str]] = {}
        for name, device in device_manager.get_devices_by_type(BoardfarmDevice).items():
            try:
                consoles = device.get_interactive_consoles()
            except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                _log.warning("cannot list consoles of %s", name, exc_info=True)
                continue
            if consoles:
                found[name] = list(consoles)
        return found

    def get(self, device_manager: Any, device: str, console: str) -> ConsoleBridge:  # noqa: ANN401
        """Return the bridge of a device console, creating it once.

        :param device_manager: boardfarm device manager
        :param device: device name
        :param console: console name on that device
        :return: the cached bridge
        :raises KeyError: when the device has no such console (an unknown
            device raises boardfarm's ``DeviceNotFound``)
        """
        key = f"{device}/{console}"
        bridge = self._consoles.get(key)
        if bridge is None:
            spawn = device_manager.get_device_by_name(device).get_interactive_consoles()[
                console
            ]
            bridge = ConsoleBridge(
                device,
                console,
                spawn,
                self._queue,
                self._loop,
                release_hold=self._release_device,
            )
            self._consoles[key] = bridge
        return bridge

    def shell(self, namespace_factory: Callable[[], dict[str, Any]]) -> ShellBridge:
        """Return the shell bridge, building its namespace on first use.

        :param namespace_factory: builds the shell namespace
        :return: the cached shell bridge
        """
        if self._shell is None:
            self._shell = ShellBridge(namespace_factory(), self._queue, self._loop)
        return self._shell

    async def close_all(self) -> None:
        """Close every console bridge, then retire the shell, and forget them all."""
        # Closed while still registered: a device hold shared by two of its
        # consoles is kept until the last one lets go.
        for bridge in list(self._consoles.values()):
            await bridge.close()
        self._consoles.clear()
        shell, self._shell = self._shell, None
        if shell is not None:
            await shell.retire()

    def _release_device(self, device: str) -> None:
        # Another console of the same device may still hold it.
        for bridge in self._consoles.values():
            if bridge.device == device and bridge._holds_device:  # noqa: SLF001
                return
        self._queue.holds.release(device)


def build_shell_namespace(runtime: Any) -> dict[str, Any]:  # noqa: ANN401
    """Seed the Python shell: boardfarm's namespace, the config and each device.

    Devices are bound by name made into an identifier (non-word characters
    become ``_``, a leading digit gets a ``_`` prefix); no existing key is
    ever overwritten.

    :param runtime: boardfarm runtime context, with devices registered
    :return: the namespace
    """
    namespace = build_namespace(runtime)
    namespace.setdefault("boardfarm_config", runtime.config)
    device_manager = runtime.device_manager
    if device_manager is not None:
        for name, device in device_manager.get_devices_by_type(BoardfarmDevice).items():
            ident = re.sub(r"\W", "_", name)
            if ident[:1].isdigit():
                ident = f"_{ident}"
            namespace.setdefault(ident, device)
    return namespace
