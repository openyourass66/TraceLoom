"""Local API sidecar process for a single desktop application instance."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hmac
import io
import json
import msvcrt
import re
import socket
import sqlite3
import sys
import threading
from pathlib import Path
from typing import BinaryIO

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from starlette.responses import JSONResponse

from attachments import create_attachment_router
from auto_organizer import AutoOrganizer, create_auto_organizer_router
from auto_memory import AutoMemory, create_auto_memory_router
from folder_watch import FolderWatch
from knowledge import KnowledgeSources
from knowledge_organization import create_knowledge_organization_router
from desktop_extensions import create_extensions_router
from chat_import import create_chat_import_router
from open_access import OpenAccess, PUBLIC_PATHS
from backup_schedule import BackupSchedule, create_backup_schedule_router
from cloud_audit import create_cloud_audit_router
from entries import Workspace, WorkspaceError, create_entry_router, open_workspace
from markdown_projection import maintain_markdown
from memories import create_memory_router
from memory_candidates import create_memory_candidates_router
from model_settings import ModelSettings, create_model_settings_router
from organization import create_organization_router
from questions import create_questions_router
from report_insights import create_report_insights_router
from structure import create_structure_router
from duplicate import create_duplicate_router
from relationships import create_relationship_router
from report_schedule import ReportSchedule, create_report_schedule_router
from search import create_search_router
from summary import create_summary_router
from timeline import create_timeline_router
from workspace_backup import create_workspace_backup_router
from workspace_files import create_workspace_files_router

TOKEN_HEX_LENGTH = 64
TOKEN_LINE_LIMIT = TOKEN_HEX_LENGTH + 2
CONTROL_LINE_LIMIT = 64
TOKEN_PATTERN = re.compile(rb"[0-9a-f]{64}")
LOCK_FILENAME = "backend.lock"
READY_PROTOCOL = 1
STARTUP_TIMEOUT_SECONDS = 10.0
GRACEFUL_SHUTDOWN_SECONDS = 3
FTS_SAMPLE_TEXT = "知迹本地检索样例"
FTS_SAMPLE_QUERY = "迹本地"


class StartupError(Exception):
    """A startup failure that is reported only through a stable label."""

    def __init__(self, label: str) -> None:
        super().__init__(label)
        self.label = label


def read_session_token(stdin: BinaryIO) -> bytes:
    """Read exactly one bounded ASCII line holding a 64-char lowercase hex token."""
    try:
        line = stdin.readline(TOKEN_LINE_LIMIT)
    except OSError:
        raise StartupError("E_TOKEN_MISSING") from None
    if not line:
        raise StartupError("E_TOKEN_MISSING")
    if not line.endswith(b"\n"):
        raise StartupError("E_TOKEN_TRUNCATED")
    body = line[:-1]
    if body.endswith(b"\r"):
        body = body[:-1]
    if not body:
        raise StartupError("E_TOKEN_MISSING")
    if len(body) != TOKEN_HEX_LENGTH:
        raise StartupError("E_TOKEN_TRUNCATED")
    if TOKEN_PATTERN.fullmatch(body) is None:
        raise StartupError("E_TOKEN_INVALID")
    return body


def prepare_data_dir(raw_path: str) -> Path:
    """Resolve, create and validate the caller-provided data directory."""
    try:
        data_dir = Path(raw_path).expanduser().resolve()
        data_dir.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError):
        raise StartupError("E_DATA_DIR_UNAVAILABLE") from None
    try:
        if not data_dir.is_dir():
            raise StartupError("E_DATA_DIR_UNAVAILABLE")
    except OSError:
        raise StartupError("E_DATA_DIR_UNAVAILABLE") from None
    return data_dir


def acquire_data_lock(data_dir: Path) -> BinaryIO:
    """Take a non-blocking exclusive byte lock on the stable backend.lock file."""
    lock_path = data_dir / LOCK_FILENAME
    try:
        handle = lock_path.open("a+b")
    except OSError:
        raise StartupError("E_DATA_DIR_UNAVAILABLE") from None
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        raise StartupError("E_DATA_DIR_LOCKED") from None
    return handle


def verify_fts5_trigram_support() -> None:
    """Build an in-memory trigram index and prove it matches a literal sample."""
    try:
        with contextlib.closing(sqlite3.connect(":memory:")) as connection:
            connection.execute(
                "CREATE VIRTUAL TABLE fts_probe USING "
                "fts5(content, tokenize='trigram case_sensitive 1')"
            )
            connection.execute(
                "INSERT INTO fts_probe(content) VALUES (?)", (FTS_SAMPLE_TEXT,)
            )
            row = connection.execute(
                "SELECT content FROM fts_probe WHERE fts_probe MATCH ?",
                (FTS_SAMPLE_QUERY,),
            ).fetchone()
    except sqlite3.Error:
        raise StartupError("E_FTS5_UNAVAILABLE") from None
    if row is None or row[0] != FTS_SAMPLE_TEXT:
        raise StartupError("E_FTS5_UNAVAILABLE")


def create_app(
    token: bytes,
    workspace: Workspace,
    summary_usage_dir: Path | None = None,
) -> FastAPI:
    """Create the authenticated application for one workspace."""
    expected_header = b"Bearer " + token
    usage_dir = summary_usage_dir or workspace.data_dir
    model_settings = ModelSettings(usage_dir)
    auto_organizer = AutoOrganizer(workspace, model_settings, usage_dir)
    auto_memory = AutoMemory(workspace, model_settings, usage_dir)
    access = OpenAccess(workspace)
    folder_watch = FolderWatch(workspace)
    knowledge_sources = KnowledgeSources(workspace)
    backup_schedule = BackupSchedule(workspace)
    report_schedule = ReportSchedule(workspace)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        async with (
            maintain_markdown(workspace),
            auto_organizer.lifespan(app),
            auto_memory.lifespan(app),
            folder_watch.lifespan(),
            knowledge_sources.lifespan(),
            backup_schedule.lifespan(),
            report_schedule.lifespan(),
        ):
            yield

    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, lifespan=lifespan)

    @app.middleware("http")
    async def require_bearer(request: Request, call_next):
        authorization = request.headers.get("authorization", "").encode("latin-1")
        if request.scope["path"] in PUBLIC_PATHS:
            try:
                access.authorize(request)
            except HTTPException:
                return JSONResponse({"detail": "unauthorized"}, status_code=401)
        elif not hmac.compare_digest(authorization, expected_header):
            return JSONResponse({"detail": "unauthorized"}, status_code=401)
        return await call_next(request)

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ready"}

    app.include_router(create_entry_router(workspace))
    app.include_router(create_attachment_router(workspace))
    app.include_router(create_organization_router(workspace))
    app.include_router(create_memory_router(workspace))
    app.include_router(create_memory_candidates_router(workspace, summary_usage_dir, model_settings=model_settings))
    app.include_router(create_relationship_router(workspace))
    app.include_router(create_timeline_router(workspace))
    app.include_router(create_workspace_files_router(workspace))
    app.include_router(folder_watch.router())
    app.include_router(knowledge_sources.router())
    app.include_router(create_knowledge_organization_router(workspace))
    app.include_router(access.router())
    app.include_router(create_chat_import_router(workspace))
    app.include_router(create_extensions_router(workspace))
    app.include_router(create_workspace_backup_router(workspace))
    app.include_router(create_backup_schedule_router(backup_schedule))
    app.include_router(create_report_schedule_router(report_schedule))
    app.include_router(create_cloud_audit_router(workspace))
    app.include_router(create_search_router(workspace))
    app.include_router(create_model_settings_router(workspace, model_settings))
    app.include_router(create_auto_organizer_router(auto_organizer))
    app.include_router(create_auto_memory_router(auto_memory))
    app.include_router(create_summary_router(workspace, summary_usage_dir, model_settings=model_settings))
    app.include_router(create_questions_router(workspace, summary_usage_dir, model_settings=model_settings))
    app.include_router(create_report_insights_router(workspace, summary_usage_dir, model_settings=model_settings))
    app.include_router(create_structure_router(workspace, summary_usage_dir, model_settings=model_settings))
    app.include_router(create_duplicate_router(workspace, summary_usage_dir, model_settings=model_settings))
    return app


def bind_local_socket() -> socket.socket:
    """Bind a TCP socket to the loopback interface on a system-assigned port."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", 0))
    except OSError:
        sock.close()
        raise StartupError("E_SOCKET_BIND_FAILED") from None
    return sock


def emit_ready(port: int) -> None:
    """Write the single ready line for this startup to stdout."""
    payload = json.dumps(
        {"event": "ready", "protocol": READY_PROTOCOL, "port": port},
        separators=(",", ":"),
    )
    sys.stdout.write(payload + "\n")
    sys.stdout.flush()


def watch_control_channel(
    stdin: BinaryIO, loop: asyncio.AbstractEventLoop, server: uvicorn.Server
) -> None:
    """Close the control channel on an explicit stop line, EOF, or extra input."""

    def request_shutdown() -> None:
        server.should_exit = True

    with contextlib.suppress(OSError):
        stdin.readline(CONTROL_LINE_LIMIT)
    with contextlib.suppress(RuntimeError):
        loop.call_soon_threadsafe(request_shutdown)


def _consume_task_outcome(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    with contextlib.suppress(Exception):
        task.exception()


async def run_server(app: FastAPI, sock: socket.socket, stdin: BinaryIO) -> None:
    """Serve until the control channel asks the process to stop."""
    loop = asyncio.get_running_loop()
    port = sock.getsockname()[1]
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        loop="asyncio",
        http="h11",
        ws="none",
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS,
    )
    server = uvicorn.Server(config)
    serve_task = asyncio.create_task(
        server.serve(sockets=[sock]), name="local-api-server"
    )
    control_thread = threading.Thread(
        target=watch_control_channel,
        args=(stdin, loop, server),
        name="local-api-control",
        daemon=True,
    )
    control_thread.start()

    try:
        deadline = loop.time() + STARTUP_TIMEOUT_SECONDS
        while not server.started:
            if serve_task.done():
                _consume_task_outcome(serve_task)
                raise StartupError("E_SERVER_START_FAILED")
            if loop.time() >= deadline:
                raise StartupError("E_SERVER_START_FAILED")
            await asyncio.sleep(0.02)
        if server.should_exit or serve_task.done():
            _consume_task_outcome(serve_task)
            raise StartupError("E_SERVER_STOPPED")
        emit_ready(port)
        try:
            await serve_task
        except asyncio.CancelledError:
            raise
        except Exception:
            raise StartupError("E_SERVER_FAILED") from None
    finally:
        if not serve_task.done():
            server.should_exit = True
            serve_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await serve_task


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="local-api")
    parser.add_argument("--data-dir", required=True)
    parser.add_argument("--summary-usage-dir")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_argument_parser().parse_args(argv)
    lock_handle: BinaryIO | None = None
    sock: socket.socket | None = None
    try:
        if sys.stdin is None:
            raise StartupError("E_TOKEN_MISSING")
        # The control reader can still be blocked when Uvicorn exits on a signal.
        # A raw stream avoids holding Python's buffered stdin lock during shutdown.
        with io.FileIO(sys.stdin.fileno(), "rb", closefd=False) as stdin:
            token = read_session_token(stdin)
            data_dir = prepare_data_dir(args.data_dir)
            lock_handle = acquire_data_lock(data_dir)
            verify_fts5_trigram_support()
            try:
                workspace = open_workspace(data_dir)
            except WorkspaceError as error:
                raise StartupError(error.label) from None
            sock = bind_local_socket()
            summary_usage_dir = (
                Path(args.summary_usage_dir) if args.summary_usage_dir else None
            )
            app = create_app(token, workspace, summary_usage_dir)
            if sys.platform == "win32":
                # Load NumPy before the control reader blocks on stdin: a first
                # import from a worker thread can deadlock inside multiarray.
                # ONNX and the model stay lazily initialized.
                try:
                    import numpy  # noqa: F401
                except (ImportError, OSError):
                    pass
            asyncio.run(run_server(app, sock, stdin))
        return 0
    except StartupError as error:
        print(error.label, file=sys.stderr, flush=True)
        return 1
    finally:
        if sock is not None:
            sock.close()
        if lock_handle is not None:
            lock_handle.close()


if __name__ == "__main__":
    sys.exit(main())
