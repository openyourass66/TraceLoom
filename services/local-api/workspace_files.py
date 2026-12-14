"""Workspace text import and open-format ZIP export endpoints."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import mimetypes
import os
import re
import sqlite3
import uuid
import zipfile
from collections.abc import Iterable
from urllib.parse import urlsplit
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from search import sync_search_entry

from entries import (
    BODY_MAX_LENGTH,
    ENTRY_COLUMNS,
    TITLE_MAX_LENGTH,
    VISIBLE_ENTRY,
    Workspace,
    read_connection,
    row_to_entry,
    utc_now,
    write_transaction,
)
from memories import export_memory_details
from organization import organization_snapshot
from privacy import PrivacyLevel, entry_privacy, set_entry_privacy
from relationships import export_relationship_data
from vault_files import (
    decrypt_original,
    decrypt_original_to,
    encrypt_original,
    encrypt_original_stream,
    iter_original,
)
from web_import import (
    WEB_ORIGINAL_NAME,
    WebDocument,
    WebImportError,
    fetch_web_document,
)

TEXT_EXTENSIONS = frozenset({".md", ".markdown", ".txt"})
DOCUMENT_EXTENSIONS = frozenset({".pdf", ".docx", ".xlsx"})
MEDIA_EXTENSIONS = frozenset({
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".heic", ".tiff", ".tif",
    ".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus",
    ".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v",
})
SUPPORTED_EXTENSIONS = TEXT_EXTENSIONS | DOCUMENT_EXTENSIONS | MEDIA_EXTENSIONS
MAX_IMPORT_FILES = 100
MAX_FOLDER_FILES = 5000
MAX_IMPORT_BYTES = 10 * 1024 * 1024
MAX_ORIGINAL_BYTES = 512 * 1024 * 1024
MAX_PATH_LENGTH = 32767
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
FORMAT_VERSION = 1

IMPORTED = "imported"
DUPLICATE = "duplicate"
RESTORE_NEEDED = "restore_needed"
FAILED = "failed"


class ImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paths: list[str] = Field(min_length=1, max_length=MAX_IMPORT_FILES)

    @field_validator("paths")
    @classmethod
    def _validate_paths(cls, values: list[str]) -> list[str]:
        for value in values:
            if not isinstance(value, str) or len(value) > MAX_PATH_LENGTH:
                raise ValueError("path is too long")
        return values


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    include_private: bool = False

    @field_validator("path")
    @classmethod
    def _clean_path(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("path must not be empty")
        if len(value) > MAX_PATH_LENGTH:
            raise ValueError("path is too long")
        return value


class FolderImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=MAX_PATH_LENGTH)


class WebImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str


class _ExportFailure(Exception):
    """An export-only failure with a stable, non-sensitive detail label."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class _OriginalConflict(Exception):
    """Raised when a hash path already holds different bytes."""


class _OriginalTooLarge(Exception):
    """The source exceeds the byte limit while being copied."""


def _import_result(
    name: str,
    status: str,
    entry_id: str | None = None,
    version: int | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "id": entry_id,
        "version": version,
        "detail": detail,
    }


def _original_relative_path(sha256: str) -> str:
    return f"originals/{sha256[:2]}/{sha256}"


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_source(source: Path, maximum: int) -> tuple[str, int]:
    """Hash a plain source without creating a plaintext staging copy."""

    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            size += len(block)
            if size > maximum:
                raise _OriginalTooLarge
            digest.update(block)
    return digest.hexdigest(), size


def _vault_key(workspace: Workspace) -> bytes | None:
    """Return the vault key, or None for a normal plaintext workspace."""

    return workspace.vault.key if workspace.vault is not None else None


def _decrypt_hash(key: bytes, path: Path) -> str:
    digest = hashlib.sha256()
    for block in iter_original(key, path):
        digest.update(block)
    return digest.hexdigest()


def _lookup_original(
    workspace: Workspace, sha256: str
) -> tuple[str, int, str | None] | None:
    with read_connection(workspace) as connection:
        row = connection.execute(
            "SELECT e.id AS id, e.version AS version, e.deleted_at AS deleted_at "
            "FROM entry_originals AS o JOIN entries AS e ON e.id = o.entry_id "
            "WHERE o.sha256 = ?",
            (sha256,),
        ).fetchone()
    if row is None:
        return None
    return str(row["id"]), int(row["version"]), row["deleted_at"]


def _copy_hashed(source: Path, target: Path, maximum: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as input_file, target.open("xb") as output_file:
        for block in iter(lambda: input_file.read(1024 * 1024), b""):
            size += len(block)
            if size > maximum:
                raise _OriginalTooLarge
            digest.update(block)
            output_file.write(block)
        output_file.flush()
        os.fsync(output_file.fileno())
    return digest.hexdigest(), size


def _publish_staged_original(
    workspace: Workspace,
    staging_path: Path,
    sha256: str,
    *,
    key: bytes | None = None,
) -> None:
    """Publish an already hashed and flushed staging file under the write lock."""

    target = workspace.originals_dir / sha256[:2] / sha256
    if target.exists():
        if target.resolve(strict=True) != target or not target.is_file():
            raise _OriginalConflict
        try:
            existing_hash = (
                _hash_file(target) if key is None else _decrypt_hash(key, target)
            )
        except OSError:
            raise _OriginalConflict from None
        if existing_hash != sha256:
            raise _OriginalConflict
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.resolve(strict=True) != target.parent:
        raise _OriginalConflict
    os.replace(staging_path, target)


def file_signature(path: Path) -> tuple[int, ...]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _import_one(
    workspace: Workspace, raw_path: str, *,
    watched_signature: tuple[int, ...] | None = None,
) -> dict[str, Any]:
    try:
        path = Path(raw_path)
        name = path.name or "unknown"
        suffix = path.suffix.lower()
    except (TypeError, ValueError):
        return _import_result("unknown", FAILED, detail="invalid_path")

    try:
        if not raw_path.strip():
            return _import_result(name, FAILED, detail="invalid_path")
        if not path.is_absolute():
            return _import_result(name, FAILED, detail="invalid_path")
        if suffix not in SUPPORTED_EXTENSIONS:
            return _import_result(name, FAILED, detail="unsupported_extension")
        if not path.is_file():
            return _import_result(name, FAILED, detail="not_a_file")
    except (OSError, ValueError):
        return _import_result(name, FAILED, detail="read_failed")

    maximum = MAX_ORIGINAL_BYTES if suffix in MEDIA_EXTENSIONS else MAX_IMPORT_BYTES
    stage = workspace.staging_dir / f"{uuid.uuid4().hex}.part"
    try:
        key = _vault_key(workspace)
        if path.stat().st_size > maximum:
            raise _OriginalTooLarge
        if key is None:
            sha256, size = _copy_hashed(path, stage, maximum)
        else:
            sha256, size = _hash_source(path, maximum)
            encrypt_original(key, path, stage, sha256, size)
        text = ""
        if suffix in TEXT_EXTENSIONS:
            raw = (
                stage.read_bytes()
                if key is None
                else decrypt_original(key, stage, sha256, size)
            )
            text = raw.decode("utf-8-sig")
            if "\x00" in text:
                return _import_result(name, FAILED, detail="invalid_encoding")
        elif suffix in DOCUMENT_EXTENSIONS:
            from document_import import TextExtractionError, extract_document

            raw = (
                stage.read_bytes()
                if key is None
                else decrypt_original(key, stage, sha256, size)
            )
            try:
                text = extract_document(raw, suffix, BODY_MAX_LENGTH)
            except TextExtractionError as error:
                return _import_result(name, FAILED, detail=str(error))
        if len(text) > BODY_MAX_LENGTH:
            return _import_result(name, FAILED, detail="content_too_large")
        media_type = "text/markdown" if suffix in {".md", ".markdown"} else (
            mimetypes.guess_type(name)[0] or "application/octet-stream"
        )
        title = (path.stem.strip() or name.strip() or "未命名")[:TITLE_MAX_LENGTH]
        if watched_signature is not None and (
            path.resolve(strict=True) != path or file_signature(path) != watched_signature
        ):
            return _import_result(name, FAILED, detail="source_changed")
        return _commit_import(
            workspace, stage, sha256, size, media_type, name, title, text, key=key,
            privacy_level="private" if watched_signature is not None else "normal",
        )
    except _OriginalTooLarge:
        return _import_result(name, FAILED, detail="file_too_large")
    except UnicodeDecodeError:
        return _import_result(name, FAILED, detail="invalid_encoding")
    except OSError:
        return _import_result(name, FAILED, detail="read_failed")
    finally:
        _remove_quietly(stage)


def _commit_import(
    workspace: Workspace, stage: Path, sha256: str, size: int,
    media_type: str, name: str, title: str, text: str,
    *, key: bytes | None = None, privacy_level: PrivacyLevel = "normal",
) -> dict[str, Any]:

    # One lock covers dedupe lookup, immutable publish and the metadata commit.
    with workspace.lock:
        try:
            existing = _lookup_original(workspace, sha256)
        except sqlite3.Error:
            return _import_result(name, FAILED, detail="transaction_failed")

        try:
            _publish_staged_original(workspace, stage, sha256, key=key)
        except _OriginalConflict:
            return _import_result(name, FAILED, detail="original_conflict")
        except OSError:
            return _import_result(name, FAILED, detail="original_write_failed")

        if existing is not None:
            existing_id, existing_version, existing_deleted_at = existing
            if existing_deleted_at is not None:
                return _import_result(
                    name,
                    RESTORE_NEEDED,
                    entry_id=existing_id,
                    version=existing_version,
                )
            return _import_result(
                name,
                DUPLICATE,
                entry_id=existing_id,
                version=existing_version,
            )

        entry_id = str(uuid.uuid4())
        now = utc_now()
        try:
            with write_transaction(workspace) as connection:
                connection.execute(
                    "INSERT INTO entries "
                    "(id, kind, title, body, event_date, category, tags, "
                    "is_private, version, created_at, updated_at, deleted_at) "
                    "VALUES (?, 'note', ?, ?, NULL, NULL, '[]', ?, 1, ?, ?, NULL)",
                    (entry_id, title, text, int(privacy_level != "normal"), now, now),
                )
                connection.execute(
                    "INSERT INTO entry_originals "
                    "(sha256, entry_id, name, media_type, byte_size, "
                    "relative_path, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        sha256,
                        entry_id,
                        name,
                        media_type,
                        size,
                        _original_relative_path(sha256),
                        now,
                    ),
                )
                sync_search_entry(connection, entry_id)
                if privacy_level != "normal":
                    set_entry_privacy(connection, entry_id, privacy_level)
                # Imported materials are knowledge entries too: place them in the
                # system inbox so folder counts and the viewer agree with the list.
                from knowledge_organization import assign_entry_if_missing

                assign_entry_if_missing(connection, entry_id)
        except sqlite3.IntegrityError:
            try:
                existing = _lookup_original(workspace, sha256)
            except sqlite3.Error:
                existing = None
            if existing is not None:
                existing_id, existing_version, existing_deleted_at = existing
                status = (
                    RESTORE_NEEDED
                    if existing_deleted_at is not None
                    else DUPLICATE
                )
                return _import_result(
                    name,
                    status,
                    entry_id=existing_id,
                    version=existing_version,
                )
            return _import_result(name, FAILED, detail="transaction_failed")
        except sqlite3.Error:
            # The published original stays as a retryable orphan; the entry
            # transaction above is rolled back as a unit.
            return _import_result(name, FAILED, detail="transaction_failed")

    return _import_result(name, IMPORTED, entry_id=entry_id, version=1)


def _web_note_title(document: WebDocument) -> str:
    title = document.title.strip()
    if not title:
        title = urlsplit(document.final_url).hostname or "网页导入"
    return title[:TITLE_MAX_LENGTH]


def _web_note_text(document: WebDocument) -> str:
    header = f"来源网址：{document.source_url}"
    if document.final_url != document.source_url:
        header += f"\n最终网址：{document.final_url}"
    return f"{header}\n\n{document.text.strip()}"


def _import_web_document(
    workspace: Workspace, document: WebDocument
) -> dict[str, Any]:
    """Store fetched HTML as the original and its readable text as a private note."""

    text = _web_note_text(document)
    if len(text) > BODY_MAX_LENGTH:
        return _import_result(WEB_ORIGINAL_NAME, FAILED, detail="content_too_large")
    html = document.html
    sha256 = hashlib.sha256(html).hexdigest()
    size = len(html)
    stage = workspace.staging_dir / f"{uuid.uuid4().hex}.part"
    key = _vault_key(workspace)
    try:
        if key is None:
            with stage.open("xb") as output:
                output.write(html)
                output.flush()
                os.fsync(output.fileno())
        else:
            # The HTML never touches disk in plaintext inside a vault library.
            encrypt_original_stream(
                key, io.BytesIO(html), stage, sha256, size
            )
        return _commit_import(
            workspace,
            stage,
            sha256,
            size,
            "text/html",
            WEB_ORIGINAL_NAME,
            _web_note_title(document),
            text,
            key=key,
            privacy_level="private",
        )
    except OSError:
        return _import_result(
            WEB_ORIGINAL_NAME, FAILED, detail="original_write_failed"
        )
    finally:
        _remove_quietly(stage)


def _validate_output_path(raw_path: str) -> Path:
    try:
        output_path = Path(raw_path)
        is_absolute = output_path.is_absolute()
        suffix_ok = output_path.suffix.lower() == ".zip"
    except (OSError, ValueError):
        raise HTTPException(
            status_code=400, detail="EXPORT_PATH_INVALID"
        ) from None
    if not is_absolute or not suffix_ok:
        raise HTTPException(status_code=400, detail="EXPORT_PATH_INVALID")
    try:
        if output_path.exists() and output_path.is_dir():
            raise HTTPException(status_code=400, detail="EXPORT_PATH_INVALID")
        if not output_path.parent.is_dir():
            raise HTTPException(status_code=400, detail="EXPORT_PATH_INVALID")
    except (OSError, ValueError):
        raise HTTPException(
            status_code=400, detail="EXPORT_PATH_INVALID"
        ) from None
    return output_path


def _canonical_entry_id(entry_id: str) -> str:
    try:
        return str(uuid.UUID(str(entry_id)))
    except (AttributeError, TypeError, ValueError):
        raise _ExportFailure("EXPORT_FAILED") from None


def _write_export_archive(
    workspace: Workspace,
    connection: sqlite3.Connection,
    rows: Iterable[sqlite3.Row],
    temp_path: Path,
    relationship_data: dict[str, list[dict[str, Any]]],
) -> tuple[int, int]:
    manifest_entries: list[dict[str, Any]] = []
    manifest_originals: list[dict[str, Any]] = []
    written_originals: dict[str, int] = {}
    organization = organization_snapshot(connection)
    key = _vault_key(workspace)

    with zipfile.ZipFile(
        temp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
    ) as archive:
        for row in rows:
            entry = row_to_entry(row)
            canonical_id = _canonical_entry_id(entry["id"])
            body_path = f"entries/{canonical_id}.md"
            entry_originals: list[dict[str, Any]] = []
            attachments: list[dict[str, Any]] = []

            originals = connection.execute(
                "SELECT sha256, name, media_type, byte_size, NULL AS attachment_id FROM entry_originals "
                "WHERE entry_id = ? UNION ALL "
                "SELECT sha256, name, media_type, byte_size, id FROM entry_attachments "
                "WHERE entry_id = ? ORDER BY sha256, attachment_id",
                (entry["id"], entry["id"]),
            ).fetchall()
            for original in originals:
                sha256 = str(original["sha256"])
                if SHA256_PATTERN.fullmatch(sha256) is None:
                    raise _ExportFailure("EXPORT_FAILED")
                archive_path = f"originals/{sha256[:2]}/{sha256}"
                source_path = workspace.originals_dir / sha256[:2] / sha256
                byte_size = int(original["byte_size"])
                if sha256 not in written_originals:
                    _write_original(
                        archive, source_path, archive_path, sha256, byte_size,
                        key=key,
                    )
                    written_originals[sha256] = byte_size
                elif written_originals[sha256] != byte_size:
                    raise _ExportFailure("ORIGINAL_UNAVAILABLE")
                metadata = {
                    "sha256": sha256,
                    "name": original["name"],
                    "media_type": original["media_type"],
                    "byte_size": int(original["byte_size"]),
                    "path": archive_path,
                    "entry_id": canonical_id,
                }
                attachment_id = original["attachment_id"]
                if attachment_id:
                    metadata = {**metadata, "attachment_id": _canonical_entry_id(attachment_id)}
                    attachments.append(metadata)
                else:
                    entry_originals.append(metadata)
                manifest_originals.append(metadata)

            archive.writestr(body_path, entry["body"].encode("utf-8"))
            memory = (
                {"memory": export_memory_details(connection, entry["id"])}
                if entry["kind"] == "memory" else {}
            )
            linked = connection.execute(
                "SELECT m.relative_path, m.absolute_path, m.state, m.fingerprint, "
                "s.name AS source_name, s.root_path "
                "FROM linked_materials m JOIN knowledge_sources s ON s.id = m.source_id "
                "WHERE m.entry_id = ?",
                (entry["id"],),
            ).fetchone()
            linked_material = (
                {
                    "storage": "linked",
                    "source_name": linked["source_name"],
                    "root_path": linked["root_path"],
                    "relative_path": linked["relative_path"],
                    "absolute_path": linked["absolute_path"],
                    "state": linked["state"],
                    "fingerprint": linked["fingerprint"],
                }
                if linked is not None else {}
            )
            manifest_entries.append(
                {
                    "id": canonical_id,
                    "kind": entry["kind"],
                    "title": entry["title"],
                    "body_path": body_path,
                    "event_date": entry["event_date"],
                    "category": entry["category"],
                    "tags": entry["tags"],
                    "private": entry["private"],
                    "privacy_level": entry_privacy(connection, entry["id"], entry["private"]),
                    "version": entry["version"],
                    "created_at": entry["created_at"],
                    "updated_at": entry["updated_at"],
                    "deleted_at": entry["deleted_at"],
                    "originals": entry_originals,
                    **organization["entries"].get(entry["id"], {}),
                    **({"attachments": attachments} if attachments else {}),
                    **memory,
                    **({"linked_material": linked_material} if linked_material else {}),
                }
            )

        manifest = {
            "format_version": FORMAT_VERSION,
            "exported_at": utc_now(),
            "entries": manifest_entries,
            "originals": manifest_originals,
            "categories": organization["categories"],
            **relationship_data,
        }
        archive.writestr(
            "manifest.json",
            json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"),
        )

    return len(manifest_entries), len(written_originals)


def _write_original(
    archive: zipfile.ZipFile,
    source_path: Path,
    archive_path: str,
    sha256: str,
    byte_size: int,
    *,
    key: bytes | None = None,
) -> None:
    digest = hashlib.sha256()
    copied = 0
    try:
        with archive.open(archive_path, "w") as output:
            if key is not None:
                decrypt_original_to(key, source_path, output, sha256, byte_size)
                return
            with source_path.open("rb") as source:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    copied += len(chunk)
                    if copied > byte_size:
                        raise _ExportFailure("ORIGINAL_UNAVAILABLE")
                    digest.update(chunk)
                    output.write(chunk)
    except OSError:
        raise _ExportFailure("ORIGINAL_UNAVAILABLE") from None
    if copied != byte_size or digest.hexdigest() != sha256:
        raise _ExportFailure("ORIGINAL_UNAVAILABLE")


def _flush_verify_and_publish(temp_path: Path, output_path: Path) -> None:
    # Windows requires a writable handle for FlushFileBuffers via os.fsync.
    with open(temp_path, "r+b") as handle:
        os.fsync(handle.fileno())
    with zipfile.ZipFile(temp_path, "r") as archive:
        if archive.testzip() is not None:
            raise _ExportFailure("EXPORT_FAILED")
    os.replace(temp_path, output_path)


def _remove_quietly(path: Path) -> None:
    with contextlib.suppress(OSError):
        path.unlink()


def create_workspace_files_router(workspace: Workspace) -> APIRouter:
    router = APIRouter()

    @router.post("/imports")
    def import_files(payload: ImportRequest) -> list[dict[str, Any]]:
        return [_import_one(workspace, raw_path) for raw_path in payload.paths]

    @router.post("/imports/web")
    def import_web(payload: WebImportRequest) -> dict[str, Any]:
        try:
            document = fetch_web_document(payload.url)
        except WebImportError as error:
            return _import_result(
                WEB_ORIGINAL_NAME, FAILED, detail=error.label
            )
        return _import_web_document(workspace, document)

    @router.post("/imports/folder")
    def list_import_folder(payload: FolderImportRequest) -> list[str]:
        return list_folder_files(workspace, Path(payload.path))

    @router.post("/exports")
    def export_workspace(payload: ExportRequest) -> dict[str, Any]:
        output_path = _validate_output_path(payload.path)
        temp_path = output_path.parent / f".zhiji-export-{uuid.uuid4().hex}.tmp"
        entry_count = 0
        original_count = 0
        visible = f"deleted_at IS NULL AND {VISIBLE_ENTRY}"
        try:
            with workspace.lock:
                with read_connection(workspace) as connection:
                    relationship_data = export_relationship_data(connection)
                    if not payload.include_private:
                        private_row = connection.execute(
                            f"SELECT COUNT(*) FROM entries WHERE {visible} AND is_private = 1"
                        ).fetchone()
                        if private_row[0] or any(
                            item["private"]
                            for key in ("entities", "relations")
                            for item in relationship_data[key]
                        ):
                            raise HTTPException(
                                status_code=409,
                                detail="PRIVATE_CONFIRMATION_REQUIRED",
                            )
                    rows = connection.execute(
                        f"SELECT {ENTRY_COLUMNS} FROM entries "
                        f"WHERE {visible} "
                        "ORDER BY created_at ASC, id ASC"
                    )
                    entry_count, original_count = _write_export_archive(
                        workspace, connection, rows, temp_path, relationship_data
                    )
                _flush_verify_and_publish(temp_path, output_path)
        except HTTPException:
            raise
        except _ExportFailure as error:
            raise HTTPException(status_code=500, detail=error.detail) from None
        except (OSError, sqlite3.Error, ValueError, zipfile.BadZipFile):
            raise HTTPException(status_code=500, detail="EXPORT_FAILED") from None
        finally:
            _remove_quietly(temp_path)
        return {
            "path": str(output_path),
            "entries": entry_count,
            "originals": original_count,
            "entities": len(relationship_data["entities"]),
            "relations": len(relationship_data["relations"]),
        }

    return router


def _skip_import_path(path: Path, workspace: Workspace) -> bool:
    return path == workspace.data_dir or path.is_symlink() or path.is_junction()


def _raise_walk_error(error: OSError) -> None:
    raise error


def list_folder_files(workspace: Workspace, directory: Path) -> list[str]:
    try:
        if not directory.is_absolute() or not directory.is_dir():
            raise HTTPException(status_code=400, detail="IMPORT_FOLDER_INVALID")
        directory = directory.resolve(strict=True)
        if directory.is_relative_to(workspace.data_dir):
            raise HTTPException(status_code=400, detail="IMPORT_FOLDER_INVALID")
        paths: list[str] = []
        for root, children, files in directory.walk(on_error=_raise_walk_error):
            children[:] = sorted(name for name in children if not _skip_import_path(root / name, workspace))
            for name in sorted(files):
                file = root / name
                if file.suffix.lower() in SUPPORTED_EXTENSIONS and not _skip_import_path(file, workspace):
                    paths.append(str(file))
                    if len(paths) > MAX_FOLDER_FILES:
                        raise HTTPException(status_code=422, detail="IMPORT_FOLDER_TOO_LARGE")
        return paths
    except OSError:
        raise HTTPException(status_code=400, detail="IMPORT_FOLDER_UNAVAILABLE") from None
