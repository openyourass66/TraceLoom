"""Local, reproducible relation suggestions. Never persist unreviewed source text."""

import hashlib
import json
import re
import sqlite3
from typing import Any, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from privacy import entry_privacy, strongest_privacy

_KINDS = {"人物": "person", "项目": "project", "主题": "topic", "时间": "topic", "地点": "topic", "事件": "topic"}
_FIELD = re.compile(r"(?:^|[\s，,；;。])(?P<field>人物|项目|主题|时间|地点|事件)[ \t]*[:：][ \t]*(?P<label>[^，,；;。\r\n、]{1,150})(?=$|[，,；;。\r\n、])")
_LIMIT = 30


class SuggestRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=36, max_length=36)


class Decision(SuggestRequest):
    key: str = Field(pattern="^[a-f0-9]{64}$")
    accept: StrictBool
    type: Literal["related", "involves", "belongs_to"] = "related"
    description: str = Field(default="", max_length=2000)


def create_dismissals(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE relation_dismissals (
            entry_id TEXT NOT NULL REFERENCES entries(id) ON DELETE CASCADE,
            fingerprint TEXT NOT NULL,
            PRIMARY KEY(entry_id, fingerprint)
        )
    """)


def suggest(connection: sqlite3.Connection, entry_id: str) -> dict[str, Any]:
    origin = connection.execute(
        "SELECT version, body, is_private FROM entries WHERE id=? AND deleted_at IS NULL "
        "AND kind IN ('note','journal')", (entry_id,),
    ).fetchone()
    if origin is None:
        raise HTTPException(409, "RELATION_ENDPOINT_UNAVAILABLE")
    body = origin["body"]
    level = entry_privacy(connection, entry_id, bool(origin["is_private"]))
    ignored = {r[0] for r in connection.execute(
        "SELECT fingerprint FROM relation_dismissals WHERE entry_id=?", (entry_id,),
    )}
    # Respect manually removed edges as well as active ones.
    linked = {tuple(row) for row in connection.execute(
        "SELECT to_kind, to_id FROM relations WHERE from_kind='entry' AND from_id=? "
        "UNION SELECT from_kind, from_id FROM relations WHERE to_kind='entry' AND to_id=?",
        (entry_id, entry_id),
    )}
    items = []
    seen = set()

    def add(kind, label, target_id, version, privacy, start, reason):
        target_kind = "entity" if kind in ("person", "topic", "project") else "entry"
        identity = (kind, target_id or label)
        if identity in seen or (target_kind, target_id) in linked:
            return
        seen.add(identity)
        end = start + len(label)
        signature = (entry_id, origin["version"], level, identity, version, privacy, start, end)
        key = hashlib.sha256(json.dumps(signature).encode()).hexdigest()
        if key in ignored:
            return
        items.append({
            "key": key, "label": label, "item_kind": kind, "target_id": target_id,
            "type": "involves" if target_kind == "entity" else "related",
            "privacy_level": strongest_privacy(level, privacy), "reason": reason,
            "excerpt": body[max(0, start - 24):end + 24],
            "source": {"entry_id": entry_id, "version": origin["version"], "start": start, "end": end},
        })

    entities = connection.execute(
        "SELECT id,name,kind,version,privacy_level,archived_at FROM entities ORDER BY id"
    ).fetchall()
    known = {(r["kind"], r["name"]) for r in entities}
    marked = set()
    for match in _FIELD.finditer(body):
        field, raw = match["field"], match["label"]
        name = raw.strip()
        marked.add((_KINDS[field], name))
        if name and (_KINDS[field], name) not in known:
            add(_KINDS[field], name, None, None, level, match.start("label") + raw.index(name), field + "标注")
        if len(items) > _LIMIT:
            break

    def hits():
        for entity in entities:
            if entity["archived_at"] is None:
                yield entity["kind"], entity["name"], entity["id"], entity["version"], entity["privacy_level"]
        for row in connection.execute("""
            SELECT e.id,e.kind,e.title,e.version,e.is_private,p.entry_id AS personal
            FROM entries e LEFT JOIN entry_private_mode p ON e.id=p.entry_id
            LEFT JOIN memory_state m ON e.id=m.entry_id
            WHERE e.deleted_at IS NULL AND e.id<>?
              AND (e.kind<>'memory' OR (m.forgotten_at IS NULL AND m.locked=0))
              AND length(e.title) >= 2
            ORDER BY e.updated_at DESC,e.id
        """, (entry_id,)):
            privacy = "normal" if not row["is_private"] else ("private" if row["personal"] else "local_only")
            yield row["kind"], row["title"], row["id"], row["version"], privacy

    for kind, name, target_id, version, privacy in hits():
        if len(items) > _LIMIT:
            break
        if len(name) < 2 and (kind, name) not in marked:
            continue
        start = body.find(name)
        if start >= 0:
            reason = "正文提及实体" if kind in ("person", "project", "topic") else "正文提及标题"
            add(kind, name, target_id, version, privacy, start, reason)
    return {"items": items[:_LIMIT], "more": len(items) > _LIMIT}
