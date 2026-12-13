"""Opt-in daily backups for the active library."""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import uuid
from contextlib import asynccontextmanager, closing
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from entries import Workspace
from workspace_backup import _validate_create_path, write_full_backup

TICK_SECONDS = 30
RETRY_SECONDS = 300


class ScheduleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent: str = Field(min_length=1, max_length=1024)
    include_private: StrictBool = False


class BackupSchedule:
    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self.path = workspace.backups_dir / "schedule.sqlite3"
        self.stop = threading.Event()
        self.wake = threading.Event()

    def _is_encrypted(self) -> bool:
        """Encrypted libraries must not publish plaintext daily ZIP backups."""

        return getattr(self.workspace, "vault", None) is not None

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS schedule (
                    slot INTEGER PRIMARY KEY CHECK(slot = 1),
                    prefix TEXT NOT NULL,
                    parent TEXT NOT NULL,
                    include_private INTEGER NOT NULL CHECK(include_private IN (0, 1)),
                    successful_day TEXT,
                    last_path TEXT,
                    last_error TEXT,
                    last_attempt REAL
                )
            """)
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def status(self) -> dict:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM schedule WHERE slot = 1").fetchone()
        if row is None:
            return {"enabled": False}
        return {
            "enabled": True, "parent": row["parent"], "include_private": bool(row["include_private"]),
            "last_path": row["last_path"], "last_error": row["last_error"],
        }

    def enable(self, request: ScheduleRequest) -> dict:
        if self._is_encrypted():
            raise HTTPException(409, "ENCRYPTED_LIBRARY_BACKUP_UNSUPPORTED")
        requested = Path(request.parent)
        parent = _validate_create_path(self.workspace, str(requested / "知迹自动备份.zip")).parent
        with self.workspace.lock, closing(self._connect()) as connection:
            connection.execute(
                "INSERT INTO schedule (slot, prefix, parent, include_private) VALUES (1, ?, ?, ?) "
                "ON CONFLICT(slot) DO UPDATE SET parent = excluded.parent, include_private = excluded.include_private, "
                "successful_day = NULL, last_error = NULL, last_attempt = NULL, last_path = NULL",
                (uuid.uuid4().hex, str(parent), int(request.include_private)),
            )
            status = self.status()
        self.wake.set()
        return status

    def disable(self) -> dict:
        with self.workspace.lock, closing(self._connect()) as connection:
            connection.execute("DELETE FROM schedule")
        return {"enabled": False}

    def tick(self, now: datetime) -> None:
        if self._is_encrypted():
            return
        day = now.astimezone().date().isoformat()
        stamp = now.timestamp()
        with self.workspace.lock, closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM schedule WHERE slot = 1").fetchone()
            if row is None or row["successful_day"] == day or self.stop.is_set():
                return
            if row["last_attempt"] is not None and 0 <= stamp - row["last_attempt"] < RETRY_SECONDS:
                return
            connection.execute("UPDATE schedule SET last_attempt = ? WHERE slot = 1", (stamp,))
            target = Path(row["parent"]) / f"知迹自动备份-{row['prefix'][:12]}-{day}.zip"
            try:
                validated = _validate_create_path(self.workspace, str(target))
                if validated != target:
                    raise HTTPException(422, "BACKUP_PATH_INVALID")
                result = write_full_backup(self.workspace, validated, include_private=bool(row["include_private"]))
            except HTTPException as error:
                connection.execute("UPDATE schedule SET last_error = ? WHERE slot = 1", (str(error.detail),))
            else:
                connection.execute("UPDATE schedule SET successful_day = ?, last_path = ?, last_error = NULL WHERE slot = 1",
                                   (day, result["path"]))

    @asynccontextmanager
    async def lifespan(self):
        def run() -> None:
            while not self.stop.is_set():
                try:
                    self.tick(datetime.now(timezone.utc))
                except (sqlite3.Error, OSError):
                    pass
                self.wake.wait(TICK_SECONDS)
                self.wake.clear()

        worker = threading.Thread(target=run, name="workspace-backup", daemon=True)
        worker.start()
        try:
            yield
        finally:
            self.stop.set()
            self.wake.set()
            await asyncio.to_thread(worker.join, 0.5)


def create_backup_schedule_router(schedule: BackupSchedule) -> APIRouter:
    router = APIRouter(prefix="/backup-schedule")
    router.get("")(schedule.status)
    router.post("/enable")(schedule.enable)
    router.post("/disable")(schedule.disable)
    return router
