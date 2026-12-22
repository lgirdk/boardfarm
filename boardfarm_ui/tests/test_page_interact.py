"""Interact page: deploy form, status, boot log, terminals and Python shell."""

import asyncio
import logging
import threading
import time

import pytest
from nicegui import background_tasks, events, ui

from boardfarm_ui.deployment import Deployment, DeployState
from boardfarm_ui.state import get_state
from tests._cat_console import CatConsole
from tests.fakes import FakeConsoleDevice, FakeRuntime

_TIMEOUT = 10.0


async def wait_until(predicate, timeout=_TIMEOUT):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail("condition not met within the timeout")
        await asyncio.sleep(0.02)


@pytest.fixture
async def _no_leaked_threads():
    yield
    await wait_until(lambda: not [
        t for t in threading.enumerate()
        if t.name.startswith(("terminal-", "pyshell-"))
    ])


@pytest.fixture
def _quiet_failed_jobs(caplog):
    """Failing boot/release jobs are logged as ERRORs (queue, deployment); expected here."""
    caplog.set_level(logging.CRITICAL, logger="boardfarm3.api.execution")
    caplog.set_level(logging.CRITICAL, logger="boardfarm_ui.deployment")


@pytest.fixture
def cat():
    console = CatConsole("ui_interact_test")
    yield console
    console.close(force=True)


def _enabled(user, text):
    return [getattr(e, "enabled", True) for e in user.find(text).elements]


def _pumps():
    return [
        t for t in background_tasks.running_tasks
        if t.get_name().startswith("xterm pump") and not t.done()
    ]


def _type(user, bridge, text):
    """Emit xterm's ``data`` event, as typing into the bridge's terminal does."""
    term = next(e for e in user.find(kind=ui.xterm).elements if e._bridge is bridge)
    for listener in list(term._event_listeners.values()):
        if listener.type == "data":
            events.handle_event(
                listener.handler,
                events.GenericEventArguments(sender=term, client=user.client, args=text),
            )


async def _read_until(queue, needle):
    seen = ""
    deadline = time.monotonic() + _TIMEOUT
    while needle not in seen:
        assert time.monotonic() < deadline, f"{needle!r} not seen in {seen!r}"
        try:
            chunk = await asyncio.wait_for(queue.get(), 0.2)
        except TimeoutError:
            continue
        assert chunk is not None
        seen += chunk
    return seen


def _mode(user):
    return [e.text for e in user.find(marker="terminal-mode").elements]


async def _deploy_with_console(user, cat):
    fake = FakeRuntime(devices={"dut": FakeConsoleDevice(console=cat)})
    deployment = Deployment(fake.factory)
    get_state().deployment = deployment
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("ready", retries=50)
    return deployment


# --- from the brief -------------------------------------------------------


async def test_deploy_and_release(user, loaded_store):
    get_state().deployment = Deployment(lambda o: FakeRuntime())
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("ready")
    user.find("Release board").click()
    await user.should_see("Deploy")


@pytest.mark.usefixtures("_quiet_failed_jobs")
async def test_failed_boot_shows_traceback(user, loaded_store):
    get_state().deployment = Deployment(
        lambda o: FakeRuntime(boot_error=RuntimeError("no serial"))
    )
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("failed")
    await user.should_see("no serial")


async def test_interact_reattaches_during_boot(user, loaded_store):
    gate = threading.Event()
    get_state().deployment = Deployment(
        lambda o: FakeRuntime(boot_gate=gate, log_on_boot="flashing image")
    )
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("booting")
    await user.open("/")
    await user.open("/interact")
    await user.should_see("booting")
    await user.should_see("flashing image")
    gate.set()
    await user.should_see("ready")


async def test_release_while_booting_waits_for_boot(user, loaded_store):
    gate = threading.Event()
    get_state().deployment = Deployment(lambda o: FakeRuntime(boot_gate=gate))
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("booting")
    user.find("Release board").click()
    await user.should_see("releasing after current step")
    assert _enabled(user, "Release board") == [False]
    gate.set()
    await user.should_see("Deploy", retries=50)


async def test_deploy_refused_while_run_active(user, loaded_store):
    get_state().executor.active = object()  # sentinel
    try:
        await user.open("/interact")
        user.find("Deploy").click()
        await user.should_see("A test run is active")
        assert get_state().deployment.state is DeployState.IDLE
    finally:
        get_state().executor.active = None


async def test_deploy_refused_while_run_starting(user, loaded_store):
    get_state().executor._starting = True  # between start() and the spawn
    try:
        await user.open("/interact")
        user.find("Deploy").click()
        await user.should_see("A test run is active")
        assert get_state().deployment.state is DeployState.IDLE
    finally:
        get_state().executor._starting = False


@pytest.mark.usefixtures("_quiet_failed_jobs")
async def test_failed_redeploy_suggests_restart(user, loaded_store, tmp_path):
    from tests.fakes import fake_deploy_request  # noqa: PLC0415

    runtimes = iter([FakeRuntime(), FakeRuntime(resolve_error=RuntimeError("bad config"))])
    deployment = Deployment(lambda o: next(runtimes))
    get_state().deployment = deployment
    await deployment.deploy(fake_deploy_request(tmp_path))
    await deployment.release()
    await deployment.wait_idle()
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("bad config")
    await user.should_see("Restart boardfarm-ui to deploy again if this persists")


@pytest.mark.usefixtures("_quiet_failed_jobs")
async def test_first_failed_deploy_does_not_suggest_restart(user, loaded_store):
    get_state().deployment = Deployment(
        lambda o: FakeRuntime(resolve_error=RuntimeError("bad config"))
    )
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("bad config")
    await user.should_not_see("Restart boardfarm-ui")


async def test_bad_plugin_args_rejected(user, loaded_store):
    await user.open("/interact")
    user.find("Plugin args").type("not-a-pair")
    user.find("Deploy").click()
    await user.should_see("key=value")
    # the placeholder says key=value too: the error must be a notification
    await wait_until(lambda: any("key=value" in m for m in user.notify.messages))
    assert get_state().deployment.state is DeployState.IDLE


# --- deploy form ----------------------------------------------------------


async def test_deploy_builds_request_and_remembers_choice(user, loaded_store):
    fake = FakeRuntime()
    get_state().deployment = Deployment(fake.factory)
    await user.open("/interact")
    user.find("Skip boot").click()
    user.find("Plugin args").type("alpha=1\nbeta = two")
    user.find("Ignore devices").type("wan,lan")
    user.find("Deploy").click()
    await user.should_see("ready")
    assert fake.options.board_name == "prplos-docker-1"
    assert fake.options.skip_boot is True
    assert fake.options.ignore_devices == "wan,lan"
    assert fake.options.plugin_args == {"alpha": "1", "beta": "two"}
    log_dir = fake.options.save_console_logs
    assert log_dir.startswith(str(get_state().results_dir / "interact"))
    assert log_dir.endswith("-prplos-docker-1/console-logs")
    assert "board" in str(fake.payload["inventory"]["prplos-docker-1"])
    settings = get_state().settings
    assert settings.last_board == "prplos-docker-1"
    assert settings.last_env == str(loaded_store.envs[0])


async def test_last_env_falls_back_to_first_when_gone(user, loaded_store):
    get_state().settings.last_env = "/nowhere/env.json"
    get_state().settings.last_board = "gone-board"
    await user.open("/interact")
    selects = list(user.find(kind=ui.select).elements)
    values = {s.props.get("label"): s.value for s in selects}
    assert values["Board"] == "prplos-docker-1"
    assert values["Environment"] == str(loaded_store.envs[0])


@pytest.mark.usefixtures("_quiet_failed_jobs")
async def test_release_error_banner(user, loaded_store):
    get_state().deployment = Deployment(
        lambda o: FakeRuntime(release_error=RuntimeError("relay stuck"))
    )
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("ready")
    user.find("Release board").click()
    await user.should_see("Release failed")
    await user.should_see("lan_phone")
    await user.should_see("relay stuck")
    await user.open("/interact")
    await user.should_see("Release failed")


async def test_add_marker(user, loaded_store, monkeypatch):
    get_state().deployment = deployment = Deployment(lambda o: FakeRuntime())
    seen = []

    async def fake_marker(message):
        seen.append(message)

    monkeypatch.setattr(deployment, "add_marker", fake_marker)
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("ready")
    user.find("Add marker").click()
    await user.should_see("Marker text")
    user.find("Write marker").click()
    await wait_until(lambda: seen)
    assert seen == ["---"]
    user.find("Release board").click()
    await user.should_see("Deploy")


# --- terminals ------------------------------------------------------------


@pytest.mark.usefixtures("_no_leaked_threads")
async def test_console_take_and_release_control(user, loaded_store, cat):
    deployment = await _deploy_with_console(user, cat)
    await user.should_see("dut/console")
    assert _mode(user) == ["view"]
    user.find("Take control").click()
    bridge = deployment.consoles.get(deployment.runtime.device_manager, "dut", "console")
    await wait_until(lambda: bridge.controlled)
    await wait_until(lambda: _mode(user) == ["control"])
    assert _enabled(user, "Take control") == [False]
    _, live = bridge.subscribe()
    _type(user, bridge, "typed-in-xterm\r")
    await _read_until(live, "typed-in-xterm")
    bridge.unsubscribe(live)
    user.find("Release control").click()
    await wait_until(lambda: not bridge.controlled)
    await wait_until(lambda: _mode(user) == ["view"])
    assert len(_pumps()) == 2  # the console and the Python shell terminals
    user.find("Release board").click()
    await user.should_see("Deploy", retries=50)
    await wait_until(lambda: not _pumps())


@pytest.mark.usefixtures("_no_leaked_threads")
async def test_dead_console_disables_take_control(user, loaded_store, cat):
    deployment = await _deploy_with_console(user, cat)
    bridge = deployment.consoles.get(deployment.runtime.device_manager, "dut", "console")
    bridge.dead = True
    await user.open("/interact")
    await user.should_see("console closed")
    assert _mode(user) == ["console closed"]
    assert _enabled(user, "Take control") == [False]
    user.find("Release board").click()
    await user.should_see("Deploy", retries=50)


@pytest.mark.usefixtures("_no_leaked_threads")
async def test_shell_makes_terminals_view_only(user, loaded_store, cat):
    deployment = await _deploy_with_console(user, cat)
    user.find(kind=ui.tab, content="Python shell").click()
    user.find("Open shell").click()
    shell = deployment.shell()
    await wait_until(lambda: shell.is_open)
    await user.should_see("Python shell is open — terminals are view-only", retries=20)
    user.find(kind=ui.tab, content="dut/console").click()
    await wait_until(lambda: _mode(user) == ["held by Python shell"])
    assert _enabled(user, "Take control") == [False]
    assert not deployment.consoles.get(
        deployment.runtime.device_manager, "dut", "console"
    ).controlled
    user.find(kind=ui.tab, content="Python shell").click()
    user.find("Close shell").click()
    await wait_until(lambda: not shell.is_open)
    await user.should_not_see(
        "Python shell is open — terminals are view-only", retries=20
    )
    user.find("Release board").click()
    await user.should_see("Deploy", retries=50)


@pytest.mark.usefixtures("_no_leaked_threads")
async def test_terminal_route_renders_console(user, loaded_store, cat):
    deployment = await _deploy_with_console(user, cat)
    await user.open("/interact/terminal/dut/console")
    await user.should_see("dut/console")
    await user.should_see("Take control")
    await user.open("/interact/shell")
    await user.should_see("Open shell")
    await deployment.release()
    await wait_until(lambda: not _pumps())  # every page's streams ended


@pytest.mark.usefixtures("_no_leaked_threads")
async def test_shell_popout_after_release_is_retired(user, loaded_store, cat):
    deployment = await _deploy_with_console(user, cat)
    await user.open("/interact/shell")
    shell = deployment.shell()
    await deployment.release()
    await user.should_see("Deployment released", retries=20)
    await wait_until(lambda: _mode(user) == ["released"])
    assert _enabled(user, "Open shell") == [False]
    user.find("Open shell").click()  # disabled: nothing happens
    await asyncio.sleep(0.2)
    assert not shell.is_open
    assert not [t for t in threading.enumerate() if t.name.startswith("pyshell-")]


@pytest.mark.usefixtures("_no_leaked_threads")
async def test_console_popout_after_release_is_closed(user, loaded_store, cat):
    deployment = await _deploy_with_console(user, cat)
    await user.open("/interact/terminal/dut/console")
    await deployment.release()
    await user.should_see("Deployment released", retries=20)
    await wait_until(lambda: _mode(user) == ["console closed"])
    assert _enabled(user, "Take control") == [False]


async def test_terminal_route_unknown_console(user, loaded_store, cat):
    deployment = await _deploy_with_console(user, cat)
    await user.open("/interact/terminal/dut/nope")
    await user.should_see("No console dut/nope")
    await deployment.release()


async def test_terminal_routes_redirect_when_idle(user):
    await user.open("/interact/shell")
    await user.should_see("Nothing is deployed")
    await user.should_see("Deploy", retries=30)
    await user.open("/interact/terminal/dut/console")
    await user.should_see("Nothing is deployed")


async def test_plugin_args_prefilled_and_captured(user, loaded_store):
    st = get_state()
    st.settings.plugin_args = {"ldap_credentials": "u;p"}
    st.deployment = Deployment(lambda o: FakeRuntime())
    await user.open("/interact")
    await user.should_see("ldap_credentials=u;p")
    user.find("Plugin args").clear()
    user.find("Plugin args").type("a=1")
    user.find("Deploy").click()
    await user.should_see("ready")
    assert st.settings.plugin_args == {"a": "1"}
    await st.deployment.release()


async def test_interact_has_no_contingency_switch(user, loaded_store):
    await user.open("/interact")
    await user.should_see("Skip boot")
    await user.should_not_see("Skip contingency checks")


@pytest.mark.parametrize(
    ("label", "hint"),
    [("Ignore devices", "comma separated"), ("Plugin args", "one key=value per line")],
)
async def test_field_hints_show_only_on_focus(user, loaded_store, label, hint):
    await user.open("/interact")
    (field,) = user.find(label).elements
    assert field.props.get("hint") == hint and field.props.get("hide-hint") is True
    assert "placeholder" not in field.props


def _expansion(user, title):
    (element,) = [e for e in user.find(ui.expansion).elements if e.props.get("label") == title]
    return element


async def test_boot_log_and_devices_are_collapsible_and_remembered(user, loaded_store):
    st = get_state()
    st.deployment = Deployment(lambda o: FakeRuntime())
    await user.open("/interact")
    user.find("Deploy").click()
    await user.should_see("ready")
    boot, devices = _expansion(user, "Boot log"), _expansion(user, "Devices")
    assert boot.value is True and devices.value is True
    assert any(isinstance(c, ui.log) for c in boot.descendants())
    assert any(isinstance(c, ui.table) for c in devices.descendants())
    boot.set_value(False)
    devices.set_value(False)
    assert st.settings.collapsed == {"boot-log", "devices"}
    await user.open("/")
    await user.open("/interact")
    await user.should_see("ready")
    assert _expansion(user, "Boot log").value is False
    assert _expansion(user, "Devices").value is False
    _expansion(user, "Devices").set_value(True)
    assert st.settings.collapsed == {"boot-log"}
    await st.deployment.release()
