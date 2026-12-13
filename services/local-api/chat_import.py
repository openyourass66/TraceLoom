"""Import ChatGPT, QQ and WeChat exports as one private searchable note.

Each source file is kept unchanged as the entry original.  Only the readable
conversation is projected into the note body, and that projection is never
silently shortened: an export that contains unsupported message content is
reported as a failed import instead.  Source paths never enter the note title,
body or import response.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from entries import BODY_MAX_LENGTH, TITLE_MAX_LENGTH, Workspace
from vault_files import encrypt_original_stream
from workspace_files import (
    _commit_import,
    _remove_quietly,
    _vault_key,
    file_signature,
)

ChatFormat = Literal["chatgpt", "qq", "wechat"]

MAX_CHAT_IMPORT_BYTES = 50 * 1024 * 1024
MAX_PATH_LENGTH = 32767

FORMAT_EXTENSIONS = {"chatgpt": ".json", "qq": ".txt", "wechat": ".csv"}
FORMAT_LABELS = {"chatgpt": "ChatGPT 聊天记录", "qq": "QQ 聊天记录", "wechat": "微信聊天记录"}
MEDIA_TYPES = {
    "chatgpt": "application/json",
    "qq": "text/plain",
    "wechat": "text/csv",
}

FAILED = "failed"

INVALID_PATH = "invalid_path"
UNSUPPORTED_EXTENSION = "unsupported_extension"
NOT_A_FILE = "not_a_file"
FILE_TOO_LARGE = "file_too_large"
EMPTY_CHAT_EXPORT = "empty_chat_export"
INVALID_ENCODING = "invalid_encoding"
INVALID_CHAT_EXPORT = "invalid_chat_export"
UNSUPPORTED_CHAT_EXPORT = "unsupported_chat_export"
CONTENT_TOO_LARGE = "content_too_large"
READ_FAILED = "read_failed"
ORIGINAL_WRITE_FAILED = "original_write_failed"

ROLE_LABELS = {
    "user": "用户",
    "assistant": "助手",
    "system": "系统",
    "tool": "工具",
    "function": "函数",
}

# QQ TXT exports put one timestamped sender header before several content lines.
QQ_HEADER = re.compile(
    r"^\[?(?P<time>\d{4}[-/]\d{1,2}[-/]\d{1,2}[ T]\d{1,2}:\d{2}"
    r"(?::\d{2})?)\]?\s+(?P<sender>\S.*)$"
)

TIME_HEADERS = frozenset({
    "time", "datetime", "timestamp", "date",
    "时间", "日期", "发送时间", "消息时间", "日期时间",
})
SENDER_HEADERS = frozenset({
    "sender", "from", "name", "nickname",
    "发送者", "发送人", "发送人昵称", "昵称", "用户", "联系人",
})
CONTENT_HEADERS = frozenset({
    "content", "message", "text", "body",
    "内容", "消息", "消息内容", "正文", "聊天内容",
})


class ChatImportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str
    format: ChatFormat


class ChatImportError(Exception):
    """A parse failure carrying only a stable, non-sensitive label."""

    def __init__(self, label: str) -> None:
        super().__init__(label)
        self.label = label


def _result(
    name: str,
    status: str,
    entry_id: str | None = None,
    version: int | None = None,
    detail: str | None = None,
) -> dict[str, Any]:
    return {
        "name": name,
        "status": status,
        "id": entry_id,
        "version": version,
        "detail": detail,
    }


def _single_line(value: str) -> str:
    """Keep content-derived labels on one line without changing their text."""

    return " ".join(value.splitlines()).strip()


def _display_name(value: str) -> str:
    return _single_line(value) or "chat-export"


def _title(format_name: str, name: str, session_title: str | None = None) -> str:
    label = FORMAT_LABELS[format_name]
    if session_title:
        value = f"{label}：{session_title}"
    else:
        value = f"{label}：{Path(name).stem or name}"
    return value[:TITLE_MAX_LENGTH]


def _decode_text(raw: bytes) -> str:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            # Older Chinese QQ/WeChat exports may use the system ANSI code page.
            text = raw.decode("gb18030")
        except UnicodeDecodeError:
            raise ChatImportError(INVALID_ENCODING) from None
    if "\x00" in text:
        raise ChatImportError(INVALID_ENCODING)
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _decode_json(raw: bytes) -> Any:
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ChatImportError(INVALID_ENCODING) from None
    if "\x00" in text:
        raise ChatImportError(INVALID_ENCODING)
    try:
        return json.loads(text)
    except MemoryError:
        raise ChatImportError(CONTENT_TOO_LARGE) from None
    except (json.JSONDecodeError, RecursionError, ValueError):
        raise ChatImportError(INVALID_CHAT_EXPORT) from None


def _format_timestamp(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        moment = datetime.fromtimestamp(value, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return moment.strftime("%Y-%m-%d %H:%M:%S UTC")


def _role_label(role: Any) -> str:
    if not isinstance(role, str) or not role.strip():
        raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
    clean = role.strip()
    return _single_line(ROLE_LABELS.get(clean.lower(), clean))


def _chatgpt_messages(
    conversation: dict[str, Any],
) -> list[tuple[str, str | None, str]]:
    mapping = conversation.get("mapping")
    current = conversation.get("current_node")
    if not isinstance(mapping, dict) or not isinstance(current, str) or not current:
        raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
    if current not in mapping:
        raise ChatImportError(INVALID_CHAT_EXPORT)

    chain: list[dict[str, Any]] = []
    seen: set[str] = set()
    node_id: str | None = current
    while node_id:
        if node_id in seen:
            raise ChatImportError(INVALID_CHAT_EXPORT)
        seen.add(node_id)
        node = mapping.get(node_id)
        if not isinstance(node, dict):
            raise ChatImportError(INVALID_CHAT_EXPORT)
        chain.append(node)
        parent = node.get("parent")
        if parent is not None and not isinstance(parent, str):
            raise ChatImportError(INVALID_CHAT_EXPORT)
        node_id = parent
    chain.reverse()

    messages: list[tuple[str, str | None, str]] = []
    for node in chain:
        message = node.get("message")
        if message is None:
            continue
        if not isinstance(message, dict):
            raise ChatImportError(INVALID_CHAT_EXPORT)
        author = message.get("author")
        role = author.get("role") if isinstance(author, dict) else None
        label = _role_label(role)
        content = message.get("content")
        if not isinstance(content, dict):
            raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
        content_type = content.get("content_type")
        if content_type not in ("text", "multimodal_text"):
            raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
        parts = content.get("parts")
        if not isinstance(parts, list):
            raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
        if any(not isinstance(part, str) for part in parts):
            # Images, files and other multimodal parts cannot be represented in
            # a text note; fail explicitly instead of dropping them.
            raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
        text = "\n".join(parts).strip()
        if not text:
            continue
        messages.append((label, _format_timestamp(message.get("create_time")), text))
    return messages


def _parse_chatgpt(raw: bytes) -> tuple[str | None, str]:
    data = _decode_json(raw)
    if isinstance(data, dict) and "mapping" in data:
        conversations = [data]
    elif isinstance(data, list):
        conversations = data
    else:
        raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
    if not conversations:
        raise ChatImportError(EMPTY_CHAT_EXPORT)
    if any(not isinstance(item, dict) for item in conversations):
        raise ChatImportError(INVALID_CHAT_EXPORT)

    sections: list[str] = []
    first_title: str | None = None
    total_messages = 0
    for conversation in conversations:
        title_value = conversation.get("title")
        if title_value is not None and not isinstance(title_value, str):
            raise ChatImportError(INVALID_CHAT_EXPORT)
        title = _single_line(title_value or "") or "未命名会话"
        if first_title is None:
            first_title = title
        messages = _chatgpt_messages(conversation)
        total_messages += len(messages)
        if not messages:
            continue
        lines = [f"## 会话：{title}"]
        for role, timestamp, text in messages:
            heading = f"### {role} · {timestamp}" if timestamp else f"### {role}"
            lines.extend([heading, text])
        sections.append("\n\n".join(lines))
    if total_messages == 0:
        raise ChatImportError(EMPTY_CHAT_EXPORT)
    body = "\n\n".join(sections)
    return (first_title if len(conversations) == 1 else None), body


def _parse_qq(raw: bytes) -> tuple[str | None, str]:
    text = _decode_text(raw)
    records: list[tuple[str, str, str]] = []
    timestamp: str | None = None
    sender: str | None = None
    content: list[str] = []

    def finish() -> None:
        if timestamp is None or sender is None:
            return
        value = "\n".join(content).strip("\n")
        records.append((timestamp, sender, value))

    for line in text.splitlines():
        match = QQ_HEADER.match(line)
        if match:
            finish()
            timestamp = _single_line(match.group("time"))
            sender = _single_line(match.group("sender"))
            content = []
            continue
        if timestamp is None:
            if line.strip():
                raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
            continue
        content.append(line)
    finish()

    if not records:
        raise ChatImportError(EMPTY_CHAT_EXPORT)
    if any(not value for _time, _sender, value in records):
        raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
    sections = [
        f"## {timestamp} · {sender}\n\n{value}"
        for timestamp, sender, value in records
    ]
    return None, "\n\n".join(sections)


def _column_indexes(header: list[str]) -> tuple[int, int, int]:
    def find(aliases: frozenset[str]) -> int | None:
        for index, value in enumerate(header):
            if value.strip().lower().lstrip("\ufeff") in aliases:
                return index
        return None

    time_index = find(TIME_HEADERS)
    sender_index = find(SENDER_HEADERS)
    content_index = find(CONTENT_HEADERS)
    if time_index is None or sender_index is None or content_index is None:
        raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
    return time_index, sender_index, content_index


def _parse_wechat(raw: bytes) -> tuple[str | None, str]:
    text = _decode_text(raw)
    try:
        rows = list(csv.reader(io.StringIO(text, newline="")))
    except csv.Error:
        raise ChatImportError(INVALID_CHAT_EXPORT) from None
    except MemoryError:
        raise ChatImportError(CONTENT_TOO_LARGE) from None

    header_index = next(
        (index for index, row in enumerate(rows) if any(cell.strip() for cell in row)),
        None,
    )
    if header_index is None:
        raise ChatImportError(EMPTY_CHAT_EXPORT)
    time_index, sender_index, content_index = _column_indexes(rows[header_index])
    required = max(time_index, sender_index, content_index)

    records: list[tuple[str, str, str]] = []
    for row in rows[header_index + 1:]:
        if not any(cell.strip() for cell in row):
            continue
        if len(row) <= required or len(row) > len(rows[header_index]):
            # Do not silently drop cells that are probably an unquoted
            # continuation of the content column.
            raise ChatImportError(INVALID_CHAT_EXPORT)
        timestamp = _single_line(row[time_index])
        sender = _single_line(row[sender_index])
        content = row[content_index].strip()
        if not timestamp or not sender:
            raise ChatImportError(UNSUPPORTED_CHAT_EXPORT)
        records.append((timestamp, sender, content))

    if not records:
        raise ChatImportError(EMPTY_CHAT_EXPORT)
    if not any(value for _time, _sender, value in records):
        raise ChatImportError(EMPTY_CHAT_EXPORT)
    sections = [
        f"## {timestamp} · {sender}\n\n{value}"
        for timestamp, sender, value in records
    ]
    return None, "\n\n".join(sections)


def _read_source(path: Path) -> tuple[bytes, tuple[int, ...]]:
    try:
        size = path.stat().st_size
        signature = file_signature(path)
    except OSError:
        raise ChatImportError(READ_FAILED) from None
    if size > MAX_CHAT_IMPORT_BYTES:
        raise ChatImportError(FILE_TOO_LARGE)
    try:
        with path.open("rb") as handle:
            raw = handle.read(MAX_CHAT_IMPORT_BYTES + 1)
    except OSError:
        raise ChatImportError(READ_FAILED) from None
    if len(raw) > MAX_CHAT_IMPORT_BYTES:
        raise ChatImportError(FILE_TOO_LARGE)
    if not raw:
        raise ChatImportError(EMPTY_CHAT_EXPORT)
    return raw, signature


def _stage_original(
    workspace: Workspace, raw: bytes
) -> tuple[Path, str, int, bytes | None]:
    sha256 = hashlib.sha256(raw).hexdigest()
    size = len(raw)
    stage = workspace.staging_dir / f"{uuid.uuid4().hex}.part"
    key = _vault_key(workspace)
    try:
        if key is None:
            with stage.open("xb") as output:
                output.write(raw)
                output.flush()
                os.fsync(output.fileno())
        else:
            # A vault workspace never writes the chat export as plaintext.
            encrypt_original_stream(key, io.BytesIO(raw), stage, sha256, size)
    except OSError:
        _remove_quietly(stage)
        raise ChatImportError(ORIGINAL_WRITE_FAILED) from None
    return stage, sha256, size, key


def _import_chat(
    workspace: Workspace, raw_path: str, format_name: str
) -> dict[str, Any]:
    name = "chat-export"
    stage: Path | None = None
    if format_name not in FORMAT_EXTENSIONS:
        return _result(name, FAILED, detail=UNSUPPORTED_CHAT_EXPORT)

    try:
        try:
            path = Path(raw_path)
            name = _display_name(path.name or name)
            suffix = path.suffix.lower()
        except (TypeError, ValueError):
            return _result(name, FAILED, detail=INVALID_PATH)

        if not isinstance(raw_path, str) or not raw_path.strip():
            return _result(name, FAILED, detail=INVALID_PATH)
        if len(raw_path) > MAX_PATH_LENGTH:
            return _result(name, FAILED, detail=INVALID_PATH)
        try:
            if not path.is_absolute():
                return _result(name, FAILED, detail=INVALID_PATH)
            if suffix != FORMAT_EXTENSIONS[format_name]:
                return _result(name, FAILED, detail=UNSUPPORTED_EXTENSION)
            if not path.is_file():
                return _result(name, FAILED, detail=NOT_A_FILE)
        except (OSError, ValueError):
            return _result(name, FAILED, detail=READ_FAILED)

        try:
            raw, signature = _read_source(path)
            parser = {
                "chatgpt": _parse_chatgpt,
                "qq": _parse_qq,
                "wechat": _parse_wechat,
            }[format_name]
            session_title, conversation = parser(raw)
        except ChatImportError as error:
            return _result(name, FAILED, detail=error.label)

        body = (
            f"# {FORMAT_LABELS[format_name]}\n\n"
            f"来源文件：{name}\n\n"
            f"{conversation}"
        )
        if len(body) > BODY_MAX_LENGTH:
            return _result(name, FAILED, detail=CONTENT_TOO_LARGE)

        stage, sha256, size, key = _stage_original(workspace, raw)
        try:
            unchanged = file_signature(path) == signature
        except OSError:
            unchanged = False
        if not unchanged:
            return _result(name, FAILED, detail=READ_FAILED)
        return _commit_import(
            workspace,
            stage,
            sha256,
            size,
            MEDIA_TYPES[format_name],
            name,
            _title(format_name, name, session_title),
            body,
            key=key,
            privacy_level="private",
        )
    except ChatImportError as error:
        return _result(name, FAILED, detail=error.label)
    except OSError:
        return _result(name, FAILED, detail=ORIGINAL_WRITE_FAILED)
    finally:
        if stage is not None:
            _remove_quietly(stage)


def create_chat_import_router(workspace: Workspace) -> APIRouter:
    router = APIRouter()

    @router.post("/imports/chat")
    def import_chat(payload: ChatImportRequest) -> dict[str, Any]:
        return _import_chat(workspace, payload.path, payload.format)

    return router
