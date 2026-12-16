"""Application model profiles with credentials held outside the workspace database."""

from __future__ import annotations

import hashlib
import http.client
import json
import re
import sqlite3
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import (
    BaseModel, ConfigDict, Field, SecretStr, StrictBool, StrictInt, ValidationError, field_validator,
    model_validator,
)

from entries import Workspace
from summary_deepseek import (
    DEEPSEEK_URL, LOCAL_ENDPOINT_PATH, LOCAL_PROVIDER, DeepSeekConfigError, DeepSeekProfile,
    load_deepseek,
)
from windows_credentials import CredentialUnavailable, WindowsCredentials

Task = Literal[
    "summary", "question", "memory_candidate", "organization", "review", "extraction",
    "duplicate_check",
]
Provider = Literal["GPT", "DeepSeek", "兼容 API", "本地模型"]
CC_SWITCH = "cc-switch"
FALLBACK_PREFIX = "fallback:"
FALLBACK_TASKS = frozenset(
    {"summary", "question", "memory_candidate", "review", "extraction", "duplicate_check"}
)
GPT_URL = "https://api.openai.com/v1/responses"
DATABASE_NAME = "model-settings.sqlite3"


class Credentials(Protocol):
    def read(self, alias: str) -> str | None: ...
    def write(self, alias: str, token: str) -> None: ...
    def delete(self, alias: str) -> None: ...


class ProfileFields(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=80)
    provider: Provider
    model: str = Field(min_length=1, max_length=200, pattern=r"^[!-~]+$")
    endpoint: str = Field(min_length=1, max_length=400)
    input_price: StrictInt = Field(ge=0, le=1_000_000)
    output_price: StrictInt = Field(ge=0, le=1_000_000)
    input_limit: StrictInt = Field(ge=2048, le=10_000_000)

    @field_validator("endpoint")
    @classmethod
    def validate_endpoint(cls, endpoint: str) -> str:
        if not endpoint.isascii() or any(not 33 <= ord(c) <= 126 for c in endpoint):
            raise ValueError("invalid endpoint")
        url = urlsplit(endpoint)
        try:
            port = url.port
        except ValueError:
            raise ValueError("invalid endpoint") from None
        if url.scheme == "http":
            valid = (
                url.hostname == "127.0.0.1"
                and port is not None
                and 0 < port <= 65535
                and url.path == LOCAL_ENDPOINT_PATH
            )
        elif url.scheme == "https":
            valid = (
                bool(url.hostname)
                and port != 0
                and re.fullmatch(r"/(?:[a-zA-Z0-9_.-]+/)*responses", url.path) is not None
                and not set(url.path.split("/")) & {".", ".."}
            )
        else:
            valid = False
        if (
            not valid
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or "?" in endpoint
            or "#" in endpoint
        ):
            raise ValueError("invalid endpoint")
        return endpoint

    @model_validator(mode="after")
    def validate_provider_endpoint(self) -> ProfileFields:
        local = self.provider == LOCAL_PROVIDER
        if (self.provider == "GPT" and self.endpoint != GPT_URL) or (
            self.provider == "DeepSeek" and self.endpoint != DEEPSEEK_URL
        ):
            raise ValueError("use the canonical provider endpoint or the custom provider")
        if local:
            if urlsplit(self.endpoint).scheme != "http" or self.input_price or self.output_price:
                raise ValueError("local models require a loopback HTTP endpoint with zero prices")
        elif urlsplit(self.endpoint).scheme != "https":
            raise ValueError("cloud providers require HTTPS")
        return self


class SaveProfile(ProfileFields):
    id: uuid.UUID | None = None
    revision: str | None = None
    api_key: SecretStr | None = None


class ProfileId(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID


class Assignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    task: Task
    id: uuid.UUID | Literal["cc-switch"]
    fallback: StrictBool = False

    @model_validator(mode="after")
    def validate_fallback(self) -> Assignment:
        if self.fallback and self.task not in FALLBACK_TASKS:
            raise ValueError("task has no fallback")
        return self


class ModelSettings:
    def __init__(self, root: Path, credentials: Credentials | None = None):
        self.path = root / DATABASE_NAME
        identity = hashlib.sha256(str(root.resolve()).casefold().encode()).hexdigest()[:24]
        self.credentials = credentials if credentials is not None else WindowsCredentials(f"Zhiji/Models/{identity}")

    @contextmanager
    def _transaction(self, write: bool = False):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        try:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS profiles "
                "(id TEXT PRIMARY KEY, revision TEXT NOT NULL, metadata TEXT NOT NULL, credential TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS assignments "
                "(task TEXT PRIMARY KEY, profile_id TEXT NOT NULL REFERENCES profiles(id) ON DELETE CASCADE)"
            )
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield connection
            connection.commit()
        finally:
            connection.close()

    def list(self) -> dict[str, Any]:
        with self._transaction() as connection:
            profiles = [
                {**json.loads(row["metadata"]), "id": row["id"], "revision": row["revision"]}
                for row in connection.execute("SELECT * FROM profiles ORDER BY id")
            ]
            assignments: dict[str, str] = {}
            fallbacks: dict[str, str] = {}
            for row in connection.execute("SELECT task, profile_id FROM assignments"):
                task, profile_id = row["task"], row["profile_id"]
                if task.startswith(FALLBACK_PREFIX):
                    fallbacks[task.removeprefix(FALLBACK_PREFIX)] = profile_id
                else:
                    assignments[task] = profile_id
        return {"profiles": profiles, "assignments": assignments, "fallbacks": fallbacks}

    def save(self, request: SaveProfile) -> dict[str, Any]:
        profile_id = str(request.id or uuid.uuid4())
        revision = uuid.uuid4().hex
        local = request.provider == LOCAL_PROVIDER
        metadata = request.model_dump(exclude={"id", "revision", "api_key"})
        new_alias = None
        old_alias = None
        try:
            with self._transaction(write=True) as connection:
                old = connection.execute("SELECT * FROM profiles WHERE id = ?", (profile_id,)).fetchone()
                if request.id is not None and (old is None or old["revision"] != request.revision):
                    raise HTTPException(409, "MODEL_SETTINGS_CHANGED")
                old_alias = old["credential"] if old is not None else None
                if local:
                    # Loopback models never use credentials, including a stale
                    # cloud key from the profile being converted.
                    token = ""
                else:
                    token = request.api_key.get_secret_value() if request.api_key else ""
                    if not token and (
                        old is None or json.loads(old["metadata"])["endpoint"] != request.endpoint
                    ):
                        raise HTTPException(422, "MODEL_KEY_REQUIRED")
                    if token:
                        if re.fullmatch(r"[!-~]{1,2560}", token) is None:
                            raise HTTPException(422, "MODEL_KEY_INVALID")
                        new_alias = uuid.uuid4().hex
                        self.credentials.write(new_alias, token)
                connection.execute(
                    "INSERT INTO profiles VALUES (?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                    "revision = excluded.revision, metadata = excluded.metadata, credential = excluded.credential",
                    (
                        profile_id, revision, json.dumps(metadata, ensure_ascii=False),
                        "" if local else (new_alias or old_alias),
                    ),
                )
        except BaseException:
            if new_alias:
                with suppress(CredentialUnavailable):
                    self.credentials.delete(new_alias)
            raise
        if old_alias and (new_alias or local):
            with suppress(CredentialUnavailable):
                self.credentials.delete(old_alias)
        return {**metadata, "id": profile_id, "revision": revision}

    def delete(self, request: ProfileId) -> None:
        with self._transaction(write=True) as connection:
            row = connection.execute(
                "DELETE FROM profiles WHERE id = ? RETURNING credential", (str(request.id),)
            ).fetchone()
        if row:
            with suppress(CredentialUnavailable):
                self.credentials.delete(row[0])

    def assign(self, request: Assignment) -> None:
        task = f"{FALLBACK_PREFIX}{request.task}" if request.fallback else request.task
        with self._transaction(write=True) as connection:
            if request.id == CC_SWITCH:
                connection.execute("DELETE FROM assignments WHERE task = ?", (task,))
            else:
                identifier = str(request.id)
                if connection.execute("SELECT 1 FROM profiles WHERE id = ?", (identifier,)).fetchone() is None:
                    raise HTTPException(404, "MODEL_NOT_FOUND")
                if request.fallback:
                    chosen = connection.execute(
                        "SELECT profile_id FROM assignments WHERE task = ?", (request.task,)
                    ).fetchone()
                    if chosen is not None and chosen[0] == identifier:
                        raise HTTPException(409, "MODEL_FALLBACK_CONFLICT")
                else:
                    connection.execute(
                        "DELETE FROM assignments WHERE task = ? AND profile_id = ?",
                        (f"{FALLBACK_PREFIX}{request.task}", identifier),
                    )
                connection.execute(
                    "INSERT INTO assignments VALUES (?, ?) "
                    "ON CONFLICT(task) DO UPDATE SET profile_id = excluded.profile_id",
                    (task, identifier),
                )

    def load(self, task: Task, selection: str | None = None, legacy=load_deepseek) -> DeepSeekProfile:
        try:
            if selection != CC_SWITCH:
                with self._transaction() as connection:
                    if selection is None:
                        chosen = connection.execute("SELECT profile_id FROM assignments WHERE task = ?", (task,)).fetchone()
                        selection = chosen[0] if chosen else None
                    if selection is not None:
                        row = connection.execute("SELECT * FROM profiles WHERE id = ?", (selection,)).fetchone()
                        if row is None:
                            raise DeepSeekConfigError()
                        metadata = ProfileFields.model_validate_json(row["metadata"])
                        local = metadata.provider == LOCAL_PROVIDER
                        token = "" if local else self.credentials.read(row["credential"])
                        if not local and not token:
                            raise DeepSeekConfigError()
                        fingerprint = hashlib.sha256(f"{row['revision']}\0{token}".encode()).hexdigest()
                        return DeepSeekProfile(
                            token=token, model=metadata.model, fingerprint=fingerprint, url=metadata.endpoint,
                            provider=metadata.provider, input_price=metadata.input_price, cached_price=metadata.input_price,
                            output_price=metadata.output_price, input_limit=metadata.input_limit, managed=True,
                            revision=row["revision"],
                        )
            return legacy()
        except (CredentialUnavailable, sqlite3.Error, OSError, ValidationError):
            raise DeepSeekConfigError() from None


def select_profile(settings: ModelSettings | None, task: Task, selection: str | None, legacy) -> DeepSeekProfile:
    if settings is not None:
        return settings.load(task, selection, legacy)
    if selection not in (None, CC_SWITCH):
        raise DeepSeekConfigError()
    return legacy()


def test_connection(profile: DeepSeekProfile, connection_factory=None) -> dict[str, Any]:
    endpoint = urlsplit(profile.url)
    path = endpoint.path.removesuffix("/responses") + "/models"
    local = profile.provider == LOCAL_PROVIDER
    headers = {"Accept": "application/json"}
    if not local:
        headers["Authorization"] = f"Bearer {profile.token}"
    if connection_factory is None:
        connection_factory = (
            http.client.HTTPConnection if local else http.client.HTTPSConnection
        )
    try:
        connection = connection_factory(endpoint.hostname, port=endpoint.port, timeout=10)
        try:
            connection.request("GET", path, headers=headers)
            response = connection.getresponse()
            if response.status in (401, 403):
                raise HTTPException(409, "MODEL_TEST_AUTH")
            if response.status != 200:
                raise HTTPException(409, "MODEL_TEST_REJECTED")
            raw = response.read(1_048_577)
            if len(raw) > 1_048_576:
                raise ValueError("response too large")
            models = json.loads(raw)["data"]
            if not isinstance(models, list):
                raise ValueError("invalid models response")
            return {"available": any(isinstance(item, dict) and item.get("id") == profile.model for item in models)}
        finally:
            connection.close()
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        raise HTTPException(409, "MODEL_TEST_UNAVAILABLE") from None


def create_model_settings_router(workspace: Workspace, settings: ModelSettings) -> APIRouter:
    router = APIRouter(prefix="/model-settings")

    @router.get("")
    def list_profiles() -> dict[str, Any]:
        try:
            return settings.list()
        except (sqlite3.Error, OSError):
            raise HTTPException(409, "MODEL_SETTINGS_UNAVAILABLE") from None

    @router.post("/{action}")
    async def change_profiles(action: str, request: Request) -> Any:
        from starlette.concurrency import run_in_threadpool

        if action not in ("save", "delete", "assign", "test"):
            raise HTTPException(404, "MODEL_ACTION_INVALID")
        try:
            raw = await request.body()
            if len(raw) > 16_384:
                raise ValueError
            model = {"save": SaveProfile, "delete": ProfileId, "assign": Assignment, "test": ProfileId}[action]
            payload = model.model_validate_json(raw)
        except (ValueError, ValidationError):
            raise HTTPException(422, "MODEL_SETTINGS_INVALID") from None

        def apply():
            try:
                if action == "test":
                    return test_connection(settings.load("summary", str(payload.id)))
                with workspace.lock:
                    if action == "save":
                        return settings.save(payload)
                    if action == "delete":
                        settings.delete(payload)
                    else:
                        settings.assign(payload)
                return {"ok": True}
            except DeepSeekConfigError:
                raise HTTPException(409, "SUMMARY_CLOUD_CONFIG_UNAVAILABLE") from None
            except (sqlite3.Error, OSError, CredentialUnavailable):
                raise HTTPException(409, "MODEL_SETTINGS_UNAVAILABLE") from None

        return await run_in_threadpool(apply)

    return router
