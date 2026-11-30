import asyncio
import re
import threading
import time
from argparse import Namespace
from types import SimpleNamespace

import pytest
from boardfarm3.api.execution import ExecutionQueue, JobState
from boardfarm3.api.holds import ALL

from boardfarm_ui.consoles import (
    ConsoleBridge,
    ConsoleRegistry,
    ControlRefused,
    ShellBridge,
    build_shell_namespace,
)
from tests._cat_console import CatConsole

_TIMEOUT = 5.0
_CSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][0-9A-B]|\x1b[=>]")


async def read_until(live, needle, reply=None):
    """Collect chunks from *live*, escapes stripped, until *needle* appears.

    *reply* answers cursor position requests as xterm.js would.
    """
    seen = ""
    deadline = time.monotonic() + _TIMEOUT
    while needle not in seen:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            pytest.fail(f"{needle!r} not seen; got {seen[-500:]!r}")
        try:
            chunk = await asyncio.wait_for(live.get(), remaining)
        except TimeoutError:
            continue
        assert chunk is not None, f"stream ended before {needle!r}; got {seen!r}"
        if reply is not None and "\x1b[6n" in chunk:
            reply("\x1b[1;1R")
        seen += _CSI.sub("", chunk)
    return seen


async def wait_until(predicate):
    deadline = time.monotonic() + _TIMEOUT
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail("condition not met within the timeout")
        await asyncio.sleep(0.02)


@pytest.fixture(autouse=True)
async def _no_leaked_threads():
    yield
    await wait_until(lambda: not [
        t for t in threading.enumerate()
        if t.name.startswith(("terminal-", "pyshell-"))
    ])


@pytest.fixture
def cat():
    console = CatConsole("ui_console_test")
    yield console
    console.close(force=True)


@pytest.fixture
def cat2():
    console = CatConsole("ui_console_test2")
    yield console
    console.close(force=True)


@pytest.fixture
def q():
    queue = ExecutionQueue()
    yield queue
    queue.shutdown()


async def test_output_reaches_subscriber_and_scrollback(cat, q):
    br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    assert br.key == "dut/console"
    await br.take_control()
    _, live = br.subscribe()
    br.send("hello\n")
    assert "hello" in await read_until(live, "hello")
    snapshot, _ = br.subscribe()
    assert "hello" in snapshot
    await br.close()


async def test_send_ignored_without_control(cat, q):
    br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    br.send("lost\n")
    assert not br.controlled
    # Had "lost" been typed, cat would echo it before "kept".
    _, live = br.subscribe()
    await br.take_control()
    br.send("kept\n")
    assert "lost" not in await read_until(live, "kept")
    await br.close()


async def test_take_control_holds_device_and_release_frees_it(cat, q):
    br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    await br.take_control()
    assert br.controlled and q.holds.is_held("dut")
    await br.release_control()
    assert not br.controlled and not q.holds.is_held("dut")
    await br.close()


async def test_shell_holds_all_and_blocks_terminal(cat, q):
    loop = asyncio.get_running_loop()
    shell = ShellBridge({"x": 41}, q, loop)
    br = ConsoleBridge("dut", "console", cat, q, loop)
    try:
        _, live = shell.subscribe()
        await shell.open()
        assert shell.is_open and q.holds.is_held(ALL)
        with pytest.raises(ControlRefused, match="Python shell is open"):
            await br.take_control()
        await read_until(live, ">>>", reply=shell.send)
        shell.send("x + 1\r")
        assert "42" in await read_until(live, "42", reply=shell.send)
    finally:
        await shell.close()
        await br.close()
    assert not shell.is_open and not q.holds.is_held(ALL)


async def test_shell_ctrl_c_interrupts_running_statement(q):
    shell = ShellBridge({}, q, asyncio.get_running_loop())
    _, live = shell.subscribe()
    await shell.open()
    try:
        await read_until(live, ">>>", reply=shell.send)
        shell.send("while True: pass\r")
        await wait_until(lambda: shell._shell.running_statement)
        shell.send("\x03")
        shell.send('print("al" + "ive")\r')
        assert "alive" in await read_until(live, "alive", reply=shell.send)
    finally:
        await shell.close()


async def test_shell_refused_while_terminal_controls(cat, q):
    loop = asyncio.get_running_loop()
    br = ConsoleBridge("dut", "console", cat, q, loop)
    shell = ShellBridge({}, q, loop)
    await br.take_control()
    with pytest.raises(ControlRefused, match="held by a UI terminal"):
        await shell.open()
    assert not shell.is_open
    await br.close()
    assert not q.holds.is_held("dut")


async def test_console_eof_releases_hold(cat, q):
    br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    _, live = br.subscribe()
    await br.take_control()
    cat.terminate(force=True)
    await wait_until(lambda: br.dead and not q.holds.is_held("dut"))
    assert not br.controlled
    # The fan-out's None sentinel tells subscribers the console is gone.
    while await asyncio.wait_for(live.get(), _TIMEOUT) is not None:
        pass
    await br.close()


async def _running_job(q, devices):
    """Submit a job that blocks until the returned gate is set."""
    gate = threading.Event()
    job = await q.submit(gate.wait, mode="async", devices=devices)
    await wait_until(lambda: job.state is JobState.RUNNING)
    return gate, job


def _bridge_threads():
    return [t for t in threading.enumerate() if t.name.startswith(("terminal-", "pyshell-"))]


@pytest.mark.parametrize("abort", ["release", "close", "cancel"])
async def test_pending_take_control_is_aborted_without_waiting(cat, q, abort):
    br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    gate, job = await _running_job(q, frozenset({"dut"}))
    try:
        take = asyncio.create_task(br.take_control())
        await wait_until(lambda: q.holds.is_held("dut"))
        if abort == "release":
            await asyncio.wait_for(br.release_control(), 1)
        elif abort == "close":
            await asyncio.wait_for(br.close(), 1)
        else:
            take.cancel()
        if abort == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(take, 1)
        else:
            await asyncio.wait_for(take, 1)  # returns quietly
        assert not q.holds.is_held("dut")
        gate.set()
        await wait_until(lambda: job.state is JobState.DONE)
        await asyncio.sleep(0.1)
        assert not br.controlled and not _bridge_threads()
    finally:
        gate.set()
        await br.close()


@pytest.mark.parametrize("abort", ["close", "cancel"])
async def test_pending_shell_open_is_aborted_without_waiting(q, abort):
    shell = ShellBridge({}, q, asyncio.get_running_loop())
    gate, job = await _running_job(q, frozenset({ALL}))
    try:
        opening = asyncio.create_task(shell.open())
        await wait_until(lambda: q.holds.is_held(ALL))
        if abort == "close":
            await asyncio.wait_for(shell.close(), 1)
        else:
            opening.cancel()
        if abort == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(opening, 1)
        else:
            await asyncio.wait_for(opening, 1)  # returns quietly
        assert not q.holds.is_held(ALL)
        gate.set()
        await wait_until(lambda: job.state is JobState.DONE)
        await asyncio.sleep(0.1)
        assert not shell.is_open and not _bridge_threads()
    finally:
        gate.set()
        await shell.close()


async def _until_locked(bridge):
    while not bridge._lock.locked():
        await asyncio.sleep(0)


async def test_release_queued_behind_a_take_aborts_it(cat, q):
    # R1 stops the threads under the lock; take T queues on the lock; R2
    # queues behind T. R2 must abort T's pending take, not just drop the hold.
    br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    await br.take_control()
    gate = threading.Event()
    job = await q.submit(gate.wait, mode="async", devices=frozenset({"dut"}), bypass_holds=True)
    try:
        await wait_until(lambda: job.state is JobState.RUNNING)
        r1 = asyncio.create_task(br.release_control())
        await _until_locked(br)
        take = asyncio.create_task(br.take_control())
        await asyncio.sleep(0)
        r2 = asyncio.create_task(br.release_control())
        await asyncio.wait_for(asyncio.gather(r1, r2), _TIMEOUT)
        await asyncio.wait_for(take, 1)  # aborted by R2: returns quietly
        assert not q.holds.is_held("dut")
        gate.set()
        await wait_until(lambda: job.state is JobState.DONE)
        await asyncio.sleep(0.1)
        assert not br.controlled and not _bridge_threads()
    finally:
        gate.set()
        await br.close()


async def test_close_queued_behind_an_open_aborts_it(q):
    # C1 ends the REPL under the lock; open O queues on the lock; C2 queues
    # behind O. C2 must close what O starts, leaving no REPL behind.
    shell = ShellBridge({"x": 1}, q, asyncio.get_running_loop())
    await shell.open()
    try:
        c1 = asyncio.create_task(shell.close())
        await _until_locked(shell)
        opening = asyncio.create_task(shell.open())
        await asyncio.sleep(0)
        c2 = asyncio.create_task(shell.close())
        await asyncio.wait_for(asyncio.gather(c1, opening, c2), _TIMEOUT)
        await asyncio.sleep(0.5)
        assert not shell.is_open and not q.holds.is_held(ALL)
        assert not _bridge_threads()
    finally:
        await shell.close()


async def test_concurrent_take_control_callers_share_one_take(cat, q):
    br = ConsoleBridge("dut", "console", cat, q, asyncio.get_running_loop())
    gate, job = await _running_job(q, frozenset({"dut"}))
    try:
        first = asyncio.create_task(br.take_control())
        second = asyncio.create_task(br.take_control())
        await asyncio.sleep(0.1)
        assert not first.done() and not second.done()
        gate.set()
        await asyncio.wait_for(asyncio.gather(first, second), _TIMEOUT)
        assert br.controlled
    finally:
        gate.set()
        await br.close()


class _Device:
    def __init__(self, consoles):
        self.consoles = consoles

    def get_interactive_consoles(self):
        return dict(self.consoles)


class _DeviceManager:
    def __init__(self, devices):
        self.devices = devices

    def get_device_by_name(self, name):
        return self.devices[name]

    def get_devices_by_type(self, _device_type):
        return dict(self.devices)


async def test_registry_caches_bridges_and_closes_all(cat, cat2, q):
    dm = _DeviceManager({
        "dut": _Device({"console": cat, "arm": cat2}),
        "wan": _Device({}),
    })
    reg = ConsoleRegistry(q, asyncio.get_running_loop())
    assert reg.list_consoles(dm) == {"dut": ["console", "arm"]}
    first = reg.get(dm, "dut", "console")
    assert reg.get(dm, "dut", "console") is first and first.key == "dut/console"
    second = reg.get(dm, "dut", "arm")
    shell = reg.shell(lambda: {"x": 1})
    assert reg.shell(lambda: {}) is shell

    # Two consoles of one device: the hold stays until both are released.
    await first.take_control()
    await second.take_control()
    await first.release_control()
    assert q.holds.is_held("dut")
    await reg.close_all()
    assert not second.controlled and not q.holds.is_held("dut")
    assert reg.get(dm, "dut", "console") is not first
    await reg.close_all()


async def test_shell_reopens_after_a_user_close(q):
    shell = ShellBridge({"x": 41}, q, asyncio.get_running_loop())
    for _ in range(2):
        await shell.open()
        assert shell.is_open and not shell.retired
        await shell.close()
        assert not shell.is_open and not q.holds.is_held(ALL)


async def test_shell_retired_by_close_all_refuses_to_open(cat, q):
    dm = _DeviceManager({"dut": _Device({"console": cat})})
    reg = ConsoleRegistry(q, asyncio.get_running_loop())
    console = reg.get(dm, "dut", "console")
    shell = reg.shell(lambda: {"x": 1})
    await reg.close_all()  # what a deployment release does
    assert shell.retired and console.closed
    with pytest.raises(ControlRefused, match="released"):
        await shell.open()
    assert not shell.is_open and not q.holds.is_held(ALL)
    assert not [t for t in threading.enumerate() if t.name.startswith("pyshell-")]
    with pytest.raises(ControlRefused, match="closed"):
        await console.take_control()


async def test_console_reports_shell_hold(cat, q):
    loop = asyncio.get_running_loop()
    console = ConsoleBridge("dut", "console", cat, q, loop)
    shell = ShellBridge({}, q, loop)
    assert not console.shell_open
    await shell.open()
    try:
        assert console.shell_open
    finally:
        await shell.close()
    assert not console.shell_open
    await console.close()


def test_build_shell_namespace_binds_devices(fake_runtime):
    ns = build_shell_namespace(fake_runtime)
    assert ns["board"] is fake_runtime.devices["board"]
    assert ns["lan_1"] is fake_runtime.devices["lan-1"]
    assert ns["_1wan"] is fake_runtime.devices["1wan"]
    assert ns["boardfarm_config"] is fake_runtime.config
    assert ns["device_manager"] is fake_runtime.device_manager


def test_build_shell_namespace_never_overwrites(fake_runtime):
    fake_runtime.devices["device_manager"] = object()
    ns = build_shell_namespace(fake_runtime)
    assert ns["device_manager"] is fake_runtime.device_manager


@pytest.fixture
def fake_runtime():
    devices = {"board": object(), "lan-1": object(), "1wan": object()}
    return SimpleNamespace(
        devices=devices,
        device_manager=SimpleNamespace(get_devices_by_type=lambda _t: dict(devices)),
        cmdline_args=Namespace(board_name="b1"),
        options=SimpleNamespace(legacy=False),
        config=object(),
    )
