"""Complete workspace backup and restore endpoints for 知迹.

A backup is a versioned ZIP containing one manifest, one SQLite snapshot and
the immutable original bytes.  A restore unpacks and verifies the package into
a new sibling directory before publishing it with a non-overwriting rename.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
import zlib
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from cryptography.exceptions import InvalidTag

from backup_crypto import decrypt_archive, publish_encrypted
from vault import Vault
from vault_files import encrypt_original

from entries import (
    DATA_VERSION,
    DATABASE_FILENAME,
    Workspace,
    WorkspaceError,
    open_workspace,
    read_connection,
    utc_now,
    write_transaction,
)
from markdown_projection import drain_markdown
from search import rebuild_search_index
from workspace_files import (
    MAX_IMPORT_BYTES,
    MAX_ORIGINAL_BYTES,
    MAX_PATH_LENGTH,
    SHA256_PATTERN,
    _ExportFailure,
    _flush_verify_and_publish,
    _hash_file,
    _original_relative_path,
    _write_original,
    _vault_key,
)

BACKUP_FORMAT = "zhiji-backup"
BACKUP_FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"
RESTORE_DIRECTORY_PREFIX = "知迹恢复-"
ENCRYPTED_DIRECTORY_PREFIX = "zhiji-encrypted-"

ORIGINAL_ARCHIVE_PATTERN = re.compile(r"originals/([0-9a-f]{2})/([0-9a-f]{64})")
MAX_MANIFEST_BYTES = 64 * 1024 * 1024
MAX_RESTORE_FILES = 200_000
SUPPORTED_COMPRESSIONS = frozenset(
    {zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED}
)

BUSINESS_TABLES = frozenset(
    {
        "entries",
        "entry_originals",
        "memory_state",
        "memory_types",
        "memory_reviews",
        "relation_dismissals",
        "report_decisions",
        "memory_revisions",
        "memory_source_history",
        "entities",
        "relations",
        "entry_revisions",
        "entry_attachments",
        "categories",
        "entry_categories",
        "entry_organization",
        "cloud_audit",
        "cloud_audit_sources",
        "entry_private_mode",
        "revision_private_mode",
        "automatic_consent",
        "automatic_results",
        "markdown_pending",
        "chat_turns",
        "chat_note_sources",
        "chat_note_source_snapshots",
        "knowledge_sources",
        "linked_materials",
        "knowledge_folders",
        "knowledge_folder_entries",
        "knowledge_copy_sources",
    }
)

# Generated tables/indexes/triggers are rebuilt from their known definitions
# instead of being trusted from the package.
DERIVED_TABLE_NAMES = (
    "entry_search_fts",
    "entry_search_fts_config",
    "entry_search_fts_data",
    "entry_search_fts_docsize",
    "entry_search_fts_idx",
    "entry_search",
)

MANIFEST_KEYS = frozenset(
    {"format", "format_version", "data_version", "created_at", "files"}
)
FILE_KEYS = frozenset({"path", "size", "sha256"})


class CreateBackupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    include_private: bool = False
    password: SecretStr | None = None

    @field_validator("path")
    @classmethod
    def _clean_path(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("path must not be empty")
        if len(value) > MAX_PATH_LENGTH:
            raise ValueError("path is too long")
        return value


class RestoreBackupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)
    parent: str = Field(min_length=1)
    password: SecretStr | None = None

    @field_validator("path", "parent")
    @classmethod
    def _clean_path(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("path must not be empty")
        if len(value) > MAX_PATH_LENGTH:
            raise ValueError("path is too long")
        return value


class EncryptLibraryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    parent: str = Field(min_length=1)

    @field_validator("parent")
    @classmethod
    def _clean_path(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("parent must not be empty")
        if len(value) > MAX_PATH_LENGTH:
            raise ValueError("parent is too long")
        return value


class _DuplicateJsonKey(ValueError):
    """Raised when a JSON object contains the same key twice."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJsonKey(key)
        result[key] = value
    return result


def _invalid_backup_path() -> NoReturn:
    raise HTTPException(status_code=400, detail="BACKUP_PATH_INVALID")


def _private_confirmation_required() -> NoReturn:
    raise HTTPException(status_code=409, detail="PRIVATE_CONFIRMATION_REQUIRED")


def _backup_original_unavailable() -> NoReturn:
    raise HTTPException(status_code=409, detail="BACKUP_ORIGINAL_UNAVAILABLE")


def _backup_failed() -> NoReturn:
    raise HTTPException(status_code=500, detail="BACKUP_FAILED")


def _library_already_encrypted() -> NoReturn:
    raise HTTPException(status_code=409, detail="LIBRARY_ALREADY_ENCRYPTED")


def _restore_invalid() -> NoReturn:
    raise HTTPException(status_code=400, detail="RESTORE_INVALID")


def _restore_unsupported_version() -> NoReturn:
    raise HTTPException(status_code=409, detail="RESTORE_UNSUPPORTED_VERSION")


def _restore_failed() -> NoReturn:
    raise HTTPException(status_code=500, detail="RESTORE_FAILED")


def _resolved_data_dir(workspace: Workspace) -> Path:
    try:
        return workspace.data_dir.resolve(strict=True)
    except OSError:
        return workspace.data_dir


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _is_junction(path: Path) -> bool:
    check = getattr(path, "is_junction", None)
    if check is None:
        return False
    try:
        return bool(check())
    except OSError:
        return False


def _password(value: SecretStr | None, minimum: int) -> str | None:
    if value is None:
        return None
    text = value.get_secret_value()
    if not minimum <= len(text) <= 256:
        raise HTTPException(400, "BACKUP_PASSWORD_INVALID")
    return text


def _validate_create_path(workspace: Workspace, raw_path: str, *, encrypted: bool = False) -> Path:
    if not raw_path.strip() or len(raw_path) > MAX_PATH_LENGTH:
        _invalid_backup_path()
    try:
        candidate = Path(raw_path)
        if not candidate.is_absolute() or candidate.suffix.lower() != (".zjb" if encrypted else ".zip"):
            _invalid_backup_path()
        parent = candidate.parent.resolve(strict=True)
        if not parent.is_dir():
            _invalid_backup_path()
    except HTTPException:
        raise
    except (OSError, ValueError):
        _invalid_backup_path()

    if _is_within(parent, _resolved_data_dir(workspace)):
        _invalid_backup_path()

    target = parent / candidate.name
    try:
        if (
            target.is_symlink()
            or _is_junction(target)
            or (target.exists() and target.is_dir())
        ):
            _invalid_backup_path()
    except OSError:
        _invalid_backup_path()
    return target


def _resolve_outside_parent(workspace: Workspace, raw_parent: str) -> Path:
    """Resolve an existing parent directory outside the active library."""

    if not raw_parent.strip() or len(raw_parent) > MAX_PATH_LENGTH:
        _restore_invalid()
    try:
        parent_candidate = Path(raw_parent)
        if not parent_candidate.is_absolute():
            _restore_invalid()
        parent = parent_candidate.resolve(strict=True)
        if not parent.is_dir():
            _restore_invalid()
    except HTTPException:
        raise
    except (OSError, ValueError):
        _restore_invalid()

    if _is_within(parent, _resolved_data_dir(workspace)):
        _restore_invalid()
    return parent


def _validate_restore_paths(
    workspace: Workspace, raw_path: str, raw_parent: str, *, encrypted: bool = False
) -> tuple[Path, Path]:
    if not raw_path.strip() or len(raw_path) > MAX_PATH_LENGTH:
        _restore_invalid()
    try:
        candidate = Path(raw_path)
        if not candidate.is_absolute() or candidate.suffix.lower() != (".zjb" if encrypted else ".zip"):
            _restore_invalid()
        archive_path = candidate.resolve(strict=True)
        if not archive_path.is_file():
            _restore_invalid()
    except HTTPException:
        raise
    except (OSError, ValueError):
        _restore_invalid()

    parent = _resolve_outside_parent(workspace, raw_parent)
    return archive_path, parent


def _has_private_content(workspace: Workspace) -> bool:
    with read_connection(workspace) as connection:
        row = connection.execute(
            "SELECT "
            "(SELECT COUNT(*) FROM entries WHERE is_private = 1) + "
            "(SELECT COUNT(*) FROM entry_revisions WHERE is_private = 1) + "
            "(SELECT COUNT(*) FROM cloud_audit WHERE is_private = 1) + "
            "(SELECT COUNT(*) FROM automatic_results WHERE is_private = 1) + "
            "(SELECT COUNT(*) FROM entities WHERE is_private = 1) + "
            "(SELECT COUNT(*) FROM memory_reviews WHERE is_private = 1) + "
            "(SELECT COUNT(*) FROM relations WHERE is_private = 1) + "
            "(SELECT COUNT(*) FROM chat_turns)"
        ).fetchone()
    return bool(row and int(row[0]) > 0)


def _snapshot_database(
    workspace: Workspace, snapshot_path: Path | str, *, serialize: bool = False
) -> tuple[int, list[tuple[str, int, str]], bytes | None]:
    """Take a consistent snapshot and read its originals inventory.

    An in-memory snapshot (``":memory:"``) may also be serialized so it can be
    handed to ``Vault.create`` without writing a plaintext database file.
    """

    source = workspace.connect()
    target: sqlite3.Connection | None = None
    try:
        target = sqlite3.connect(snapshot_path, isolation_level=None)
        target.row_factory = sqlite3.Row
        if serialize:
            target.execute("PRAGMA temp_store = MEMORY")
        source.backup(target)
        version_row = target.execute("PRAGMA user_version").fetchone()
        if version_row is None or int(version_row[0]) != DATA_VERSION:
            raise sqlite3.DatabaseError("unexpected data version")
        target.execute("DELETE FROM automatic_consent")
        target.execute("DELETE FROM markdown_pending")
        check = target.execute("PRAGMA integrity_check").fetchone()
        if check is None or check[0] != "ok":
            raise sqlite3.DatabaseError("integrity check failed")
        if target.execute("PRAGMA foreign_key_check").fetchone() is not None:
            raise sqlite3.DatabaseError("foreign key check failed")
        entries = int(
            target.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        )
        rows = _original_inventory(target, DATA_VERSION)
        originals = [
            (str(row["sha256"]), int(row["byte_size"]), str(row["relative_path"]))
            for row in rows
        ]
        image = target.serialize() if serialize else None
        return entries, originals, image
    finally:
        if target is not None:
            target.close()
        source.close()


def _original_inventory(connection: sqlite3.Connection, version: int) -> list[sqlite3.Row]:
    statement = "SELECT sha256, byte_size, relative_path FROM entry_originals"
    if version >= 6:
        statement += " UNION SELECT sha256, byte_size, relative_path FROM entry_attachments"
    return connection.execute(statement + " ORDER BY sha256").fetchall()


def _verify_original_source(
    workspace: Workspace,
    source_path: Path,
    relative_path: str,
    sha256: str,
    byte_size: int,
    *,
    encrypted: bool = False,
) -> None:
    if (
        SHA256_PATTERN.fullmatch(sha256) is None
        or relative_path != _original_relative_path(sha256)
        or not 0 <= byte_size <= MAX_ORIGINAL_BYTES
    ):
        _backup_original_unavailable()
    try:
        expected = workspace.originals_dir / sha256[:2] / sha256
        actual = source_path.resolve(strict=True)
    except OSError:
        _backup_original_unavailable()
    if actual != expected or not actual.is_file():
        _backup_original_unavailable()
    if encrypted:
        # Ciphertext is larger than the plaintext size recorded in the DB.
        # The decrypting writer verifies the tag, length and hash.
        return
    try:
        if actual.stat().st_size != byte_size:
            _backup_original_unavailable()
    except OSError:
        _backup_original_unavailable()


def _create_backup_archive(
    workspace: Workspace,
    snapshot_path: Path,
    originals: list[tuple[str, int, str]],
    temp_path: Path,
) -> int:
    if len(originals) + 1 > MAX_RESTORE_FILES:
        _backup_failed()
    key = _vault_key(workspace)
    try:
        database_size = snapshot_path.stat().st_size
        database_sha = _hash_file(snapshot_path)
    except OSError:
        _backup_failed()

    files: list[dict[str, Any]] = [
        {
            "path": DATABASE_FILENAME,
            "size": database_size,
            "sha256": database_sha,
        }
    ]

    try:
        with zipfile.ZipFile(
            temp_path,
            "w",
            compression=zipfile.ZIP_DEFLATED,
            compresslevel=6,
            allowZip64=True,
        ) as archive:
            archive.write(snapshot_path, DATABASE_FILENAME)
            for sha256, byte_size, relative_path in originals:
                archive_path = _original_relative_path(sha256)
                if relative_path != archive_path or archive_path in archive.NameToInfo:
                    _backup_original_unavailable()
                source_path = workspace.originals_dir / sha256[:2] / sha256
                _verify_original_source(
                    workspace,
                    source_path,
                    relative_path,
                    sha256,
                    byte_size,
                    encrypted=key is not None,
                )
                try:
                    _write_original(archive, source_path, archive_path, sha256, byte_size, key=key)
                except (OSError, _ExportFailure):
                    _backup_original_unavailable()
                files.append(
                    {
                        "path": archive_path,
                        "size": byte_size,
                        "sha256": sha256,
                    }
                )

            manifest = {
                "format": BACKUP_FORMAT,
                "format_version": BACKUP_FORMAT_VERSION,
                "data_version": DATA_VERSION,
                "created_at": utc_now(),
                "files": files,
            }
            manifest_bytes = json.dumps(manifest, separators=(",", ":")).encode("utf-8")
            if len(manifest_bytes) > MAX_MANIFEST_BYTES:
                _backup_failed()
            archive.writestr(MANIFEST_NAME, manifest_bytes)
    except HTTPException:
        raise
    except _ExportFailure:
        _backup_failed()
    except (OSError, sqlite3.Error, ValueError, zipfile.BadZipFile):
        _backup_failed()
    return len(originals)


def _is_supported_zip_entry(info: zipfile.ZipInfo) -> bool:
    if info.orig_filename != info.filename or info.is_dir():
        return False
    if info.external_attr & 0x10:  # MS-DOS directory attribute
        return False
    if info.flag_bits & 0x1:
        return False
    if info.compress_type not in SUPPORTED_COMPRESSIONS:
        return False
    mode = info.external_attr >> 16
    file_type = stat.S_IFMT(mode)
    if file_type not in (0, stat.S_IFREG):
        return False
    return True


def _read_archive_entry(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int
) -> bytes:
    if info.file_size < 0 or info.file_size > limit:
        _restore_invalid()
    try:
        with archive.open(info, "r") as stream:
            data = stream.read(limit + 1)
    except HTTPException:
        raise
    except (
        RuntimeError,
        NotImplementedError,
        OSError,
        ValueError,
        zipfile.BadZipFile,
    ):
        _restore_invalid()
    if len(data) > limit:
        _restore_invalid()
    return data


def _parse_manifest(raw_data: bytes) -> tuple[int, dict[str, tuple[int, str]]]:
    try:
        text = raw_data.decode("utf-8")
        manifest = json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, ValueError, _DuplicateJsonKey, RecursionError):
        _restore_invalid()

    if not isinstance(manifest, dict) or set(manifest) != MANIFEST_KEYS:
        _restore_invalid()

    if manifest["format"] != BACKUP_FORMAT:
        _restore_invalid()

    format_version = manifest["format_version"]
    if isinstance(format_version, bool) or not isinstance(format_version, int):
        _restore_invalid()
    if format_version > BACKUP_FORMAT_VERSION:
        _restore_unsupported_version()
    if format_version != BACKUP_FORMAT_VERSION:
        _restore_invalid()

    data_version = manifest["data_version"]
    if isinstance(data_version, bool) or not isinstance(data_version, int):
        _restore_invalid()
    if not 4 <= data_version <= DATA_VERSION:
        _restore_unsupported_version()

    created_at = manifest["created_at"]
    if not isinstance(created_at, str) or not 0 < len(created_at) <= 64:
        _restore_invalid()

    files = manifest["files"]
    if not isinstance(files, list) or not 1 <= len(files) <= MAX_RESTORE_FILES:
        _restore_invalid()

    specs: dict[str, tuple[int, str]] = {}
    database_seen = False
    for item in files:
        if not isinstance(item, dict) or set(item) != FILE_KEYS:
            _restore_invalid()
        path = item["path"]
        size = item["size"]
        sha256 = item["sha256"]
        if not isinstance(path, str) or len(path) > MAX_PATH_LENGTH:
            _restore_invalid()
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            _restore_invalid()
        if not isinstance(sha256, str) or SHA256_PATTERN.fullmatch(sha256) is None:
            _restore_invalid()
        if path in specs:
            _restore_invalid()

        if path == DATABASE_FILENAME:
            if database_seen or size == 0:
                _restore_invalid()
            database_seen = True
        else:
            match = ORIGINAL_ARCHIVE_PATTERN.fullmatch(path)
            if match is None:
                _restore_invalid()
            prefix, path_sha = match.groups()
            if path_sha != sha256 or prefix != path_sha[:2]:
                _restore_invalid()
            if size > (MAX_ORIGINAL_BYTES if data_version >= 6 else MAX_IMPORT_BYTES):
                _restore_invalid()
        specs[path] = (size, sha256)

    if not database_seen:
        _restore_invalid()
    return data_version, specs


def _inspect_archive(
    archive: zipfile.ZipFile,
) -> tuple[int, dict[str, tuple[int, str]], dict[str, zipfile.ZipInfo]]:
    infos = archive.infolist()
    if not infos or len(infos) > MAX_RESTORE_FILES + 1:
        _restore_invalid()

    by_name: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        name = info.filename
        if not name or name in by_name or not _is_supported_zip_entry(info):
            _restore_invalid()
        if (
            name != MANIFEST_NAME
            and name != DATABASE_FILENAME
            and ORIGINAL_ARCHIVE_PATTERN.fullmatch(name) is None
        ):
            _restore_invalid()
        by_name[name] = info

    manifest_info = by_name.get(MANIFEST_NAME)
    if manifest_info is None:
        _restore_invalid()

    data_version, specs = _parse_manifest(
        _read_archive_entry(archive, manifest_info, MAX_MANIFEST_BYTES)
    )

    expected_names = set(specs) | {MANIFEST_NAME}
    if set(by_name) != expected_names:
        _restore_invalid()
    for path, (size, _sha256) in specs.items():
        if by_name[path].file_size != size:
            _restore_invalid()
    return data_version, specs, by_name


def _check_restore_capacity(parent: Path, specs: dict[str, tuple[int, str]]) -> None:
    total = sum(size for size, _sha256 in specs.values())
    try:
        free = shutil.disk_usage(parent).free
    except OSError:
        _restore_failed()
    if total > free:
        _restore_failed()


def _extract_entry(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    destination: Path,
    size: int,
    sha256: str,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    copied = 0
    try:
        with archive.open(info, "r") as source, open(destination, "xb") as target:
            while True:
                chunk = source.read(1024 * 1024)
                if not chunk:
                    break
                copied += len(chunk)
                if copied > size:
                    _restore_invalid()
                digest.update(chunk)
                target.write(chunk)
            target.flush()
            os.fsync(target.fileno())
    except HTTPException:
        raise
    except (
        RuntimeError,
        NotImplementedError,
        ValueError,
        zipfile.BadZipFile,
        zlib.error,
    ):
        _restore_invalid()
    except OSError:
        _restore_failed()
    if copied != size or digest.hexdigest() != sha256:
        _restore_invalid()


def _extract_archive(
    archive: zipfile.ZipFile,
    specs: dict[str, tuple[int, str]],
    infos: dict[str, zipfile.ZipInfo],
    staging: Path,
) -> Path:
    database_path = staging / DATABASE_FILENAME
    database_size, database_sha = specs[DATABASE_FILENAME]
    _extract_entry(
        archive,
        infos[DATABASE_FILENAME],
        database_path,
        database_size,
        database_sha,
    )

    for path, (size, sha256) in specs.items():
        if path == DATABASE_FILENAME:
            continue
        match = ORIGINAL_ARCHIVE_PATTERN.fullmatch(path)
        if match is None or match.group(2) != sha256:
            _restore_invalid()
        destination = staging / "originals" / sha256[:2] / sha256
        _extract_entry(archive, infos[path], destination, size, sha256)

    (staging / "staging").mkdir(parents=True, exist_ok=True)
    (staging / "backups").mkdir(parents=True, exist_ok=True)
    (staging / "originals").mkdir(parents=True, exist_ok=True)
    return database_path


def _reference_schema(data_version: int) -> set[tuple[str, str, str, str | None]]:
    """Read the canonical schema from a freshly created reference library."""

    try:
        with tempfile.TemporaryDirectory(prefix=".zhiji-schema-") as temporary:
            reference = open_workspace(Path(temporary))
            if data_version < 20:
                with write_transaction(reference) as connection:
                    connection.execute("DROP TABLE automatic_consent")
                    connection.execute("""
                        CREATE TABLE automatic_consent (
                            id INTEGER PRIMARY KEY CHECK (id = 1),
                            profile_id TEXT NOT NULL,
                            fingerprint TEXT NOT NULL,
                            since TEXT NOT NULL,
                            categories TEXT NOT NULL
                        )
                    """)
            if data_version < 12:
                # Compare old backups against the original v4 tables and triggers.
                from relationships import create_relationship_schema

                with write_transaction(reference) as connection:
                    connection.execute("DROP TABLE relations")
                    connection.execute("DROP TABLE entities")
                    create_relationship_schema(connection)
            with read_connection(reference) as connection:
                rows = connection.execute(
                    "SELECT type, name, tbl_name, sql FROM sqlite_master"
                ).fetchall()
    except (OSError, WorkspaceError, sqlite3.Error):
        _restore_failed()
    return {tuple(row) for row in rows}


def _validate_restored_database(
    database_path: Path,
    specs: dict[str, tuple[int, str]],
    data_version: int,
) -> tuple[int, int]:
    reference_schema = _reference_schema(data_version)
    if data_version < 20:
        reference_schema = {
            row for row in reference_schema
            if row[2] not in {
                "knowledge_folders",
                "knowledge_folder_entries",
                "knowledge_copy_sources",
            }
        }
    if data_version < 19:
        reference_schema = {
            row for row in reference_schema
            if row[2] not in {"knowledge_sources", "linked_materials"}
        }
    if data_version < 18:
        reference_schema = {row for row in reference_schema if row[2] != "chat_note_source_snapshots"}
    if data_version < 17:
        reference_schema = {row for row in reference_schema if row[2] != "chat_note_sources"}
    if data_version < 16:
        reference_schema = {row for row in reference_schema if row[2] != "chat_turns"}
    if data_version < 15:
        reference_schema = {row for row in reference_schema if row[2] != "report_decisions"}
    if data_version < 14:
        reference_schema = {row for row in reference_schema if row[2] != "relation_dismissals"}
    if data_version < 13:
        reference_schema = {row for row in reference_schema if row[2] not in {"memory_types", "memory_reviews"}}
    if data_version == 4:
        reference_schema = {row for row in reference_schema if row[2] != "entry_revisions"}
    if data_version < 6:
        reference_schema = {row for row in reference_schema if row[2] != "entry_attachments"}
    if data_version < 7:
        reference_schema = {row for row in reference_schema if row[2] not in {"categories", "entry_categories", "entry_organization"}}
    if data_version < 8:
        reference_schema = {row for row in reference_schema if row[2] not in {"cloud_audit", "cloud_audit_sources"} and row[1] != "entry_cloud_audit_privacy"}
    if data_version < 9:
        reference_schema = {row for row in reference_schema if row[2] not in {"entry_private_mode", "revision_private_mode"}}
    if data_version < 10:
        reference_schema = {row for row in reference_schema if row[2] not in {"automatic_consent", "automatic_results"}
                            and row[1] != "entry_automatic_results_privacy"}
    if data_version < 11:
        reference_schema = {row for row in reference_schema if row[2] != "markdown_pending"
                            and row[1] not in {"markdown_entry_insert", "markdown_entry_update", "markdown_entry_delete"}}
    expected_originals = {
        path: (size, sha256)
        for path, (size, sha256) in specs.items()
        if path != DATABASE_FILENAME
    }

    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(database_path, timeout=5.0, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA trusted_schema = OFF")
        connection.execute("PRAGMA foreign_keys = OFF")

        version_row = connection.execute("PRAGMA user_version").fetchone()
        if version_row is None:
            _restore_invalid()
        version = version_row[0]
        if isinstance(version, bool) or not isinstance(version, int):
            _restore_invalid()
        if version <= 0:
            _restore_invalid()
        if version != data_version:
            _restore_invalid()

        rows = connection.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master"
        ).fetchall()
        restored_schema = {tuple(row) for row in rows}
        business_schema = {row for row in reference_schema if row[2] in BUSINESS_TABLES}
        # Missing derived search objects are rebuilt after validation.
        if not business_schema <= restored_schema <= reference_schema:
            _restore_invalid()

        check = connection.execute("PRAGMA integrity_check").fetchall()
        if len(check) != 1 or check[0][0] != "ok":
            _restore_invalid()
        if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
            _restore_invalid()

        broken_endpoint = connection.execute(
            "SELECT 1 FROM relations r WHERE "
            "(r.from_kind = 'entry' AND NOT EXISTS "
            "(SELECT 1 FROM entries e WHERE e.id = r.from_id)) OR "
            "(r.from_kind = 'entity' AND NOT EXISTS "
            "(SELECT 1 FROM entities e WHERE e.id = r.from_id)) OR "
            "(r.to_kind = 'entry' AND NOT EXISTS "
            "(SELECT 1 FROM entries e WHERE e.id = r.to_id)) OR "
            "(r.to_kind = 'entity' AND NOT EXISTS "
            "(SELECT 1 FROM entities e WHERE e.id = r.to_id)) OR "
            "(r.source_entry_id IS NOT NULL AND NOT EXISTS "
            "(SELECT 1 FROM entries e WHERE e.id = r.source_entry_id)) "
            "LIMIT 1"
        ).fetchone()
        if broken_endpoint is not None:
            _restore_invalid()

        original_rows = _original_inventory(connection, data_version)
        if len(original_rows) != len(expected_originals):
            _restore_invalid()
        for row in original_rows:
            sha256 = row["sha256"]
            byte_size = row["byte_size"]
            relative_path = row["relative_path"]
            if (
                not isinstance(sha256, str)
                or SHA256_PATTERN.fullmatch(sha256) is None
                or not isinstance(byte_size, int)
                or isinstance(byte_size, bool)
                or byte_size < 0
                or not isinstance(relative_path, str)
                or relative_path != _original_relative_path(sha256)
            ):
                _restore_invalid()
            if expected_originals.get(relative_path) != (byte_size, sha256):
                _restore_invalid()

        entries = int(
            connection.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        )
        return entries, len(original_rows)
    except HTTPException:
        raise
    except (OSError, sqlite3.Error, TypeError, ValueError):
        _restore_invalid()
    finally:
        if connection is not None:
            connection.close()


def _rebuild_restored_index(staging: Path, database_path: Path, data_version: int) -> None:
    restored = Workspace(
        data_dir=staging,
        database_path=database_path,
        originals_dir=staging / "originals",
        staging_dir=staging / "staging",
        backups_dir=staging / "backups",
    )
    try:
        with write_transaction(restored) as connection:
            if data_version >= 10:
                connection.execute("DELETE FROM automatic_consent")
            if data_version >= 11:
                connection.execute("DELETE FROM markdown_pending")
            # Remove known derived objects (including orphan FTS shadow tables)
            # before the canonical rebuild creates a clean projection.
            for table in DERIVED_TABLE_NAMES:
                connection.execute(f"DROP TABLE IF EXISTS {table}")
            rebuild_search_index(connection)
    except sqlite3.Error:
        _restore_failed()

    probe: sqlite3.Connection | None = None
    try:
        probe = sqlite3.connect(database_path, timeout=5.0, isolation_level=None)
        check = probe.execute("PRAGMA integrity_check").fetchone()
        if check is None or check[0] != "ok":
            _restore_invalid()
        if probe.execute("PRAGMA foreign_key_check").fetchone() is not None:
            _restore_invalid()
    except HTTPException:
        raise
    except (OSError, sqlite3.Error):
        _restore_failed()
    finally:
        if probe is not None:
            probe.close()


def _publish_directory(staging: Path, parent: Path, *, encrypted: bool = False) -> Path:
    prefix = ENCRYPTED_DIRECTORY_PREFIX if encrypted else RESTORE_DIRECTORY_PREFIX
    fail = _backup_failed if encrypted else _restore_failed
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    base = f"{prefix}{stamp}"
    for index in range(1, 1000):
        name = base if index == 1 else f"{base}-{index}"
        target = parent / name
        if target.exists() or target.is_symlink() or _is_junction(target):
            continue
        try:
            os.rename(staging, target)
            return target
        except FileExistsError:
            continue
        except OSError:
            fail()
    fail()


def write_full_backup(
    workspace: Workspace, output_path: Path, *, include_private: bool, password: str | None = None
) -> dict[str, Any]:
    try:
        with workspace.lock:
            try:
                private = _has_private_content(workspace)
            except sqlite3.Error:
                _backup_failed()
            if private and not include_private:
                _private_confirmation_required()

            try:
                staging = tempfile.TemporaryDirectory(
                    prefix=".zhiji-backup-",
                    dir=None if password is not None else str(output_path.parent),
                )
            except OSError:
                _backup_failed()
            with staging as temporary:
                temporary_path = Path(temporary)
                snapshot_path = temporary_path / DATABASE_FILENAME
                archive_path = temporary_path / "backup.zip"
                try:
                    entries, originals, _image = _snapshot_database(
                        workspace, snapshot_path
                    )
                except (OSError, sqlite3.Error, TypeError, ValueError):
                    _backup_failed()
                originals_count = _create_backup_archive(
                    workspace, snapshot_path, originals, archive_path
                )
                try:
                    if password is None:
                        _flush_verify_and_publish(archive_path, output_path)
                    else:
                        with zipfile.ZipFile(archive_path) as archive:
                            if archive.testzip() is not None:
                                _backup_failed()
                        publish_encrypted(archive_path, output_path, password)
                except _ExportFailure:
                    _backup_failed()
                except OSError:
                    _backup_failed()
    except HTTPException:
        raise
    except (
        OSError,
        sqlite3.Error,
        TypeError,
        ValueError,
        zipfile.BadZipFile,
        InvalidTag,
    ):
        _backup_failed()
    return {
        "path": str(output_path),
        "entries": entries,
        "originals": originals_count,
    }


def write_encrypted_library(workspace: Workspace, parent: Path) -> dict[str, Any]:
    """Publish a standalone encrypted copy of the active library.

    The SQLite snapshot stays in memory and every original is streamed
    directly into a ciphertext file, so no plaintext staging file is created.  The
    source library is never modified or replaced.
    """

    if workspace.vault is not None:
        _library_already_encrypted()

    staging_path: Path | None = None
    published_path: Path | None = None
    try:
        with workspace.lock:
            try:
                entries, originals, image = _snapshot_database(
                    workspace, ":memory:", serialize=True
                )
            except (OSError, sqlite3.Error, TypeError, ValueError):
                _backup_failed()
            if image is None:
                _backup_failed()
            try:
                staging_path = Path(
                    tempfile.mkdtemp(
                        prefix=".zhiji-encrypted-", dir=str(parent)
                    )
                )
            except OSError:
                _backup_failed()
            key = Vault.create(staging_path, image).key
            del image
            for sha256, byte_size, relative_path in originals:
                source_path = workspace.originals_dir / sha256[:2] / sha256
                _verify_original_source(
                    workspace,
                    source_path,
                    relative_path,
                    sha256,
                    byte_size,
                )
                target_path = staging_path / relative_path
                try:
                    target_path.parent.mkdir(parents=True, exist_ok=True)
                    encrypt_original(
                        key, source_path, target_path, sha256, byte_size
                    )
                except OSError:
                    _backup_original_unavailable()
        try:
            open_workspace(staging_path)
        except WorkspaceError:
            _backup_failed()
        published_path = _publish_directory(staging_path, parent, encrypted=True)
    except HTTPException:
        raise
    except (OSError, sqlite3.Error, TypeError, ValueError, WorkspaceError):
        _backup_failed()
    finally:
        if staging_path is not None and published_path is None:
            shutil.rmtree(staging_path, ignore_errors=True)
    return {
        "path": str(parent / published_path.name),
        "entries": entries,
        "originals": len(originals),
    }


def create_workspace_backup_router(workspace: Workspace) -> APIRouter:
    router = APIRouter()

    @router.post("/backups/create")
    def create_backup(payload: CreateBackupRequest) -> dict[str, Any]:
        password = _password(payload.password, 10)
        output_path = _validate_create_path(workspace, payload.path, encrypted=password is not None)
        result = write_full_backup(
            workspace, output_path, include_private=payload.include_private, password=password
        )
        return {**result, "path": str(Path(payload.path))}

    @router.post("/backups/encrypt-library")
    def encrypt_library(payload: EncryptLibraryRequest) -> dict[str, Any]:
        parent = _resolve_outside_parent(workspace, payload.parent)
        result = write_encrypted_library(workspace, parent)
        return {
            **result,
            "path": str(Path(payload.parent) / Path(result["path"]).name),
        }

    @router.post("/backups/restore")
    def restore_backup(payload: RestoreBackupRequest) -> dict[str, Any]:
        password = _password(payload.password, 1)
        archive_path, parent = _validate_restore_paths(
            workspace, payload.path, payload.parent, encrypted=password is not None
        )
        staging_path: Path | None = None
        published_path: Path | None = None
        try:
            with ExitStack() as stack:
                if password is not None:
                    source = stack.enter_context(tempfile.TemporaryFile())
                    try:
                        decrypt_archive(archive_path, password, source)
                    except InvalidTag:
                        raise HTTPException(400, "RESTORE_DECRYPT_FAILED") from None
                else:
                    source = archive_path
                try:
                    archive = stack.enter_context(zipfile.ZipFile(source, "r"))
                except (OSError, ValueError, zipfile.BadZipFile):
                    _restore_invalid()
                data_version, specs, infos = _inspect_archive(archive)
                _check_restore_capacity(parent, specs)
                try:
                    staging_path = Path(
                        tempfile.mkdtemp(
                            prefix=".zhiji-restore-",
                            dir=str(parent),
                        )
                    )
                except OSError:
                    _restore_failed()
                database_path = _extract_archive(
                    archive, specs, infos, staging_path
                )

            entries, originals = _validate_restored_database(
                database_path, specs, data_version
            )
            _rebuild_restored_index(staging_path, database_path, data_version)
            try:
                restored = open_workspace(staging_path)
            except WorkspaceError:
                _restore_failed()
            cursor = drain_markdown(restored)
            while cursor is not None:
                cursor = drain_markdown(restored, after=cursor)
            with read_connection(restored) as connection:
                if connection.execute("SELECT 1 FROM markdown_pending LIMIT 1").fetchone():
                    _restore_failed()
            published_path = _publish_directory(staging_path, parent)
        except HTTPException:
            raise
        except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error):
            _restore_invalid()
        except (OSError, sqlite3.Error, TypeError, ValueError):
            _restore_failed()
        finally:
            if staging_path is not None and published_path is None:
                shutil.rmtree(staging_path, ignore_errors=True)

        return {
            "path": str(Path(payload.parent) / published_path.name),
            "entries": entries,
            "originals": originals,
        }

    return router
