"""Preview and generate one duplicate check over local candidate entries.

The preview reads one non-private visible note or journal, keeps its title and
the first fixed-length excerpt, and finds up to eight local candidates that
share title tokens.  Both the current text and the exact candidate titles and
excerpts are cached with a one-time ticket; generation revalidates the source,
the candidates and the configured profile before reserving the shared budget.

The provider response is untrusted text: it must be one literal JSON object
``{"duplicates": [{"entry_id", "level", "reason"}]}`` whose ids all come from
the previewed candidates.  Nothing is written to the business database.
"""

from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr

from cloud_workflow import (
    SUMMARY_CLOUD_ENDPOINT,
    SUMMARY_CLOUD_PROVIDER,
    open_cloud_ledger,
    run_cloud_request,
)
from entries import VISIBLE_ENTRY, Workspace, read_connection
from model_settings import ModelSettings, select_profile
from privacy import entry_privacy
from redaction import redact_text
from summary_deepseek import (
    DEEPSEEK_MODEL,
    RESERVATION_MICROUSD,
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    SendGuard,
    duplicate_check,
    load_deepseek,
)
from summary_usage import SummaryUsageStore, SummaryUsageUnavailable

CURRENT_EXCERPT_LIMIT = 2_000
CANDIDATE_EXCERPT_LIMIT = 300
CANDIDATE_SCAN_LIMIT = 200
CANDIDATE_LIMIT = 8
MIN_TITLE_OVERLAP = 0.1
MAX_REASON_CHARACTERS = 60
DUPLICATE_LEVELS = frozenset({"exact", "near"})
DUPLICATE_KINDS = frozenset({"note", "journal"})
PREVIEW_CACHE_LIMIT = 32
PREVIEW_TTL_SECONDS = 300.0

_ASCII_WORD = re.compile(r"[A-Za-z0-9_]{2,}")
_CJK_CHARACTER = re.compile(r"[\u4e00-\u9fff]")


@dataclass(frozen=True)
class _DuplicatePreview:
    preview_id: str
    entry_id: str
    version: int
    updated_at: str
    title: str
    excerpt: str
    candidates: tuple[dict[str, Any], ...]
    fingerprint: str
    created_at: float
    profile_id: str | None
    redact: bool


class _DuplicatePreviewCache:
    """A per-router bounded cache with a fixed, one-time preview lifetime."""

    def __init__(self) -> None:
        self._items: dict[str, _DuplicatePreview] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            preview_id
            for preview_id, preview in self._items.items()
            if now - preview.created_at > PREVIEW_TTL_SECONDS
        ]
        for preview_id in expired:
            self._items.pop(preview_id, None)

    def add(self, preview: _DuplicatePreview) -> None:
        with self._lock:
            self._purge(preview.created_at)
            if len(self._items) >= PREVIEW_CACHE_LIMIT:
                del self._items[next(iter(self._items))]
            self._items[preview.preview_id] = preview

    def peek(self, preview_id: str) -> _DuplicatePreview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.get(preview_id)

    def pop(self, preview_id: str) -> _DuplicatePreview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.pop(preview_id, None)


class DuplicatePreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    entry_id: StrictStr = Field(max_length=36)
    profile_id: StrictStr | None = Field(default=None, max_length=36)
    redact: StrictBool = True


class DuplicateGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_id: StrictStr


class _InvalidResponse(Exception):
    """Internal signal for a response that is not the accepted literal shape."""


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _load_profile(load_cloud: Any, model_settings: ModelSettings | None,
                  profile_id: str | None) -> DeepSeekProfile:
    try:
        return select_profile(model_settings, "duplicate_check", profile_id, load_cloud)
    except DeepSeekConfigError:
        _fail(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")


def _try_load_profile(load_cloud: Any, model_settings: ModelSettings | None,
                      profile_id: str | None) -> DeepSeekProfile | None:
    try:
        return select_profile(model_settings, "duplicate_check", profile_id, load_cloud)
    except DeepSeekConfigError:
        return None


def _tokens(text: str) -> set[str]:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    tokens = set(_ASCII_WORD.findall(normalized))
    characters = _CJK_CHARACTER.findall(normalized)
    tokens.update(first + second for first, second in zip(characters, characters[1:]))
    return tokens


def _title_overlap(left: str, right: str) -> float:
    first = _tokens(left)
    second = _tokens(right)
    if not first or not second:
        return 0.0
    return len(first & second) / len(first | second)


def _read_source(
    workspace: Workspace, entry_id: str
) -> tuple[dict[str, Any], bool]:
    """Return the snapshot and whether the entry is private."""

    with read_connection(workspace) as connection:
        row = connection.execute(
            "SELECT id, kind, title, body, version, is_private, updated_at "
            "FROM entries WHERE id = ? AND " + VISIBLE_ENTRY,
            (entry_id,),
        ).fetchone()
        if row is None or row["kind"] not in DUPLICATE_KINDS:
            _fail(404, "DUPLICATE_SOURCE_UNAVAILABLE")
        private = entry_privacy(connection, entry_id, bool(row["is_private"])) != "normal"
    body = str(row["body"])
    return {
        "entry_id": str(row["id"]),
        "kind": str(row["kind"]),
        "version": int(row["version"]),
        "updated_at": str(row["updated_at"]),
        "title": str(row["title"]),
        "excerpt": body[:CURRENT_EXCERPT_LIMIT],
    }, private


def _candidates(
    connection: Any, source: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return up to eight same-kind normal entries sharing title tokens."""

    rows = connection.execute(
        "SELECT id, title, body, is_private, updated_at FROM entries "
        "WHERE id <> ? AND kind = ? AND " + VISIBLE_ENTRY + " "
        "ORDER BY updated_at DESC LIMIT ?",
        (source["entry_id"], source["kind"], CANDIDATE_SCAN_LIMIT),
    ).fetchall()
    scored: list[tuple[float, str, dict[str, Any]]] = []
    for row in rows:
        entry_id = str(row["id"])
        if entry_privacy(connection, entry_id, bool(row["is_private"])) != "normal":
            continue
        title = str(row["title"])
        score = _title_overlap(source["title"], title)
        if score < MIN_TITLE_OVERLAP:
            continue
        scored.append((
            score,
            str(row["updated_at"]),
            {
                "entry_id": entry_id,
                "title": title,
                "excerpt": str(row["body"])[:CANDIDATE_EXCERPT_LIMIT],
            },
        ))
    scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in scored[:CANDIDATE_LIMIT]]


def _display(preview: _DuplicatePreview) -> dict[str, Any]:
    return {
        "entry_id": preview.entry_id,
        "version": preview.version,
        "title": redact_text(preview.title, preview.redact),
        "excerpt": redact_text(preview.excerpt, preview.redact),
        "candidates": [
            {
                "entry_id": candidate["entry_id"],
                "title": redact_text(candidate["title"], preview.redact),
                "excerpt": redact_text(candidate["excerpt"], preview.redact),
            }
            for candidate in preview.candidates
        ],
    }


def _candidate_signature(candidates: tuple[dict[str, Any], ...]) -> list[tuple[str, str, str]]:
    return [
        (candidate["entry_id"], candidate["title"], candidate["excerpt"])
        for candidate in candidates
    ]


def _check_source(workspace: Workspace, preview: _DuplicatePreview) -> None:
    snapshot, private = _read_source(workspace, preview.entry_id)
    if private:
        _fail(403, "DUPLICATE_SOURCE_PRIVATE")
    if (
        snapshot["version"] != preview.version
        or snapshot["updated_at"] != preview.updated_at
        or snapshot["title"] != preview.title
        or snapshot["excerpt"] != preview.excerpt
    ):
        _fail(409, "DUPLICATE_SOURCE_CHANGED")
    with read_connection(workspace) as connection:
        candidates = _candidates(connection, snapshot)
    if _candidate_signature(tuple(candidates)) != _candidate_signature(preview.candidates):
        _fail(409, "DUPLICATE_CANDIDATES_CHANGED")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidResponse()
        result[key] = value
    return result


def _reject_constant(_value: str) -> Any:
    raise _InvalidResponse()


def _parse_duplicates(
    text: Any, candidate_ids: frozenset[str]
) -> list[dict[str, str]]:
    if not isinstance(text, str) or not text.strip():
        _fail(409, "DUPLICATE_INVALID_RESPONSE")
    try:
        document = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (_InvalidResponse, ValueError, RecursionError):
        _fail(409, "DUPLICATE_INVALID_RESPONSE")
    if not isinstance(document, dict) or set(document) != {"duplicates"}:
        _fail(409, "DUPLICATE_INVALID_RESPONSE")
    items = document["duplicates"]
    if not isinstance(items, list) or len(items) > CANDIDATE_LIMIT:
        _fail(409, "DUPLICATE_INVALID_RESPONSE")
    seen: set[str] = set()
    duplicates: list[dict[str, str]] = []
    try:
        for item in items:
            if not isinstance(item, dict) or set(item) != {"entry_id", "level", "reason"}:
                raise _InvalidResponse()
            entry_id = item["entry_id"]
            level = item["level"]
            reason = item["reason"]
            if not isinstance(entry_id, str) or entry_id not in candidate_ids:
                raise _InvalidResponse()
            if not isinstance(level, str) or level not in DUPLICATE_LEVELS:
                raise _InvalidResponse()
            if not isinstance(reason, str):
                raise _InvalidResponse()
            trimmed = reason.strip()
            if not trimmed or len(trimmed) > MAX_REASON_CHARACTERS:
                raise _InvalidResponse()
            if entry_id in seen:
                raise _InvalidResponse()
            seen.add(entry_id)
            duplicates.append({"entry_id": entry_id, "level": level, "reason": trimmed})
    except _InvalidResponse:
        _fail(409, "DUPLICATE_INVALID_RESPONSE")
    return duplicates


def create_duplicate_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    load_cloud: Any = load_deepseek,
    model_settings: ModelSettings | None = None,
    generate_cloud: Any = duplicate_check,
) -> APIRouter:
    """Create the fixed duplicate-check routes for one workspace."""

    router = APIRouter(prefix="/automatic-organization")
    ledger_dir = Path(usage_dir) if usage_dir is not None else workspace.data_dir
    cloud_store: SummaryUsageStore = open_cloud_ledger(ledger_dir)
    previews = _DuplicatePreviewCache()

    def preview_usage() -> dict[str, Any] | None:
        try:
            return cloud_store.get_usage()
        except SummaryUsageUnavailable:
            return None

    @router.post("/duplicates/preview")
    def duplicate_preview(payload: DuplicatePreviewRequest) -> dict[str, Any]:
        snapshot, private = _read_source(workspace, payload.entry_id)
        if private:
            _fail(403, "DUPLICATE_SOURCE_PRIVATE")
        if not snapshot["excerpt"].strip():
            _fail(422, "DUPLICATE_SOURCE_EMPTY")
        with read_connection(workspace) as connection:
            candidates = tuple(_candidates(connection, snapshot))
        usage_snapshot = preview_usage()
        profile = _try_load_profile(load_cloud, model_settings, payload.profile_id)

        preview_id: str | None = None
        preview = _DuplicatePreview(
            preview_id=str(uuid.uuid4()),
            entry_id=snapshot["entry_id"],
            version=snapshot["version"],
            updated_at=snapshot["updated_at"],
            title=snapshot["title"],
            excerpt=snapshot["excerpt"],
            candidates=candidates,
            fingerprint=profile.fingerprint if profile is not None else "",
            created_at=time.monotonic(),
            profile_id=payload.profile_id,
            redact=payload.redact,
        )
        # A ticket is issued only when there is something to send and the
        # ledger is readable; local candidates stay visible either way.
        if profile is not None and usage_snapshot is not None and candidates:
            previews.add(preview)
            preview_id = preview.preview_id

        return {
            "preview_id": preview_id,
            **_display(preview),
            "provider": profile.provider if profile else SUMMARY_CLOUD_PROVIDER,
            "model": profile.model if profile else DEEPSEEK_MODEL,
            "endpoint": profile.url if profile else SUMMARY_CLOUD_ENDPOINT,
            "estimated_points": (
                profile.reservation if profile else RESERVATION_MICROUSD
            ),
            "usage": usage_snapshot,
            "configured": profile is not None,
        }

    @router.post("/duplicates/generate")
    def duplicate_generate(payload: DuplicateGenerateRequest) -> dict[str, Any]:
        preview = previews.peek(payload.preview_id)
        if preview is None:
            _fail(410, "DUPLICATE_PREVIEW_EXPIRED")

        def check() -> DeepSeekProfile:
            profile = _load_profile(load_cloud, model_settings, preview.profile_id)
            if profile.fingerprint != preview.fingerprint:
                _fail(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
            _check_source(workspace, preview)
            return profile

        check()
        if previews.pop(payload.preview_id) is None:
            _fail(410, "DUPLICATE_PREVIEW_EXPIRED")

        def invoke(
            profile: DeepSeekProfile, send_guard: SendGuard
        ) -> DeepSeekResult:
            document = {
                "entry": {
                    "title": redact_text(preview.title, preview.redact),
                    "excerpt": redact_text(preview.excerpt, preview.redact),
                },
                "candidates": [
                    {
                        "entry_id": candidate["entry_id"],
                        "title": redact_text(candidate["title"], preview.redact),
                        "excerpt": redact_text(candidate["excerpt"], preview.redact),
                    }
                    for candidate in preview.candidates
                ],
            }
            return generate_cloud(profile, document, send_guard=send_guard)

        result, usage_snapshot = run_cloud_request(
            workspace,
            cloud_store,
            preview.preview_id,
            check,
            invoke,
            workflow="duplicate_check",
            source_ids=(preview.entry_id,) + tuple(
                candidate["entry_id"] for candidate in preview.candidates
            ),
        )

        # The charge is already settled; a preview that went stale while the
        # provider answered must not be shown.
        with workspace.lock:
            _check_source(workspace, preview)

        duplicates = _parse_duplicates(
            getattr(result, "text", None),
            frozenset(candidate["entry_id"] for candidate in preview.candidates),
        )
        titles = {
            candidate["entry_id"]: redact_text(candidate["title"], preview.redact)
            for candidate in preview.candidates
        }
        return {
            "duplicates": [
                {"title": titles[item["entry_id"]], **item} for item in duplicates
            ],
            "candidates": len(preview.candidates),
            "version": preview.version,
            "usage": usage_snapshot,
        }

    return router