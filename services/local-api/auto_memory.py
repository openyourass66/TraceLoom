"""Authorized background creation of reviewable memory candidates.

A consent binds one saved model profile, its exact configuration fingerprint and
the enabling moment.  From then on the background worker may take one ordinary
note or journal per module that changed after the consent (and has no queued,
generated or dismissed candidate yet), send its title and a bounded excerpt, and
file the returned candidate in the existing manual review queue.  Everything the
model returns is untrusted: the local source metadata, privacy flag and excerpt
range are always supplied by this module, and a candidate is never written to
long-term memory without the normal editor confirmation.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
import uuid
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from cloud_workflow import open_cloud_ledger, run_cloud_request
from entries import Workspace, read_connection, utc_now, write_transaction
from memory_candidates import _parse_candidate
from model_settings import ModelSettings
from redaction import redact_text
from summary_deepseek import DeepSeekConfigError, DeepSeekProfile, suggest_memory
from summary_usage import SummaryUsageUnavailable

EXCERPT_LIMIT = 2_000
WHITESPACE = "char(9)||char(10)||char(13)||' '"


def create_auto_memory_schema(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS auto_memory_consent (
            module TEXT PRIMARY KEY CHECK (module IN ('knowledge', 'journal')),
            profile_id TEXT NOT NULL,
            fingerprint TEXT NOT NULL,
            since TEXT NOT NULL
        )
    """)
    # One row per source version that was already offered to the worker, so a
    # consumed, dismissed or empty candidate is never generated twice.
    connection.execute("""
        CREATE TABLE IF NOT EXISTS auto_memory_log (
            entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            version INTEGER NOT NULL CHECK (version >= 1),
            review_id TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (entry_id, version)
        )
    """)


class EnableMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")

    module: Literal["knowledge", "journal"] = "knowledge"
    profile_id: uuid.UUID
    revision: str = Field(pattern=r"^[0-9a-f]{32}$")


def _consent(
    connection: sqlite3.Connection, module: str
) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM auto_memory_consent WHERE module = ?", (module,)
    ).fetchone()


def _kind(module: str) -> str:
    return "note" if module == "knowledge" else "journal"


class AutoMemory:
    def __init__(
        self,
        workspace: Workspace,
        settings: ModelSettings,
        usage_dir,
        *,
        generate=suggest_memory,
    ):
        self.workspace = workspace
        self.settings = settings
        self.ledger = open_cloud_ledger(usage_dir)
        self.generate = generate
        self.stop = threading.Event()
        self.wake = threading.Event()

    @asynccontextmanager
    async def lifespan(self, _app):
        worker = threading.Thread(
            target=self._loop, name="workspace-memory-candidates", daemon=True
        )
        worker.start()
        try:
            yield
        finally:
            self.stop.set()
            self.wake.set()
            await asyncio.to_thread(worker.join, 0.5)

    def _loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.run_once()
            except (sqlite3.Error, OSError):
                pass
            self.wake.wait(3)
            self.wake.clear()

    def enable(self, payload: EnableMemory) -> None:
        with write_transaction(self.workspace) as connection:
            try:
                profile = self.settings.load(
                    "memory_candidate", str(payload.profile_id)
                )
            except DeepSeekConfigError:
                raise HTTPException(
                    409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE"
                ) from None
            if profile.revision != payload.revision:
                raise HTTPException(409, "MODEL_SETTINGS_CHANGED")
            connection.execute(
                "INSERT INTO auto_memory_consent VALUES (?, ?, ?, ?) "
                "ON CONFLICT(module) DO UPDATE SET "
                "profile_id = excluded.profile_id, "
                "fingerprint = excluded.fingerprint, since = excluded.since",
                (payload.module, str(payload.profile_id), profile.fingerprint, utc_now()),
            )
        self.wake.set()

    def disable(self, module: str = "knowledge") -> None:
        with write_transaction(self.workspace) as connection:
            connection.execute(
                "DELETE FROM auto_memory_consent WHERE module = ?", (module,)
            )

    def state(self, module: str = "knowledge") -> dict[str, Any]:
        with read_connection(self.workspace) as connection:
            consent = _consent(connection, module)
        state = "disabled"
        if consent is not None:
            try:
                profile = self._profile(consent)
                state = (
                    "active"
                    if self.ledger.get_usage()["available"] >= profile.reservation
                    else "budget"
                )
            except HTTPException:
                state = "profile"
            except SummaryUsageUnavailable:
                state = "budget"
        return {
            "module": module,
            "state": state,
            "profile_id": consent["profile_id"] if consent else None,
        }

    def _profile(self, consent: sqlite3.Row) -> DeepSeekProfile:
        try:
            profile = self.settings.load(
                "memory_candidate", consent["profile_id"]
            )
        except DeepSeekConfigError:
            raise HTTPException(
                409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE"
            ) from None
        if profile.fingerprint != consent["fingerprint"]:
            raise HTTPException(409, "SUMMARY_CLOUD_CONFIG_CHANGED")
        return profile

    def run_once(self) -> None:
        with read_connection(self.workspace) as connection:
            consents = connection.execute(
                "SELECT * FROM auto_memory_consent ORDER BY module"
            ).fetchall()
        for consent in consents:
            if self.stop.is_set():
                return
            self._run_consent(consent)

    def _run_consent(self, consent: sqlite3.Row) -> None:
        module = str(consent["module"])
        kind = _kind(module)
        with read_connection(self.workspace) as connection:
            source = connection.execute(
                f"SELECT id, version, title, substr(body, 1, ?) AS excerpt "
                f"FROM entries e WHERE kind = ? AND deleted_at IS NULL "
                f"AND is_private = 0 AND updated_at >= ? "
                f"AND trim(substr(body, 1, ?), {WHITESPACE}) <> '' "
                "AND NOT EXISTS (SELECT 1 FROM auto_memory_log l "
                "WHERE l.entry_id = e.id AND l.version = e.version) "
                "AND NOT EXISTS (SELECT 1 FROM memory_reviews r "
                "WHERE r.entry_id = e.id AND r.version = e.version) "
                "ORDER BY updated_at, id LIMIT 1",
                (EXCERPT_LIMIT, kind, consent["since"], EXCERPT_LIMIT),
            ).fetchone()
        if source is None:
            return
        excerpt = str(source["excerpt"])
        try:
            profile = self._profile(consent)
            if self.ledger.get_usage()["available"] < profile.reservation:
                return
        except (HTTPException, SummaryUsageUnavailable):
            return

        request_id = str(uuid.uuid4())
        with write_transaction(self.workspace) as connection:
            connection.execute(
                "INSERT OR IGNORE INTO auto_memory_log "
                "(entry_id, version, review_id, created_at) VALUES (?, ?, NULL, ?)",
                (source["id"], source["version"], utc_now()),
            )

        def check() -> DeepSeekProfile:
            with read_connection(self.workspace) as connection:
                self._check_current(connection, consent, source)
            return self._profile(consent)

        def invoke(target, guard):
            return self.generate(
                target,
                redact_text(source["title"]),
                redact_text(excerpt),
                send_guard=guard,
            )

        try:
            response, _usage = run_cloud_request(
                self.workspace,
                self.ledger,
                request_id,
                check,
                invoke,
                workflow="memory_candidate",
                source_ids=(source["id"],),
            )
            candidate = _parse_candidate(response.text)
            if candidate is None:
                return
            title = str(candidate["title"]).strip()
            body = str(candidate["body"]).strip()
            if not title or not body:
                return
            with write_transaction(self.workspace) as connection:
                self._check_current(connection, consent, source)
                review_id = str(uuid.uuid4())
                connection.execute(
                    "INSERT INTO memory_reviews "
                    "(id, entry_id, version, start, end, title, body, is_private, created_at) "
                    "VALUES (?, ?, ?, 0, ?, ?, ?, (SELECT is_private FROM entries WHERE id = ?), ?)",
                    (review_id, source["id"], source["version"], len(excerpt),
                     title, body, source["id"], utc_now()),
                )
                connection.execute(
                    "UPDATE auto_memory_log SET review_id = ? "
                    "WHERE entry_id = ? AND version = ?",
                    (review_id, source["id"], source["version"]),
                )
        except HTTPException as error:
            if error.detail == "SUMMARY_BUDGET_EXCEEDED":
                # Not a final answer: forget the attempt so the entry is retried
                # once budget returns.
                with write_transaction(self.workspace) as connection:
                    connection.execute(
                        "DELETE FROM auto_memory_log WHERE entry_id = ? AND version = ?",
                        (source["id"], source["version"]),
                    )

    def _check_current(self, connection, consent, source) -> None:
        current = _consent(connection, str(consent["module"]))
        if self.stop.is_set() or current is None or tuple(current) != tuple(consent):
            raise HTTPException(409, "ORGANIZATION_REVOKED")
        active = connection.execute(
            "SELECT 1 FROM entries WHERE id = ? AND kind = ? AND version = ? "
            "AND deleted_at IS NULL AND is_private = 0",
            (source["id"], _kind(str(consent["module"])), source["version"]),
        ).fetchone()
        if active is None:
            raise HTTPException(409, "ORGANIZATION_SOURCE_CHANGED")


def create_auto_memory_router(memory: AutoMemory) -> APIRouter:
    router = APIRouter(prefix="/automatic-organization")

    @router.get("/memory")
    def get_state(
        module: Literal["knowledge", "journal"] = Query(default="knowledge"),
    ):
        return memory.state(module)

    @router.post("/memory/enable")
    def enable(payload: EnableMemory):
        memory.enable(payload)
        return {"ok": True}

    @router.post("/memory/disable")
    def disable(module: Annotated[Literal["knowledge", "journal"], Query()] = "knowledge"):
        memory.disable(module)
        return {"ok": True}

    return router
