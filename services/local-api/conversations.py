"""Multi-turn plain and library conversations over the fixed cloud workflow.

Threads are stored in the workspace database as private local history.  A preview
freezes the exact question, the exact recent context that may be sent, the
current selected library excerpts, the profile fingerprint and the thread
version.  Generation consumes that one-time ticket, rechecks the thread, every
historical source and every current source under the workspace lock before the
reservation and again after the TLS handshake, and inserts the new turn in one
write transaction that repeats the same checks.

Plain conversations never retrieve or send library excerpts.  Library
conversations only accept normal, active, unchanged sources.  If any excerpt
used by an earlier turn has since changed, been trashed, been forgotten or had
its privacy tightened, the thread is blocked: it cannot continue and the stored
derived answers, citations and excerpts are no longer shown.
"""

from __future__ import annotations

import json
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass
from typing import Any, Literal, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    field_validator,
    model_validator,
)

from cloud_workflow import (
    SUMMARY_CLOUD_ENDPOINT,
    SUMMARY_CLOUD_PROVIDER,
    run_cloud_request,
)
from entries import (
    TITLE_MAX_LENGTH,
    EntryCreate,
    Workspace,
    insert_entry,
    read_connection,
    utc_now,
    write_transaction,
)
from memory_candidates import _forgotten_overlap
from model_settings import ModelSettings, select_profile
from question_search import find_question_sources
from questions import (
    _check_source,
    _load_profile,
    _outgoing_source,
    _parse_answer,
    _public_source,
    _select_sources,
    _try_load_profile,
)
from redaction import redact_source, redact_text
from relationships import UUID_PATTERN
from summary_deepseek import (
    DEEPSEEK_MODEL,
    RESERVATION_MICROUSD,
    DeepSeekResult,
    SendGuard,
    chat_reply,
    web_source_labels,
)
from summary_usage import SummaryUsageStore, SummaryUsageUnavailable

CHAT_CONTEXT_TURN_LIMIT = 3
CHAT_CONTEXT_CHAR_LIMIT = 4_000
CHAT_PREVIEW_CACHE_LIMIT = 128
CHAT_PREVIEW_TTL_SECONDS = 300.0


@dataclass(frozen=True)
class _ChatPreview:
    preview_id: str
    mode: str
    thread_id: str
    new_thread: bool
    expected_version: tuple[int, int] | None
    question: str
    sources: tuple[dict[str, Any], ...]
    context: tuple[dict[str, str], ...]
    fingerprint: str
    created_at: float
    profile_id: str | None
    redact: bool
    web: bool = False


class _ChatPreviewCache:
    """Pending and in-flight chat previews with one-time consumption."""

    def __init__(self) -> None:
        self._pending: dict[str, _ChatPreview] = {}
        self._active: dict[str, str] = {}
        self._lock = threading.Lock()

    def _purge(self, now: float) -> None:
        expired = [
            preview_id
            for preview_id, preview in self._pending.items()
            if now - preview.created_at > CHAT_PREVIEW_TTL_SECONDS
        ]
        for preview_id in expired:
            self._pending.pop(preview_id, None)

    def add(self, preview: _ChatPreview) -> None:
        with self._lock:
            self._purge(preview.created_at)
            if len(self._pending) >= CHAT_PREVIEW_CACHE_LIMIT:
                del self._pending[next(iter(self._pending))]
            self._pending[preview.preview_id] = preview

    def begin(self, preview_id: str) -> _ChatPreview | None:
        with self._lock:
            self._purge(time.monotonic())
            preview = self._pending.pop(preview_id, None)
            if preview is not None:
                self._active[preview_id] = ""
            return preview

    def cancel(self, preview_id: str) -> bool:
        with self._lock:
            self._purge(time.monotonic())
            return self._pending.pop(preview_id, None) is not None

    def append_progress(self, preview_id: str, text: str) -> None:
        with self._lock:
            if preview_id in self._active:
                self._active[preview_id] += text

    def progress(self, preview_id: str) -> str | None:
        with self._lock:
            self._purge(time.monotonic())
            if preview_id in self._active:
                return self._active[preview_id]
            if preview_id in self._pending:
                return ""
            return None

    def finish(self, preview_id: str) -> None:
        with self._lock:
            self._active.pop(preview_id, None)


_OP_FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "list": (frozenset(), frozenset()),
    "read": (frozenset({"id"}), frozenset({"id"})),
    "delete": (frozenset({"id"}), frozenset({"id"})),
    "preview": (
        frozenset({
            "mode", "id", "question", "keywords", "kind", "entry_id",
            "profile_id", "history", "redact", "web",
        }),
        frozenset({"mode", "question", "history"}),
    ),
    "cancel": (frozenset({"preview_id"}), frozenset({"preview_id"})),
    "generate": (
        frozenset({"preview_id", "source_ids", "stream"}),
        frozenset({"preview_id", "source_ids", "stream"}),
    ),
    "progress": (frozenset({"preview_id"}), frozenset({"preview_id"})),
    "save_note": (frozenset({"id", "index"}), frozenset({"id", "index"})),
}


class ChatRequest(BaseModel):
    """One chat operation; unknown or op-inappropriate fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    op: Literal[
        "list", "read", "delete", "preview", "cancel", "generate", "progress", "save_note",
    ]
    id: StrictStr | None = Field(default=None, max_length=36)
    index: StrictInt | None = Field(default=None, ge=0)
    mode: Literal["plain", "library"] | None = None
    question: StrictStr | None = None
    keywords: StrictStr | None = None
    kind: Literal["journal", "note"] | None = None
    entry_id: StrictStr | None = Field(default=None, max_length=36)
    web: StrictBool = False
    profile_id: StrictStr | None = Field(default=None, max_length=36)
    history: StrictBool | None = None
    redact: StrictBool = True
    preview_id: StrictStr | None = Field(default=None, max_length=36)
    source_ids: list[StrictStr] | None = None
    stream: StrictBool | None = None

    @model_validator(mode="before")
    @classmethod
    def _shape(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        op = data.get("op")
        if op not in _OP_FIELDS:
            raise ValueError("invalid op")
        allowed, required = _OP_FIELDS[op]
        keys = set(data) - {"op"}
        if keys - allowed:
            raise ValueError("unexpected field")
        if required - keys:
            raise ValueError("missing field")
        return data

    @model_validator(mode="after")
    def _required_values(self) -> "ChatRequest":
        if self.op in ("read", "delete") and self.id is None:
            raise ValueError("id is required")
        if self.op == "preview":
            if self.mode is None or self.question is None or self.history is None:
                raise ValueError("mode, question and history are required")
        if self.op in ("cancel", "progress", "generate") and self.preview_id is None:
            raise ValueError("preview_id is required")
        if self.op == "generate" and (self.source_ids is None or self.stream is None):
            raise ValueError("source_ids and stream are required")
        if self.op == "save_note" and (self.id is None or self.index is None):
            raise ValueError("id and index are required")
        return self

    @field_validator("id", "preview_id", "entry_id")
    @classmethod
    def _validate_uuid(cls, value: str | None) -> str | None:
        if value is not None and UUID_PATTERN.fullmatch(value) is None:
            raise ValueError("must be a canonical UUID")
        return value

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.strip():
            raise ValueError("question must not be blank")
        if len(value) > 500:
            raise ValueError("question is too long")
        return value

    @field_validator("keywords")
    @classmethod
    def _validate_keywords(cls, value: str | None) -> str | None:
        if value is not None and len(value) > 128:
            raise ValueError("keywords are too long")
        return value


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _decode_list(raw: Any) -> list[dict[str, Any]]:
    try:
        value = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        _fail(409, "CHAT_THREAD_INVALID")
    if not isinstance(value, list) or any(not isinstance(item, dict) for item in value):
        _fail(409, "CHAT_THREAD_INVALID")
    return value


def _dump_list(value: list[dict[str, Any]]) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _load_turns(connection: Any, thread_id: str) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT seq, mode, question, answer, model, created_at, sources, paragraphs "
        "FROM chat_turns WHERE thread_id = ? ORDER BY seq ASC",
        (thread_id,),
    ).fetchall()
    return [
        {
            "seq": int(row["seq"]),
            "mode": str(row["mode"]),
            "question": str(row["question"]),
            "answer": str(row["answer"]),
            "model": str(row["model"]),
            "created_at": str(row["created_at"]),
            "sources": _decode_list(row["sources"]),
            "paragraphs": _decode_list(row["paragraphs"]),
        }
        for row in rows
    ]


def _read_turns(workspace: Workspace, thread_id: str) -> list[dict[str, Any]]:
    with read_connection(workspace) as connection:
        return _load_turns(connection, thread_id)


def _thread_mode(turns: list[dict[str, Any]]) -> str:
    modes = {str(turn["mode"]) for turn in turns}
    if len(modes) != 1:
        _fail(409, "CHAT_THREAD_INVALID")
    return modes.pop()


def _thread_state(connection: Any, thread_id: str) -> tuple[int, int]:
    row = connection.execute(
        "SELECT COUNT(*) AS count, COALESCE(MAX(seq), 0) AS max_seq "
        "FROM chat_turns WHERE thread_id = ?",
        (thread_id,),
    ).fetchone()
    if row is None:
        return 0, 0
    return int(row["count"]), int(row["max_seq"])


def _turn_sources(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for turn in turns:
        for source in turn["sources"]:
            if isinstance(source, dict):
                sources.append(source)
    return sources


def _check_chat_sources(
    connection: Any,
    sources: list[dict[str, Any]],
    *,
    blocked_code: str | None = None,
) -> None:
    """Require normal, active, unchanged sources.

    All sources additionally reject ranges tied to a forgotten memory.
    ``blocked_code`` maps every historical-source failure to one stable code so
    a previously used excerpt can never continue a thread.
    """

    for source in sources:
        if not isinstance(source, dict):
            _fail(409, blocked_code or "CHAT_THREAD_BLOCKED")
        if source.get("private"):
            if blocked_code is not None:
                _fail(409, blocked_code)
            _fail(403, "QUESTION_SOURCE_PRIVATE")
        try:
            _check_source(connection, source)
            forgotten = _forgotten_overlap(
                connection,
                str(source["entry_id"]),
                int(source["version"]),
                int(source["start"]),
                int(source["end"]),
            )
            if forgotten:
                _fail(409, blocked_code or "CHAT_THREAD_BLOCKED")
        except HTTPException:
            if blocked_code is not None:
                _fail(409, blocked_code)
            raise
        except (KeyError, TypeError, ValueError):
            _fail(409, blocked_code or "CHAT_THREAD_BLOCKED")


def _blocked_in_connection(connection: Any, turns: list[dict[str, Any]]) -> bool:
    if any((t["mode"] == "library") != bool(t["sources"]) for t in turns):
        return True
    sources = _turn_sources(turns)
    if not sources:
        return False
    try:
        _check_chat_sources(connection, sources, blocked_code="CHAT_THREAD_BLOCKED")
    except HTTPException:
        return True
    return False


def _note_title(question: str) -> str:
    """Mirror the desktop note title derived from the stored question."""

    text = " ".join(unicodedata.normalize("NFC", question).strip().split())
    text = text[: TITLE_MAX_LENGTH - 3]
    return f"对话：{text or '问答记录'}"


def _note_body(turn: dict[str, Any]) -> str:
    """Mirror the desktop answer body derived from the stored turn."""

    paragraphs = [
        str(paragraph.get("text", "")).strip()
        for paragraph in turn["paragraphs"]
        if isinstance(paragraph, dict)
    ]
    text = "\n\n".join(paragraph for paragraph in paragraphs if paragraph)
    return (text or str(turn["answer"])).strip()


def _save_chat_note(workspace: Workspace, thread_id: str, index: int) -> dict[str, Any]:
    """Create one private note from an authoritative stored chat turn.

    The whole operation runs in one write transaction: the thread is reloaded,
    every source used by this and earlier turns is revalidated, the note and its
    inherited source links are inserted, and the search projection is synced.
    """

    with write_transaction(workspace) as connection:
        turns = _load_turns(connection, thread_id)
        if not turns:
            _fail(404, "CHAT_THREAD_NOT_FOUND")
        if index >= len(turns):
            _fail(404, "CHAT_TURN_NOT_FOUND")
        if _blocked_in_connection(connection, turns):
            _fail(409, "CHAT_THREAD_BLOCKED")

        body = _note_body(turns[index])
        if not body:
            _fail(422, "CHAT_NOTE_EMPTY")
        try:
            payload = EntryCreate(
                kind="note",
                title=_note_title(turns[index]["question"]),
                body=body,
                private=True,
                privacy_level="private",
            )
        except ValidationError:
            _fail(409, "CHAT_THREAD_INVALID")

        source_snapshots = tuple(
            source for turn in turns[:index + 1] for source in turn["sources"]
        )
        return insert_entry(connection, payload, source_snapshots=source_snapshots)


def _context(turns: list[dict[str, Any]], history: bool) -> tuple[dict[str, str], ...]:
    """Return the exact recent context, newest turns first until the cap."""

    if not history:
        return ()
    selected: list[dict[str, str]] = []
    total = 0
    for turn in reversed(turns[-CHAT_CONTEXT_TURN_LIMIT:]):
        question = str(turn["question"])
        answer = str(turn["answer"])
        size = len(question) + len(answer)
        if total + size > CHAT_CONTEXT_CHAR_LIMIT:
            break
        selected.append({"question": question, "answer": answer})
        total += size
    selected.reverse()
    return tuple(selected)


def _read_thread(workspace: Workspace, thread_id: str) -> dict[str, Any]:
    with read_connection(workspace) as connection:
        turns = _load_turns(connection, thread_id)
        if not turns:
            _fail(404, "CHAT_THREAD_NOT_FOUND")
        mode = _thread_mode(turns)
        blocked = _blocked_in_connection(connection, turns)
    return {
        "id": thread_id,
        "mode": mode,
        "turns": [
            {
                "question": turn["question"],
                "answer": "" if blocked else turn["answer"],
                "model": turn["model"],
                "created_at": turn["created_at"],
                "sources": [] if blocked else turn["sources"],
                "paragraphs": [] if blocked else turn["paragraphs"],
                "blocked": blocked,
            }
            for turn in turns
        ],
    }


def _check_thread_current(connection: Any, preview: _ChatPreview) -> None:
    state = _thread_state(connection, preview.thread_id)
    if preview.new_thread:
        if state != (0, 0):
            _fail(409, "CHAT_THREAD_CHANGED")
        return
    if state == (0, 0):
        _fail(404, "CHAT_THREAD_NOT_FOUND")
    if state != preview.expected_version:
        _fail(409, "CHAT_THREAD_CHANGED")
    row = connection.execute(
        "SELECT mode FROM chat_turns WHERE thread_id = ? LIMIT 1",
        (preview.thread_id,),
    ).fetchone()
    if row is None:
        _fail(409, "CHAT_THREAD_CHANGED")
    if str(row["mode"]) != preview.mode:
        _fail(409, "CHAT_MODE_MISMATCH")


def _redact_context(
    context: tuple[dict[str, str], ...] | list[dict[str, str]], enabled: bool,
) -> list[dict[str, str]]:
    return [
        {
            "question": redact_text(item["question"], enabled),
            "answer": redact_text(item["answer"], enabled),
        }
        for item in context
    ]


def install_chat(
    router: APIRouter,
    workspace: Workspace,
    cloud_store: SummaryUsageStore,
    model_settings: ModelSettings | None,
    load_cloud: Any,
    *,
    reply: Any = None,
) -> None:
    """Install the fixed ``POST /questions/chat`` operation set."""

    generate_cloud = reply if reply is not None else chat_reply
    previews = _ChatPreviewCache()

    def usage_snapshot() -> dict[str, Any] | None:
        try:
            return cloud_store.get_usage()
        except SummaryUsageUnavailable:
            return None

    def list_threads() -> dict[str, Any]:
        with read_connection(workspace) as connection:
            rows = connection.execute(
                "SELECT t.thread_id AS thread_id, MIN(t.mode) AS mode, "
                "COUNT(*) AS count, MAX(t.created_at) AS updated_at, "
                "(SELECT q.question FROM chat_turns q WHERE q.thread_id = t.thread_id "
                " ORDER BY q.seq ASC LIMIT 1) AS title "
                "FROM chat_turns t GROUP BY t.thread_id "
                "ORDER BY updated_at DESC, thread_id ASC"
            ).fetchall()
        return {
            "threads": [
                {
                    "id": str(row["thread_id"]),
                    "mode": str(row["mode"]),
                    "title": str(row["title"]),
                    "updated_at": str(row["updated_at"]),
                    "count": int(row["count"]),
                }
                for row in rows
            ]
        }

    def read_thread(thread_id: str) -> dict[str, Any]:
        return _read_thread(workspace, thread_id)

    def delete_thread(thread_id: str) -> dict[str, bool]:
        with write_transaction(workspace) as connection:
            connection.execute("DELETE FROM chat_turns WHERE thread_id = ?", (thread_id,))
        return {"ok": True}

    def preview(payload: ChatRequest) -> dict[str, Any]:
        mode = payload.mode
        assert mode is not None and payload.history is not None
        question = payload.question
        assert question is not None
        keywords = payload.keywords or ""
        # Searched pages can only be cited in a plain answer; a library answer
        # is validated against the caller's own source ids.
        web = bool(payload.web) and mode == "plain"

        turns: list[dict[str, Any]] = []
        expected_version: tuple[int, int] | None = None
        if payload.id is not None:
            with read_connection(workspace) as connection:
                turns = _load_turns(connection, payload.id)
                if not turns:
                    _fail(404, "CHAT_THREAD_NOT_FOUND")
                if _thread_mode(turns) != mode:
                    _fail(409, "CHAT_MODE_MISMATCH")
                if _blocked_in_connection(connection, turns):
                    _fail(409, "CHAT_THREAD_BLOCKED")
                expected_version = _thread_state(connection, payload.id)
            thread_id = payload.id
            new_thread = False
        else:
            thread_id = str(uuid.uuid4())
            new_thread = True

        context = _context(turns, payload.history)
        if mode == "plain":
            sources: list[dict[str, Any]] = []
        else:
            found = find_question_sources(
                workspace,
                question,
                keywords=keywords,
                include_private=False,
                kind=payload.kind,
                entry_id=payload.entry_id,
            )
            with read_connection(workspace) as connection:
                sources = [
                    _public_source(item) for item in found
                    if not _forgotten_overlap(
                        connection, item["entry_id"], item["version"], item["start"], item["end"],
                    )
                ]
            if any(source.get("private") for source in sources):
                _fail(403, "QUESTION_SOURCE_PRIVATE")

        usage = usage_snapshot()
        profile = _try_load_profile(
            lambda: select_profile(model_settings, "question", payload.profile_id, load_cloud)
        )
        configured = profile is not None
        redact = payload.redact
        preview_id: str | None = None
        if profile is not None and usage is not None and (mode == "plain" or bool(sources)):
            ticket = _ChatPreview(
                preview_id=str(uuid.uuid4()),
                mode=mode,
                thread_id=thread_id,
                new_thread=new_thread,
                expected_version=expected_version,
                question=question,
                sources=tuple(dict(source) for source in sources),
                context=context,
                fingerprint=profile.fingerprint,
                created_at=time.monotonic(),
                profile_id=payload.profile_id,
                redact=redact, web=web,
            )
            previews.add(ticket)
            preview_id = ticket.preview_id

        return {
            "preview_id": preview_id,
            "question": redact_text(question, redact),
            "model": profile.model if profile is not None else DEEPSEEK_MODEL,
            "provider": profile.provider if profile is not None else SUMMARY_CLOUD_PROVIDER,
            "endpoint": profile.url if profile is not None else SUMMARY_CLOUD_ENDPOINT,
            "estimated_points": profile.reservation if profile is not None else RESERVATION_MICROUSD,
            "usage": usage,
            "configured": configured,
            "sources": [
                redact_source(source, redact) for source in sources
            ],
            "context": _redact_context(context, redact),
        }

    def generate(payload: ChatRequest) -> dict[str, Any]:
        assert payload.preview_id is not None and payload.source_ids is not None
        assert payload.stream is not None
        ticket = previews.begin(payload.preview_id)
        if ticket is None:
            _fail(410, "CHAT_PREVIEW_EXPIRED")
        try:
            if ticket.mode == "library" and payload.stream:
                _fail(422, "CHAT_STREAM_NOT_ALLOWED")

            if ticket.mode == "plain":
                if payload.source_ids:
                    _fail(422, "CHAT_SOURCE_NOT_ALLOWED")
                selected: list[dict[str, Any]] = []
            else:
                if not payload.source_ids:
                    _fail(422, "CHAT_SELECTION_INVALID")
                try:
                    selected = _select_sources(ticket.sources, payload.source_ids)
                except HTTPException as error:
                    if error.detail == "QUESTION_SELECTION_INVALID":
                        _fail(422, "CHAT_SELECTION_INVALID")
                    raise

            previous_turns = _read_turns(workspace, ticket.thread_id)
            if ticket.new_thread and previous_turns:
                _fail(409, "CHAT_THREAD_CHANGED")
            if not ticket.new_thread and not previous_turns:
                _fail(404, "CHAT_THREAD_NOT_FOUND")
            if previous_turns and _thread_mode(previous_turns) != ticket.mode:
                _fail(409, "CHAT_MODE_MISMATCH")
            previous_sources = _turn_sources(previous_turns)
            source_ids = tuple(dict.fromkeys(
                str(source["entry_id"]) for source in (*selected, *previous_sources)
            ))

            def progress(text: str) -> None:
                if isinstance(text, str):
                    previews.append_progress(ticket.preview_id, text)

            delta = progress if (ticket.mode == "plain" and payload.stream) else None

            def check() -> Any:
                profile = _load_profile(
                    lambda: select_profile(model_settings, "question", ticket.profile_id, load_cloud)
                )
                if profile.fingerprint != ticket.fingerprint:
                    _fail(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
                with read_connection(workspace) as connection:
                    _check_thread_current(connection, ticket)
                    if ticket.mode == "library":
                        _check_chat_sources(connection, selected)
                        _check_chat_sources(
                            connection, previous_sources, blocked_code="CHAT_THREAD_BLOCKED",
                        )
                return profile

            profile_holder: dict[str, Any] = {}

            def invoke(profile: Any, send_guard: SendGuard) -> DeepSeekResult:
                profile_holder["profile"] = profile
                kwargs: dict[str, Any] = {"send_guard": send_guard}
                if delta is not None:
                    kwargs["on_delta"] = delta
                if ticket.web:
                    # Only the real transport knows how to ask for a search;
                    # injected replies keep their previous signature.
                    kwargs["web"] = True
                return generate_cloud(
                    profile,
                    redact_text(ticket.question, ticket.redact),
                    _redact_context(ticket.context, ticket.redact),
                    [
                        _outgoing_source(source, ticket.redact)
                        for source in selected
                    ],
                    **kwargs,
                )

            result, _usage = run_cloud_request(
                workspace,
                cloud_store,
                ticket.preview_id,
                check,
                invoke,
                workflow="library_chat" if ticket.mode == "library" else "chat",
                source_ids=source_ids,
            )

            with write_transaction(workspace) as connection:
                # Write-transaction recheck: a thread or source change since the
                # preview must never be persisted under an older ticket.
                _check_thread_current(connection, ticket)
                if ticket.mode == "library":
                    _check_chat_sources(connection, selected)
                    _check_chat_sources(
                        connection, previous_sources, blocked_code="CHAT_THREAD_BLOCKED",
                    )

                if ticket.mode == "plain":
                    text = getattr(result, "text", None)
                    if not isinstance(text, str) or not text.strip():
                        _fail(409, "CHAT_INVALID_RESPONSE")
                    answer = text.strip()
                    searched = getattr(result, "sources", ())
                    labels = web_source_labels(searched) if searched else ""
                    if labels:
                        # The searched pages are part of the answer, so history
                        # keeps them without a schema change.
                        answer = f"{answer}\n\n联网来源\n{labels}"
                    paragraphs: list[dict[str, Any]] = []
                    stored_sources: list[dict[str, Any]] = []
                else:
                    try:
                        parsed = _parse_answer(getattr(result, "text", None), selected)
                    except HTTPException as error:
                        if error.detail == "QUESTION_CITATION_INVALID":
                            _fail(422, "CHAT_CITATION_INVALID")
                        if error.detail == "QUESTION_INVALID_RESPONSE":
                            _fail(409, "CHAT_INVALID_RESPONSE")
                        raise
                    stored_sources = [dict(source) for source in selected]
                    if parsed["insufficient"]:
                        answer = ""
                        paragraphs = []
                    else:
                        paragraphs = parsed["paragraphs"]
                        answer = "\n\n".join(
                            str(paragraph["text"]) for paragraph in paragraphs
                        )

                seq = _thread_state(connection, ticket.thread_id)[1] + 1
                profile = profile_holder.get("profile")
                model = str(getattr(profile, "model", DEEPSEEK_MODEL))
                connection.execute(
                    "INSERT INTO chat_turns "
                    "(thread_id, seq, mode, question, answer, model, created_at, sources, paragraphs) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ticket.thread_id,
                        seq,
                        ticket.mode,
                        ticket.question,
                        answer,
                        model,
                        utc_now(),
                        _dump_list(stored_sources),
                        _dump_list(paragraphs),
                    ),
                )

            return _read_thread(workspace, ticket.thread_id)
        finally:
            previews.finish(ticket.preview_id)

    @router.post("/questions/chat")
    def question_chat(payload: ChatRequest) -> dict[str, Any]:
        if payload.op == "list":
            return list_threads()
        if payload.op == "read":
            assert payload.id is not None
            return read_thread(payload.id)
        if payload.op == "delete":
            assert payload.id is not None
            return delete_thread(payload.id)
        if payload.op == "preview":
            return preview(payload)
        if payload.op == "cancel":
            assert payload.preview_id is not None
            previews.cancel(payload.preview_id)
            return {"ok": True}
        if payload.op == "generate":
            return generate(payload)
        if payload.op == "save_note":
            assert payload.id is not None and payload.index is not None
            return _save_chat_note(workspace, payload.id, payload.index)
        assert payload.preview_id is not None
        text = previews.progress(payload.preview_id)
        if text is None:
            _fail(410, "CHAT_PREVIEW_EXPIRED")
        return {"text": text}
