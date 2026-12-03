"""DOCSIS boot files on the WAN's tftp directory: list, decompile, push.

Manual testers edit a CPE's compiled boot files (``.cfg`` for the cable modem,
``.bin`` for the MTA) in place. Keeping the file name means a CPE reboot picks
the change up without re-provisioning.

Nothing here touches the WAN's shared pexpect console or the session's job
queue: a tester usually has the WAN terminal open, which holds that console.
Commands go over a short-lived ssh connection of their own, files over scp,
like ``LinuxDevice._scp_local_files`` already does.

``boardfarm3_docsis`` is not a dependency of this package; it is imported only
when a session has no CPE able to encode its own boot files.
"""

from __future__ import annotations

import asyncio
import re
import shlex
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from http import HTTPStatus
from pathlib import Path
from typing import Any, Literal, Protocol, TypedDict

import pexpect
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict
from starlette.concurrency import run_in_threadpool

from boardfarm3.api.routers import require_device_manager
from boardfarm3.devices.base_devices import BoardfarmDevice
from boardfarm3.exceptions import SCPConnectionError
from boardfarm3.lib.connections.local_cmd import LocalCmd
from boardfarm3.templates.wan import WAN

BOOTFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.(cfg|bin)$")
ITC_MESSAGE = "boot files on this bed are served by ITC"
DEFAULT_TFTPBOOT = "/tftpboot"
TIMEOUT = 20

BootKind = Literal["cm", "mta"]
Encoder = Callable[[str, BootKind], Path]

_MTA_HASH = "pktcMtaDevProvConfigHash"
_GONE = 3  # exit code of the push command when the target file has vanished
_KIND_BY_SUFFIX: dict[str, BootKind] = {"cfg": "cm", "bin": "mta"}


class BootFileError(Exception):
    """A boot-file operation failed; carries the HTTP status to answer with."""

    def __init__(self, status: int, detail: str, output: str | None = None) -> None:
        """Initialise the error.

        :param status: HTTP status code
        :type status: int
        :param detail: human-readable reason
        :type detail: str
        :param output: tool output worth showing (compiler, shell), if any
        :type output: str | None
        """
        super().__init__(status, detail, output)
        self.status = status
        self.detail = detail
        self.output = output

    def __str__(self) -> str:
        """Return the human-readable reason.

        :return: the detail
        :rtype: str
        """
        return self.detail


@dataclass(frozen=True)
class BootFile:
    """One regular file in the tftp directory."""

    name: str
    size: int
    mtime: float
    kind: BootKind | None
    latest: bool

    def as_dict(self) -> dict[str, Any]:
        """Return the JSON shape.

        :return: the file as a plain dict
        :rtype: dict[str, Any]
        """
        return asdict(self)


class DecodedResult(TypedDict):
    """Result of a decompilation."""

    name: str
    kind: BootKind
    text: str


class SourceResult(TypedDict):
    """The environment's boot-file text and the WAN file it would replace."""

    kind: BootKind
    text: str
    target: str | None


class PushResult(TypedDict):
    """Result of a push."""

    name: str
    backup: str
    size: int


class WanShell(Protocol):
    """What the boot-file operations need from the WAN."""

    def run(self, command: str) -> tuple[int, str]:
        """Run a shell command on the WAN; return exit code and output.

        :param command: shell command to run
        :type command: str
        :return: exit code and combined output
        :rtype: tuple[int, str]
        """

    def fetch(self, remote_path: str, local_path: Path) -> None:
        """Copy a WAN file to a local path.

        :param remote_path: path of the file on the WAN
        :type remote_path: str
        :param local_path: where to store the copy
        :type local_path: Path
        """

    def put(self, local_path: Path, remote_path: str) -> None:
        """Copy a local file to a WAN path.

        :param local_path: file to copy
        :type local_path: Path
        :param remote_path: destination path on the WAN
        :type remote_path: str
        """


@dataclass
class Targets:
    """The devices and settings a boot-file operation works with."""

    wan_name: str
    wan: Any
    directory: str
    mibs: list[str]
    encode: Encoder
    #: The environment's boot-file text per kind, from the CPE; None without one.
    source: Callable[[BootKind], str] | None = None


def kind_of(name: str) -> BootKind | None:
    """Return the boot-file kind of an editable file name.

    :param name: file name
    :type name: str
    :return: ``"cm"`` for ``.cfg``, ``"mta"`` for ``.bin``, None otherwise
        (including names the agent refuses to edit)
    :rtype: BootKind | None
    """
    match = BOOTFILE_NAME_RE.fullmatch(name)
    return _KIND_BY_SUFFIX[match.group(1)] if match else None


def parse_listing(output: str) -> list[BootFile]:
    r"""Parse ``find -printf '%f\t%s\t%T@\n'`` output, newest first.

    The newest ``cm`` and the newest ``mta`` file are flagged ``latest``.

    :param output: listing output
    :type output: str
    :return: files, newest first
    :rtype: list[BootFile]
    """
    rows: list[tuple[str, int, float]] = []
    for line in output.splitlines():
        parts = line.rstrip("\r").split("\t")
        if len(parts) != 3:  # noqa: PLR2004
            continue
        name, raw_size, raw_mtime = parts
        try:
            rows.append((name, int(raw_size), float(raw_mtime)))
        except ValueError:
            continue
    rows.sort(key=lambda row: row[2], reverse=True)
    seen: set[BootKind] = set()
    files = []
    for name, size, mtime in rows:
        kind = kind_of(name)
        latest = kind is not None and kind not in seen
        if kind is not None:
            seen.add(kind)
        files.append(BootFile(name, size, mtime, kind, latest))
    return files


def strip_mta_hash(text: str) -> str:
    """Drop the MTA config-hash object from decompiled MTA text.

    ``docsis -d`` shows the hash ``-eu`` added; encoding it again would add
    a second one, so it is never shown to, or taken from, the user.

    :param text: MTA boot file text
    :type text: str
    :return: the text without hash lines
    :rtype: str
    """
    return "".join(
        line for line in text.splitlines(keepends=True) if _MTA_HASH not in line
    )


def _find_cpe_sw(device_manager: Any) -> Any:  # noqa: ANN401
    for device in device_manager.get_devices_by_type(BoardfarmDevice).values():
        sw = getattr(device, "sw", None)
        if sw is not None and hasattr(sw, "_get_device_mibs_path"):
            return sw
    return None


def _default_encoding() -> tuple[list[str], Encoder]:
    try:
        # pylint: disable=import-outside-toplevel
        from boardfarm3_docsis.configs import (  # noqa: PLC0415
            DOCSIS_DEVICE_MIBS_PATH,
        )
        from boardfarm3_docsis.lib.docsis_encoder import (  # noqa: PLC0415
            DocsisConfigEncoder,
        )

        from boardfarm3.configs import GENERIC_DEVICE_MIBS_PATH  # noqa: PLC0415
    except ImportError as exc:
        raise BootFileError(
            int(HTTPStatus.NOT_IMPLEMENTED),
            "boardfarm3_docsis is not installed on this agent",
        ) from exc
    mibs = [GENERIC_DEVICE_MIBS_PATH, DOCSIS_DEVICE_MIBS_PATH]

    def encode(text: str, kind: BootKind) -> Path:
        encoder = DocsisConfigEncoder()
        if kind == "cm":
            return encoder.encode_cm_config(text, mibs)
        return encoder.encode_mta_config(text, mibs)

    return mibs, encode


def resolve_targets(device_manager: Any) -> Targets:  # noqa: ANN401
    """Find the WAN, the tftp directory, the MIBs and the encoder to use.

    :param device_manager: the session's device manager
    :type device_manager: Any
    :return: the targets
    :rtype: Targets
    :raises BootFileError: 409 on an ITC bed or without a WAN; 501 when no
        encoder is available
    """
    for device in device_manager.get_devices_by_type(BoardfarmDevice).values():
        if any(cls.__name__ == "ITCProvisioner" for cls in type(device).__mro__):
            raise BootFileError(int(HTTPStatus.CONFLICT), ITC_MESSAGE)
    wans = device_manager.get_devices_by_type(WAN)
    if not wans:
        raise BootFileError(int(HTTPStatus.CONFLICT), "this board has no WAN device")
    wan_name, wan = next(iter(wans.items()))
    directory = getattr(wan, "_tftpboot_dir", DEFAULT_TFTPBOOT)
    sw = _find_cpe_sw(device_manager)
    source: Callable[[BootKind], str] | None = None
    if (
        sw is not None
        and callable(getattr(sw, "get_boot_file", None))
        and callable(getattr(sw, "get_mta_boot_file", None))
    ):

        def _read_source(kind: BootKind) -> str:
            if kind == "cm":
                return str(sw.get_boot_file() or "")
            return str(sw.get_mta_boot_file() or "")

        source = _read_source

    if sw is None:
        mibs, encode = _default_encoding()
    else:
        mibs = list(sw._get_device_mibs_path())  # noqa: SLF001  # pylint: disable=protected-access

        def encode(text: str, kind: BootKind) -> Path:
            # pylint: disable=protected-access
            if kind == "cm":
                return sw._encode_cm_config(text)  # noqa: SLF001
            return sw._encode_mta_config(text)  # noqa: SLF001

    return Targets(wan_name, wan, directory, mibs, encode, source)


def run_docsis(args: list[str], timeout: float = TIMEOUT) -> tuple[int, str, str]:
    """Run the local ``docsis`` compiler.

    The streams stay apart: a successful decode's text is stdout only, while
    MIB-parser warnings land on stderr and must not reach the editor.

    :param args: arguments after ``docsis``
    :type args: list[str]
    :param timeout: seconds before giving up
    :type timeout: float
    :return: exit code, stdout and stderr
    :rtype: tuple[int, str, str]
    """
    try:
        done = subprocess.run(  # noqa: S603
            ["docsis", *args],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return 127, "", "docsis compiler not found on this agent"
    except subprocess.TimeoutExpired:
        return 124, "", f"docsis did not finish within {timeout:g} s"
    return done.returncode, done.stdout, done.stderr


def list_bootfiles(
    shell: WanShell, directory: str, wan_name: str = "wan"
) -> list[BootFile]:
    """List the regular files of the WAN's tftp directory, newest first.

    :param shell: WAN access
    :type shell: WanShell
    :param directory: tftp directory on the WAN
    :type directory: str
    :param wan_name: WAN device name, for the error text
    :type wan_name: str
    :return: the files
    :rtype: list[BootFile]
    :raises BootFileError: 404 when the directory is missing, 502 when the
        listing fails otherwise
    """
    quoted = shlex.quote(directory)
    code, output = shell.run(
        f"test -d {quoted} && find {quoted} -maxdepth 1 -type f"
        " -printf '%f\\t%s\\t%T@\\n'",
    )
    if code != 0:
        if not output.strip():
            raise BootFileError(
                int(HTTPStatus.NOT_FOUND), f"{directory} not found on {wan_name}"
            )
        raise BootFileError(
            int(HTTPStatus.BAD_GATEWAY), f"listing {directory} failed", output
        )
    return parse_listing(output)


def available_sources(targets: Targets) -> dict[BootKind, bool]:
    """Say which boot-file texts the environment has, without touching the WAN.

    :param targets: resolved targets
    :type targets: Targets
    :return: ``{"cm": bool, "mta": bool}``
    :rtype: dict[BootKind, bool]
    """
    kinds: tuple[BootKind, ...] = ("cm", "mta")
    if targets.source is None:
        return dict.fromkeys(kinds, False)
    return {kind: bool(targets.source(kind).strip()) for kind in kinds}


def environment_source(
    shell: WanShell, targets: Targets, kind: BootKind
) -> SourceResult:
    """Return the environment's boot-file text and the WAN file it replaces.

    The text is what provisioning compiled (the session's merged board
    config); the target is the newest WAN file of the same kind, or None.

    :param shell: WAN access
    :type shell: WanShell
    :param targets: resolved targets
    :type targets: Targets
    :param kind: ``"cm"`` or ``"mta"``
    :type kind: BootKind
    :return: kind, text and target file name
    :rtype: SourceResult
    :raises BootFileError: 404 when the environment has no such text
    """
    text = targets.source(kind) if targets.source is not None else ""
    if not text.strip():
        label = "CM boot file" if kind == "cm" else "MTA boot file"
        raise BootFileError(
            int(HTTPStatus.NOT_FOUND), f"no {label} in this environment"
        )
    files = list_bootfiles(shell, targets.directory, targets.wan_name)
    target = next((f.name for f in files if f.kind == kind and f.latest), None)
    return {"kind": kind, "text": text, "target": target}


def _checked_kind(shell: WanShell, targets: Targets, name: str) -> BootKind:
    kind = kind_of(name)
    if kind is None:
        raise BootFileError(int(HTTPStatus.BAD_REQUEST), "invalid boot file name")
    names = {f.name for f in list_bootfiles(shell, targets.directory, targets.wan_name)}
    if name not in names:
        raise BootFileError(
            int(HTTPStatus.NOT_FOUND), f"{name} is no longer in {targets.directory}"
        )
    return kind


def decode_bootfile(shell: WanShell, targets: Targets, name: str) -> DecodedResult:
    """Fetch a boot file from the WAN and decompile it.

    :param shell: WAN access
    :type shell: WanShell
    :param targets: resolved targets
    :type targets: Targets
    :param name: file name in the tftp directory
    :type name: str
    :return: name, kind and text
    :rtype: DecodedResult
    :raises BootFileError: 400/404 for a bad or missing name, 422 when the
        compiler cannot decode it
    """
    kind = _checked_kind(shell, targets, name)
    with tempfile.TemporaryDirectory(prefix="bootfile-") as scratch:
        local = Path(scratch) / name
        shell.fetch(f"{targets.directory}/{name}", local)
        code, stdout, stderr = run_docsis(
            ["-M", ":".join(targets.mibs), "-d", str(local)]
        )
    if code != 0:
        raise BootFileError(
            int(HTTPStatus.UNPROCESSABLE_ENTITY),
            "decompilation failed",
            stdout + stderr,
        )
    text = strip_mta_hash(stdout) if kind == "mta" else stdout
    return {"name": name, "kind": kind, "text": text}


def _compile_diagnostics(text: str, kind: BootKind, mibs: list[str]) -> str | None:
    with tempfile.TemporaryDirectory(prefix="bootfile-") as scratch:
        source = Path(scratch) / "in.txt"
        source.write_text(text, encoding="utf-8")
        out = str(Path(scratch) / "out")
        mib_args = ["-M", ":".join(mibs)]
        if kind == "cm":
            args = [*mib_args, "-e", str(source), "/dev/null", out]
        else:
            args = [*mib_args, "-eu", "-p", str(source), out]
        code, stdout, stderr = run_docsis(args)
    return stdout + stderr if code != 0 else None


def push_bootfile(
    shell: WanShell, targets: Targets, name: str, text: str
) -> PushResult:
    """Compile text and replace the WAN's boot file with it, keeping ``.old``.

    Nothing on the WAN changes unless compilation succeeds. ``<name>.old`` is
    created only once, so it keeps the as-provisioned file.

    :param shell: WAN access
    :type shell: WanShell
    :param targets: resolved targets
    :type targets: Targets
    :param name: file name in the tftp directory
    :type name: str
    :param text: boot file text
    :type text: str
    :return: name, backup name and new size
    :rtype: PushResult
    :raises BootFileError: 400/404 for a bad or missing name, 422 when
        compilation fails, 502 when the WAN refuses the write
    """
    # No separate listing round trip (the portal allows 30 s per call): the
    # existence check runs on the WAN in the same command as the swap.
    kind = kind_of(name)
    if kind is None:
        raise BootFileError(int(HTTPStatus.BAD_REQUEST), "invalid boot file name")
    if kind == "mta":
        text = strip_mta_hash(text)
    try:
        encoded = targets.encode(text, kind)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        output = _compile_diagnostics(text, kind, targets.mibs) or str(exc)
        raise BootFileError(
            int(HTTPStatus.UNPROCESSABLE_ENTITY), "compilation failed", output
        ) from exc
    try:
        size = encoded.stat().st_size
        directory = shlex.quote(targets.directory)
        target = shlex.quote(name)
        backup = shlex.quote(f"{name}.old")
        staged = shlex.quote(f".{name}.new")
        shell.put(encoded, f"{targets.directory}/.{name}.new")
        code, output = shell.run(
            f"cd {directory} && {{ [ -f {target} ] || {{ rm -f {staged}; exit {_GONE}; }}; }}"
            f" && {{ [ -e {backup} ] || cp -p {target} {backup}; }}"
            f" && mv -f {staged} {target}",
        )
        if code == _GONE:
            raise BootFileError(
                int(HTTPStatus.NOT_FOUND), f"{name} is no longer in {targets.directory}"
            )
        if code != 0:
            shell.run(f"rm -f {directory}/{staged}")
            raise BootFileError(
                int(HTTPStatus.BAD_GATEWAY), f"writing {name} failed", output
            )
    finally:
        encoded.unlink(missing_ok=True)
    return {"name": name, "backup": f"{name}.old", "size": size}


class SshWanShell:
    """``WanShell`` over the WAN's own ssh/scp, never its shared console."""

    def __init__(self, wan: Any) -> None:  # noqa: ANN401
        """Initialise the shell.

        :param wan: a ``LinuxDevice``-based WAN
        :type wan: Any
        """
        self._wan = wan

    def run(self, command: str) -> tuple[int, str]:
        """Run a command over a fresh ssh connection.

        :param command: shell command for the WAN
        :type command: str
        :return: exit code and output
        :rtype: tuple[int, str]
        :raises BootFileError: 504 when the WAN does not answer in time
        """
        wan = self._wan
        # pylint: disable=protected-access
        config = wan._config  # noqa: SLF001
        session = LocalCmd(
            f"{wan.device_name}.bootfiles",
            "ssh",
            save_console_logs="",
            args=[
                f"-p {config.get('port', '22')}",
                "-o StrictHostKeyChecking=no",
                "-o UserKnownHostsFile=/dev/null",
                "-o LogLevel=ERROR",
                f"{wan._username}@{config.get('ipaddr')}",  # noqa: SLF001
                command,
            ],
        )
        try:
            index = session.expect([" password:", pexpect.EOF], timeout=TIMEOUT)
            if index == 0:
                session.sendline(wan._password)  # noqa: SLF001
                session.expect(pexpect.EOF, timeout=TIMEOUT)
        except pexpect.TIMEOUT as exc:
            session.close(force=True)
            raise BootFileError(
                int(HTTPStatus.GATEWAY_TIMEOUT),
                f"WAN did not answer within {TIMEOUT} s",
            ) from exc
        output = (session.before or "").replace("\r", "")
        session.close()
        code = session.exitstatus if session.exitstatus is not None else 1
        return code, output

    def fetch(self, remote_path: str, local_path: Path) -> None:
        """Copy a WAN file to a local path.

        :param remote_path: path on the WAN
        :type remote_path: str
        :param local_path: local destination
        :type local_path: Path
        :raises BootFileError: 502 when scp fails, 504 when it times out
        """
        try:
            self._wan.scp_device_file_to_local(str(local_path), remote_path)
        except pexpect.TIMEOUT as exc:
            raise BootFileError(
                int(HTTPStatus.GATEWAY_TIMEOUT),
                f"copying {remote_path} failed (timed out)",
            ) from exc
        except (SCPConnectionError, pexpect.ExceptionPexpect) as exc:
            raise BootFileError(
                int(HTTPStatus.BAD_GATEWAY), f"copying {remote_path} failed"
            ) from exc

    def put(self, local_path: Path, remote_path: str) -> None:
        """Copy a local file to a WAN path.

        :param local_path: local source
        :type local_path: Path
        :param remote_path: path on the WAN
        :type remote_path: str
        :raises BootFileError: 502 when scp fails, 504 when it times out
        """
        try:
            self._wan.scp_local_file_to_device(str(local_path), remote_path)
        except pexpect.TIMEOUT as exc:
            raise BootFileError(
                int(HTTPStatus.GATEWAY_TIMEOUT),
                f"copying to {remote_path} failed (timed out)",
            ) from exc
        except (SCPConnectionError, pexpect.ExceptionPexpect) as exc:
            raise BootFileError(
                int(HTTPStatus.BAD_GATEWAY), f"copying to {remote_path} failed"
            ) from exc


# ---------------------------------------------------------------------------
# HTTP routes
# ---------------------------------------------------------------------------

#: Builds the WAN access for a request; tests replace it.
wan_shell_factory: Callable[[Any], WanShell] = SshWanShell  # pylint: disable=invalid-name


class PushIn(BaseModel):
    """Body of ``PUT /bootfiles/{name}``."""

    model_config = ConfigDict(extra="forbid")

    text: str


bootfiles_router = APIRouter(prefix="/bootfiles", tags=["bootfiles"])


def _error_response(exc: BootFileError) -> JSONResponse:
    content: dict[str, Any] = {"detail": exc.detail}
    if exc.output is not None:
        content["output"] = exc.output
    return JSONResponse(status_code=exc.status, content=content)


def _lock(request: Request) -> asyncio.Lock:
    lock = getattr(request.app.state, "bootfiles_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        request.app.state.bootfiles_lock = lock
    return lock


async def _call(request: Request, operation: Callable[[WanShell, Targets], Any]) -> Any:  # noqa: ANN401
    device_manager = require_device_manager(request.app.state.session)
    try:
        targets = resolve_targets(device_manager)
        shell = wan_shell_factory(targets.wan)
        async with _lock(request):
            return await run_in_threadpool(operation, shell, targets)
    except BootFileError as exc:
        return _error_response(exc)


@bootfiles_router.get("")
async def get_bootfiles(request: Request) -> Any:  # noqa: ANN401
    """List the WAN's tftp directory, newest first.

    :param request: incoming request
    :type request: Request
    :return: WAN name, directory and files
    :rtype: Any
    """

    def operation(shell: WanShell, targets: Targets) -> dict[str, Any]:
        files = list_bootfiles(shell, targets.directory, targets.wan_name)
        return {
            "device": targets.wan_name,
            "directory": targets.directory,
            "files": [f.as_dict() for f in files],
        }

    return await _call(request, operation)


@bootfiles_router.post("/sources")
async def post_sources(request: Request) -> Any:  # noqa: ANN401
    """Say which boot-file texts the environment has (``cm`` / ``mta``).

    POST for the same creator/admin-only reason as ``/source/{kind}``.

    :param request: incoming request
    :type request: Request
    :return: ``{"cm": bool, "mta": bool}``
    :rtype: Any
    """
    return await _call(request, lambda _shell, targets: available_sources(targets))


# POST, not GET: like decode, boot-file content (MTA files carry SIP
# credentials) must stay creator/admin-only, and the portal proxy lets any
# logged-in user GET a session's routes.
@bootfiles_router.post("/source/{kind}")
async def get_source(kind: BootKind, request: Request) -> Any:  # noqa: ANN401
    """Return the environment's CM or MTA boot-file text and its WAN target.

    :param kind: ``cm`` or ``mta``
    :type kind: BootKind
    :param request: incoming request
    :type request: Request
    :return: kind, text and target file name
    :rtype: Any
    """
    return await _call(
        request, lambda shell, targets: environment_source(shell, targets, kind)
    )


@bootfiles_router.post("/{name}/decode")
async def post_decode(name: str, request: Request) -> Any:  # noqa: ANN401
    """Fetch a boot file from the WAN and decompile it.

    :param name: file name in the tftp directory
    :type name: str
    :param request: incoming request
    :type request: Request
    :return: name, kind and text
    :rtype: Any
    """
    return await _call(
        request, lambda shell, targets: decode_bootfile(shell, targets, name)
    )


@bootfiles_router.put("/{name}")
async def put_bootfile(name: str, body: PushIn, request: Request) -> Any:  # noqa: ANN401
    """Compile text and replace the boot file, keeping ``<name>.old``.

    :param name: file name in the tftp directory
    :type name: str
    :param body: the boot file text
    :type body: PushIn
    :param request: incoming request
    :type request: Request
    :return: name, backup name and size
    :rtype: Any
    """
    return await _call(
        request, lambda shell, targets: push_bootfile(shell, targets, name, body.text)
    )
