"""Local audit of request bodies sent by fixed cloud workflows."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, HTTPException

from entries import Workspace, read_connection, utc_now, write_transaction

AUDIT_COLUMNS = "id, workflow, provider, model, endpoint, sent_at, status, is_private"


def create_audit_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE cloud_audit (
            id TEXT PRIMARY KEY NOT NULL,
            workflow TEXT NOT NULL,
            provider TEXT NOT NULL,
            model TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            sent_at TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('attempted', 'responded', 'rejected', 'uncertain')),
            is_private INTEGER NOT NULL CHECK (is_private IN (0, 1)),
            request_body TEXT NOT NULL
        )
    """)
    connection.execute("CREATE INDEX cloud_audit_order ON cloud_audit (sent_at DESC, id ASC)")
    connection.execute("""
        CREATE TABLE cloud_audit_sources (
            request_id TEXT NOT NULL REFERENCES cloud_audit(id) ON DELETE CASCADE,
            entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            PRIMARY KEY (entry_id, request_id)
        )
    """)
    connection.execute("""
        CREATE TRIGGER entry_cloud_audit_privacy AFTER UPDATE OF is_private ON entries
        WHEN NEW.is_private = 1
        BEGIN
            UPDATE cloud_audit SET is_private = 1 WHERE id IN (
                SELECT request_id FROM cloud_audit_sources WHERE entry_id = NEW.id
            );
        END
    """)


def record_dispatch(
    workspace: Workspace, request_id: str, workflow: str, provider: str,
    model: str, endpoint: str, source_ids: tuple[str, ...], body: bytes,
) -> None:
    with write_transaction(workspace) as connection:
        entry_ids = tuple(dict.fromkeys(source_ids))
        private = workflow in ("chat", "library_chat") or any(
            connection.execute(
                "SELECT is_private FROM entries WHERE id = ?", (entry_id,)
            ).fetchone()[0]
            for entry_id in entry_ids
        )
        connection.execute(
            "INSERT INTO cloud_audit "
            "(id, workflow, provider, model, endpoint, sent_at, status, is_private, request_body) "
            "VALUES (?, ?, ?, ?, ?, ?, 'attempted', ?, ?)",
            (request_id, workflow, provider, model, endpoint, utc_now(), int(private), body.decode("utf-8")),
        )
        connection.executemany(
            "INSERT INTO cloud_audit_sources (request_id, entry_id) VALUES (?, ?)",
            [(request_id, entry_id) for entry_id in entry_ids],
        )


def record_outcome(workspace: Workspace, request_id: str, status: str) -> None:
    with write_transaction(workspace) as connection:
        connection.execute("UPDATE cloud_audit SET status = ? WHERE id = ?", (status, request_id))


def create_cloud_audit_router(workspace: Workspace) -> APIRouter:
    router = APIRouter(prefix="/cloud-audit")

    @router.get("")
    def list_audit(offset: int = 0) -> dict[str, Any]:
        if not 0 <= offset <= 2_147_483_647:
            raise HTTPException(status_code=422, detail="VALIDATION_FAILED")
        with read_connection(workspace) as connection:
            rows = connection.execute(
                f"SELECT {AUDIT_COLUMNS} FROM cloud_audit ORDER BY sent_at DESC, id ASC LIMIT 51 OFFSET ?",
                (offset,),
            ).fetchall()
        return {"records": [dict(row) for row in rows[:50]], "next_offset": offset + 50 if len(rows) > 50 else None}

    @router.get("/{request_id}")
    def read_audit(request_id: str) -> dict[str, Any]:
        with read_connection(workspace) as connection:
            row = connection.execute(
                f"SELECT {AUDIT_COLUMNS}, request_body FROM cloud_audit WHERE id = ?", (request_id,)
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="CLOUD_AUDIT_NOT_FOUND")
        return dict(row)

    return router
