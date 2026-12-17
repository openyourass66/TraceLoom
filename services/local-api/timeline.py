"""AI-summarized multi-thread event timelines built incrementally from normal journals.

Each timeline represents one coherent event thread (for example, a move, a
project, or a new habit).  Weekly automatic extraction or manual period runs
read normal journal entries in a date range, pass them together with a compact
summary of existing timelines, and either append dated, source-linked nodes to
existing timelines or create new timelines.  Private journals are always
excluded.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from cloud_workflow import open_cloud_ledger, run_cloud_request
from entries import (
    UUID_PATTERN,
    VISIBLE_ENTRY,
    Workspace,
    read_connection,
    utc_now,
    write_transaction,
)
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
    timeline_extract,
)
from summary_usage import SummaryUsageStore, SummaryUsageUnavailable

DATE_PATTERN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
ENTRY_LIMIT = 120
ENTRY_EXCERPT_LIMIT = 400
TOTAL_CHARACTER_LIMIT = 12_000
EXISTING_TIMELINE_CONTEXT_LIMIT = 40
RECENT_NODES_PER_TIMELINE = 3
MAX_TIMELINE_TITLE = 80
MAX_TIMELINE_SUMMARY = 200
MAX_NODE_TITLE = 80
MAX_NODE_DETAIL = 300
MAX_UPDATES_PER_RUN = 10
MAX_NEW_TIMELINES_PER_RUN = 6
MAX_NODES_PER_TIMELINE_RUN = 12
AUTO_INTERVAL_DAYS = 7
AUTO_CHECK_SECONDS = 300.0
OUTPUT_TOKEN_ESTIMATE = 1_200

_WHITESPACE = " \t\r\n"


def _fail(status_code: int, detail: str) -> NoReturn:
    raise HTTPException(status_code=status_code, detail=detail)


def _parse_date(raw: str) -> date:
    if not DATE_PATTERN.fullmatch(raw):
        _fail(422, "TIMELINE_RANGE_INVALID")
    try:
        return date.fromisoformat(raw)
    except ValueError:
        _fail(422, "TIMELINE_RANGE_INVALID")


def _validated_range(start: str, end: str) -> tuple[date, date]:
    first = _parse_date(start)
    last = _parse_date(end)
    if first > last or (last - first).days > 366:
        _fail(422, "TIMELINE_RANGE_INVALID")
    return first, last


def _validated_uuid(value: str, detail: str = "TIMELINE_NOT_FOUND") -> str:
    if UUID_PATTERN.fullmatch(value) is None:
        _fail(404, detail)
    return value


def create_timeline_schema(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS event_timelines (
            id TEXT PRIMARY KEY NOT NULL,
            title TEXT NOT NULL,
            summary TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS event_timeline_nodes (
            id TEXT PRIMARY KEY NOT NULL,
            timeline_id TEXT NOT NULL REFERENCES event_timelines(id) ON DELETE CASCADE,
            event_date TEXT NOT NULL,
            title TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            source_entry_id TEXT,
            source_title TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS event_timeline_nodes_order "
        "ON event_timeline_nodes (timeline_id, event_date ASC, created_at ASC)"
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS timeline_settings (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            auto INTEGER NOT NULL DEFAULT 1 CHECK (auto IN (0, 1)),
            last_run TEXT,
            last_status TEXT,
            last_error TEXT
        )
        """
    )
    connection.execute("INSERT OR IGNORE INTO timeline_settings (id) VALUES (1)")


@dataclass(frozen=True)
class _Source:
    entry_id: str
    version: int
    date: str
    title: str
    body: str


def _sources(workspace: Workspace, start: date, end: date) -> tuple[list[_Source], int]:
    """Return normal journal entries in [start, end] and the excluded private count."""

    with read_connection(workspace) as connection:
        rows = connection.execute(
            "SELECT id, version, event_date, title, body, is_private FROM entries "
            "WHERE kind = 'journal' AND deleted_at IS NULL AND " + VISIBLE_ENTRY + " "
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
    return sources, seen_private


def _payload_entries(sources: list[_Source]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    remaining = TOTAL_CHARACTER_LIMIT
    for index, source in enumerate(sources, start=1):
        if remaining <= 0:
            break
        body = source.body[:remaining] if len(source.body) > remaining else source.body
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


def _existing_context(
    connection: sqlite3.Connection,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Build compact prompt context for existing timelines with short T1..Tk aliases."""

    rows = connection.execute(
        "SELECT id, title, summary FROM event_timelines "
        "ORDER BY updated_at DESC, id ASC LIMIT ?",
        (EXISTING_TIMELINE_CONTEXT_LIMIT,),
    ).fetchall()
    context: list[dict[str, Any]] = []
    alias_map: dict[str, str] = {}
    for index, row in enumerate(rows, start=1):
        alias = f"T{index}"
        timeline_id = str(row["id"])
        alias_map[alias] = timeline_id
        node_rows = connection.execute(
            "SELECT event_date, title FROM event_timeline_nodes "
            "WHERE timeline_id = ? "
            "ORDER BY event_date DESC, created_at DESC LIMIT ?",
            (timeline_id, RECENT_NODES_PER_TIMELINE),
        ).fetchall()
        context.append(
            {
                "id": alias,
                "title": str(row["title"]),
                "summary": str(row["summary"]),
                "recent_nodes": [
                    {"date": str(n["event_date"]), "title": str(n["title"])}
                    for n in reversed(node_rows)
                ],
            }
        )
    return context, alias_map


def _read_settings(connection: sqlite3.Connection) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM timeline_settings WHERE id = 1").fetchone()
    if row is None:
        return {"auto": True, "last_run": None, "last_status": None, "last_error": None}
    return {
        "auto": bool(row["auto"]),
        "last_run": row["last_run"],
        "last_status": row["last_status"],
        "last_error": row["last_error"],
    }


def _list_timelines(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT id, title, summary, created_at, updated_at "
        "FROM event_timelines ORDER BY updated_at DESC, created_at DESC, id ASC"
    ).fetchall()
    node_rows = connection.execute(
        "SELECT n.id, n.timeline_id, n.event_date, n.title, n.detail, "
        "n.source_entry_id, n.source_title, n.created_at, "
        "CASE WHEN e.id IS NOT NULL AND e.deleted_at IS NULL THEN 1 ELSE 0 END AS source_available "
        "FROM event_timeline_nodes n "
        "LEFT JOIN entries e ON e.id = n.source_entry_id "
        "ORDER BY n.event_date ASC, n.created_at ASC, n.id ASC"
    ).fetchall()
    by_timeline: dict[str, list[dict[str, Any]]] = {}
    for node in node_rows:
        tid = str(node["timeline_id"])
        by_timeline.setdefault(tid, []).append(
            {
                "id": str(node["id"]),
                "timeline_id": tid,
                "date": str(node["event_date"]),
                "title": str(node["title"]),
                "detail": str(node["detail"]),
                "source_entry_id": node["source_entry_id"],
                "source_title": str(node["source_title"]),
                "source_available": bool(node["source_available"]),
                "created_at": str(node["created_at"]),
            }
        )
    result: list[dict[str, Any]] = []
    for row in rows:
        tid = str(row["id"])
        nodes = by_timeline.get(tid, [])
        result.append(
            {
                "id": tid,
                "title": str(row["title"]),
                "summary": str(row["summary"]),
                "start_date": nodes[0]["date"] if nodes else None,
                "end_date": nodes[-1]["date"] if nodes else None,
                "node_count": len(nodes),
                "nodes": nodes,
                "created_at": str(row["created_at"]),
                "updated_at": str(row["updated_at"]),
            }
        )
    return result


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


def _parse_nodes(raw_nodes: Any, entry_count: int) -> list[dict[str, Any]]:
    if not isinstance(raw_nodes, list) or len(raw_nodes) > MAX_NODES_PER_TIMELINE_RUN:
        _fail(409, "TIMELINE_INVALID_RESPONSE")
    nodes: list[dict[str, Any]] = []
    for item in raw_nodes:
        if not isinstance(item, dict):
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        raw_date = item.get("date")
        raw_title = item.get("title")
        raw_detail = item.get("detail", "")
        raw_index = item.get("entry_index")
        if not isinstance(raw_date, str) or not DATE_PATTERN.fullmatch(raw_date.strip()):
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        try:
            date.fromisoformat(raw_date.strip())
        except ValueError:
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        if not isinstance(raw_title, str) or not raw_title.strip():
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        title = raw_title.strip()[:MAX_NODE_TITLE]
        if raw_detail is None:
            detail = ""
        elif isinstance(raw_detail, str):
            detail = raw_detail.strip()[:MAX_NODE_DETAIL]
        else:
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        if (
            not isinstance(raw_index, int)
            or isinstance(raw_index, bool)
            or raw_index < 1
            or raw_index > entry_count
        ):
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        nodes.append(
            {
                "date": raw_date.strip(),
                "title": title,
                "detail": detail,
                "entry_index": raw_index,
            }
        )
    return nodes


def _parse_response(
    text: Any, entry_count: int, valid_aliases: set[str]
) -> dict[str, Any]:
    if not isinstance(text, str) or not text.strip():
        _fail(409, "TIMELINE_INVALID_RESPONSE")
    stripped = _strip_fence(text)
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end <= start:
        _fail(409, "TIMELINE_INVALID_RESPONSE")
    try:
        document = json.loads(
            stripped[start : end + 1],
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_constant,
        )
    except (_InvalidResponse, ValueError, RecursionError):
        _fail(409, "TIMELINE_INVALID_RESPONSE")
    if not isinstance(document, dict):
        _fail(409, "TIMELINE_INVALID_RESPONSE")
    if set(document) - {"updates", "new_timelines"}:
        _fail(409, "TIMELINE_INVALID_RESPONSE")

    raw_updates = document.get("updates", [])
    raw_new = document.get("new_timelines", [])
    if not isinstance(raw_updates, list) or len(raw_updates) > MAX_UPDATES_PER_RUN:
        _fail(409, "TIMELINE_INVALID_RESPONSE")
    if not isinstance(raw_new, list) or len(raw_new) > MAX_NEW_TIMELINES_PER_RUN:
        _fail(409, "TIMELINE_INVALID_RESPONSE")

    updates: list[dict[str, Any]] = []
    for item in raw_updates:
        if not isinstance(item, dict):
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        alias = item.get("timeline_id")
        if not isinstance(alias, str) or alias not in valid_aliases:
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        raw_summary = item.get("summary")
        if raw_summary is not None and not isinstance(raw_summary, str):
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        summary = raw_summary.strip()[:MAX_TIMELINE_SUMMARY] if isinstance(raw_summary, str) else None
        nodes = _parse_nodes(item.get("nodes", []), entry_count)
        if not nodes:
            continue
        updates.append({"alias": alias, "summary": summary, "nodes": nodes})

    new_timelines: list[dict[str, Any]] = []
    for item in raw_new:
        if not isinstance(item, dict):
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        raw_title = item.get("title")
        if not isinstance(raw_title, str) or not raw_title.strip():
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        raw_summary = item.get("summary", "")
        if raw_summary is None:
            summary = ""
        elif isinstance(raw_summary, str):
            summary = raw_summary.strip()[:MAX_TIMELINE_SUMMARY]
        else:
            _fail(409, "TIMELINE_INVALID_RESPONSE")
        nodes = _parse_nodes(item.get("nodes", []), entry_count)
        if not nodes:
            continue
        new_timelines.append(
            {
                "title": raw_title.strip()[:MAX_TIMELINE_TITLE],
                "summary": summary,
                "nodes": nodes,
            }
        )

    return {"updates": updates, "new_timelines": new_timelines}


def _apply_extraction(
    workspace: Workspace,
    parsed: dict[str, Any],
    sources: list[_Source],
    alias_map: dict[str, str],
) -> dict[str, int]:
    now = utc_now()
    updated_timelines = 0
    created_timelines = 0
    added_nodes = 0

    with write_transaction(workspace) as connection:
        for update in parsed["updates"]:
            timeline_id = alias_map.get(update["alias"])
            if not timeline_id:
                continue
            exists = connection.execute(
                "SELECT 1 FROM event_timelines WHERE id = ?", (timeline_id,)
            ).fetchone()
            if exists is None:
                continue
            inserted_here = 0
            for node in update["nodes"]:
                src = sources[node["entry_index"] - 1]
                duplicate = connection.execute(
                    "SELECT 1 FROM event_timeline_nodes "
                    "WHERE timeline_id = ? AND event_date = ? "
                    "AND source_entry_id = ? AND title = ?",
                    (timeline_id, node["date"], src.entry_id, node["title"]),
                ).fetchone()
                if duplicate is not None:
                    continue
                connection.execute(
                    "INSERT INTO event_timeline_nodes "
                    "(id, timeline_id, event_date, title, detail, source_entry_id, source_title, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(uuid.uuid4()),
                        timeline_id,
                        node["date"],
                        node["title"],
                        node["detail"],
                        src.entry_id,
                        src.title,
                        now,
                    ),
                )
                inserted_here += 1
                added_nodes += 1
            if inserted_here > 0 or update["summary"]:
                if update["summary"]:
                    connection.execute(
                        "UPDATE event_timelines SET summary = ?, updated_at = ? WHERE id = ?",
                        (update["summary"], now, timeline_id),
                    )
                else:
                    connection.execute(
                        "UPDATE event_timelines SET updated_at = ? WHERE id = ?",
                        (now, timeline_id),
                    )
                updated_timelines += 1

        for item in parsed["new_timelines"]:
            timeline_id = str(uuid.uuid4())
            connection.execute(
                "INSERT INTO event_timelines (id, title, summary, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (timeline_id, item["title"], item["summary"], now, now),
            )
            created_timelines += 1
            for node in item["nodes"]:
                src = sources[node["entry_index"] - 1]
                connection.execute(
                    "INSERT INTO event_timeline_nodes "
                    "(id, timeline_id, event_date, title, detail, source_entry_id, source_title, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        str(uuid.uuid4()),
                        timeline_id,
                        node["date"],
                        node["title"],
                        node["detail"],
                        src.entry_id,
                        src.title,
                        now,
                    ),
                )
                added_nodes += 1

    return {
        "updated_timelines": updated_timelines,
        "created_timelines": created_timelines,
        "added_nodes": added_nodes,
    }


def _estimate_microusd(profile: DeepSeekProfile | None, characters: int) -> int:
    if profile is None:
        return RESERVATION_MICROUSD
    if profile.input_price == 0 and profile.output_price == 0:
        return 0
    tokens = max(1, characters) + OUTPUT_TOKEN_ESTIMATE
    return max(1, (tokens * profile.input_price) // 1_000)


def _usage(store: SummaryUsageStore) -> dict[str, Any] | None:
    try:
        return store.get_usage()
    except SummaryUsageUnavailable:
        return None


def _load_profile(
    load_cloud: Any, model_settings: ModelSettings | None, profile_id: str | None
) -> DeepSeekProfile:
    try:
        return select_profile(model_settings, "timeline", profile_id, load_cloud)
    except DeepSeekConfigError:
        _fail(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE")


def _run_extraction(
    workspace: Workspace,
    store: SummaryUsageStore,
    *,
    start: date,
    end: date,
    profile: DeepSeekProfile,
    generate_cloud: Any,
) -> dict[str, int] | None:
    sources, _private = _sources(workspace, start, end)
    if not sources:
        return None
    entries = _payload_entries(sources)
    if not entries:
        return None
    with read_connection(workspace) as connection:
        existing_context, alias_map = _existing_context(connection)

    def check() -> DeepSeekProfile:
        current_sources, _ = _sources(workspace, start, end)
        if [(s.entry_id, s.version) for s in current_sources] != [
            (s.entry_id, s.version) for s in sources
        ]:
            _fail(409, "TIMELINE_SOURCES_CHANGED")
        return profile

    def invoke(target: DeepSeekProfile, guard: SendGuard) -> DeepSeekResult:
        return generate_cloud(
            target,
            {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "existing_timelines": existing_context,
                "entries": entries,
            },
            send_guard=guard,
        )

    result, _usage_row = run_cloud_request(
        workspace,
        store,
        str(uuid.uuid4()),
        check,
        invoke,
        workflow="timeline",
        source_ids=tuple(source.entry_id for source in sources),
    )
    parsed = _parse_response(
        getattr(result, "text", None), len(entries), set(alias_map.keys())
    )
    return _apply_extraction(workspace, parsed, sources, alias_map)


class TimelineAnalysis:
    """Weekly automatic extraction of event timelines from the last 7 days of normal journals."""

    def __init__(
        self,
        workspace: Workspace,
        settings: ModelSettings,
        usage_dir: Path | str | None = None,
        *,
        generate_cloud: Any = timeline_extract,
    ) -> None:
        self.workspace = workspace
        self.settings = settings
        self.ledger = open_cloud_ledger(Path(usage_dir) if usage_dir else workspace.data_dir)
        self.generate_cloud = generate_cloud
        self.stop = threading.Event()
        self.wake = threading.Event()

    @asynccontextmanager
    async def lifespan(self, _app: Any):
        worker = threading.Thread(target=self._loop, name="timeline-analysis", daemon=True)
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
        self._extract(start, end)

    def _extract(self, start: date, end: date) -> None:
        try:
            profile = select_profile(self.settings, "timeline", None, load_deepseek)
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
            outcome = _run_extraction(
                self.workspace,
                self.ledger,
                start=start,
                end=end,
                profile=profile,
                generate_cloud=self.generate_cloud,
            )
        except HTTPException as error:
            self._record("error", str(error.detail))
            return
        except (sqlite3.Error, OSError):
            self._record("error", "TIMELINE_FAILED")
            return
        if outcome is None:
            self._record("empty", "没有可整理的日记")
            return
        self._record("ok", None)

    def _record(self, status: str, error: str | None) -> None:
        with write_transaction(self.workspace) as connection:
            connection.execute(
                "UPDATE timeline_settings SET last_run = ?, last_status = ?, "
                "last_error = ? WHERE id = 1",
                (utc_now(), status, error),
            )


class TimelineRangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    start: str = Field(min_length=10, max_length=10)
    end: str = Field(min_length=10, max_length=10)
    profile_id: str | None = None


class TimelineUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=MAX_TIMELINE_TITLE)
    summary: str = Field(default="", max_length=MAX_TIMELINE_SUMMARY)


class TimelineSettingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    auto: bool


def create_timeline_router(
    workspace: Workspace,
    usage_dir: Path | None = None,
    *,
    load_cloud: Any = load_deepseek,
    model_settings: ModelSettings | None = None,
    generate_cloud: Any = timeline_extract,
    job: TimelineAnalysis | None = None,
) -> APIRouter:
    """Create AI event timeline routes for one workspace."""

    router = APIRouter(prefix="/timelines")
    store = open_cloud_ledger(
        Path(usage_dir) if usage_dir is not None else workspace.data_dir
    )

    def _profile(profile_id: str | None) -> DeepSeekProfile:
        return _load_profile(load_cloud, model_settings, profile_id)

    @router.get("")
    def timeline_list() -> dict[str, Any]:
        with read_connection(workspace) as connection:
            return {
                "timelines": _list_timelines(connection),
                "settings": _read_settings(connection),
            }

    @router.post("/preview")
    def timeline_preview(payload: TimelineRangeRequest) -> dict[str, Any]:
        start, end = _validated_range(payload.start, payload.end)
        sources, private = _sources(workspace, start, end)
        entries = _payload_entries(sources)
        with read_connection(workspace) as connection:
            existing_context, _ = _existing_context(connection)
        characters = sum(len(entry["body"]) for entry in entries) + len(
            json.dumps(existing_context, ensure_ascii=False)
        )
        try:
            profile = _profile(payload.profile_id)
        except HTTPException:
            profile = None
        return {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "entry_count": len(entries),
            "private_count": private,
            "existing_timeline_count": len(existing_context),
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

    @router.post("/generate")
    def timeline_generate(payload: TimelineRangeRequest) -> dict[str, Any]:
        start, end = _validated_range(payload.start, payload.end)
        sources, _private = _sources(workspace, start, end)
        if not sources:
            _fail(422, "TIMELINE_NO_ENTRIES")
        profile = _profile(payload.profile_id)
        outcome = _run_extraction(
            workspace,
            store,
            start=start,
            end=end,
            profile=profile,
            generate_cloud=generate_cloud,
        )
        if outcome is None:
            _fail(422, "TIMELINE_NO_ENTRIES")
        with read_connection(workspace) as connection:
            timelines = _list_timelines(connection)
            settings = _read_settings(connection)
        return {
            "result": outcome,
            "timelines": timelines,
            "settings": settings,
        }

    @router.patch("/{timeline_id}")
    def timeline_update(
        timeline_id: str, payload: TimelineUpdateRequest
    ) -> dict[str, Any]:
        tid = _validated_uuid(timeline_id)
        title = payload.title.strip()
        if not title:
            _fail(422, "TIMELINE_TITLE_REQUIRED")
        summary = payload.summary.strip()
        with write_transaction(workspace) as connection:
            cursor = connection.execute(
                "UPDATE event_timelines SET title = ?, summary = ?, updated_at = ? WHERE id = ?",
                (title, summary, utc_now(), tid),
            )
            if cursor.rowcount == 0:
                _fail(404, "TIMELINE_NOT_FOUND")
            timelines = _list_timelines(connection)
        updated = next((item for item in timelines if item["id"] == tid), None)
        return {"timeline": updated}

    @router.delete("/nodes/{node_id}")
    def timeline_node_delete(node_id: str) -> dict[str, bool]:
        nid = _validated_uuid(node_id, "TIMELINE_NODE_NOT_FOUND")
        with write_transaction(workspace) as connection:
            cursor = connection.execute(
                "DELETE FROM event_timeline_nodes WHERE id = ?", (nid,)
            )
        return {"deleted": cursor.rowcount > 0}

    @router.delete("/{timeline_id}")
    def timeline_delete(timeline_id: str) -> dict[str, bool]:
        tid = _validated_uuid(timeline_id)
        with write_transaction(workspace) as connection:
            cursor = connection.execute(
                "DELETE FROM event_timelines WHERE id = ?", (tid,)
            )
        return {"deleted": cursor.rowcount > 0}

    @router.put("/settings")
    def timeline_settings(payload: TimelineSettingsRequest) -> dict[str, Any]:
        with write_transaction(workspace) as connection:
            connection.execute(
                "UPDATE timeline_settings SET auto = ? WHERE id = 1",
                (1 if payload.auto else 0,),
            )
            settings = _read_settings(connection)
        if job is not None:
            job.wake.set()
        return {"settings": settings}

    return router
