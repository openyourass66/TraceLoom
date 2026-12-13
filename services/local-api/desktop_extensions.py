"""Explicit local attachment analysis and verified, encrypted off-site copies."""
from datetime import datetime
from pathlib import Path
import tempfile
import threading
import time
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, SecretStr

from attachments import _attachment, _require_active
from backup_crypto import decrypt_archive
from entries import Workspace, read_connection
from media_tools import MediaError, extract_media, tools_status
from vault_files import decrypt_original_to
from workspace_backup import _password, _validate_create_path, write_full_backup
from workspace_files import (
    SHA256_PATTERN, MAX_ORIGINAL_BYTES, _OriginalTooLarge, _copy_hashed, _original_relative_path, _vault_key,
)


class MediaRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entry_id: str
    attachment_id: str
    mode: Literal["ocr", "subtitles", "transcribe"]


class OffsiteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent: str
    password: SecretStr
    include_private: bool


def local_copy(workspace, payload, folder):
    with workspace.lock, read_connection(workspace) as db:
        _require_active(db, payload.entry_id)
        item = _attachment(db, payload.entry_id, payload.attachment_id)
        digest, size = item["sha256"], item["byte_size"]
        if (not SHA256_PATTERN.fullmatch(digest) or size > MAX_ORIGINAL_BYTES or
                item["relative_path"] != _original_relative_path(digest)):
            raise ValueError
        source = workspace.originals_dir / digest[:2] / digest
        if source.resolve(strict=True) != source or not source.is_file():
            raise ValueError
        suffix = Path(item["name"]).suffix.lower()
        video = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
        supported = {
            "ocr": {".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"},
            "subtitles": video,
            "transcribe": video | {".wav", ".mp3", ".m4a", ".flac", ".ogg", ".aac", ".opus"},
        }
        if suffix not in supported[payload.mode]:
            raise HTTPException(400, "MEDIA_UNSUPPORTED")
        target = Path(folder) / ("source" + suffix)
        key = _vault_key(workspace)
        if key is None:
            if _copy_hashed(source, target, size) != (digest, size):
                raise ValueError
        else:
            with target.open("xb") as output:
                decrypt_original_to(key, source, output, digest, size)
        return target, digest


def create_extensions_router(workspace: Workspace):
    router = APIRouter()
    worker = threading.Lock()
    counts = {"ocr": 0, "subtitles": 0, "transcribe": 0}

    @router.get("/media/status")
    def status():
        return {"tools": tools_status(), "completed": counts.copy()}

    @router.post("/media/extract")
    def extract(payload: MediaRequest):
        if not worker.acquire(blocking=False):
            raise HTTPException(409, "MEDIA_BUSY")
        try:
            started = time.monotonic()
            with tempfile.TemporaryDirectory(prefix="zhiji-analysis-") as folder:
                path, digest = local_copy(workspace, payload, folder)
                result = extract_media(path, payload.mode)
            with read_connection(workspace) as db:
                _require_active(db, payload.entry_id)
                if _attachment(db, payload.entry_id, payload.attachment_id)["sha256"] != digest:
                    raise HTTPException(409, "ENTRY_STATE_CONFLICT")
            counts[payload.mode] += 1
            return {"text": result, "seconds": round(time.monotonic() - started, 1),
                    "count": counts[payload.mode]}
        except MediaError as exc:
            raise HTTPException(422, "MEDIA_" + str(exc).upper()) from None
        except (OSError, ValueError, _OriginalTooLarge):
            raise HTTPException(409, "MEDIA_ORIGINAL_INVALID") from None
        finally:
            worker.release()

    @router.post("/backups/offsite")
    def offsite(payload: OffsiteRequest):
        password = _password(payload.password, 10)
        name = f"知迹-{datetime.now():%Y%m%d-%H%M%S}-{uuid4().hex[:10]}.zjb"
        target = _validate_create_path(workspace, str(Path(payload.parent) / name), encrypted=True)
        result = write_full_backup(workspace, target, include_private=payload.include_private, password=password)
        try:
            decrypt_archive(target, password, None)
        except Exception:
            raise HTTPException(409, "OFFSITE_VERIFY_FAILED") from None
        return {**result, "verified": True}

    return router
