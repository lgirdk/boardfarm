"""Unit tests for the DOCSIS boot-file core logic."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pexpect
import pytest

from boardfarm3.api import bootfiles
from boardfarm3.api.bootfiles import (
    ITC_MESSAGE,
    BootFileError,
    SshWanShell,
    Targets,
    decode_bootfile,
    kind_of,
    list_bootfiles,
    parse_listing,
    push_bootfile,
    resolve_targets,
    strip_mta_hash,
)

from ._bootfiles_fakes import (
    FakeCpe,
    FakeDM,
    FakeSW,
    FakeWan,
    ITCProvisioner,
    LocalShell,
)

if TYPE_CHECKING:
    from pathlib import Path

HASH = "\tSnmpMibObject pktcMtaDevProvConfigHash.0 HexString 0xce58;\n"


@pytest.fixture(name="tftp")
def tftp_fixture(tmp_path: Path) -> Path:
    directory = tmp_path / "tftpboot"
    directory.mkdir()
    (directory / "c.cfg").write_bytes(b"ORIGINAL")
    return directory


@pytest.fixture(name="sw")
def sw_fixture() -> FakeSW:
    return FakeSW()


@pytest.fixture(name="targets")
def targets_fixture(tftp: Path, sw: FakeSW) -> Targets:
    dm = FakeDM({"wan": FakeWan(str(tftp)), "board": FakeCpe(sw)})
    return resolve_targets(dm)


@pytest.fixture(name="shell")
def shell_fixture() -> LocalShell:
    return LocalShell()


def _stub_docsis(
    monkeypatch: pytest.MonkeyPatch, code: int, stdout: str, stderr: str = ""
) -> list[list[str]]:
    calls: list[list[str]] = []

    def fake(args: list[str], timeout: float = 20) -> tuple[int, str, str]:  # noqa: ARG001
        calls.append(args)
        return code, stdout, stderr

    monkeypatch.setattr(bootfiles, "run_docsis", fake)
    return calls


def test_kind_of() -> None:
    assert kind_of("cm-config-ab12.cfg") == "cm"
    assert kind_of("mta-config-x.bin") == "mta"
    assert kind_of("x.cfg.old") is None
    assert kind_of(".hidden.cfg") is None
    assert kind_of("c.cfg\n") is None
    assert kind_of("a b.cfg") is None


def test_parse_listing_sorts_and_flags_latest() -> None:
    out = "old.cfg\t10\t100.0\nnew.cfg\t20\t300.0\nm.bin\t5\t200.0\nreadme\t1\t400.0\n"
    files = parse_listing(out)
    assert [f.name for f in files] == ["readme", "new.cfg", "m.bin", "old.cfg"]
    assert {f.name for f in files if f.latest} == {"new.cfg", "m.bin"}
    assert files[0].kind is None
    assert files[1].kind == "cm"
    assert files[1].size == 20


def test_parse_listing_odd_names() -> None:
    files = parse_listing("a b.cfg\t1\t1.0\nx.cfg.old\t1\t2.0\n\ngarbage\n")
    assert [(f.name, f.kind) for f in files] == [("x.cfg.old", None), ("a b.cfg", None)]


def test_strip_mta_hash() -> None:
    text = "Main\n{\n\tA 1;\n" + HASH + "}\n"
    assert strip_mta_hash(text) == "Main\n{\n\tA 1;\n}\n"


def test_resolve_targets_no_wan(sw: FakeSW) -> None:
    with pytest.raises(BootFileError) as err:
        resolve_targets(FakeDM({"board": FakeCpe(sw)}))
    assert err.value.status == 409


def test_resolve_targets_itc(tftp: Path) -> None:
    dm = FakeDM({"wan": FakeWan(str(tftp)), "provisioner": ITCProvisioner()})
    with pytest.raises(BootFileError) as err:
        resolve_targets(dm)
    assert (err.value.status, err.value.detail) == (409, ITC_MESSAGE)


def test_resolve_targets_uses_cpe_sw(targets: Targets, sw: FakeSW, tftp: Path) -> None:
    assert targets.wan_name == "wan"
    assert targets.directory == str(tftp)
    assert targets.mibs == ["/m1", "/m2"]
    targets.encode("X", "mta").unlink()
    assert sw.mta_texts == ["X"]


def test_list_bootfiles(shell: LocalShell, tftp: Path) -> None:
    (tftp / "m.bin").write_bytes(b"12345")
    files = list_bootfiles(shell, str(tftp))
    assert {f.name: (f.kind, f.size) for f in files} == {
        "c.cfg": ("cm", 8),
        "m.bin": ("mta", 5),
    }


def test_list_missing_directory(shell: LocalShell, tmp_path: Path) -> None:
    missing = tmp_path / "nope"
    with pytest.raises(BootFileError) as err:
        list_bootfiles(shell, str(missing))
    assert err.value.status == 404
    assert err.value.detail == f"{missing} not found on wan"


def test_decode_strips_mta_hash(
    monkeypatch: pytest.MonkeyPatch, shell: LocalShell, targets: Targets, tftp: Path
) -> None:
    (tftp / "m.bin").write_bytes(b"BIN")
    calls = _stub_docsis(monkeypatch, 0, "Main\n{\n\tA 1;\n" + HASH + "}\n")
    result = decode_bootfile(shell, targets, "m.bin")
    assert result["kind"] == "mta"
    assert result["name"] == "m.bin"
    assert "pktcMtaDevProvConfigHash" not in result["text"]
    assert calls[0][:3] == ["-M", "/m1:/m2", "-d"]


def test_decode_failure_is_422(
    monkeypatch: pytest.MonkeyPatch, shell: LocalShell, targets: Targets
) -> None:
    _stub_docsis(monkeypatch, 255, "Unrecognized symbol")
    with pytest.raises(BootFileError) as err:
        decode_bootfile(shell, targets, "c.cfg")
    assert err.value.status == 422
    assert "Unrecognized symbol" in (err.value.output or "")


def test_decode_rejects_bad_name(shell: LocalShell, targets: Targets) -> None:
    with pytest.raises(BootFileError) as err:
        decode_bootfile(shell, targets, "../etc/passwd")
    assert err.value.status == 400


def test_push_writes_and_backs_up(
    shell: LocalShell, targets: Targets, tftp: Path
) -> None:
    result = push_bootfile(shell, targets, "c.cfg", "NEW")
    assert (tftp / "c.cfg").read_bytes() == b"ENC:NEW"
    assert (tftp / "c.cfg.old").read_bytes() == b"ORIGINAL"
    assert not (tftp / ".c.cfg.new").exists()
    assert result == {"name": "c.cfg", "backup": "c.cfg.old", "size": 7}


def test_second_push_keeps_first_old(
    shell: LocalShell, targets: Targets, tftp: Path
) -> None:
    push_bootfile(shell, targets, "c.cfg", "ONE")
    push_bootfile(shell, targets, "c.cfg", "TWO")
    assert (tftp / "c.cfg").read_bytes() == b"ENC:TWO"
    assert (tftp / "c.cfg.old").read_bytes() == b"ORIGINAL"


def test_push_compile_failure_writes_nothing(
    monkeypatch: pytest.MonkeyPatch,
    shell: LocalShell,
    targets: Targets,
    sw: FakeSW,
    tftp: Path,
) -> None:
    sw.fail = True
    _stub_docsis(monkeypatch, 255, "Unrecognized symbol X at line 3")
    with pytest.raises(BootFileError) as err:
        push_bootfile(shell, targets, "c.cfg", "BAD")
    assert err.value.status == 422
    assert err.value.detail == "compilation failed"
    assert "Unrecognized symbol" in (err.value.output or "")
    assert sorted(p.name for p in tftp.iterdir()) == ["c.cfg"]
    assert (tftp / "c.cfg").read_bytes() == b"ORIGINAL"


def test_push_missing_file_writes_nothing(
    shell: LocalShell, targets: Targets, tftp: Path
) -> None:
    with pytest.raises(BootFileError) as err:
        push_bootfile(shell, targets, "gone.cfg", "X")
    assert err.value.status == 404
    assert err.value.detail == f"gone.cfg is no longer in {tftp}"
    assert sorted(p.name for p in tftp.iterdir()) == ["c.cfg"]


def test_push_mta_strips_hash(
    shell: LocalShell, targets: Targets, sw: FakeSW, tftp: Path
) -> None:
    (tftp / "m.bin").write_bytes(b"BIN")
    push_bootfile(shell, targets, "m.bin", "A\n" + HASH + "B\n")
    assert sw.mta_texts == ["A\nB\n"]


def test_decode_ignores_stderr_noise(
    monkeypatch: pytest.MonkeyPatch, shell: LocalShell, targets: Targets
) -> None:
    _stub_docsis(
        monkeypatch, 0, "Main\n{\n}\n", "MIB search path: /m1\nUnlinked OID x\n"
    )
    assert decode_bootfile(shell, targets, "c.cfg")["text"] == "Main\n{\n}\n"


def test_decode_failure_output_has_both_streams(
    monkeypatch: pytest.MonkeyPatch, shell: LocalShell, targets: Targets
) -> None:
    _stub_docsis(monkeypatch, 255, "partial", "Unrecognized symbol")
    with pytest.raises(BootFileError) as err:
        decode_bootfile(shell, targets, "c.cfg")
    assert "partial" in (err.value.output or "")
    assert "Unrecognized symbol" in (err.value.output or "")


def test_push_makes_no_separate_listing(shell: LocalShell, targets: Targets) -> None:
    push_bootfile(shell, targets, "c.cfg", "NEW")
    assert len(shell.commands) == 1
    assert "find" not in shell.commands[0]


def test_push_rejects_trailing_newline(shell: LocalShell, targets: Targets) -> None:
    with pytest.raises(BootFileError) as err:
        push_bootfile(shell, targets, "c.cfg\n", "X")
    assert err.value.status == 400


class _ScpTimeoutWan:
    device_name = "wan"

    def scp_device_file_to_local(self, _local: str, _remote: str) -> None:
        msg = "scp stalled"
        raise pexpect.TIMEOUT(msg)

    def scp_local_file_to_device(self, _local: str, _remote: str) -> None:
        msg = "scp stalled"
        raise pexpect.TIMEOUT(msg)


def test_ssh_shell_scp_timeout_is_504(tmp_path: Path) -> None:
    shell = SshWanShell(_ScpTimeoutWan())
    with pytest.raises(BootFileError) as err:
        shell.fetch("/tftpboot/c.cfg", tmp_path / "c.cfg")
    assert err.value.status == 504
    with pytest.raises(BootFileError) as err:
        shell.put(tmp_path / "c.cfg", "/tftpboot/.c.cfg.new")
    assert err.value.status == 504
