"""Evidence-grounded question previews, selection, budget and citations.

The local search step never contacts a provider.  A preview caches the exact
question and exact excerpts it may send, together with the current profile
fingerprint.  Generation consumes that one-time ticket, revalidates privacy,
version, title, excerpt and visibility under the workspace lock, reserves the
shared dollar budget and only then dispatches the selected sources.

The provider response is treated as untrusted text: it must be one literal JSON
object with no duplicate keys, no extra fields and only source ids that were
actually sent.  Answers are returned to the caller and never stored in the
business database unless the caller explicitly saves one as a private note.
"""

from __future__ import annotations

import json
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictStr,
    ValidationError,
    field_validator,
)

from cloud_workflow import (
    SUMMARY_CLOUD_ENDPOINT,
    SUMMARY_CLOUD_PROVIDER,
    open_cloud_ledger,
    run_cloud_request,
)
from entries import (
    TITLE_MAX_LENGTH,
    VISIBLE_ENTRY,
    EntryCreate,
    Workspace,
    insert_entry,
    read_connection,
    write_transaction,
)
from memory_candidates import _forgotten_overlap
from model_settings import ModelSettings, select_profile
from privacy import entry_privacy
from question_search import find_question_sources
from redaction import redact_source, redact_text
from relationships import UUID_PATTERN
from summary_deepseek import (
    DEEPSEEK_MODEL,
    RESERVATION_MICROUSD,
    DeepSeekConfigError,
    DeepSeekProfile,
    DeepSeekResult,
    SendGuard,
    answer_question,
    load_deepseek,
)
from summary_usage import SummaryUsageStore, SummaryUsageUnavailable

QUESTION_MAX_LENGTH = 500
QUESTION_KEYWORDS_MAX_LENGTH = 128
QUESTION_SOURCE_LIMIT = 8
QUESTION_PREVIEW_CACHE_LIMIT = 128
QUESTION_PREVIEW_TTL_SECONDS = 300.0
QUESTION_SAVE_CACHE_LIMIT = 64
QUESTION_SAVE_TTL_SECONDS = 1_800.0

PUBLIC_SOURCE_KEYS = (
    "recorded_at",
    "private",
    "id",
    "entry_id",
    "title",
    "version",
    "excerpt",
    "start",
    "end",
)


@dataclass(frozen=True)
class _QuestionPreview:
    preview_id: str
    question: str
    sources: tuple[dict[str, Any], ...]
    fingerprint: str
    created_at: float
    profile_id: str | None
    redact: bool


class _QuestionPreviewCache:
    """A per-router bounded cache with a fixed, one-time preview lifetime."""

    def __init__(self) -> None:
        self._items: dict[str, _QuestionPreview] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            preview_id
            for preview_id, preview in self._items.items()
            if now - preview.created_at > QUESTION_PREVIEW_TTL_SECONDS
        ]
        for preview_id in expired:
            self._items.pop(preview_id, None)

    def add(self, preview: _QuestionPreview) -> None:
        with self._lock:
            self._purge(preview.created_at)
            if len(self._items) >= QUESTION_PREVIEW_CACHE_LIMIT:
                del self._items[next(iter(self._items))]
            self._items[preview.preview_id] = preview

    def take(self, preview_id: str) -> _QuestionPreview | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.pop(preview_id, None)


@dataclass(frozen=True)
class _QuestionSave:
    save_id: str
    question: str
    paragraphs: tuple[dict[str, Any], ...]
    sources: tuple[dict[str, Any], ...]
    created_at: float


class _QuestionSaveCache:
    """Bounded, expiring snapshots of answered questions not yet saved."""

    def __init__(self) -> None:
        self._items: dict[str, _QuestionSave] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            save_id
            for save_id, saved in self._items.items()
            if now - saved.created_at > QUESTION_SAVE_TTL_SECONDS
        ]
        for save_id in expired:
            self._items.pop(save_id, None)

    def add(self, saved: _QuestionSave) -> None:
        with self._lock:
            self._purge(saved.created_at)
            if len(self._items) >= QUESTION_SAVE_CACHE_LIMIT:
                del self._items[next(iter(self._items))]
            self._items[saved.save_id] = saved

    def get(self, save_id: str) -> _QuestionSave | None:
        with self._lock:
            self._purge(time.monotonic())
            return self._items.get(save_id)

    def discard(self, save_id: str) -> None:
        with self._lock:
            self._items.pop(save_id, None)


class QuestionPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: StrictStr
    keywords: StrictStr = ""
    kind: Literal["journal", "note"] | None = None
    entry_id: StrictStr | None = Field(default=None, max_length=36)
    include_private: StrictBool = False
    redact: StrictBool = True
    profile_id: StrictStr | None = Field(default=None, max_length=36)

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question must not be blank")
        if len(value) > QUESTION_MAX_LENGTH:
            raise ValueError("question is too long")
        return value

    @field_validator("keywords")
    @classmethod
    def _validate_keywords(cls, value: str) -> str:
        if len(value) > QUESTION_KEYWORDS_MAX_LENGTH:
            raise ValueError("keywords are too long")
        return value

    @field_validator("entry_id")
    @classmethod
    def _validate_entry_id(cls, value: str | None) -> str | None:
        if value is not None and UUID_PATTERN.fullmatch(value) is None:
            raise ValueError("must be a canonical UUID")
        return value


class QuestionTicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    preview_id: StrictStr

    @field_validator("preview_id")
    @classmethod
    def _validate_preview_id(cls, value: str) -> str:
        if UUID_PATTERN.fullmatch(value) is None:
            raise ValueError("must be a canonical UUID")
        return value


class QuestionGenerateRequest(QuestionTicketRequest):
    source_ids: list[StrictStr]


class QuestionSaveNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    save_id: StrictStr

    @field_validator("save_id")
    @classmethod
    def _validate_save_id(cls, value: str) -> str:
        if UUID_PATTERN.fullmatch(value) is None:
            raise ValueError("must be a canonical UUID")
        return value


class _InvalidAnswer(Exception):
    """Internal signal for a response that is not the accepted literal shape."""


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _public_source(item: Any) -> dict[str, Any]:
    """Return fields available to the local citation display."""

    return {key: item[key] for key in PUBLIC_SOURCE_KEYS}


def _outgoing_source(source: dict[str, Any], enabled: bool) -> dict[str, str]:
    """Return the exact source fields transmitted after optional redaction."""

    redacted = redact_source(source, enabled)
    return {
        "id": str(redacted["id"]),
        "title": str(redacted["title"]),
        "excerpt": str(redacted["excerpt"]),
    }


def _load_profile(load_cloud: Any) -> DeepSeekProfile:
    try:
        return load_cloud()
    except DeepSeekConfigError:
        _fail(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")


def _try_load_profile(load_cloud: Any) -> DeepSeekProfile | None:
    try:
        return load_cloud()
    except DeepSeekConfigError:
        return None


def _check_source(connection: Any, source: dict[str, Any]) -> None:
    row = connection.execute(
        "SELECT id, title, body, version, is_private, deleted_at "
        "FROM entries WHERE id = ? AND " + VISIBLE_ENTRY,
        (source["entry_id"],),
    ).fetchone()
    if row is None or row["deleted_at"] is not None:
        _fail(404, "QUESTION_SOURCE_UNAVAILABLE")
    level = entry_privacy(connection, source["entry_id"], bool(row["is_private"]))
    if level != "normal" and not (level == "private" and source["private"]):
        _fail(403, "QUESTION_SOURCE_PRIVATE")
    if (
        int(row["version"]) != source["version"]
        or str(row["title"]) != source["title"]
    ):
        _fail(409, "QUESTION_SOURCE_CHANGED")
    body = str(row["body"])
    start = source["start"]
    end = source["end"]
    if (
        isinstance(start, bool)
        or not isinstance(start, int)
        or isinstance(end, bool)
        or not isinstance(end, int)
        or not 0 <= start <= end <= len(body)
        or body[start:end] != source["excerpt"]
    ):
        _fail(409, "QUESTION_SOURCE_CHANGED")


def _check_sources(workspace: Workspace, sources: list[dict[str, Any]]) -> None:
    with read_connection(workspace) as connection:
        for source in sources:
            _check_source(connection, source)


def _select_sources(
    preview_sources: tuple[dict[str, Any], ...], requested_ids: list[str]
) -> list[dict[str, Any]]:
    if not 1 <= len(requested_ids) <= QUESTION_SOURCE_LIMIT:
        _fail(422, "QUESTION_SELECTION_INVALID")
    if len(set(requested_ids)) != len(requested_ids):
        _fail(422, "QUESTION_SELECTION_INVALID")
    by_id = {source["id"]: source for source in preview_sources}
    if any(source_id not in by_id for source_id in requested_ids):
        _fail(422, "QUESTION_SELECTION_INVALID")
    selected = set(requested_ids)
    # Preserve preview order regardless of the order the caller supplied.
    return [
        dict(source)
        for source in preview_sources
        if source["id"] in selected
    ]


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidAnswer()
        result[key] = value
    return result


def _reject_constant(_value: str) -> Any:
    raise _InvalidAnswer()


def _parse_answer(
    text: Any, sources: list[dict[str, Any]]
) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        _fail(409, "QUESTION_INVALID_RESPONSE")
    try:
        document = json.loads(
            text,
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (_InvalidAnswer, ValueError, RecursionError):
        _fail(409, "QUESTION_INVALID_RESPONSE")
    if not isinstance(document, dict):
        _fail(409, "QUESTION_INVALID_RESPONSE")
    if set(document) != {"insufficient", "paragraphs"}:
        _fail(409, "QUESTION_INVALID_RESPONSE")
    insufficient = document["insufficient"]
    paragraphs = document["paragraphs"]
    if not isinstance(insufficient, bool) or not isinstance(paragraphs, list):
        _fail(409, "QUESTION_INVALID_RESPONSE")
    if insufficient:
        if paragraphs:
            _fail(409, "QUESTION_INVALID_RESPONSE")
        return {"insufficient": True, "paragraphs": []}
    if not paragraphs:
        _fail(409, "QUESTION_INVALID_RESPONSE")

    allowed_ids = {source["id"] for source in sources}
    cleaned: list[dict[str, Any]] = []
    for paragraph in paragraphs:
        if not isinstance(paragraph, dict):
            _fail(409, "QUESTION_INVALID_RESPONSE")
        if set(paragraph) != {"text", "source_ids"}:
            _fail(409, "QUESTION_INVALID_RESPONSE")
        paragraph_text = paragraph["text"]
        source_ids = paragraph["source_ids"]
        if not isinstance(paragraph_text, str) or not paragraph_text.strip():
            _fail(409, "QUESTION_INVALID_RESPONSE")
        if not isinstance(source_ids, list) or not source_ids:
            _fail(409, "QUESTION_INVALID_RESPONSE")
        for source_id in source_ids:
            if not isinstance(source_id, str):
                _fail(409, "QUESTION_INVALID_RESPONSE")
            if source_id not in allowed_ids:
                _fail(422, "QUESTION_CITATION_INVALID")
        cleaned.append(
            {"text": paragraph_text, "source_ids": list(source_ids)}
        )
    return {"insufficient": False, "paragraphs": cleaned}


def _question_note_title(question: str) -> str:
    text = " ".join(unicodedata.normalize("NFC", question).strip().split())
    text = text[: TITLE_MAX_LENGTH - 3]
    return f"问答：{text or '问答记录'}"


def _question_note_body(saved: _QuestionSave) -> str:
    return "\n\n".join(
        str(paragraph.get("text", "")).strip()
        for paragraph in saved.paragraphs
        if isinstance(paragraph, dict)
    ).strip()


def create_questions_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    load_cloud: Any = load_deepseek,
    model_settings: ModelSettings | None = None,
    generate_cloud: Any = answer_question,
    chat_reply: Any | None = None,
) -> APIRouter:
    """Create the fixed question routes for one workspace and shared ledger."""

    router = APIRouter()
    ledger_dir = Path(usage_dir) if usage_dir is not None else workspace.data_dir
    cloud_store: SummaryUsageStore = open_cloud_ledger(ledger_dir)
    previews = _QuestionPreviewCache()
    saves = _QuestionSaveCache()

    def preview_usage() -> dict[str, Any] | None:
        try:
            return cloud_store.get_usage()
        except SummaryUsageUnavailable:
            return None

    @router.post("/questions/preview")
    def question_preview(payload: QuestionPreviewRequest) -> dict[str, Any]:
        found = find_question_sources(
            workspace,
            payload.question,
            keywords=payload.keywords,
            include_private=payload.include_private,
            kind=payload.kind,
            entry_id=payload.entry_id,
        )
        sources = [_public_source(item) for item in found]
        usage_snapshot = preview_usage()
        profile = _try_load_profile(lambda: select_profile(model_settings, "question", payload.profile_id, load_cloud))

        preview_id: str | None = None
        if profile is not None and sources and usage_snapshot is not None:
            preview = _QuestionPreview(
                preview_id=str(uuid.uuid4()),
                question=payload.question,
                sources=tuple(dict(source) for source in sources),
                fingerprint=profile.fingerprint,
                created_at=time.monotonic(),
                profile_id=payload.profile_id,
                redact=payload.redact,
            )
            previews.add(preview)
            preview_id = preview.preview_id

        return {
            "preview_id": preview_id,
            "question": redact_text(payload.question, payload.redact),
            "sources": [
                redact_source(source, payload.redact) for source in sources
            ],
            "provider": profile.provider if profile else SUMMARY_CLOUD_PROVIDER,
            "model": profile.model if profile else DEEPSEEK_MODEL,
            "endpoint": profile.url if profile else SUMMARY_CLOUD_ENDPOINT,
            "estimated_points": profile.reservation if profile else RESERVATION_MICROUSD,
            "usage": usage_snapshot,
            "configured": profile is not None,
        }

    @router.post("/questions/generate")
    def question_generate(payload: QuestionGenerateRequest) -> dict[str, Any]:
        preview = previews.take(payload.preview_id)
        if preview is None:
            _fail(410, "QUESTION_PREVIEW_EXPIRED")
        selected = _select_sources(preview.sources, payload.source_ids)

        def check() -> DeepSeekProfile:
            profile = _load_profile(lambda: select_profile(model_settings, "question", preview.profile_id, load_cloud))
            if profile.fingerprint != preview.fingerprint:
                _fail(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
            _check_sources(workspace, selected)
            return profile

        def invoke(
            profile: DeepSeekProfile, send_guard: SendGuard
        ) -> DeepSeekResult:
            return generate_cloud(
                profile,
                redact_text(preview.question, preview.redact),
                [
                    _outgoing_source(source, preview.redact)
                    for source in selected
                ],
                send_guard=send_guard,
            )

        result, usage_snapshot = run_cloud_request(
            workspace, cloud_store, preview.preview_id, check, invoke,
            workflow="question", source_ids=tuple(source["entry_id"] for source in selected),
        )

        # The actual charge is already settled.  A source that changed while
        # the provider was answering must not be shown, but it is not refunded.
        with workspace.lock:
            _check_sources(workspace, selected)

        answer = _parse_answer(getattr(result, "text", None), selected)
        save_id: str | None = None
        if not answer["insufficient"]:
            save_id = str(uuid.uuid4())
            saves.add(_QuestionSave(
                save_id=save_id,
                question=preview.question,
                paragraphs=tuple(
                    dict(paragraph) for paragraph in answer["paragraphs"]
                ),
                sources=tuple(dict(source) for source in selected),
                created_at=time.monotonic(),
            ))
        return {
            **answer,
            "save_id": save_id,
            "sources": list(selected),
            "usage": usage_snapshot,
        }

    @router.post("/questions/save-note")
    def question_save_note(payload: QuestionSaveNoteRequest) -> dict[str, Any]:
        # Keep the one-shot token until the database (including vault publication)
        # commits. The workspace RLock serializes competing saves of the same reply.
        with workspace.lock:
            saved = saves.get(payload.save_id)
            if saved is None:
                _fail(410, "QUESTION_SAVE_EXPIRED")
            with write_transaction(workspace) as connection:
                for source in saved.sources:
                    _check_source(connection, source)
                    if _forgotten_overlap(
                        connection,
                        str(source["entry_id"]),
                        int(source["version"]),
                        int(source["start"]),
                        int(source["end"]),
                    ):
                        _fail(409, "QUESTION_SOURCE_CHANGED")
                body = _question_note_body(saved)
                if not body:
                    _fail(409, "QUESTION_INVALID_RESPONSE")
                try:
                    entry = EntryCreate(
                        kind="note",
                        title=_question_note_title(saved.question),
                        body=body,
                        private=True,
                        privacy_level="private",
                    )
                except ValidationError:
                    _fail(409, "QUESTION_INVALID_RESPONSE")
                created = insert_entry(connection, entry, source_snapshots=saved.sources)
            saves.discard(payload.save_id)
            return created

    @router.post("/questions/cancel")
    def question_cancel(payload: QuestionTicketRequest) -> dict[str, bool]:
        return {"canceled": previews.take(payload.preview_id) is not None}

    from conversations import install_chat

    install_chat(
        router,
        workspace,
        cloud_store,
        model_settings,
        load_cloud,
        reply=chat_reply,
    )
    return router
