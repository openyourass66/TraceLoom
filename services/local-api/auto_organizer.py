"""Authorized version-based organization of ordinary notes and journals."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from cloud_workflow import open_cloud_ledger, run_cloud_request
from entries import Workspace, read_connection, utc_now, write_transaction
from model_settings import ModelSettings
from redaction import redact_text
from reports import ReportRequest, run_report
from summary_deepseek import DeepSeekConfigError, DeepSeekProfile, organize
from summary_usage import SummaryUsageUnavailable

EXCERPT_LIMIT = 4000
MAX_CATEGORIES = 30
RETRYABLE_FAILURES = frozenset({"SUMMARY_CLOUD_UNAVAILABLE", "CLOUD_AUDIT_UNAVAILABLE"})
Label = Annotated[str, Field(min_length=1, max_length=64)]


def create_organizer_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE automatic_consent (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            profile_id TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            since TEXT NOT NULL,
            categories TEXT NOT NULL
        )
    """)
    connection.execute("""
        CREATE TABLE automatic_results (
            id TEXT PRIMARY KEY NOT NULL,
            entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            source_version INTEGER NOT NULL CHECK (source_version >= 1),
            status TEXT NOT NULL CHECK (status IN ('running', 'ready', 'failed', 'stale', 'withdrawn')),
            result TEXT,
            detail TEXT,
            locked INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0, 1)),
            is_private INTEGER NOT NULL DEFAULT 0 CHECK (is_private IN (0, 1)),
            updated_at TEXT NOT NULL,
            UNIQUE (entry_id, source_version)
        )
    """)
    connection.execute("""
        CREATE TRIGGER entry_automatic_results_privacy AFTER UPDATE OF is_private ON entries
        WHEN NEW.is_private = 1
        BEGIN
            UPDATE automatic_results SET is_private = 1 WHERE entry_id = NEW.id;
        END
    """)


class OrganizationContent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    summary: str = Field(min_length=1, max_length=1500)
    keywords: list[Label] = Field(max_length=12)
    tags: list[Label] = Field(max_length=12)
    category: str | None = Field(max_length=100)


class EnableOrganization(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile_id: uuid.UUID
    revision: str = Field(pattern=r"^[0-9a-f]{32}$")
    categories: list[str] = Field(max_length=MAX_CATEGORIES)


class EditOrganization(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID
    action: Literal["edit", "lock", "unlock", "withdraw", "retry"]
    expected_updated_at: str
    content: OrganizationContent | None = None


def _consent(connection: sqlite3.Connection) -> sqlite3.Row | None:
    return connection.execute("SELECT * FROM automatic_consent WHERE id = 1").fetchone()


def _catalog(connection: sqlite3.Connection) -> list[str]:
    return [row[0] for row in connection.execute("SELECT name FROM categories ORDER BY name")]


class AutoOrganizer:
    def __init__(self, workspace: Workspace, settings: ModelSettings, usage_dir, *, generate=organize):
        self.workspace = workspace
        self.settings = settings
        self.ledger = open_cloud_ledger(usage_dir)
        self.generate = generate
        self.stop = threading.Event()
        self.wake = threading.Event()

    @asynccontextmanager
    async def lifespan(self, _app):
        worker = threading.Thread(target=self._loop, name="workspace-organization", daemon=True)
        worker.start()
        try:
            yield
        finally:
            self.stop.set()
            self.wake.set()
            await asyncio.to_thread(worker.join, 0.5)

    def _loop(self) -> None:
        try:
            with write_transaction(self.workspace) as connection:
                connection.execute(
                    "UPDATE automatic_results SET status = 'failed', detail = 'INTERRUPTED', updated_at = ? WHERE status = 'running'",
                    (utc_now(),),
                )
        except sqlite3.Error:
            return
        while not self.stop.is_set():
            try:
                self.run_once()
            except (sqlite3.Error, OSError):
                pass
            self.wake.wait(3)
            self.wake.clear()

    def enable(self, payload: EnableOrganization) -> None:
        with write_transaction(self.workspace) as connection:
            known = set(_catalog(connection))
            if not set(payload.categories) <= known:
                raise HTTPException(422, "ORGANIZATION_CATEGORY_INVALID")
            try:
                profile = self.settings.load("organization", str(payload.profile_id))
            except DeepSeekConfigError:
                raise HTTPException(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE") from None
            if profile.revision != payload.revision:
                raise HTTPException(409, "MODEL_SETTINGS_CHANGED")
            # The consent starts from the enabling action and always binds the
            # exact model configuration and classification names displayed.
            connection.execute(
                "INSERT INTO automatic_consent VALUES (1, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "profile_id = excluded.profile_id, fingerprint = excluded.fingerprint, "
                "since = excluded.since, categories = excluded.categories",
                (str(payload.profile_id), profile.fingerprint, utc_now(), json.dumps(list(dict.fromkeys(payload.categories)))),
            )
        self.wake.set()

    def disable(self) -> None:
        with write_transaction(self.workspace) as connection:
            connection.execute("DELETE FROM automatic_consent")

    def _profile(self, consent: sqlite3.Row) -> DeepSeekProfile:
        try:
            profile = self.settings.load("organization", consent["profile_id"])
        except DeepSeekConfigError:
            raise HTTPException(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE") from None
        if profile.fingerprint != consent["fingerprint"]:
            raise HTTPException(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
        return profile

    def run_once(self) -> None:
        with read_connection(self.workspace) as connection:
            consent = _consent(connection)
            if consent is None or self.stop.is_set():
                return
            source = connection.execute(
                "SELECT id, version, title, substr(body, 1, ?) AS excerpt FROM entries e "
                "WHERE kind IN ('note', 'journal') AND deleted_at IS NULL AND is_private = 0 "
                "AND updated_at >= ? AND trim(substr(body, 1, ?), char(9)||char(10)||char(13)||' ') <> '' "
                "AND NOT EXISTS (SELECT 1 FROM automatic_results r WHERE r.entry_id = e.id "
                "AND (r.source_version = e.version OR r.locked = 1)) "
                "ORDER BY updated_at, id LIMIT 1",
                (EXCERPT_LIMIT, consent["since"], EXCERPT_LIMIT),
            ).fetchone()
        if source is None:
            return
        try:
            profile = self._profile(consent)
            if self.ledger.get_usage()["available"] < profile.reservation:
                return
        except (HTTPException, SummaryUsageUnavailable):
            return

        request_id = str(uuid.uuid4())
        # Outbound text is always redacted.  A consent name that redaction would
        # change is withheld from the model and from the allowed response set.
        categories = [
            name
            for name in json.loads(consent["categories"])
            if redact_text(name) == name
        ]
        with write_transaction(self.workspace) as connection:
            connection.execute(
                "INSERT INTO automatic_results (id, entry_id, source_version, status, updated_at) "
                "VALUES (?, ?, ?, 'running', ?)",
                (request_id, source["id"], source["version"], utc_now()),
            )

        def check() -> DeepSeekProfile:
            with read_connection(self.workspace) as connection:
                self._check_current(connection, consent, source)
            return self._profile(consent)

        def invoke(target, guard):
            return self.generate(
                target,
                redact_text(source["title"]),
                redact_text(source["excerpt"]),
                categories,
                send_guard=guard,
            )

        try:
            response, _usage = run_cloud_request(
                self.workspace, self.ledger, request_id, check, invoke,
                workflow="organization", source_ids=(source["id"],),
            )
            parsed = OrganizationContent.model_validate_json(response.text)
            if parsed.category is not None and parsed.category not in categories:
                raise ValueError("category outside consent")
            with write_transaction(self.workspace) as connection:
                self._check_current(connection, consent, source)
                self._profile(consent)
                if parsed.category is not None and parsed.category not in _catalog(connection):
                    parsed.category = None
                connection.execute(
                    "UPDATE automatic_results SET status = 'ready', result = ?, updated_at = ? WHERE id = ?",
                    (parsed.model_dump_json(), utc_now(), request_id),
                )
        except HTTPException as error:
            with write_transaction(self.workspace) as connection:
                if error.detail == "SUMMARY_BUDGET_EXCEEDED":
                    connection.execute("DELETE FROM automatic_results WHERE id = ?", (request_id,))
                else:
                    status = "stale" if error.detail in ("ORGANIZATION_REVOKED", "ORGANIZATION_SOURCE_CHANGED") else "failed"
                    self._finish(connection, request_id, status, str(error.detail))
        except ValueError:
            with write_transaction(self.workspace) as connection:
                self._finish(connection, request_id, "failed", "ORGANIZATION_INVALID_RESPONSE")

    def _check_current(self, connection, consent, source) -> None:
        current = _consent(connection)
        if self.stop.is_set() or current is None or tuple(current) != tuple(consent):
            raise HTTPException(409, "ORGANIZATION_REVOKED")
        active = connection.execute(
            "SELECT 1 FROM entries WHERE id = ? AND version = ? AND deleted_at IS NULL AND is_private = 0 "
            "AND NOT EXISTS (SELECT 1 FROM automatic_results WHERE entry_id = entries.id AND locked = 1)",
            (source["id"], source["version"]),
        ).fetchone()
        if active is None:
            raise HTTPException(409, "ORGANIZATION_SOURCE_CHANGED")

    @staticmethod
    def _finish(connection, request_id: str, status: str, detail: str) -> None:
        connection.execute(
            "UPDATE automatic_results SET status = ?, detail = ?, updated_at = ? WHERE id = ?",
            (status, detail, utc_now(), request_id),
        )

    def list(self, offset: int) -> dict[str, Any]:
        with read_connection(self.workspace) as connection:
            consent = _consent(connection)
            categories = _catalog(connection)
            rows = connection.execute(
                "SELECT r.*, e.title, e.version AS current_version, e.deleted_at AS source_deleted, "
                "e.updated_at AS source_updated_at "
                "FROM automatic_results r JOIN entries e ON e.id = r.entry_id "
                "ORDER BY r.updated_at DESC, r.id LIMIT 51 OFFSET ?", (offset,),
            ).fetchall()
        state = "disabled"
        if consent is not None:
            try:
                profile = self._profile(consent)
                state = "active" if self.ledger.get_usage()["available"] >= profile.reservation else "budget"
            except HTTPException:
                state = "profile"
            except SummaryUsageUnavailable:
                state = "budget"
        return {
            "state": state, "profile_id": consent["profile_id"] if consent else None,
            "allowed_categories": json.loads(consent["categories"]) if consent else [],
            "categories": categories, "records": [
                {
                    **dict(row),
                    "result": json.loads(row["result"]) if row["result"] else None,
                    "retryable": state == "active" and row["status"] == "failed"
                    and row["detail"] in RETRYABLE_FAILURES and not row["is_private"]
                    and row["current_version"] == row["source_version"] and row["source_deleted"] is None
                    and row["source_updated_at"] >= consent["since"],
                } for row in rows[:50]
            ], "next_offset": offset + 50 if len(rows) > 50 else None,
        }

    def edit(self, payload: EditOrganization) -> None:
        with write_transaction(self.workspace) as connection:
            row = connection.execute("SELECT * FROM automatic_results WHERE id = ?", (str(payload.id),)).fetchone()
            if row is None:
                raise HTTPException(404, "ORGANIZATION_RESULT_NOT_FOUND")
            if row["updated_at"] != payload.expected_updated_at:
                raise HTTPException(409, "ORGANIZATION_RESULT_CHANGED")
            if payload.action == "retry":
                self._retry(connection, row)
            elif row["status"] != "ready":
                raise HTTPException(409, "ORGANIZATION_RESULT_CHANGED")
            elif payload.action in ("lock", "unlock"):
                connection.execute("UPDATE automatic_results SET locked = ?, updated_at = ? WHERE id = ?",
                                   (int(payload.action == "lock"), utc_now(), row["id"]))
            elif row["locked"]:
                raise HTTPException(409, "ORGANIZATION_RESULT_LOCKED")
            elif payload.action == "withdraw":
                connection.execute("UPDATE automatic_results SET status = 'withdrawn', result = NULL, updated_at = ? WHERE id = ?",
                                   (utc_now(), row["id"]))
            elif payload.content is not None:
                if payload.content.category is not None and payload.content.category not in _catalog(connection):
                    raise HTTPException(422, "ORGANIZATION_CATEGORY_INVALID")
                connection.execute("UPDATE automatic_results SET result = ?, updated_at = ? WHERE id = ?",
                                   (payload.content.model_dump_json(), utc_now(), row["id"]))
            else:
                raise HTTPException(422, "VALIDATION_FAILED")
        self.wake.set()

    def _retry(self, connection: sqlite3.Connection, row: sqlite3.Row) -> None:
        consent = _consent(connection)
        if row["status"] != "failed" or row["detail"] not in RETRYABLE_FAILURES or row["is_private"] or consent is None:
            raise HTTPException(409, "ORGANIZATION_RESULT_CHANGED")
        self._check_current(connection, consent, {"id": row["entry_id"], "version": row["source_version"]})
        eligible = connection.execute("SELECT updated_at >= ? FROM entries WHERE id = ?",
                                      (consent["since"], row["entry_id"])).fetchone()
        if not eligible or not eligible[0]:
            raise HTTPException(409, "ORGANIZATION_SOURCE_CHANGED")
        profile = self._profile(consent)
        try:
            if self.ledger.get_usage()["available"] < profile.reservation:
                raise HTTPException(409, "SUMMARY_BUDGET_EXCEEDED")
        except SummaryUsageUnavailable:
            raise HTTPException(409, "SUMMARY_USAGE_UNAVAILABLE") from None
        connection.execute("DELETE FROM automatic_results WHERE id = ?", (row["id"],))


def create_auto_organizer_router(organizer: AutoOrganizer) -> APIRouter:
    router = APIRouter(prefix="/automatic-organization")

    @router.get("")
    def get_state(offset: Annotated[int, Query(ge=0, le=2_147_483_647)] = 0):
        return organizer.list(offset)

    @router.post("/enable")
    def enable(payload: EnableOrganization):
        organizer.enable(payload)
        return {"ok": True}

    @router.post("/disable")
    def disable():
        organizer.disable()
        return {"ok": True}

    @router.post("/result")
    def edit(payload: EditOrganization):
        organizer.edit(payload)
        return {"ok": True}

    @router.post("/reports")
    def reports(payload: ReportRequest):
        return run_report(organizer.workspace, payload)

    return router
