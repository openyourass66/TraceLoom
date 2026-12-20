"""Local collections, favorites and archives linked to existing entry IDs."""

from __future__ import annotations

import sqlite3
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from entries import (
    CATEGORY_MAX_LENGTH, VISIBLE_ENTRY, EntryCreate, Workspace, _regular_entry,
    _replace_entry, _revision_snapshot, read_connection, write_transaction,
)

DEFAULT_CATEGORIES = (
    "收集箱", "日记", "生活与经历", "人物与关系", "阅读与兴趣",
    "学习与技术", "项目与创作", "实用资料", "归档",
)


def create_organization_schema(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE categories (name TEXT PRIMARY KEY NOT NULL)")
    connection.execute("""
        CREATE TABLE entry_categories (
            entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            category TEXT NOT NULL REFERENCES categories(name),
            PRIMARY KEY (entry_id, category)
        )
    """)
    connection.execute("""
        CREATE TABLE entry_organization (
            entry_id TEXT PRIMARY KEY NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            favorite INTEGER NOT NULL DEFAULT 0 CHECK (favorite IN (0, 1)),
            archived INTEGER NOT NULL DEFAULT 0 CHECK (archived IN (0, 1))
        )
    """)
    connection.executemany("INSERT INTO categories (name) VALUES (?)", [(name,) for name in DEFAULT_CATEGORIES])


class OrganizationChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["create_category", "add_category", "remove_category", "favorite", "unfavorite", "archive", "unarchive"]
    ids: list[UUID] = Field(default_factory=list, max_length=100)
    category: str | None = Field(default=None, max_length=CATEGORY_MAX_LENGTH)
    scope: Literal["knowledge", "journal"] | None = None

    @field_validator("category")
    @classmethod
    def clean_category(cls, value: str | None) -> str | None:
        return value.strip() or None if value else None


def _categories(connection: sqlite3.Connection) -> list[str]:
    names = {
        row[0] for row in connection.execute(
            "SELECT name FROM categories UNION SELECT category FROM entries "
            f"WHERE kind <> 'memory' AND deleted_at IS NULL AND category IS NOT NULL AND {VISIBLE_ENTRY}"
        )
    }
    return [*DEFAULT_CATEGORIES, *sorted(names.difference(DEFAULT_CATEGORIES))]


def organization_snapshot(connection: sqlite3.Connection) -> dict[str, Any]:
    details: dict[str, Any] = {}
    for row in connection.execute(
        "SELECT e.id, e.category, coalesce(o.favorite, 0), coalesce(o.archived, 0) "
        "FROM entries e LEFT JOIN entry_organization o ON o.entry_id = e.id "
        "WHERE e.deleted_at IS NULL AND e.kind <> 'memory' "
        "AND (e.category IS NOT NULL OR o.favorite OR o.archived OR EXISTS "
        "(SELECT 1 FROM entry_categories c WHERE c.entry_id = e.id))"
    ):
        entry_id, primary, favorite, archived = row
        details[entry_id] = {"categories": [primary] if primary else [], "favorite": bool(favorite), "archived": bool(archived)}
    for entry_id, category in connection.execute("SELECT entry_id, category FROM entry_categories ORDER BY category"):
        if entry_id in details and category not in details[entry_id]["categories"]:
            details[entry_id]["categories"].append(category)
    return {"categories": _categories(connection), "entries": details}


def _set_flag(connection: sqlite3.Connection, entry_id: str, action: str) -> None:
    column = "favorite" if action in ("favorite", "unfavorite") else "archived"
    enabled = int(action in ("favorite", "archive"))
    connection.execute(
        f"INSERT INTO entry_organization (entry_id, {column}) VALUES (?, ?) "
        f"ON CONFLICT(entry_id) DO UPDATE SET {column} = excluded.{column}",
        (entry_id, enabled),
    )


def _change_category(connection: sqlite3.Connection, row: sqlite3.Row, name: str, add: bool) -> None:
    if add:
        connection.execute(
            "INSERT INTO entry_categories (entry_id, category) VALUES (?, ?) ON CONFLICT DO NOTHING",
            (row["id"], name),
        )
        return
    connection.execute("DELETE FROM entry_categories WHERE entry_id = ? AND category = ?", (row["id"], name))
    if row["category"] == name:
        snapshot = _revision_snapshot(row)
        snapshot["category"] = None
        _replace_entry(connection, row, EntryCreate.model_validate(snapshot))


def create_organization_router(workspace: Workspace) -> APIRouter:
    router = APIRouter()

    @router.get("/organization")
    def list_organization() -> dict[str, Any]:
        with read_connection(workspace) as connection:
            return organization_snapshot(connection)

    @router.post("/organization")
    def change_organization(payload: OrganizationChange) -> dict[str, Any]:
        name = payload.category
        with write_transaction(workspace) as connection:
            if payload.action == "create_category":
                if payload.ids or name is None:
                    raise HTTPException(status_code=422, detail="CATEGORY_REQUIRED")
                connection.execute("INSERT INTO categories (name) VALUES (?) ON CONFLICT DO NOTHING", (name,))
                return organization_snapshot(connection)

            ids = list(dict.fromkeys(str(value) for value in payload.ids))
            if not ids:
                raise HTTPException(status_code=422, detail="ENTRY_SELECTION_REQUIRED")
            rows = [_regular_entry(connection, entry_id) for entry_id in ids]
            if payload.scope == "knowledge" and any(row["kind"] != "note" for row in rows):
                raise HTTPException(status_code=422, detail="ORGANIZATION_SCOPE_INVALID")
            if payload.scope == "journal" and any(row["kind"] != "journal" for row in rows):
                raise HTTPException(status_code=422, detail="ORGANIZATION_SCOPE_INVALID")
            if any(row["deleted_at"] is not None for row in rows):
                raise HTTPException(status_code=409, detail="ENTRY_STATE_CONFLICT")
            if payload.action in ("archive", "unarchive") and any(row["kind"] == "note" for row in rows):
                raise HTTPException(status_code=422, detail="ORGANIZATION_SCOPE_INVALID")
            if payload.action in ("add_category", "remove_category"):
                if name is None or name not in _categories(connection):
                    raise HTTPException(status_code=422, detail="CATEGORY_REQUIRED")
                connection.execute("INSERT INTO categories (name) VALUES (?) ON CONFLICT DO NOTHING", (name,))
                for row in rows:
                    _change_category(connection, row, name, payload.action == "add_category")
            else:
                if name is not None:
                    raise HTTPException(status_code=422, detail="VALIDATION_FAILED")
                for entry_id in ids:
                    _set_flag(connection, entry_id, payload.action)
            return organization_snapshot(connection)

    return router
