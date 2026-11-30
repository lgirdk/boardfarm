"""Reader and writer threads driving a shared pexpect console while in control."""

# Copied from boardfarm3/api/terminal.py @ 8c77895a
# (_Reader, _Writer, _set_nonblocking, _restore_flags; wait_ended is
# _wait_ended on asyncio instead of anyio). Private there, so copied here.

from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import os
import select
import threading
import time
from queue import SimpleQueue
from typing import TYPE_CHECKING, Any

import pexpect

if TYPE_CHECKING:
    from collections.abc import Callable

_log = logging.getLogger(__name__)

_READ_SIZE = 4096
# Bounds how long stopping the reader takes: it checks its stop flag this often.
_READ_TIMEOUT = 0.2
# How long the writer waits for room in a full console per lap; it checks its
# stop flag between laps.
_WRITE_WAIT = 0.1
# How often a detach checks whether the threads have ended.
_STOP_POLL = 0.02
# A detach still waiting after this long logs a warning (and keeps waiting).
_STOP_WARN_AFTER = 2.0


class _Reader:
    """Daemon thread draining a console while a human controls it.

    It discards what it reads: the console's raw tee has already published
    it to the viewers and the console log, and an empty pexpect buffer means
    the next ``expect()`` after the terminal starts on fresh output.
    """

    def __init__(self, console: Any, on_eof: Callable[[], None]) -> None:  # noqa: ANN401
        self._console = console
        self._on_eof = on_eof
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run,
            name=f"terminal-{getattr(console, 'name', 'console')}",
            daemon=True,
        )
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._console.read_nonblocking(_READ_SIZE, timeout=_READ_TIMEOUT)
            except pexpect.TIMEOUT:  # noqa: PERF203
                continue
            except pexpect.EOF:
                self._on_eof()
                return
            except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
                # A closed fd and the like: the console is gone, same as EOF.
                _log.exception("terminal reader stopped on a console error")
                self._on_eof()
                return

    def stop(self) -> None:
        """Ask the thread to stop after its current read."""
        self._stop.set()

    def is_alive(self) -> bool:
        """Tell whether the thread still runs.

        :return: True until the thread has ended
        :rtype: bool
        """
        return self._thread.is_alive()


class _Writer:
    """Daemon thread typing the controller's input into the console.

    Writes straight to the PTY: ``spawn.send`` sleeps ``delaybeforesend``
    (50 ms) per call, which would stall the event loop on every keystroke and
    make a paste crawl, and it wants text, which a frame boundary can split
    inside a multibyte character.

    The console fd is non-blocking while the writer runs, so a console that
    does not drain (a big paste into a slow serial line) never pins the thread
    in ``os.write``: it waits for room in short ``select`` laps and checks its
    stop flag between them. Stopping drops whatever input is still queued.
    """

    def __init__(self, console: Any) -> None:  # noqa: ANN401
        self._fd: int = console.child_fd
        self._stop = threading.Event()
        # None wakes the thread on stop; FIFO keeps keystrokes in order.
        self._pending: SimpleQueue[bytes | None] = SimpleQueue()
        self._flags = _set_nonblocking(self._fd)
        self._thread = threading.Thread(
            target=self._run,
            name=f"terminal-in-{getattr(console, 'name', 'console')}",
            daemon=True,
        )
        self._thread.start()

    def put(self, data: bytes) -> None:
        """Queue *data* for the console without blocking.

        :param data: raw input bytes
        :type data: bytes
        """
        if not self._stop.is_set():
            self._pending.put(data)

    def _run(self) -> None:
        try:
            while not self._stop.is_set():
                data = self._pending.get()
                if data is None or not self._write_all(memoryview(data)):
                    return
        finally:
            _restore_flags(self._fd, self._flags)

    def _write_all(self, view: memoryview) -> bool:
        """Write *view* to the console, waiting for room in short laps.

        :param view: bytes still to write
        :type view: memoryview
        :return: False when the writer must end (stopped or console gone)
        :rtype: bool
        """
        while view:
            if self._stop.is_set():
                return False
            try:
                written = os.write(self._fd, view)
            except BlockingIOError:
                written = 0
            except OSError:
                # The console is gone; the reader reports it as EOF.
                _log.exception("terminal writer stopped on a console error")
                return False
            if written:
                view = view[written:]
                continue
            # The fd may close meanwhile; the next lap's write reports it.
            with contextlib.suppress(OSError, ValueError):
                select.select([], [self._fd], [], _WRITE_WAIT)
        return True

    def stop(self) -> None:
        """Ask the thread to stop now, dropping the input still queued."""
        self._stop.set()
        self._pending.put(None)

    def is_alive(self) -> bool:
        """Tell whether the thread still runs.

        :return: True until the thread has ended
        :rtype: bool
        """
        return self._thread.is_alive()


def _set_nonblocking(fd: int) -> int | None:
    """Make *fd* non-blocking.

    :param fd: file descriptor
    :type fd: int
    :return: its previous flags, or None when they could not be read
    :rtype: int | None
    """
    try:
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    except OSError:
        return None
    return flags


def _restore_flags(fd: int, flags: int | None) -> None:
    """Give *fd* back the *flags* :func:`_set_nonblocking` saved.

    :param fd: file descriptor
    :type fd: int
    :param flags: saved flags, or None to leave the fd alone
    :type flags: int | None
    """
    if flags is not None:
        with contextlib.suppress(OSError):
            fcntl.fcntl(fd, fcntl.F_SETFL, flags)


async def wait_ended(thread: _Reader | _Writer, what: str) -> None:
    """Poll, without blocking the loop, until *thread* has ended.

    :param thread: the stopped reader or writer
    :type thread: _Reader | _Writer
    :param what: name used in the slow-stop warning
    :type what: str
    """
    started = time.monotonic()
    warned = False
    while thread.is_alive():
        if not warned and time.monotonic() - started > _STOP_WARN_AFTER:
            _log.warning(
                "terminal %s still running %.0f s after stop", what, _STOP_WARN_AFTER
            )
            warned = True
        await asyncio.sleep(_STOP_POLL)
