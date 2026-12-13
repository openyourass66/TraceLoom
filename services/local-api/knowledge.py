"""Knowledge materials and linked folder sources.

Entries remain the searchable logical objects. Managed imports keep their
immutable bytes in ``entry_originals``; linked materials retain their original
path outside the library and only cache metadata plus optional extracted text.
"""

from __future__ import annotations

import json
import mimetypes
import os
import sqlite3
import tempfile
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.background import BackgroundTask

from document_import import TextExtractionError, extract_document
from entries import (
    BODY_MAX_LENGTH,
    EntryCreate,
    Workspace,
    _regular_entry,
    _replace_entry,
    insert_entry,
    read_connection,
    utc_now,
    write_transaction,
)
from privacy import entry_privacy
from search import sync_search_entry
from vault_files import decrypt_original_to
from workspace_files import (
    DOCUMENT_EXTENSIONS,
    MAX_ORIGINAL_BYTES,
    SUPPORTED_EXTENSIONS,
    TEXT_EXTENSIONS,
    _OriginalConflict,
    _OriginalTooLarge,
    _copy_hashed,
    _hash_source,
    _original_relative_path,
    _publish_staged_original,
    _remove_quietly,
    _vault_key,
)

SOURCE_INTERVAL = 15
SOURCE_FILE_LIMIT = 5000
INDEX_BYTES = 10 * 1024 * 1024

KNOWLEDGE_SCHEMA = (
    """
    CREATE TABLE knowledge_sources (
        id TEXT PRIMARY KEY NOT NULL,
        kind TEXT NOT NULL CHECK (kind = 'folder'),
        name TEXT NOT NULL,
        root_path TEXT NOT NULL,
        recursive INTEGER NOT NULL DEFAULT 1 CHECK (recursive IN (0, 1)),
        index_text INTEGER NOT NULL DEFAULT 1 CHECK (index_text IN (0, 1)),
        enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        last_scan_at TEXT,
        last_error TEXT
    )
    """,
    "CREATE UNIQUE INDEX knowledge_sources_root_index ON knowledge_sources (root_path)",
    """
    CREATE TABLE linked_materials (
        entry_id TEXT PRIMARY KEY NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
        source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
        relative_path TEXT NOT NULL,
        absolute_path TEXT NOT NULL,
        name TEXT NOT NULL,
        media_type TEXT NOT NULL,
        byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
        fingerprint TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('available', 'missing', 'detached')),
        indexed_at TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        UNIQUE (source_id, relative_path)
    )
    """,
    "CREATE INDEX linked_materials_source_index ON linked_materials (source_id, state)",
)


def create_knowledge_schema(connection: sqlite3.Connection) -> None:
    for statement in KNOWLEDGE_SCHEMA:
        connection.execute(statement)


def _material_type(name: str, media_type: str) -> str:
    suffix = Path(name).suffix.lower()
    if media_type.startswith("image/") or suffix in {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".tif", ".tiff",
    }:
        return "image"
    if media_type == "application/pdf" or suffix == ".pdf":
        return "pdf"
    if media_type.startswith("audio/") or suffix in {
        ".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus",
    }:
        return "audio"
    if media_type.startswith("video/") or suffix in {
        ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v",
    }:
        return "video"
    if suffix == ".docx":
        return "word"
    if suffix == ".xlsx":
        return "spreadsheet"
    if suffix in TEXT_EXTENSIONS:
        return "text"
    return "file"


def _detail(
    *,
    entry_id: str,
    storage: str,
    name: str,
    media_type: str,
    byte_size: int,
    source_id: str | None = None,
    source_name: str | None = None,
    state: str = "available",
) -> dict[str, Any]:
    return {
        "entry_id": entry_id,
        "storage": storage,
        "type": _material_type(name, media_type),
        "name": name,
        "media_type": media_type,
        "byte_size": int(byte_size),
        "source_id": source_id,
        "source_name": source_name,
        "state": state,
    }


def material_details(
    connection: sqlite3.Connection, entry_id: str
) -> dict[str, Any] | None:
    original = connection.execute(
        "SELECT entry_id, name, media_type, byte_size FROM entry_originals "
        "WHERE entry_id = ? ORDER BY created_at, sha256 LIMIT 1",
        (entry_id,),
    ).fetchone()
    if original is not None:
        return _detail(
            entry_id=str(original["entry_id"]),
            storage="managed",
            name=str(original["name"]),
            media_type=str(original["media_type"]),
            byte_size=int(original["byte_size"]),
        )
    linked = connection.execute(
        "SELECT m.entry_id, m.name, m.media_type, m.byte_size, m.source_id, "
        "m.state, s.name AS source_name "
        "FROM linked_materials m JOIN knowledge_sources s ON s.id = m.source_id "
        "WHERE m.entry_id = ?",
        (entry_id,),
    ).fetchone()
    if linked is None:
        return None
    return _detail(
        entry_id=str(linked["entry_id"]),
        storage="linked",
        name=str(linked["name"]),
        media_type=str(linked["media_type"]),
        byte_size=int(linked["byte_size"]),
        source_id=str(linked["source_id"]),
        source_name=str(linked["source_name"]),
        state=str(linked["state"]),
    )


def material_details_map(
    connection: sqlite3.Connection, entry_ids: list[str]
) -> dict[str, dict[str, Any]]:
    if not entry_ids:
        return {}
    placeholders = ",".join("?" for _ in entry_ids)
    result: dict[str, dict[str, Any]] = {}
    for row in connection.execute(
        "SELECT entry_id, name, media_type, byte_size FROM entry_originals "
        f"WHERE entry_id IN ({placeholders}) ORDER BY created_at, sha256",
        entry_ids,
    ):
        entry_id = str(row["entry_id"])
        result.setdefault(
            entry_id,
            _detail(
                entry_id=entry_id,
                storage="managed",
                name=str(row["name"]),
                media_type=str(row["media_type"]),
                byte_size=int(row["byte_size"]),
            ),
        )
    for row in connection.execute(
        "SELECT m.entry_id, m.name, m.media_type, m.byte_size, m.source_id, "
        "m.state, s.name AS source_name "
        "FROM linked_materials m JOIN knowledge_sources s ON s.id = m.source_id "
        f"WHERE m.entry_id IN ({placeholders})",
        entry_ids,
    ):
        entry_id = str(row["entry_id"])
        result[entry_id] = _detail(
            entry_id=entry_id,
            storage="linked",
            name=str(row["name"]),
            media_type=str(row["media_type"]),
            byte_size=int(row["byte_size"]),
            source_id=str(row["source_id"]),
            source_name=str(row["source_name"]),
            state=str(row["state"]),
        )
    return result


class SourceStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    recursive: bool = True
    index_text: bool = True


class SourceToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


class KnowledgeSources:
    """Persist folder sources and scan linked files outside the library."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self._scan_lock = threading.Lock()
        self._shutdown = threading.Event()

    @staticmethod
    def _source(connection: sqlite3.Connection, source_id: str) -> sqlite3.Row:
        row = connection.execute(
            "SELECT s.*, "
            "(SELECT COUNT(*) FROM linked_materials m WHERE m.source_id = s.id) AS item_count "
            "FROM knowledge_sources s WHERE s.id = ?",
            (source_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="SOURCE_NOT_FOUND")
        return row

    @staticmethod
    def _source_output(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": str(row["id"]),
            "kind": str(row["kind"]),
            "name": str(row["name"]),
            "path": str(row["root_path"]),
            "recursive": bool(row["recursive"]),
            "index_text": bool(row["index_text"]),
            "enabled": bool(row["enabled"]),
            "item_count": int(row["item_count"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "last_scan_at": row["last_scan_at"],
            "last_error": row["last_error"],
        }

    def list(self) -> list[dict[str, Any]]:
        with read_connection(self.workspace) as connection:
            rows = connection.execute(
                "SELECT s.*, "
                "(SELECT COUNT(*) FROM linked_materials m WHERE m.source_id = s.id) AS item_count "
                "FROM knowledge_sources s ORDER BY s.created_at, s.id"
            ).fetchall()
        return [self._source_output(row) for row in rows]

    def start(self, payload: SourceStart) -> dict[str, Any]:
        try:
            supplied = Path(payload.path)
            if not supplied.is_absolute() or supplied.is_symlink() or supplied.is_junction():
                raise OSError
            root = supplied.resolve(strict=True)
            if not root.is_dir() or root.is_relative_to(self.workspace.data_dir.resolve()):
                raise OSError
            self._enumerate(root, payload.recursive)
        except RuntimeError:
            raise HTTPException(status_code=422, detail="SOURCE_TOO_MANY") from None
        except (OSError, ValueError):
            raise HTTPException(status_code=400, detail="SOURCE_PATH_INVALID") from None

        now = utc_now()
        with write_transaction(self.workspace) as connection:
            existing = connection.execute(
                "SELECT id FROM knowledge_sources WHERE root_path = ?", (str(root),)
            ).fetchone()
            if existing is None:
                source_id = str(uuid.uuid4())
                connection.execute(
                    "INSERT INTO knowledge_sources "
                    "(id, kind, name, root_path, recursive, index_text, enabled, "
                    "created_at, updated_at, last_scan_at, last_error) "
                    "VALUES (?, 'folder', ?, ?, ?, ?, 1, ?, ?, NULL, NULL)",
                    (
                        source_id,
                        root.name or str(root),
                        str(root),
                        int(payload.recursive),
                        int(payload.index_text),
                        now,
                        now,
                    ),
                )
            else:
                source_id = str(existing["id"])
                connection.execute(
                    "UPDATE knowledge_sources SET recursive = ?, index_text = ?, enabled = 1, "
                    "updated_at = ?, last_error = NULL WHERE id = ?",
                    (int(payload.recursive), int(payload.index_text), now, source_id),
                )
        self.scan(source_id)
        with read_connection(self.workspace) as connection:
            return self._source_output(self._source(connection, source_id))

    def toggle(self, source_id: str, enabled: bool) -> dict[str, Any]:
        now = utc_now()
        with write_transaction(self.workspace) as connection:
            self._source(connection, source_id)
            connection.execute(
                "UPDATE knowledge_sources SET enabled = ?, updated_at = ? WHERE id = ?",
                (int(enabled), now, source_id),
            )
            if not enabled:
                connection.execute(
                    "UPDATE linked_materials SET state = 'detached', updated_at = ? "
                    "WHERE source_id = ?",
                    (now, source_id),
                )
        if enabled:
            self.scan(source_id)
        with read_connection(self.workspace) as connection:
            return self._source_output(self._source(connection, source_id))

    def scan(self, source_id: str) -> dict[str, Any]:
        with self._scan_lock:
            self._scan_locked(source_id)
        with read_connection(self.workspace) as connection:
            return self._source_output(self._source(connection, source_id))

    def scan_all(self) -> None:
        with read_connection(self.workspace) as connection:
            ids = [
                str(row["id"])
                for row in connection.execute(
                    "SELECT id FROM knowledge_sources WHERE enabled = 1 ORDER BY created_at, id"
                )
            ]
        for source_id in ids:
            try:
                self.scan(source_id)
            except Exception:
                continue

    @staticmethod
    def _enumerate(root: Path, recursive: bool) -> list[Path]:
        files: list[Path] = []
        iterator = root.rglob("*") if recursive else root.iterdir()
        for path in iterator:
            try:
                if (
                    path.is_file()
                    and not path.is_symlink()
                    and path.suffix.lower() in SUPPORTED_EXTENSIONS
                    and path.resolve(strict=True) == path
                    and path.is_relative_to(root)
                ):
                    files.append(path)
            except OSError:
                continue
            if len(files) > SOURCE_FILE_LIMIT:
                raise RuntimeError("too_many")
        files.sort(key=lambda item: item.relative_to(root).as_posix().casefold())
        return files

    def _scan_locked(self, source_id: str) -> None:
        with read_connection(self.workspace) as connection:
            source = self._source(connection, source_id)
        root = Path(str(source["root_path"]))
        recursive = bool(source["recursive"])
        if not root.is_dir():
            self._mark_unavailable(source_id, "unavailable")
            return
        try:
            files = self._enumerate(root, recursive)
        except RuntimeError:
            self._mark_unavailable(source_id, "too_many")
            return
        except (OSError, ValueError):
            self._mark_unavailable(source_id, "unavailable")
            return

        seen: set[str] = set()
        for path in files:
            try:
                stat = path.stat()
                relative = path.relative_to(root).as_posix()
            except (OSError, ValueError):
                continue
            seen.add(relative)
            fingerprint = f"{stat.st_size}:{stat.st_mtime_ns}"
            try:
                self._sync_file(source_id, root, path, relative, fingerprint, bool(source["index_text"]))
            except (OSError, sqlite3.Error, TextExtractionError):
                continue
        now = utc_now()
        with write_transaction(self.workspace) as connection:
            rows = connection.execute(
                "SELECT entry_id, relative_path FROM linked_materials WHERE source_id = ?",
                (source_id,),
            ).fetchall()
            for row in rows:
                if str(row["relative_path"]) not in seen:
                    connection.execute(
                        "UPDATE linked_materials SET state = 'missing', updated_at = ? "
                        "WHERE entry_id = ? AND state <> 'detached'",
                        (now, row["entry_id"]),
                    )
            connection.execute(
                "UPDATE knowledge_sources SET last_scan_at = ?, last_error = NULL, updated_at = ? "
                "WHERE id = ?",
                (now, now, source_id),
            )

    def _mark_unavailable(self, source_id: str, label: str) -> None:
        now = utc_now()
        with write_transaction(self.workspace) as connection:
            connection.execute(
                "UPDATE knowledge_sources SET last_scan_at = ?, last_error = ?, updated_at = ? "
                "WHERE id = ?",
                (now, label, now, source_id),
            )
            connection.execute(
                "UPDATE linked_materials SET state = 'missing', updated_at = ? "
                "WHERE source_id = ? AND state <> 'detached'",
                (now, source_id),
            )

    def _extract(self, path: Path, suffix: str) -> str:
        try:
            if path.stat().st_size > INDEX_BYTES:
                return ""
            data = path.read_bytes()
            if suffix in TEXT_EXTENSIONS:
                text = data.decode("utf-8-sig")
                return text if "\x00" not in text else ""
            if suffix in DOCUMENT_EXTENSIONS:
                return extract_document(data, suffix, BODY_MAX_LENGTH)
        except (OSError, UnicodeDecodeError, TextExtractionError):
            return ""
        return ""

    def _sync_file(
        self,
        source_id: str,
        root: Path,
        path: Path,
        relative: str,
        fingerprint: str,
        index_text: bool,
    ) -> None:
        now = utc_now()
        stat = path.stat()
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if path.suffix.lower() in {".md", ".markdown"}:
            media_type = "text/markdown"
        elif path.suffix.lower() == ".txt":
            media_type = "text/plain"
        with read_connection(self.workspace) as connection:
            linked = connection.execute(
                "SELECT entry_id, fingerprint, state FROM linked_materials "
                "WHERE source_id = ? AND relative_path = ?",
                (source_id, relative),
            ).fetchone()
        suffix = path.suffix.lower()
        text = self._extract(path, suffix) if index_text else ""
        title = (path.stem.strip() or path.name)[:300]
        if linked is None:
            with write_transaction(self.workspace) as connection:
                entry = insert_entry(
                    connection,
                    EntryCreate(kind="note", title=title, body=text),
                )
                entry_id = str(entry["id"])
                connection.execute(
                    "INSERT INTO linked_materials "
                    "(entry_id, source_id, relative_path, absolute_path, name, media_type, "
                    "byte_size, fingerprint, state, indexed_at, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'available', ?, ?, ?)",
                    (
                        entry_id,
                        source_id,
                        relative,
                        str(path),
                        path.name,
                        media_type,
                        stat.st_size,
                        fingerprint,
                        now if text else None,
                        now,
                        now,
                    ),
                )
            return

        entry_id = str(linked["entry_id"])
        if str(linked["fingerprint"]) == fingerprint:
            if linked["state"] != "available":
                with write_transaction(self.workspace) as connection:
                    connection.execute(
                        "UPDATE linked_materials SET state = 'available', absolute_path = ?, "
                        "updated_at = ? WHERE entry_id = ?",
                        (str(path), now, entry_id),
                    )
            return

        with write_transaction(self.workspace) as connection:
            current = _regular_entry(connection, entry_id)
            if str(current["title"]) != title or str(current["body"]) != text:
                _replace_entry(
                    connection,
                    current,
                    EntryCreate(
                        kind="note",
                        title=title,
                        body=text,
                        event_date=current["event_date"],
                        category=current["category"],
                        tags=json.loads(current["tags"]),
                        private=bool(current["is_private"]),
                        privacy_level=entry_privacy(
                            connection, entry_id, bool(current["is_private"])
                        ),
                    ),
                )
            connection.execute(
                "UPDATE linked_materials SET absolute_path = ?, name = ?, media_type = ?, "
                "byte_size = ?, fingerprint = ?, state = 'available', indexed_at = ?, "
                "updated_at = ? WHERE entry_id = ?",
                (
                    str(path), path.name, media_type, stat.st_size, fingerprint,
                    now if text else None, now, entry_id,
                ),
            )

    def import_material(self, entry_id: str) -> dict[str, Any]:
        with read_connection(self.workspace) as connection:
            linked = connection.execute(
                "SELECT * FROM linked_materials WHERE entry_id = ?", (entry_id,)
            ).fetchone()
            if linked is None:
                raise HTTPException(status_code=404, detail="LINKED_MATERIAL_NOT_FOUND")
        source = Path(str(linked["absolute_path"]))
        try:
            if not source.is_absolute() or not source.is_file() or source.is_symlink():
                raise OSError
            if source.stat().st_size > MAX_ORIGINAL_BYTES:
                raise _OriginalTooLarge
        except _OriginalTooLarge:
            raise HTTPException(status_code=413, detail="MATERIAL_TOO_LARGE") from None
        except OSError:
            raise HTTPException(status_code=409, detail="MATERIAL_UNAVAILABLE") from None

        stage = self.workspace.staging_dir / f"{uuid.uuid4().hex}.part"
        try:
            key = _vault_key(self.workspace)
            if key is None:
                sha256, size = _copy_hashed(source, stage, MAX_ORIGINAL_BYTES)
            else:
                from vault_files import encrypt_original

                sha256, size = _hash_source(source, MAX_ORIGINAL_BYTES)
                encrypt_original(key, source, stage, sha256, size)
            with write_transaction(self.workspace) as connection:
                if connection.execute(
                    "SELECT 1 FROM entry_originals WHERE entry_id = ?", (entry_id,)
                ).fetchone():
                    raise HTTPException(status_code=409, detail="MATERIAL_ALREADY_MANAGED")
                _publish_staged_original(self.workspace, stage, sha256, key=key)
                now = utc_now()
                connection.execute(
                    "INSERT INTO entry_originals "
                    "(sha256, entry_id, name, media_type, byte_size, relative_path, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        sha256,
                        entry_id,
                        str(linked["name"]),
                        str(linked["media_type"]),
                        size,
                        _original_relative_path(sha256),
                        now,
                    ),
                )
                connection.execute("DELETE FROM linked_materials WHERE entry_id = ?", (entry_id,))
                sync_search_entry(connection, entry_id)
        except _OriginalConflict:
            raise HTTPException(status_code=409, detail="MATERIAL_ALREADY_MANAGED") from None
        finally:
            _remove_quietly(stage)
        with read_connection(self.workspace) as connection:
            return material_details(connection, entry_id) or {}

    @asynccontextmanager
    async def lifespan(self):
        self._shutdown.clear()

        def run() -> None:
            self.scan_all()
            while not self._shutdown.wait(SOURCE_INTERVAL):
                self.scan_all()

        worker = threading.Thread(target=run, name="knowledge-sources", daemon=True)
        worker.start()
        try:
            yield
        finally:
            self._shutdown.set()
            await __import__("asyncio").to_thread(worker.join, 1)

    def router(self) -> APIRouter:
        router = APIRouter(prefix="/knowledge")

        @router.get("/sources")
        def list_sources() -> list[dict[str, Any]]:
            return self.list()

        @router.post("/sources")
        def start_source(payload: SourceStart) -> dict[str, Any]:
            return self.start(payload)

        @router.post("/sources/{source_id}/scan")
        def scan_source(source_id: str) -> dict[str, Any]:
            return self.scan(source_id)

        @router.post("/sources/{source_id}/toggle")
        def toggle_source(source_id: str, payload: SourceToggle) -> dict[str, Any]:
            return self.toggle(source_id, payload.enabled)

        @router.post("/materials/{entry_id}/import")
        def import_material(entry_id: str) -> dict[str, Any]:
            return self.import_material(entry_id)

        @router.api_route("/materials/{entry_id}/content", methods=["GET", "HEAD"])
        def material_content(entry_id: str, request: Request):
            with read_connection(self.workspace) as connection:
                original = connection.execute(
                    "SELECT name, media_type, byte_size, sha256, relative_path "
                    "FROM entry_originals WHERE entry_id = ? LIMIT 1",
                    (entry_id,),
                ).fetchone()
                if original is not None:
                    source = self.workspace.originals_dir / str(original["sha256"])[:2] / str(
                        original["sha256"]
                    )
                    name = str(original["name"])
                    media_type = str(original["media_type"])
                    size = int(original["byte_size"])
                    encrypted = self.workspace.vault is not None
                else:
                    linked = connection.execute(
                        "SELECT absolute_path, name, media_type, byte_size, state "
                        "FROM linked_materials WHERE entry_id = ?",
                        (entry_id,),
                    ).fetchone()
                    if linked is None:
                        raise HTTPException(status_code=404, detail="MATERIAL_NOT_FOUND")
                    source = Path(str(linked["absolute_path"]))
                    name = str(linked["name"])
                    media_type = str(linked["media_type"])
                    size = int(linked["byte_size"])
                    encrypted = False
                    if linked["state"] not in ("available", "detached") or not source.is_file():
                        raise HTTPException(status_code=409, detail="MATERIAL_UNAVAILABLE")

            temporary: Path | None = None
            background = None
            try:
                if encrypted:
                    descriptor, name_on_disk = tempfile.mkstemp(
                        dir=self.workspace.staging_dir, suffix=".preview"
                    )
                    temporary = Path(name_on_disk)
                    with os.fdopen(descriptor, "wb") as output:
                        decrypt_original_to(
                            self.workspace.vault.key,
                            source,
                            output,
                            str(original["sha256"]),
                            size,
                        )
                    source = temporary
                    background = BackgroundTask(_remove_quietly, temporary)
                elif not source.is_file():
                    raise HTTPException(status_code=409, detail="MATERIAL_UNAVAILABLE")
                return FileResponse(
                    source,
                    media_type=media_type,
                    headers={
                        "Cache-Control": "no-store",
                        "Access-Control-Allow-Origin": "*",
                        "Content-Disposition": f"inline; filename*=UTF-8''{_quoted(name)}",
                    },
                    background=background,
                )
            except HTTPException:
                if temporary is not None:
                    _remove_quietly(temporary)
                raise
            except (OSError, ValueError):
                if temporary is not None:
                    _remove_quietly(temporary)
                raise HTTPException(status_code=409, detail="MATERIAL_UNAVAILABLE") from None

        return router


def _quoted(value: str) -> str:
    from urllib.parse import quote

    return quote(value.replace("\\", "_").replace("/", "_"), safe="")
