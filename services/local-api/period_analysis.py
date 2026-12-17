"""Analyze the journal over one date range and keep the result locally.

``/period-analyses`` previews and runs one cloud analysis over the journal
entries of a chosen period.  Only the title and a short body excerpt of each
entry leave the machine, private entries are always excluded, and the result is
stored as a ``period_analyses`` row so it can be reread later.

A small background loop performs the same analysis automatically once every
seven days while the app runs (``analysis_settings``).  Missed windows are not
back-filled; the next eligible run covers the most recent seven days.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from cloud_workflow import open_cloud_ledger, run_cloud_request
from entries import VISIBLE_ENTRY, Workspace, read_connection, utc_now, write_transaction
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
    load_deepseek,
    period_analysis,
)
from summary_usage import SummaryUsageStore, SummaryUsageUnavailable

DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ENTRY_LIMIT = 120
ENTRY_EXCERPT_LIMIT = 400
TOTAL_CHARACTER_LIMIT = 12_000
MAX_SUMMARY_CHARACTERS = 4_000
MAX_THEME_CHARACTERS = 80
MAX_QUESTION_CHARACTERS = 120
THEME_LIMIT = 5
QUESTION_LIMIT = 3
ANALYSIS_LIST_LIMIT = 200
AUTO_INTERVAL_DAYS = 7
AUTO_CHECK_SECONDS = 300.0
OUTPUT_TOKEN_ESTIMATE = 1_000

_WHITESPACE = " \t\r\n"


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _parse_date(raw: str) -> date:
    if not DATE_PATTERN.fullmatch(raw):
        _fail(422, "ANALYSIS_RANGE_INVALID")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        _fail(422, "ANALYSIS_RANGE_INVALID")


def _validated_range(start: str, end: str) -> tuple[date, date]:
    first = _parse_date(start)
    last = _parse_date(end)
    if first > last or (last - first).days > 366:
        _fail(422, "ANALYSIS_RANGE_INVALID")
    return first, last


def create_period_analysis_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS period_analyses (
            id TEXT PRIMARY KEY,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            title TEXT NOT NULL,
            body TEXT NOT NULL,
            themes TEXT NOT NULL,
            questions TEXT NOT NULL,
            sources TEXT NOT NULL,
            model TEXT NOT NULL,
            profile_id TEXT,
            automatic INTEGER NOT NULL DEFAULT 0 CHECK (automatic IN (0, 1)),
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS analysis_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            auto INTEGER NOT NULL DEFAULT 1 CHECK (auto IN (0, 1)),
            last_run TEXT,
            last_status TEXT,
            last_error TEXT
        )
        """
    )
    connection.execute("INSERT OR IGNORE INTO analysis_settings (id) VALUES (1)")


@dataclass(frozen=True)
class _Source:
    entry_id: str
    version: int
    date: str
    title: str
    body: str


def _sources(workspace: Workspace, start: date, end: date) -> tuple[list[_Source], int]:
    """Return the exact non-private journal snapshots for one closed range."""

    with read_connection(workspace) as connection:
        rows = connection.execute(
            "SELECT id, version, event_date, title, body, is_private FROM entries "
            "WHERE kind = 'journal' AND " + VISIBLE_ENTRY + " "
            "AND event_date BETWEEN ? AND ? "
            "ORDER BY event_date ASC, id ASC LIMIT ?",
            (start.isoformat(), end.isoformat(), ENTRY_LIMIT),
        ).fetchall()
        sources: list[_Source] = []
        seen_private = 0
        for row in rows:
            entry_id = str(row["id"])
            if entry_privacy(connection, entry_id, bool(row["is_private"])) != "normal":
                seen_private += 1
                continue
            body = str(row["body"]).strip(_WHITESPACE)
            if not body:
                continue
            sources.append(
                _Source(
                    entry_id=entry_id,
                    version=int(row["version"]),
                    date=str(row["event_date"]),
                    title=redact_text(str(row["title"])).strip(),
                    body=redact_text(body[:ENTRY_EXCERPT_LIMIT]).strip(),
                )
            )
        if len(sources) > ENTRY_LIMIT:
            sources = sources[:ENTRY_LIMIT]
    return sources, seen_private


def _payload_text(sources: list[_Source]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    remaining = TOTAL_CHARACTER_LIMIT
    for index, source in enumerate(sources, start=1):
        body = source.body
        if remaining <= 0:
            break
        if len(body) > remaining:
            body = body[:remaining]
        entries.append(
            {
                "index": index,
                "date": source.date,
                "title": source.title,
                "body": body,
            }
        )
        remaining -= len(body)
    return entries


def _estimate_microusd(profile: DeepSeekProfile | None, characters: int) -> int:
    if profile is None:
        return RESERVATION_MICROUSD
    if profile.input_price == 0 and profile.output_price == 0:
        return 0
    tokens = max(1, characters) + OUTPUT_TOKEN_ESTIMATE
    return max(1, (tokens * profile.input_price) // 1_000)


def _display(sources: list[_Source]) -> list[dict[str, str]]:
    return [
        {"entry_id": source.entry_id, "date": source.date, "title": source.title}
        for source in sources
    ]


def _usage(store: SummaryUsageStore) -> dict[str, Any] | None:
    try:
        return store.get_usage()
    except SummaryUsageUnavailable:
        return None


def _load_profile(
    load_cloud: Any, model_settings: ModelSettings | None, profile_id: str | None
) -> DeepSeekProfile:
    try:
        return select_profile(model_settings, "analysis", profile_id, load_cloud)
    except DeepSeekConfigError:
        _fail(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")


class _InvalidResponse(Exception):
    pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _InvalidResponse()
        result[key] = value
    return result


def _reject_constant(_value: str) -> Any:
    raise _InvalidResponse()


def _strip_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        first_break = stripped.find("\n")
        if first_break != -1:
            stripped = stripped[first_break + 1 :]
        if stripped.endswith("```"):
            stripped = stripped[:-3]
    return stripped.strip()


def _parse_analysis(
    text: Any, entry_count: int
) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    stripped = _strip_fence(text)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end <= start:
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    try:
        document = json.loads(
            stripped[start : end + 1],
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (_InvalidResponse, ValueError, RecursionError):
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    if not isinstance(document, dict) or "summary" not in document:
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    if set(document) - {"summary", "themes", "questions", "cited"}:
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    summary = document.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    summary = summary.strip()
    if len(summary) > MAX_SUMMARY_CHARACTERS:
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    themes = _string_list(document.get("themes"), THEME_LIMIT, MAX_THEME_CHARACTERS)
    questions = _string_list(
        document.get("questions"), QUESTION_LIMIT, MAX_QUESTION_CHARACTERS
    )
    cited = _cited(document.get("cited"), entry_count)
    return {"summary": summary, "themes": themes, "questions": questions, "cited": cited}


def _string_list(value: Any, limit: int, max_characters: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > limit:
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            _fail(409, "ANALYSIS_INVALID_RESPONSE")
        trimmed = item.strip()
        if not trimmed or len(trimmed) > max_characters:
            _fail(409, "ANALYSIS_INVALID_RESPONSE")
        result.append(trimmed)
    return result


def _cited(value: Any, entry_count: int) -> list[int]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > 12:
        _fail(409, "ANALYSIS_INVALID_RESPONSE")
    result: list[int] = []
    for item in value:
        if not isinstance(item, int) or isinstance(item, bool):
            _fail(409, "ANALYSIS_INVALID_RESPONSE")
        if item < 1 or item > entry_count or item in result:
            _fail(409, "ANALYSIS_INVALID_RESPONSE")
        result.append(item)
    return result


def _title(start: date, end: date) -> str:
    return f"{start.isoformat()} 至 {end.isoformat()}"


def _insert_analysis(
    workspace: Workspace,
    *,
    start: date,
    end: date,
    summary: str,
    themes: list[str],
    questions: list[str],
    cited: list[int],
    sources: list[_Source],
    model: str,
    profile_id: str | None,
    automatic: bool,
) -> dict[str, Any]:
    analysis_id = str(uuid.uuid4())
    chosen = [sources[index - 1] for index in cited]
    body = summary
    if themes:
        body += "\n\n**反复出现的主题**\n" + "\n".join(f"- {item}" for item in themes)
    if questions:
        body += "\n\n**值得继续想的问题**\n" + "\n".join(f"- {item}" for item in questions)
    with write_transaction(workspace) as connection:
        connection.execute(
            "INSERT INTO period_analyses (id, start_date, end_date, title, body, themes, "
            "questions, sources, model, profile_id, automatic, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                analysis_id,
                start.isoformat(),
                end.isoformat(),
                _title(start, end),
                body,
                json.dumps(themes, ensure_ascii=False),
                json.dumps(questions, ensure_ascii=False),
                json.dumps(_display(chosen), ensure_ascii=False),
                model,
                profile_id,
                1 if automatic else 0,
                utc_now(),
            ),
        )
    return {
        "id": analysis_id,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "title": _title(start, end),
        "body": body,
        "themes": themes,
        "questions": questions,
        "sources": _display(chosen),
        "model": model,
        "profile_id": profile_id,
        "automatic": automatic,
        "created_at": utc_now(),
    }


def _run_analysis(
    workspace: Workspace,
    store: SummaryUsageStore,
    *,
    start: date,
    end: date,
    profile: DeepSeekProfile,
    profile_id: str | None,
    automatic: bool,
    generate_cloud: Any,
) -> dict[str, Any] | None:
    """Run one billed analysis; return the stored row or None when empty."""

    sources, _private = _sources(workspace, start, end)
    if not sources:
        return None
    entries = _payload_text(sources)
    if not entries:
        return None

    def check() -> DeepSeekProfile:
        current_sources, _ = _sources(workspace, start, end)
        if [(source.entry_id, source.version) for source in current_sources] != [
            (source.entry_id, source.version) for source in sources
        ]:
            _fail(409, "ANALYSIS_SOURCES_CHANGED")
        return profile

    def invoke(target: DeepSeekProfile, guard: SendGuard) -> DeepSeekResult:
        return generate_cloud(
            target,
            {"start": start.isoformat(), "end": end.isoformat(), "entries": entries},
            send_guard=guard,
        )

    result, _usage = run_cloud_request(
        workspace,
        store,
        str(uuid.uuid4()),
        check,
        invoke,
        workflow="analysis",
        source_ids=tuple(source.entry_id for source in sources),
    )
    parsed = _parse_analysis(getattr(result, "text", None), len(entries))
    return _insert_analysis(
        workspace,
        start=start,
        end=end,
        summary=parsed["summary"],
        themes=parsed["themes"],
        questions=parsed["questions"],
        cited=parsed["cited"],
        sources=sources,
        model=profile.model,
        profile_id=profile_id,
        automatic=automatic,
    )


class AnalysisSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto: bool


class AnalysisPreviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str = Field(min_length=10, max_length=10)
    end: str = Field(min_length=10, max_length=10)
    profile_id: str | None = None


class AnalysisGenerateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str = Field(min_length=10, max_length=10)
    end: str = Field(min_length=10, max_length=10)
    profile_id: str | None = None


def _read_settings(connection: sqlite3.Connection) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM analysis_settings WHERE id = 1").fetchone()
    return {
        "auto": bool(row["auto"]),
        "last_run": row["last_run"],
        "last_status": row["last_status"],
        "last_error": row["last_error"],
    }


def _recent_analyses(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT id, start_date, end_date, title, body, themes, questions, sources, "
        "model, automatic, created_at FROM period_analyses "
        "ORDER BY created_at DESC, id DESC LIMIT ?",
        (ANALYSIS_LIST_LIMIT,),
    ).fetchall()
    return [
        {
            "id": str(row["id"]),
            "start": str(row["start_date"]),
            "end": str(row["end_date"]),
            "title": str(row["title"]),
            "body": str(row["body"]),
            "themes": json.loads(row["themes"]),
            "questions": json.loads(row["questions"]),
            "sources": json.loads(row["sources"]),
            "model": str(row["model"]),
            "automatic": bool(row["automatic"]),
            "created_at": str(row["created_at"]),
        }
        for row in rows
    ]


class PeriodAnalysis:
    """Weekly automatic analysis over the last seven days of journal entries."""

    def __init__(
        self,
        workspace: Workspace,
        settings: ModelSettings,
        usage_dir: Path | str | None = None,
        *,
        generate_cloud: Any = period_analysis,
    ) -> None:
        self.workspace = workspace
        self.settings = settings
        self.ledger = open_cloud_ledger(Path(usage_dir) if usage_dir else workspace.data_dir)
        self.generate_cloud = generate_cloud
        self.stop = threading.Event()
        self.wake = threading.Event()

    @asynccontextmanager
    async def lifespan(self, _app):
        worker = threading.Thread(target=self._loop, name="period-analysis", daemon=True)
        worker.start()
        try:
            yield
        finally:
            self.stop.set()
            self.wake.set()
            worker.join(0.5)

    def _loop(self) -> None:
        while not self.stop.is_set():
            if self.wake.wait(AUTO_CHECK_SECONDS):
                self.wake.clear()
                continue
            try:
                self.run_once()
            except (sqlite3.Error, OSError):
                pass

    def run_once(self) -> None:
        with read_connection(self.workspace) as connection:
            settings = _read_settings(connection)
        if not settings["auto"]:
            return
        last_run = settings["last_run"]
        if isinstance(last_run, str):
            try:
                previous = datetime.fromisoformat(last_run.replace("Z", "+00:00"))
            except ValueError:
                previous = None
            if previous is not None:
                due = previous + timedelta(days=AUTO_INTERVAL_DAYS)
                if datetime.now(previous.tzinfo) < due:
                    return
        end = date.today()
        start = end - timedelta(days=AUTO_INTERVAL_DAYS - 1)
        self._analyze(start, end, automatic=True)

    def _analyze(self, start: date, end: date, *, automatic: bool) -> None:
        try:
            profile = select_profile(self.settings, "analysis", None, load_deepseek)
        except DeepSeekConfigError:
            self._record("profile", "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")
            return
        try:
            if self.ledger.get_usage()["available"] < profile.reservation:
                self._record("budget", "SUMMARY_BUDGET_EXCEEDED")
                return
        except SummaryUsageUnavailable:
            self._record("budget", "SUMMARY_USAGE_UNAVAILABLE")
            return
        try:
            row = _run_analysis(
                self.workspace,
                self.ledger,
                start=start,
                end=end,
                profile=profile,
                profile_id=None,
                automatic=automatic,
                generate_cloud=self.generate_cloud,
            )
        except HTTPException as error:
            self._record("error", str(error.detail))
            return
        except (sqlite3.Error, OSError):
            self._record("error", "ANALYSIS_FAILED")
            return
        if row is None:
            self._record("empty", "没有可分析的日记")
            return
        self._record("ok", None)

    def _record(self, status: str, error: str | None) -> None:
        with write_transaction(self.workspace) as connection:
            connection.execute(
                "UPDATE analysis_settings SET last_run = ?, last_status = ?, "
                "last_error = ? WHERE id = 1",
                (utc_now(), status, error),
            )


def create_period_analysis_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    load_cloud: Any = load_deepseek,
    model_settings: ModelSettings | None = None,
    generate_cloud: Any = period_analysis,
    job: PeriodAnalysis | None = None,
) -> APIRouter:
    """Create the period-analysis routes for one workspace."""

    router = APIRouter(prefix="/period-analyses")
    store = open_cloud_ledger(
        Path(usage_dir) if usage_dir is not None else workspace.data_dir
    )

    def _profile(profile_id: str | None) -> DeepSeekProfile:
        return _load_profile(load_cloud, model_settings, profile_id)

    def preview(payload: AnalysisPreviewRequest) -> dict[str, Any]:
        start, end = _validated_range(payload.start, payload.end)
        sources, private = _sources(workspace, start, end)
        entries = _payload_text(sources)
        characters = sum(len(entry["body"]) for entry in entries)
        try:
            profile = _profile(payload.profile_id)
        except HTTPException:
            profile = None
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "entry_count": len(entries),
            "private_count": private,
            "characters": characters,
            "entries": [
                {"date": entry["date"], "title": entry["title"]}
                for entry in entries
            ],
            "estimated_microusd": _estimate_microusd(profile, characters),
            "provider": profile.provider if profile else None,
            "model": profile.model if profile else DEEPSEEK_MODEL,
            "configured": profile is not None,
            "usage": _usage(store),
        }

    @router.post("/preview")
    def analysis_preview(payload: AnalysisPreviewRequest) -> dict[str, Any]:
        return preview(payload)

    @router.get("")
    def analysis_list() -> dict[str, Any]:
        with read_connection(workspace) as connection:
            return {
                "analyses": _recent_analyses(connection),
                "settings": _read_settings(connection),
            }

    @router.post("")
    def analysis_generate(payload: AnalysisGenerateRequest) -> dict[str, Any]:
        start, end = _validated_range(payload.start, payload.end)
        sources, _private = _sources(workspace, start, end)
        if not sources:
            _fail(422, "ANALYSIS_NO_ENTRIES")
        profile = _profile(payload.profile_id)
        row = _run_analysis(
            workspace,
            store,
            start=start,
            end=end,
            profile=profile,
            profile_id=payload.profile_id,
            automatic=False,
            generate_cloud=generate_cloud,
        )
        if row is None:
            _fail(422, "ANALYSIS_NO_ENTRIES")
        return {"analysis": row}

    @router.delete("/{analysis_id}")
    def analysis_delete(analysis_id: str) -> dict[str, bool]:
        with write_transaction(workspace) as connection:
            cursor = connection.execute(
                "DELETE FROM period_analyses WHERE id = ?", (analysis_id,)
            )
        return {"deleted": cursor.rowcount > 0}

    @router.put("/settings")
    def analysis_settings(payload: AnalysisSettings) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            connection.execute(
                "UPDATE analysis_settings SET auto = ? WHERE id = 1",
                (1 if payload.auto else 0,),
            )
            settings = _read_settings(connection)
        if job is not None:
            job.wake.set()
        return {"settings": settings}

    return router
