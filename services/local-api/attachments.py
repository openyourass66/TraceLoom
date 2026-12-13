"""Retain attachments as immutable original bytes referenced by a saved entry."""

from __future__ import annotations

import mimetypes
import os
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from entries import Workspace, _regular_entry, read_connection, utc_now, write_transaction
from vault_files import decrypt_original_to, encrypt_original
from workspace_files import (
    MAX_ORIGINAL_BYTES, MAX_PATH_LENGTH, SHA256_PATTERN, ImportRequest,
    _OriginalConflict, _OriginalTooLarge, _copy_hashed, _hash_source,
    _original_relative_path, _publish_staged_original, _remove_quietly,
    _vault_key,
)

ATTACHMENT_COLUMNS = "id, name, media_type, byte_size, sha256, created_at"


class AttachmentOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=MAX_PATH_LENGTH)


class AttachmentError(Exception):
    pass


def _require_active(connection: sqlite3.Connection, entry_id: str) -> None:
    if _regular_entry(connection, entry_id)["deleted_at"] is not None:
        raise HTTPException(status_code=409, detail="ENTRY_STATE_CONFLICT")


def _attach_one(workspace: Workspace, entry_id: str, raw_path: str) -> dict[str, Any]:
    stage = workspace.staging_dir / f"{uuid.uuid4().hex}.part"
    name = "附件"
    try:
        path = Path(raw_path)
        name = path.name or name
        if not path.is_absolute() or not path.is_file():
            raise AttachmentError("not_a_file")
        if path.stat().st_size > MAX_ORIGINAL_BYTES:
            raise AttachmentError("file_too_large")
        key = _vault_key(workspace)
        if key is None:
            sha256, size = _copy_hashed(path, stage, MAX_ORIGINAL_BYTES)
        else:
            sha256, size = _hash_source(path, MAX_ORIGINAL_BYTES)
            encrypt_original(key, path, stage, sha256, size)
        with write_transaction(workspace) as connection:
            _require_active(connection, entry_id)
            _publish_staged_original(workspace, stage, sha256, key=key)
            existing = connection.execute(
                f"SELECT {ATTACHMENT_COLUMNS} FROM entry_attachments WHERE entry_id = ? AND sha256 = ?",
                (entry_id, sha256),
            ).fetchone()
            if existing is not None:
                return {"name": name, "status": "duplicate", "attachment": dict(existing)}

            identifier = str(uuid.uuid4())
            media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
            created_at = utc_now()
            connection.execute(
                "INSERT INTO entry_attachments "
                "(id, entry_id, sha256, name, media_type, byte_size, relative_path, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (identifier, entry_id, sha256, name, media_type, size, _original_relative_path(sha256), created_at),
            )
            return {"name": name, "status": "added", "attachment": {
                "id": identifier, "name": name, "media_type": media_type,
                "byte_size": size, "sha256": sha256, "created_at": created_at,
            }}
    except _OriginalTooLarge:
        detail = "file_too_large"
    except AttachmentError as error:
        detail = str(error)
    except _OriginalConflict:
        detail = "original_conflict"
    except (OSError, ValueError, sqlite3.Error):
        detail = "attachment_write_failed"
    finally:
        _remove_quietly(stage)
    return {"name": name, "status": "failed", "detail": detail}


def _attachment(connection: sqlite3.Connection, entry_id: str, attachment_id: str) -> sqlite3.Row:
    if attachment_id.startswith("original-"):
        row = connection.execute(
            "SELECT name, media_type, byte_size, sha256, created_at, relative_path "
            "FROM entry_originals WHERE entry_id = ? AND sha256 = ?",
            (entry_id, attachment_id.removeprefix("original-")),
        ).fetchone()
        if row is not None:
            return row
    row = connection.execute(
        f"SELECT {ATTACHMENT_COLUMNS}, relative_path FROM entry_attachments WHERE id = ? AND entry_id = ?",
        (attachment_id, entry_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="ATTACHMENT_NOT_FOUND")
    return row


def create_attachment_router(workspace: Workspace) -> APIRouter:
    router = APIRouter(prefix="/entries/{entry_id}/attachments")

    @router.get("")
    def list_attachments(entry_id: str) -> list[dict[str, Any]]:
        with read_connection(workspace) as connection:
            _regular_entry(connection, entry_id)
            originals = connection.execute(
                "SELECT 'original-' || sha256 AS id, name, media_type, byte_size, sha256, created_at "
                "FROM entry_originals WHERE entry_id = ? ORDER BY sha256", (entry_id,),
            )
            attachments = [dict(row) for row in connection.execute(
                f"SELECT {ATTACHMENT_COLUMNS} FROM entry_attachments WHERE entry_id = ? ORDER BY created_at, id",
                (entry_id,),
            )]
            return [{**dict(row), "original": True} for row in originals] + attachments

    @router.post("")
    def add_attachments(entry_id: str, payload: ImportRequest) -> list[dict[str, Any]]:
        with read_connection(workspace) as connection:
            _require_active(connection, entry_id)
        return [_attach_one(workspace, entry_id, path) for path in payload.paths]

    @router.delete("/{attachment_id}")
    def remove_attachment(entry_id: str, attachment_id: str) -> dict[str, str]:
        with write_transaction(workspace) as connection:
            _require_active(connection, entry_id)
            _attachment(connection, entry_id, attachment_id)
            if attachment_id.startswith("original-"):
                raise HTTPException(status_code=409, detail="ATTACHMENT_READ_ONLY")
            connection.execute("DELETE FROM entry_attachments WHERE id = ?", (attachment_id,))
        return {"id": attachment_id}

    @router.post("/{attachment_id}/save")
    def save_attachment(entry_id: str, attachment_id: str, payload: AttachmentOutput) -> dict[str, str]:
        try:
            selected = Path(payload.path)
            if not selected.is_absolute() or not selected.name:
                raise ValueError
            target = selected.parent.resolve(strict=True) / selected.name
            if not target.parent.is_dir() or target.is_symlink() or target.is_relative_to(workspace.data_dir):
                raise ValueError
        except (OSError, ValueError):
            raise HTTPException(status_code=400, detail="ATTACHMENT_PATH_INVALID") from None

        stage = target.parent / f".zhiji-attachment-{uuid.uuid4().hex}.tmp"
        try:
            with workspace.lock, read_connection(workspace) as connection:
                _regular_entry(connection, entry_id)
                attachment = _attachment(connection, entry_id, attachment_id)
                sha256 = attachment["sha256"]
                if SHA256_PATTERN.fullmatch(sha256) is None or attachment["relative_path"] != _original_relative_path(sha256):
                    raise AttachmentError("original_conflict")
                source = workspace.originals_dir / sha256[:2] / sha256
                if source.resolve(strict=True) != source or not source.is_file():
                    raise AttachmentError("original_conflict")
                key = _vault_key(workspace)
                if key is None:
                    copied = _copy_hashed(source, stage, attachment["byte_size"])
                    if copied != (sha256, attachment["byte_size"]):
                        raise AttachmentError("original_conflict")
                else:
                    with stage.open("xb") as output:
                        decrypt_original_to(
                            key, source, output, sha256, attachment["byte_size"]
                        )
                        output.flush()
                        os.fsync(output.fileno())
                os.replace(stage, target)
        except (OSError, ValueError, AttachmentError, _OriginalTooLarge):
            raise HTTPException(status_code=500, detail="ATTACHMENT_SAVE_FAILED") from None
        finally:
            _remove_quietly(stage)
        return {"path": str(selected)}

    return router
