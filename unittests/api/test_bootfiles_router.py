"""Unit tests for the ``/bootfiles`` agent routes."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from boardfarm3.api import app as app_module
from boardfarm3.api import bootfiles
from boardfarm3.api.bootfiles import ITC_MESSAGE
from boardfarm3.api.session import Session, SessionState

from ._bootfiles_fakes import (
    FakeCpe,
    FakeDM,
    FakeSW,
    FakeWan,
    ITCProvisioner,
    LocalShell,
)
from .conftest import FakeRuntime

if TYPE_CHECKING:
    from collections.abc import Iterator

    from boardfarm3.api.runtime import RuntimeOptions


class _Env:
    def __init__(self, client: TestClient, tftp: Path, dm: FakeDM) -> None:
        self.client = client
        self.tftp = tftp
        self.dm = dm

    @property
    def session(self) -> Session:
        return self.client.app.state.session  # type: ignore[attr-defined]


@pytest.fixture(name="env")
def env_fixture(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Env]:
    tftp = tmp_path / "tftpboot"
    tftp.mkdir()
    (tftp / "c.cfg").write_bytes(b"ORIGINAL")
    (tftp / "m.bin").write_bytes(b"BIN")
    (tftp / "notes.txt").write_bytes(b"x")

    def build(session_id: str, options: RuntimeOptions) -> Session:
        return Session(session_id, options, runtime=FakeRuntime())

    monkeypatch.setattr(app_module, "build_session", build)
    monkeypatch.setattr(bootfiles, "wan_shell_factory", lambda _wan: LocalShell())
    dm = FakeDM({"wan": FakeWan(str(tftp)), "board": FakeCpe(FakeSW())})
    application = app_module.create_app("s-test", "board-1")
    with TestClient(application) as client:
        session = application.state.session
        session.runtime.device_manager = dm
        session.state = SessionState.READY
        yield _Env(client, tftp, dm)


def test_list_ok(env: _Env) -> None:
    response = env.client.get("/bootfiles")
    assert response.status_code == 200
    body = response.json()
    assert body["device"] == "wan"
    assert body["directory"] == str(env.tftp)
    assert {f["name"]: f["kind"] for f in body["files"]} == {
        "c.cfg": "cm",
        "m.bin": "mta",
        "notes.txt": None,
    }
    assert set(body["files"][0]) == {"name", "size", "mtime", "kind", "latest"}


def test_list_empty_directory(env: _Env) -> None:
    for path in env.tftp.iterdir():
        path.unlink()
    assert env.client.get("/bootfiles").json()["files"] == []


def test_list_missing_directory(env: _Env) -> None:
    for path in env.tftp.iterdir():
        path.unlink()
    env.tftp.rmdir()
    response = env.client.get("/bootfiles")
    assert response.status_code == 404
    assert response.json()["detail"].endswith("not found on wan")


def test_not_booted_is_409(env: _Env) -> None:
    env.session.state = SessionState.CREATED
    assert env.client.get("/bootfiles").status_code == 409


def test_itc_is_409(env: _Env) -> None:
    env.dm.devices["provisioner"] = ITCProvisioner()
    response = env.client.get("/bootfiles")
    assert (response.status_code, response.json()["detail"]) == (409, ITC_MESSAGE)


def test_decode_and_push_round(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootfiles, "run_docsis", lambda *_a, **_k: (0, "TEXT", ""))
    decoded = env.client.post("/bootfiles/c.cfg/decode")
    assert decoded.status_code == 200
    assert decoded.json() == {"name": "c.cfg", "kind": "cm", "text": "TEXT"}
    pushed = env.client.put("/bootfiles/c.cfg", json={"text": "NEW"})
    assert pushed.status_code == 200
    assert pushed.json() == {"name": "c.cfg", "backup": "c.cfg.old", "size": 7}
    assert (env.tftp / "c.cfg").read_bytes() == b"ENC:NEW"


def test_push_compile_error_body(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.dm.devices["board"].sw.fail = True
    monkeypatch.setattr(
        bootfiles, "run_docsis", lambda *_a, **_k: (255, "", "Unrecognized symbol X")
    )
    response = env.client.put("/bootfiles/c.cfg", json={"text": "BAD"})
    assert response.status_code == 422
    assert response.json() == {
        "detail": "compilation failed",
        "output": "Unrecognized symbol X",
    }


def test_push_rejects_unknown_fields(env: _Env) -> None:
    response = env.client.put("/bootfiles/c.cfg", json={"text": "X", "path": "/etc"})
    assert response.status_code == 422


def test_works_while_wan_console_held(env: _Env) -> None:
    env.session.holds.hold("wan", "terminal held by alice")
    assert env.client.get("/bootfiles").status_code == 200


def test_source_cm(env: _Env) -> None:
    response = env.client.post("/bootfiles/source/cm")
    assert response.status_code == 200
    assert response.json() == {"kind": "cm", "text": "CM TEXT", "target": "c.cfg"}


def test_source_target_is_newest(env: _Env) -> None:
    newer = env.tftp / "newer.cfg"
    newer.write_bytes(b"N")
    stamp = (env.tftp / "c.cfg").stat().st_mtime + 100
    os.utime(newer, (stamp, stamp))
    assert env.client.post("/bootfiles/source/cm").json()["target"] == "newer.cfg"


def test_source_without_target(env: _Env) -> None:
    (env.tftp / "m.bin").unlink()
    assert env.client.post("/bootfiles/source/mta").json() == {
        "kind": "mta",
        "text": "MTA TEXT",
        "target": None,
    }


def test_source_mta_empty_is_404(env: _Env) -> None:
    env.dm.devices["board"].sw.mta_boot_file = ""
    response = env.client.post("/bootfiles/source/mta")
    assert (response.status_code, response.json()["detail"]) == (
        404,
        "no MTA boot file in this environment",
    )


def test_source_without_cpe_is_404(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    del env.dm.devices["board"]
    monkeypatch.setattr(
        bootfiles, "_default_encoding", lambda: (["/m"], lambda text, _kind: Path(text))
    )
    response = env.client.post("/bootfiles/source/cm")
    assert (response.status_code, response.json()["detail"]) == (
        404,
        "no CM boot file in this environment",
    )


def test_source_unknown_kind_is_422(env: _Env) -> None:
    assert env.client.post("/bootfiles/source/foo").status_code == 422


def test_source_is_not_a_get(env: _Env) -> None:
    # Boot-file text (MTA files carry SIP credentials) stays creator/admin-only:
    # the portal lets any logged-in user GET a session's routes.
    assert env.client.get("/bootfiles/source/cm").status_code == 405


def test_source_cpe_without_getters_is_404(env: _Env) -> None:
    class _SwWithoutGetters(FakeSW):
        get_boot_file = None  # type: ignore[assignment]
        get_mta_boot_file = None  # type: ignore[assignment]

    env.dm.devices["board"] = FakeCpe(_SwWithoutGetters())
    response = env.client.post("/bootfiles/source/cm")
    assert (response.status_code, response.json()["detail"]) == (
        404,
        "no CM boot file in this environment",
    )


def test_source_itc_is_409(env: _Env) -> None:
    env.dm.devices["provisioner"] = ITCProvisioner()
    response = env.client.post("/bootfiles/source/cm")
    assert (response.status_code, response.json()["detail"]) == (409, ITC_MESSAGE)


class _NoWanShell(LocalShell):
    def run(self, command: str) -> tuple[int, str]:
        msg = f"the WAN must not be contacted: {command}"
        raise AssertionError(msg)


def test_sources_both(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(bootfiles, "wan_shell_factory", lambda _wan: _NoWanShell())
    response = env.client.post("/bootfiles/sources")
    assert response.status_code == 200
    assert response.json() == {"cm": True, "mta": True}


def test_sources_mta_empty(env: _Env) -> None:
    env.dm.devices["board"].sw.mta_boot_file = "  \n"
    assert env.client.post("/bootfiles/sources").json() == {"cm": True, "mta": False}


def test_sources_without_cpe(env: _Env, monkeypatch: pytest.MonkeyPatch) -> None:
    del env.dm.devices["board"]
    monkeypatch.setattr(
        bootfiles, "_default_encoding", lambda: (["/m"], lambda text, _kind: Path(text))
    )
    assert env.client.post("/bootfiles/sources").json() == {"cm": False, "mta": False}


def test_sources_itc_is_409(env: _Env) -> None:
    env.dm.devices["provisioner"] = ITCProvisioner()
    assert env.client.post("/bootfiles/sources").status_code == 409
