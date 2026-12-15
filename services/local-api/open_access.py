"""Session-scoped read access. External clients never get the desktop credential."""
import hmac
import json
import secrets
import threading
import time
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from entries import BODY_MAX_LENGTH, VISIBLE_ENTRY, Workspace, read_connection
from memory_candidates import _forgotten_overlap

PUBLIC_PATHS = {"/open/v1/query", "/open/mcp"}
TTL = 3600


class Grant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entries: dict[UUID, int] = Field(min_length=1, max_length=50)
    client: str = Field(min_length=1, max_length=60)


class Query(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(default="", max_length=150)
    offset: int = Field(default=0, ge=0, le=50)
    limit: int = Field(default=5, ge=1, le=10)
    start: int = Field(default=0, ge=0, le=BODY_MAX_LENGTH)


def eligible(connection, versions):
    rows = connection.execute(
        "SELECT id,kind,title,body,event_date,version,updated_at FROM entries "
        "WHERE deleted_at IS NULL AND is_private=0 AND " + VISIBLE_ENTRY +
        " AND id IN (" + ",".join("?" for _ in versions) + ") ORDER BY updated_at DESC,id",
        tuple(versions),
    )
    for row in rows:
        if (versions[row["id"]] == row["version"] and
                not _forgotten_overlap(connection, row["id"], row["version"], 0, len(row["body"]))):
            yield dict(row)


class OpenAccess:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.bearer = b""
        self.versions = {}
        self.expires = 0
        self.client = ""
        self.calls = 0

    def status(self):
        with self.lock:
            if self.expires <= time.monotonic():
                self.reset()
            return dict(enabled=bool(self.bearer), client=self.client, count=len(self.versions),
                        seconds=max(0, int(self.expires - time.monotonic())), calls=self.calls)

    def grant(self, payload: Grant, request: Request):
        versions = {str(k): v for k, v in payload.entries.items()}
        with read_connection(self.workspace) as db:
            if sum(1 for _ in eligible(db, versions)) != len(versions):
                raise HTTPException(409, "ACCESS_SOURCE_CHANGED")
        token = secrets.token_urlsafe(32)
        with self.lock:
            self.reset()
            self.versions = versions
            self.bearer = b"Bearer " + token.encode()
            self.client = payload.client
            self.expires = time.monotonic() + TTL
        port = request.scope["server"][1]
        return dict(token=token, base=f"http://127.0.0.1:{port}/open")

    def revoke(self):
        with self.lock:
            self.reset()
        return {"enabled": False}

    def authorize(self, request):
        with self.lock:
            supplied = request.headers.get("authorization", "").encode("latin1")
            if (not self.bearer or time.monotonic() >= self.expires or
                    not hmac.compare_digest(supplied, self.bearer) or "origin" in request.headers):
                raise HTTPException(401, "unauthorized")
            return self.versions.copy()

    def query(self, request: Request, payload: Query):
        versions = self.authorize(request)
        with read_connection(self.workspace) as db:
            allowed = set()
            needle = payload.query.casefold().strip()
            total = 0
            page = []
            for row in eligible(db, versions):
                allowed.add(row["id"])
                if needle and needle not in row["title"].casefold() and needle not in row["body"].casefold():
                    continue
                total += 1
                if total <= payload.offset or len(page) >= payload.limit:
                    continue
                page.append(row)
                row["length"] = len(row["body"])
                row["body"] = row["body"][payload.start:payload.start + 4000]
                row["history"] = [dict(item) for item in db.execute(
                    "SELECT version,updated_at FROM entry_revisions WHERE entry_id=? "
                    "AND is_private=0 ORDER BY version DESC LIMIT 10", (row["id"],))]
            links = []
            if allowed:
                marks = ",".join("?" for _ in allowed)
                links = [dict(r) for r in db.execute(
                    "SELECT from_id,to_id,type FROM relations WHERE removed_at IS NULL AND is_private=0 "
                    "AND from_kind='entry' AND to_kind='entry' "
                    f"AND from_id IN ({marks}) AND to_id IN ({marks}) "
                    f"AND (source_entry_id IS NULL OR source_entry_id IN ({marks})) LIMIT 100",
                    tuple(allowed) * 3)]
        self.authorize(request)
        with self.lock:
            self.calls += 1
        return {"total": total, "entries": page, "relations": links}

    def mcp(self, request: Request, payload: dict):
        self.authorize(request)
        method = payload.get("method")
        ident = payload.get("id")
        envelope = {"jsonrpc": "2.0", "id": ident}

        def error(code, message):
            return {**envelope, "error": {"code": code, "message": message}}

        if payload.get("jsonrpc") != "2.0" or not isinstance(method, str):
            return error(-32600, "Invalid request")
        if "id" not in payload:
            return Response(status_code=202)
        args = payload.get("params", {})
        if not isinstance(args, dict):
            return error(-32602, "Invalid params")
        if method == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                      "serverInfo": {"name": "zhiji", "version": "0.6.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [{"name": "zhiji_query", "description": "Search authorized Zhiji entries and relations",
                                 "inputSchema": Query.model_json_schema(), "annotations": {"readOnlyHint": True}}]}
        elif method == "tools/call" and args.get("name") == "zhiji_query":
            try:
                data = self.query(request, Query.model_validate(args.get("arguments", {})))
            except ValidationError:
                return error(-32602, "Invalid params")
            result = {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False)}]}
        elif method == "tools/call":
            return error(-32602, "Unknown tool")
        else:
            return error(-32601, "Method not found")
        return {**envelope, "result": result}

    def router(self):
        router = APIRouter()
        router.get("/access/status")(self.status)
        router.post("/access/grant")(self.grant)
        router.post("/access/revoke")(self.revoke)
        router.post("/open/v1/query")(self.query)
        router.post("/open/mcp")(self.mcp)
        return router
