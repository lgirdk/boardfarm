import asyncio
import logging
import threading
import time

import pytest
from boardfarm3.api.console import ConsoleCapture
from boardfarm3.lib import device_manager as device_manager_module

from boardfarm_ui.consoles import ShellBridge
from boardfarm_ui.deployment import (
    DeploymentBusy,
    DeployState,
    Deployment,
    RedeployUnavailable,
)
from tests.fakes import FakeRuntime
from tests.fakes import fake_deploy_request as req

_TIMEOUT = 5.0


async def wait_until(predicate):
    deadline = time.monotonic() + _TIMEOUT
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail("condition not met within the timeout")
        await asyncio.sleep(0.02)


async def test_deploy_ready_then_release(tmp_path):
    fake = FakeRuntime()
    d = Deployment(fake.factory)
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    await d.release()
    assert d.state is DeployState.IDLE
    assert fake.calls == ["resolve", "register_devices", "boot", "release:success"]
    assert d.runtime is None and d.consoles is None


async def test_boot_failure_is_failed_with_traceback(tmp_path):
    fake = FakeRuntime(boot_error=RuntimeError("no serial"))
    d = Deployment(fake.factory)
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.FAILED)
    assert "no serial" in d.error
    assert "Traceback" in d.error
    await d.release()
    assert d.state is DeployState.IDLE
    assert fake.calls[-1] == "release:failed"


async def test_resolve_failure_is_failed_without_consoles(tmp_path):
    fake = FakeRuntime(resolve_error=ValueError("bad inventory"))
    d = Deployment(fake.factory)
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.FAILED)
    assert "bad inventory" in d.error
    assert d.consoles is None
    assert "boot" not in fake.calls
    await d.release()
    assert d.state is DeployState.IDLE


async def test_second_deploy_is_busy(tmp_path):
    fake = FakeRuntime()
    d = Deployment(fake.factory)
    await d.deploy(req(tmp_path))
    with pytest.raises(DeploymentBusy):
        await d.deploy(req(tmp_path))
    assert await d.shutdown(timeout=5) == []
    assert d.state is DeployState.IDLE


async def test_redeploy_unavailable_while_device_manager_is_set(tmp_path):
    device_manager_module._DEVICE_MANAGER_INSTANCE = object()
    d = Deployment(FakeRuntime().factory)
    with pytest.raises(RedeployUnavailable):
        await d.deploy(req(tmp_path))
    assert d.state is DeployState.IDLE
    assert d.queue is None and d.log is None


async def test_release_during_boot_runs_after_boot(tmp_path):
    gate = threading.Event()
    fake = FakeRuntime(boot_gate=gate)
    d = Deployment(fake.factory)
    await d.deploy(req(tmp_path))
    await wait_until(lambda: "boot" in fake.calls)
    await d.release()
    assert d.state is DeployState.RELEASING and d.release_pending
    await d.release()  # a second request while pending is a no-op
    gate.set()
    await wait_until(lambda: d.state is DeployState.IDLE)
    assert fake.calls[-1] == "release:success"
    assert fake.calls.count("release:success") == 1
    assert not d.release_pending


async def test_wait_idle_waits_for_a_pending_release(tmp_path):
    gate = threading.Event()
    fake = FakeRuntime(boot_gate=gate)
    d = Deployment(fake.factory)
    await d.wait_idle()  # nothing deployed: returns at once
    await d.deploy(req(tmp_path))
    await d.release()  # only records the release while booting
    waiter = asyncio.create_task(d.wait_idle())
    await asyncio.sleep(0.2)
    assert not waiter.done() and d.state is DeployState.RELEASING
    gate.set()
    await asyncio.wait_for(waiter, _TIMEOUT)
    assert d.state is DeployState.IDLE and fake.calls[-1] == "release:success"


async def test_restart_hint_only_when_a_redeploy_fails_to_configure(tmp_path):
    runtimes = iter([
        FakeRuntime(resolve_error=RuntimeError("first")),
        FakeRuntime(),
        FakeRuntime(resolve_error=RuntimeError("third")),
    ])
    d = Deployment(lambda o: next(runtimes))
    await d.deploy(req(tmp_path))
    assert d.state is DeployState.FAILED and d.error_hint is None
    await d.release()
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    assert d.error_hint is None
    await d.release()
    await d.deploy(req(tmp_path))
    assert d.state is DeployState.FAILED and "third" in d.error
    assert "Restart boardfarm-ui to deploy again if this persists" in d.error_hint
    await d.release()


async def test_release_twice_releases_once(tmp_path):
    fake = FakeRuntime()
    d = Deployment(fake.factory)
    await d.release()  # nothing deployed: no-op
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    await asyncio.gather(d.release(), d.release())
    assert d.state is DeployState.IDLE
    assert [c for c in fake.calls if c.startswith("release")] == ["release:success"]
    await d.release()
    assert d.state is DeployState.IDLE


async def test_redeploy_after_release(tmp_path):
    d = Deployment(lambda o: FakeRuntime().factory(o))
    for _ in range(2):
        await d.deploy(req(tmp_path))
        await wait_until(lambda: d.state is DeployState.READY)
        await d.release()
    assert d.state is DeployState.IDLE


async def test_options_and_payload_passed(tmp_path):
    seen = {}
    fake = FakeRuntime()
    d = Deployment(lambda o: (seen.setdefault("o", o), fake.factory(o))[1])
    r = req(tmp_path, skip_boot=True, plugin_args={"ldap_credentials": "u;p"})
    await d.deploy(r)
    await wait_until(lambda: d.state is DeployState.READY)
    assert seen["o"].board_name == "b1" and seen["o"].skip_boot
    assert seen["o"].plugin_args == {"ldap_credentials": "u;p"}
    assert seen["o"].save_console_logs == str(r.console_log_dir)
    assert fake.payload == {"inventory": r.inventory, "env": r.env}
    assert d.board == "b1"
    await d.release()


async def test_capture_collects_framework_log(tmp_path):
    fake = FakeRuntime(log_on_boot="booting board")
    d = Deployment(fake.factory)
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    events, _ = d.log.read(0)
    assert any("booting board" in e.line for e in events)
    capture = d._capture
    assert capture in logging.getLogger("boardfarm3").handlers
    await d.release()
    # The capture is gone, but the last deployment's log stays readable.
    for name in ("boardfarm3", "pexpect"):
        assert not any(
            isinstance(h, ConsoleCapture) for h in logging.getLogger(name).handlers
        )
    assert any("booting board" in e.line for e in d.log.read(0)[0])


async def test_add_marker_logs_on_pexpect_loggers(tmp_path):
    logging.getLogger("pexpect.dut.console")  # a device console logger
    d = Deployment(FakeRuntime().factory)
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    await d.add_marker("step one")
    lines = [e.line for e in d.log.read(0, device="dut")[0]]
    assert lines == ["#" * 80, f"#{'STEP ONE': ^78}#", "#" * 80]
    await d.release()


async def test_devices_and_shell(tmp_path):
    class FakeCpe:
        pass

    fake = FakeRuntime(devices={"dut": FakeCpe()})
    d = Deployment(fake.factory)
    assert d.devices() == []
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    assert d.devices() == [("dut", "debian_cpe", "FakeCpe")]
    shell = d.shell()
    assert isinstance(shell, ShellBridge)
    assert d.shell() is shell
    await d.release()
    assert d.devices() == []


async def test_remove_on_change_stops_callbacks(tmp_path):
    seen = []
    d = Deployment(FakeRuntime().factory)

    def cb():
        seen.append(d.state)

    d.on_change(cb)
    d.remove_on_change(cb)
    d.remove_on_change(cb)  # unknown: ignored
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    await d.release()
    assert seen == []


async def test_on_change_fires_on_every_transition(tmp_path):
    seen = []
    d = Deployment(FakeRuntime().factory)

    def broken():
        raise RuntimeError("callback bug")

    d.on_change(broken)
    d.on_change(lambda: seen.append(d.state))
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    await d.release()
    assert seen == [
        DeployState.BOOTING,
        DeployState.READY,
        DeployState.RELEASING,
        DeployState.IDLE,
    ]


async def test_shutdown_with_nothing_deployed(tmp_path):
    d = Deployment(FakeRuntime().factory)
    assert await d.shutdown(timeout=1) == []


async def test_shutdown_times_out_when_boot_hangs(tmp_path):
    gate = threading.Event()
    fake = FakeRuntime(boot_gate=gate)
    d = Deployment(fake.factory)
    await d.deploy(req(tmp_path))
    assert await d.shutdown(timeout=0.3) == ["dut"]
    gate.set()
    await wait_until(lambda: d.state is DeployState.IDLE)
    assert fake.calls[-1] == "release:success"


async def test_release_while_building_devices_skips_boot(tmp_path):
    gate = threading.Event()
    fake = FakeRuntime()
    d = Deployment(lambda o: (gate.wait(5), fake.factory(o))[1])
    deploying = asyncio.create_task(d.deploy(req(tmp_path)))
    await wait_until(lambda: d.state is DeployState.BOOTING)
    await d.release()
    assert d.state is DeployState.RELEASING and d.release_pending
    gate.set()
    await deploying
    await wait_until(lambda: d.state is DeployState.IDLE)
    assert fake.calls == ["resolve", "register_devices", "release:failed"]


async def test_failed_device_release_is_recorded(tmp_path, caplog):
    fake = FakeRuntime(release_error=RuntimeError("stuck console"))
    d = Deployment(fake.factory)
    seen = []
    d.on_change(lambda: seen.append((d.state, d.release_error is not None)))
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    await d.release()
    assert d.state is DeployState.IDLE
    assert "stuck console" in d.release_error
    assert d.held_devices == ["dut"]
    assert seen[-1] == (DeployState.IDLE, True)
    assert d.queue is None and d.runtime is None
    assert device_manager_module._DEVICE_MANAGER_INSTANCE is None
    assert not any(
        isinstance(h, ConsoleCapture)
        for h in logging.getLogger("boardfarm3").handlers
    )
    with caplog.at_level(logging.WARNING, logger="boardfarm_ui.deployment"):
        assert await d.shutdown(timeout=5) == ["dut"]
    assert any("may still be held: dut" in r.getMessage() for r in caplog.records)
    # The next deployment starts with a clean slate.
    fake.release_error = None
    await d.deploy(req(tmp_path))
    assert d.release_error is None and d.held_devices == []
    await wait_until(lambda: d.state is DeployState.READY)
    assert await d.shutdown(timeout=5) == []


async def test_shutdown_reports_failed_release_when_deployed(tmp_path, caplog):
    d = Deployment(FakeRuntime(release_error=RuntimeError("stuck")).factory)
    await d.deploy(req(tmp_path))
    await wait_until(lambda: d.state is DeployState.READY)
    with caplog.at_level(logging.WARNING, logger="boardfarm_ui.deployment"):
        assert await d.shutdown(timeout=5) == ["dut"]
    assert d.state is DeployState.IDLE
    assert any("may still be held: dut" in r.getMessage() for r in caplog.records)


async def test_shell_refused_unless_ready_or_failed(tmp_path):
    gate = threading.Event()
    fake = FakeRuntime(boot_gate=gate)
    d = Deployment(fake.factory)
    with pytest.raises(RuntimeError):
        d.shell()
    await d.deploy(req(tmp_path))
    await wait_until(lambda: "boot" in fake.calls)
    with pytest.raises(RuntimeError):
        d.shell()  # booting
    await d.release()
    with pytest.raises(RuntimeError):
        d.shell()  # releasing
    gate.set()
    await wait_until(lambda: d.state is DeployState.IDLE)


async def test_unexpected_start_failure_ends_failed(tmp_path, monkeypatch):
    def broken_registry(*args):
        raise RuntimeError("registry bug")

    monkeypatch.setattr("boardfarm_ui.deployment.ConsoleRegistry", broken_registry)
    fake = FakeRuntime()
    d = Deployment(fake.factory)
    await d.deploy(req(tmp_path))
    assert d.state is DeployState.FAILED
    assert "registry bug" in d.error
    await d.release()
    assert d.state is DeployState.IDLE
    assert fake.calls[-1] == "release:failed"
