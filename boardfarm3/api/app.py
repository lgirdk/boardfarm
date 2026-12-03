"""FastAPI application for the boardfarm runtime agent."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import tarfile
import tempfile
import time
from contextlib import asynccontextmanager
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import pexpect
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers

from boardfarm3.api import SESSION_HEADER
from boardfarm3.api import bundle as bundle_module
from boardfarm3.api.bootfiles import bootfiles_router
from boardfarm3.api.bundle import write_bundle
from boardfarm3.api.console import console_download_name
from boardfarm3.api.diagnostics import thread_snapshot
from boardfarm3.api.entrypoints import plugin_versions
from boardfarm3.api.errors import console_tail_from, error_envelope, http_status_for
from boardfarm3.api.holds import ConsoleHeld
from boardfarm3.api.logs import artifact_dir
from boardfarm3.api.modes import INTERACT, load_plugin_modes
from boardfarm3.api.pyshell import pyshell_router
from boardfarm3.api.routers import _async_response, require_device_manager
from boardfarm3.api.runtime import RuntimeOptions
from boardfarm3.api.session import Session, SessionConflict, SessionState
from boardfarm3.api.terminal import ssh_terminal_eligible, terminal_router
from boardfarm3.devices.base_devices import BoardfarmDevice
from boardfarm3.exceptions import BoardfarmException

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from boardfarm3.api.modes import SessionMode


class ConfigOptions(BaseModel):
    """Runtime option overrides accepted by ``POST /session/config``.

    Fields mirror the settable fields of ``RuntimeOptions``. ``board_name``
    is intentionally excluded: it identifies which board this agent owns and
    is fixed at ``create_app()`` time, not something a config call should be
    able to move. ``extra="forbid"`` turns an unknown key into a visible
    ``422`` instead of the silent no-op that ``Session.configure()``'s
    ``hasattr``-guarded ``setattr`` would otherwise produce.
    """

    model_config = ConfigDict(extra="forbid")

    skip_boot: bool | None = None
    legacy: bool | None = None
    skip_contingency_checks: bool | None = None
    save_console_logs: str | None = None
    ignore_devices: str | None = None
    quiet_after: float | None = None
    plugin_args: dict[str, Any] = Field(default_factory=dict)


class ConfigIn(BaseModel):
    """Body of ``POST /session/config``."""

    model_config = ConfigDict(extra="forbid")

    payload: dict[str, Any]
    options: ConfigOptions = Field(default_factory=ConfigOptions)
    mode: str = INTERACT
    run: dict[str, Any] | None = None


class ExecIn(BaseModel):
    """Body of ``POST /devices/{device_name}/exec``."""

    model_config = ConfigDict(extra="forbid")

    command: str
    console_name: str = "console"
    timeout: int | None = None


class CommandIn(BaseModel):
    """Body of the deprecated ``POST /devices``."""

    device: str
    command: str
    console_name: str = "console"
    timeout: int | None = None


def _console_names(device: Any) -> list[str]:  # noqa: ANN401
    """Return a device's interactive console names, empty when it has none.

    :param device: a registered device
    :type device: Any
    :return: console names
    :rtype: list[str]
    """
    getter = getattr(device, "get_interactive_consoles", None)
    if getter is None:
        return []
    try:
        return list(getter().keys())
    except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
        return []


_log = logging.getLogger(__name__)


def _strip_operation_desc(operation: dict[str, Any]) -> None:
    """Strip Sphinx field-list lines from a single OpenAPI operation description.

    :param operation: OpenAPI operation object (mutated in-place)
    :type operation: dict[str, Any]
    """
    desc = operation.get("description", "")
    if desc:
        operation["description"] = _strip_sphinx_params(desc)


def _strip_sphinx_params(text: str) -> str:
    """Return the introductory paragraph of a Sphinx docstring.

    Strips all content from the first Sphinx field-list marker onward
    (any line whose stripped form starts with ``:``, e.g. ``:param``,
    ``:type:``, ``:return:``, ``:raises:``).

    :param text: raw docstring text
    :type text: str
    :return: text with Sphinx field-list lines removed
    :rtype: str
    """
    clean: list[str] = []
    for line in text.splitlines():
        if line.lstrip().startswith(":"):
            break
        clean.append(line)
    return "\n".join(clean).rstrip()


# WebSocket close code for a connection addressed to another session.
SESSION_MISMATCH_CLOSE = 4409


class SessionGuard:  # pylint: disable=too-few-public-methods
    """Refuse requests the control plane addressed to a different session."""

    def __init__(self, app: ASGIApp, session_id: str) -> None:
        """Wrap *app*.

        :param app: the ASGI application to protect
        :type app: ASGIApp
        :param session_id: the session this agent serves
        :type session_id: str
        """
        self._app = app
        self._session_id = session_id

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Serve the request unless it names another session.

        :param scope: ASGI connection scope
        :type scope: Scope
        :param receive: ASGI receive channel
        :type receive: Receive
        :param send: ASGI send channel
        :type send: Send
        """
        if scope["type"] == "websocket":
            claimed = Headers(scope=scope).get(SESSION_HEADER)
            if claimed is not None and claimed != self._session_id:
                # Refused before the handshake is accepted.
                await receive()  # websocket.connect
                await send(
                    {
                        "type": "websocket.close",
                        "code": SESSION_MISMATCH_CLOSE,
                        "reason": "session mismatch",
                    }
                )
                return
        if scope["type"] == "http":
            claimed = Headers(scope=scope).get(SESSION_HEADER)
            if claimed is not None and claimed != self._session_id:
                response = JSONResponse(
                    status_code=int(HTTPStatus.CONFLICT),
                    content={
                        "error": "SessionMismatch",
                        "message": (
                            f"this agent serves {self._session_id}, not {claimed}"
                        ),
                        "session_id": self._session_id,
                    },
                )
                await response(scope, receive, send)
                return
        await self._app(scope, receive, send)


def _write_console_archive(directory: Path, dest: Path) -> None:
    """Write a tar.gz of a console-log directory.

    :param directory: console-log directory
    :type directory: Path
    :param dest: archive to write
    :type dest: Path
    """
    with tarfile.open(dest, "w:gz") as archive:
        bundle_module.add_tree(archive, directory, "console-logs")


def _write_run_archive(directory: Path, dest: Path) -> None:
    """Write a tar.gz of a run directory; empty while nothing was written yet.

    :param directory: the run directory
    :type directory: Path
    :param dest: archive to write
    :type dest: Path
    """
    with tarfile.open(dest, "w:gz") as archive:
        if directory.is_dir():
            bundle_module.add_tree(archive, directory, "run")


async def _build_in_thread(
    build: Callable[..., Any],
    *args: Any,  # noqa: ANN401
    prefix: str,
    name: str,
) -> Path:
    """Run *build* off the event loop into a fresh temp dir; remove it on failure.

    :param build: blocking callable taking ``(*args, dest)``
    :type build: Callable[..., Any]
    :param args: leading arguments for *build*
    :type args: Any
    :param prefix: temp directory prefix
    :type prefix: str
    :param name: file name of the artefact inside the temp dir
    :type name: str
    :return: path of the built artefact
    :rtype: Path
    :raises BaseException: whatever *build* raised, once the temp dir is gone
    """
    dest = Path(tempfile.mkdtemp(prefix=prefix)) / name
    try:
        await run_in_threadpool(build, *args, dest)
    except BaseException:
        shutil.rmtree(dest.parent, ignore_errors=True)
        raise
    return dest


async def _stream_then_remove(path: Path) -> AsyncIterator[bytes]:
    """Stream a temp file, then delete its directory.

    :param path: file to stream
    :type path: Path
    :yield: file chunks
    :rtype: AsyncIterator[bytes]
    """
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(64 * 1024):
                yield chunk
    finally:
        shutil.rmtree(path.parent, ignore_errors=True)


class ErrorEnvelope:  # pylint: disable=too-few-public-methods
    """Answer any exception no handler claimed with the API error envelope.

    Starlette's ``Exception`` handler runs in ``ServerErrorMiddleware``, which
    re-raises afterwards; an ASGI middleware inside it returns cleanly.
    """

    def __init__(
        self,
        app: ASGIApp,
        respond: Any,  # noqa: ANN401
    ) -> None:
        """Wrap *app*.

        :param app: the ASGI application
        :type app: ASGIApp
        :param respond: builds the response for an exception
        :type respond: Any
        """
        self._app = app
        self._respond = respond

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Run the request, turning an unhandled exception into the envelope.

        :param scope: ASGI connection scope
        :type scope: Scope
        :param receive: ASGI receive channel
        :type receive: Receive
        :param send: ASGI send channel
        :type send: Send
        :raises Exception: when the response had already started
        """
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return
        started = False

        async def tracked(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self._app(scope, receive, tracked)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            if started:
                raise
            _log.error("unhandled error on %s", scope.get("path"), exc_info=exc)
            await self._respond(exc)(scope, receive, send)


def build_session(session_id: str, options: RuntimeOptions) -> Session:
    """Build a session. Overridden in tests to inject a fake runtime.

    :param session_id: session identifier
    :type session_id: str
    :param options: runtime options
    :type options: RuntimeOptions
    :return: session
    :rtype: Session
    """
    return Session(session_id, options, modes=load_plugin_modes())


def create_app(  # noqa: C901, PLR0915  # pylint: disable=too-many-locals,too-many-statements
    session_id: str,
    board_name: str,
) -> FastAPI:
    """Build the runtime agent application for one session.

    :param session_id: session identifier assigned by the control plane
    :type session_id: str
    :param board_name: board this agent owns
    :type board_name: str
    :return: FastAPI application
    :rtype: FastAPI
    """
    state: dict[str, Any] = {}

    async def release_once() -> None:
        # Session.release() submits to the execution queue and then shuts
        # the queue down, so calling it twice raises RuntimeError from the
        # already-shutdown ThreadPoolExecutor. DELETE /session and lifespan
        # shutdown both call this helper, so whichever runs first wins and
        # the other is a no-op.
        if state.get("released"):
            failure = state.get("release_error")
            if failure is not None:
                # Not "released": the devices may not have been let go.
                msg = f"the session release failed: {failure}"
                raise RuntimeError(msg)
            return
        state["released"] = True
        try:
            await state["session"].release()
        except Exception as exc:
            state["release_error"] = exc
            raise

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        session = build_session(
            session_id,
            RuntimeOptions(
                board_name=board_name,
                # console/ subdirectory, so agent.log sits beside it at the
                # artifact root rather than inside the console-logs archive
                # member (Task 12 relies on this layout).
                save_console_logs=str(artifact_dir(session_id) / "console"),
            ),
        )
        state["session"] = session
        state["released"] = False
        # Exposed on app.state (in addition to the closure above) purely as
        # an observability/testability seam -- nothing here reads it back.
        app.state.session = session
        yield
        try:
            await release_once()
        except Exception:  # noqa: BLE001  # pylint: disable=broad-exception-caught
            # Already reported to whoever asked for the release; at shutdown
            # there is nobody left to tell.
            _log.exception("session release failed")

    app = FastAPI(title=f"boardfarm runtime agent [{board_name}]", lifespan=lifespan)
    app.add_middleware(SessionGuard, session_id=session_id)

    _orig_openapi = app.openapi

    def _clean_openapi() -> dict[str, Any]:
        schema = _orig_openapi()
        for path_item in schema.get("paths", {}).values():
            for operation in path_item.values():
                if isinstance(operation, dict):
                    _strip_operation_desc(operation)
        return schema

    app.openapi = _clean_openapi  # type: ignore[method-assign]

    # Discover and mount plugin-contributed routers (template methods, use cases, etc.).
    # load_plugin_routers() uses a short-lived PluginManager for the boardfarm_api
    # entrypoint group — separate from the process-global boardfarm PluginManager.
    # pylint: disable-next=import-outside-toplevel
    from boardfarm3.api.routers import (  # noqa: PLC0415
        load_plugin_routers,
    )

    # WebSocket onto a device's shared pexpect console.
    app.include_router(terminal_router)
    # WebSocket onto a ptpython REPL on the session's live objects.
    app.include_router(pyshell_router)
    # DOCSIS boot files on the WAN's tftp directory: list, decompile, push.
    app.include_router(bootfiles_router)

    _plugin_routers, _skipped = load_plugin_routers()
    for _router in _plugin_routers:
        app.include_router(_router)
    for _s in _skipped:
        _log.warning(
            "template route skipped: %s.%s — %s", _s.template, _s.method, _s.reason
        )
    app.state.skipped_routes = [
        {"template": s.template, "method": s.method, "reason": s.reason}
        for s in _skipped
    ]

    def session() -> Session:
        return state["session"]

    # Handle BoardfarmException and pexpect errors specifically, NOT bare
    # Exception. Starlette's ServerErrorMiddleware re-raises after running an
    # `Exception` handler, so TestClient would see the exception instead of the
    # envelope. Narrower handlers run in ExceptionMiddleware and return cleanly.
    def envelope_response(exc: Exception, status: int | None = None) -> JSONResponse:
        current = state.get("session")
        return JSONResponse(
            status_code=status if status is not None else http_status_for(exc),
            content=error_envelope(
                exc,
                session_id=session_id,
                console_tail=(
                    console_tail_from(current.buffer, None) if current else ""
                ),
            ),
        )

    async def handle_boardfarm_error(_: Request, exc: Exception) -> JSONResponse:
        return envelope_response(exc)

    async def handle_console_held(_: Request, exc: Exception) -> JSONResponse:
        # Same {"detail": ...} body as the other 409s on device calls, for
        # every route that submits a job, wherever the refusal was raised.
        return JSONResponse(
            status_code=int(HTTPStatus.CONFLICT),
            content={"detail": str(exc)},
        )

    app.add_exception_handler(ConsoleHeld, handle_console_held)
    app.add_middleware(ErrorEnvelope, respond=envelope_response)

    for exception_type in (BoardfarmException, pexpect.TIMEOUT, pexpect.EOF):
        app.add_exception_handler(exception_type, handle_boardfarm_error)

    @app.exception_handler(RequestValidationError)
    async def validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        # The default 422 echoes each failing input, so run.env and credentials leak.
        errors = [{k: v for k, v in e.items() if k != "input"} for e in exc.errors()]
        return JSONResponse(
            status_code=int(HTTPStatus.UNPROCESSABLE_ENTITY),
            content={"detail": jsonable_encoder(errors)},
        )

    versions = plugin_versions()

    @app.get("/health")
    async def health() -> dict[str, Any]:
        # versions lets control notice an agent image that differs from it.
        return {
            **session().status(),
            "versions": versions,
            "modes": [INTERACT, *sorted(session().modes)],
        }

    def _confined_console_dir(requested: str) -> str:
        # /console/archive and the diagnostics bundle tar this directory, so
        # it must stay inside the session's artifact dir. Relative paths are
        # taken relative to that dir.
        root = artifact_dir(session_id).resolve()
        candidate = (root / requested).resolve()
        if not candidate.is_relative_to(root):
            raise HTTPException(
                status_code=int(HTTPStatus.UNPROCESSABLE_ENTITY),
                detail=f"save_console_logs must be inside {root}",
            )
        return str(candidate)

    @app.post("/session/config")
    async def configure(body: ConfigIn) -> dict[str, Any]:
        current = session()
        overrides = body.options.model_dump(exclude_none=True)
        if overrides.get("save_console_logs"):
            overrides["save_console_logs"] = _confined_console_dir(
                overrides["save_console_logs"]
            )
        try:
            await current.configure(
                body.payload, overrides, mode=body.mode, run=body.run
            )
        except SessionConflict as exc:
            raise HTTPException(
                status_code=int(HTTPStatus.CONFLICT), detail=str(exc)
            ) from exc
        except (KeyError, TypeError, ValueError) as exc:
            # The payload did not have the shape the resolver needs. A Response
            # bypasses the route's response model, so the annotation stays.
            return envelope_response(exc, int(HTTPStatus.BAD_REQUEST))  # type: ignore[return-value]
        return current.status()

    @app.post("/session/boot", status_code=int(HTTPStatus.ACCEPTED))
    async def boot(mode: Literal["sync", "async"] = "sync") -> dict[str, Any]:
        current = session()
        if current.state is not SessionState.CONFIGURED:
            raise HTTPException(
                status_code=int(HTTPStatus.CONFLICT),
                detail=f"cannot boot from state {current.state.value}",
            )
        if mode == "async":
            # Fire-and-forget: keep a strong reference on `state` so the task
            # is not garbage-collected mid-boot, and consume its exception
            # (Session.boot() records failures on the session itself; it
            # should not raise here) so asyncio does not warn that it was
            # never retrieved.
            task = asyncio.create_task(current.boot())
            task.add_done_callback(
                lambda done: None if done.cancelled() else done.exception(),
            )
            state["boot_task"] = task
            # Yield to the event loop once so the task can run up to its first
            # suspension point (queue.submit with mode="async" is effectively
            # synchronous), ensuring _boot_job is set before status() is called.
            await asyncio.sleep(0)
        else:
            await current.boot()
        return current.status()

    @app.get("/session")
    async def status() -> dict[str, Any]:
        return session().status()

    @app.delete("/session")
    async def release() -> dict[str, str]:
        await release_once()
        return {"status": "released"}

    def _run_of(current: Session) -> SessionMode:
        if current.run is None:
            raise HTTPException(
                status_code=int(HTTPStatus.NOT_FOUND),
                detail=f"session {session_id} has no run",
            )
        return current.run

    def _log_failed_cancel(done: asyncio.Task[bool]) -> None:
        # The route has answered by now and run.cancel() records nothing
        # itself, so a failure would otherwise vanish.
        if done.cancelled():
            return
        exc = done.exception()
        if exc is not None:
            _log.error(
                "could not cancel the run of session %s", session_id, exc_info=exc
            )

    @app.get("/run")
    async def run_status() -> dict[str, Any]:
        return _run_of(session()).status()

    @app.post("/run/cancel", status_code=int(HTTPStatus.ACCEPTED))
    async def run_cancel() -> dict[str, str]:
        run = _run_of(session())
        if run.running_since() is None:
            raise HTTPException(
                status_code=int(HTTPStatus.CONFLICT), detail="the run is not running"
            )
        # The escalation can take the whole cancel grace: answer now, cancel
        # in the background, and keep a reference so the task is not collected.
        task = asyncio.create_task(run.cancel())
        task.add_done_callback(_log_failed_cancel)
        state["cancel_task"] = task
        return {"status": "cancelling"}

    @app.get("/run/artifacts")
    async def run_artifacts() -> Response:
        _run_of(session())
        archive = await _build_in_thread(
            _write_run_archive,
            artifact_dir(session_id) / "run",
            prefix="bf-run-",
            name="run.tar.gz",
        )
        return StreamingResponse(
            _stream_then_remove(archive),
            media_type="application/gzip",
            headers={
                "Content-Disposition": f'attachment; filename="{session_id}-run.tar.gz"',
            },
        )

    @app.get("/devices")
    async def devices() -> dict[str, Any]:
        current = session()
        if current.runtime.device_manager is None:
            return {"devices": []}
        found = current.runtime.device_manager.get_devices_by_type(BoardfarmDevice)
        return {
            "devices": [
                {
                    "name": name,
                    "type": type(device).__name__,
                    "consoles": _console_names(device),
                    "ssh_terminals": ssh_terminal_eligible(device),
                    "templates": sorted(
                        base.__name__
                        for base in type(device).__mro__
                        if getattr(base, "__abstractmethods__", None)
                    ),
                }
                for name, device in found.items()
            ],
        }

    async def _exec(
        device_name: str,
        command: str,
        console_name: str,
        timeout: int | None,
        mode: str,
    ) -> Any:  # noqa: ANN401
        current = session()
        device = require_device_manager(current).get_device_by_name(device_name)
        consoles = device.get_interactive_consoles()
        console = consoles.get(console_name)
        if console is None:
            raise HTTPException(
                status_code=int(HTTPStatus.NOT_FOUND),
                detail=(
                    f"device {device_name} has no console {console_name!r};"
                    f" it has {sorted(consoles)}"
                ),
            )
        kwargs = {} if timeout is None else {"timeout": timeout}
        # Through the queue: its single worker is what keeps two operations
        # off one pexpect console, and it keeps the event loop free.
        return await current.queue.submit(
            lambda: console.execute_command(command, **kwargs),
            mode=mode,
            devices=frozenset({device_name}),
        )

    @app.post("/devices/{device_name}/exec")
    async def exec_command(
        device_name: str,
        body: ExecIn,
        mode: Literal["sync", "async"] = "sync",
    ) -> Any:  # noqa: ANN401
        job = await _exec(
            device_name, body.command, body.console_name, body.timeout, mode
        )
        if mode == "async":
            return _async_response(job)
        return {"result": job.result, "job_id": job.id}

    @app.post("/devices", deprecated=True)
    async def execute_command(body: CommandIn) -> dict[str, Any]:
        job = await _exec(
            body.device, body.command, body.console_name, body.timeout, "sync"
        )
        return {"output": job.result}

    @app.get("/console")
    async def console(
        cursor: int = 0,
        device: str | None = None,
        stream: str | None = None,
        limit: int = 10_000,
    ) -> dict[str, Any]:
        events, next_cursor = session().buffer.read(
            cursor=cursor,
            device=device,
            stream=stream,
            limit=limit,
        )
        return {"events": [event.__dict__ for event in events], "cursor": next_cursor}

    @app.get("/console/stream")
    async def console_stream(
        request: Request,
        device: str | None = None,
        cursor: int = 0,
        stream: str | None = None,
    ) -> StreamingResponse:
        """Stream console events to the client as Server-Sent Events.

        Replays buffered history from ``cursor``, then follows the live
        console. A quiet console still produces a ``: keepalive`` comment
        frame every ``BOARDFARM_SSE_KEEPALIVE`` seconds (default 15, read
        from the environment at request time) so that an intermediate proxy
        does not treat a long silence -- a CPE-online wait, an image flash
        -- as a dead connection.

        :param request: incoming request, polled to detect client disconnect
        :type request: Request
        :param device: restrict the stream to this device's events, defaults to None
        :type device: str | None
        :param cursor: sequence number to replay buffered history from
        :type cursor: int
        :param stream: restrict the stream to one stream name (``pytest``,
            ``console``, ...), defaults to None
        :type stream: str | None
        :return: an SSE response backed by an endless event generator
        :rtype: StreamingResponse
        """
        keepalive = float(os.environ.get("BOARDFARM_SSE_KEEPALIVE", "15"))

        async def events() -> AsyncIterator[str]:
            """Yield SSE frames: buffered history, then live events, then keepalives.

            :yield: an SSE ``data:`` frame per console event, or a
                ``: keepalive`` comment frame after a quiet spell
            :rtype: str
            """
            buf = session().buffer
            last_sent = time.monotonic()
            async with buf.subscription() as queue:
                # Snapshot the head before reading history so events that
                # arrive between subscription and read are yielded exactly
                # once — from the live queue, not duplicated from history.
                live_from = buf.next_seq
                past, _ = buf.read(
                    cursor=cursor, limit=50_000, device=device, stream=stream
                )
                for event in past:
                    if event.seq < live_from:
                        yield f"data: {json.dumps(event.__dict__)}\n\n"
                        last_sent = time.monotonic()
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=1.0)
                    except asyncio.TimeoutError:
                        # A quiet console must still produce bytes, or an
                        # intermediate proxy will treat the stream as dead.
                        if time.monotonic() - last_sent >= keepalive:
                            yield ": keepalive\n\n"
                            last_sent = time.monotonic()
                        continue
                    if device is not None and event.device != device:
                        continue
                    if stream is not None and event.stream != stream:
                        continue
                    yield f"data: {json.dumps(event.__dict__)}\n\n"
                    last_sent = time.monotonic()

        return StreamingResponse(
            events(),
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-cache"},
        )

    @app.get("/console/archive")
    async def console_archive() -> Response:
        current = session()
        directory = current.options.save_console_logs
        if not directory or not Path(directory).is_dir():
            raise HTTPException(
                status_code=int(HTTPStatus.NOT_FOUND),
                detail="save_console_logs is not enabled for this session",
            )
        archive = await _build_in_thread(
            _write_console_archive,
            Path(directory),
            prefix="bf-console-",
            name="console.tar.gz",
        )
        return StreamingResponse(
            _stream_then_remove(archive),
            media_type="application/gzip",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{session_id}-console-logs.tar.gz"'
                ),
            },
        )

    @app.get("/console/download")
    async def console_download() -> Response:
        """Return the session's complete console log, ``console_full.txt.gz``.

        Served as-is (no ``Content-Encoding``), so proxies pass the gzip bytes
        through untouched.

        :return: the log, streamed from a finalised snapshot
        :rtype: Response
        :raises HTTPException: 404 when nothing has been logged yet
        """
        served = await _build_in_thread(
            session().capture.copy_log_file,
            prefix="bf-console-download-",
            name=console_download_name(session_id),
        )
        if not served.is_file():
            shutil.rmtree(served.parent, ignore_errors=True)
            raise HTTPException(
                status_code=int(HTTPStatus.NOT_FOUND),
                detail={"error": "NoConsoleLog", "session_id": session_id},
            )
        return StreamingResponse(
            _stream_then_remove(served),
            media_type="application/gzip",
            headers={
                "Content-Disposition": f'attachment; filename="{served.name}"',
            },
        )

    @app.get("/jobs/{job_id}")
    async def job(job_id: str) -> dict[str, Any]:
        found = session().queue.get(job_id)
        if found is None:
            raise HTTPException(
                status_code=int(HTTPStatus.NOT_FOUND),
                detail=f"unknown job {job_id}",
            )
        return {
            "job_id": found.id,
            "state": found.state.value,
            "result": found.result,
            "error": (
                error_envelope(found.error, session_id=session_id, job_id=found.id)
                if found.error
                else None
            ),
        }

    @app.get("/jobs/{job_id}/console")
    async def job_console(job_id: str, cursor: int = 0) -> dict[str, Any]:
        events, next_cursor = session().buffer.read(cursor=cursor, job_id=job_id)
        return {"events": [event.__dict__ for event in events], "cursor": next_cursor}

    @app.get("/diagnostics/skipped-routes")
    async def diagnostics_skipped_routes() -> dict[str, Any]:
        """List template methods that the router generator could not expose.

        Returns methods excluded from route generation (non-serialisable returns,
        missing annotations, properties, etc.) so developers know what to add
        manually.

        :return: skipped method list
        :rtype: dict[str, Any]
        """
        return {"skipped": app.state.skipped_routes}

    @app.get("/diagnostics/threads")
    async def diagnostics_threads() -> dict[str, Any]:
        """Return the stack of every live thread.

        Two samples taken 30 s apart, diffed, distinguish a wedged worker
        from a healthy long wait.

        :return: thread snapshot
        :rtype: dict[str, Any]
        """
        return thread_snapshot()

    @app.get("/diagnostics/bundle")
    async def diagnostics_bundle() -> StreamingResponse:
        """Return a tar.gz of everything needed to debug this session.

        Valid in any state including ready -- taking a bundle has no side
        effects on the session.

        :return: streaming gzip archive
        :rtype: StreamingResponse
        """
        bundle = await _build_in_thread(
            write_bundle,
            session(),
            prefix="bf-bundle-",
            name="bundle.tar.gz",
        )
        return StreamingResponse(
            _stream_then_remove(bundle),
            media_type="application/gzip",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{session_id}-diagnostics.tar.gz"'
                ),
            },
        )

    return app
