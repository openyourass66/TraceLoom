"""Verify ChatGPT, QQ and WeChat chat exports through the import router.

The checks cover branch selection, role/time sections, multi-line messages,
Chinese CSV header aliases, explicit parse failures, private notes, originals,
search indexing, deduplication and encrypted-vault storage.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
from hashlib import sha256
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient

import chat_import
from chat_import import create_chat_import_router
from entries import Workspace, open_workspace, read_connection
from search import create_search_router
from vault import Vault
from vault_files import decrypt_original

CHATGPT_MARKER = "chatgptbranchmarker2026"
CHATGPT_DISCARDED = "discardedbranchnetworkmarker"
QQ_MARKER = "qqmultilinemarker2026"
WECHAT_MARKER = "wechatcsvmarker2026"
VAULT_MARKER = "vaultchatmarker2026"


def chatgpt_export(marker: str, discarded: str) -> bytes:
    conversations = [
        {
            "title": "项目讨论",
            "current_node": "assistant-1",
            "mapping": {
                "root": {
                    "id": "root",
                    "parent": None,
                    "message": None,
                    "children": ["user-1", "discarded"],
                },
                "user-1": {
                    "id": "user-1",
                    "parent": "root",
                    "children": ["assistant-1"],
                    "message": {
                        "author": {"role": "user", "name": None},
                        "create_time": 1700000000.0,
                        "content": {
                            "content_type": "text",
                            "parts": [f"主线问题 {marker}"],
                        },
                    },
                },
                "assistant-1": {
                    "id": "assistant-1",
                    "parent": "user-1",
                    "children": [],
                    "message": {
                        "author": {"role": "assistant", "name": None},
                        "create_time": 1700000060.0,
                        "content": {
                            "content_type": "text",
                            "parts": ["主线回答，包含中文。", "第二段回答。"],
                        },
                    },
                },
                "discarded": {
                    "id": "discarded",
                    "parent": "root",
                    "children": [],
                    "message": {
                        "author": {"role": "assistant", "name": None},
                        "create_time": 1700000120.0,
                        "content": {
                            "content_type": "text",
                            "parts": [f"不应导入 {discarded}"],
                        },
                    },
                },
            },
        }
    ]
    return json.dumps(conversations, ensure_ascii=False).encode("utf-8")


QQ_EXPORT = """2024-05-01 09:00:00 张三
第一行消息
第二行消息 qqmultilinemarker2026
第三行仍在同一条消息

2024-05-01 09:01:00 李四
收到，中文回复。
"""

WECHAT_EXPORT = """时间,发送者,内容
2024-06-01 10:00:00,王五,微信独特标记 wechatcsvmarker2026
2024-06-01 10:01:00,赵六,"带引号的多行内容
第二行内容"
"""


@contextmanager
def patched(target: Any, name: str, value: Any):
    previous = getattr(target, name)
    setattr(target, name, value)
    try:
        yield
    finally:
        setattr(target, name, previous)


@contextmanager
def client_for(workspace: Workspace):
    app = FastAPI()
    app.include_router(create_chat_import_router(workspace))
    app.include_router(create_search_router(workspace))
    with TestClient(app) as client:
        yield client


def post_chat(client: TestClient, path: Path | str, format: str, expect: int = 200):
    response = client.post(
        "/imports/chat",
        json={"path": str(path), "format": format},
    )
    assert response.status_code == expect, response.text
    return response.json()


def query(workspace: Workspace, statement: str, parameters: tuple[Any, ...] = ()):
    with read_connection(workspace) as connection:
        return connection.execute(statement, parameters).fetchall()


def check_entry(workspace: Workspace, entry_id: str, *markers: str) -> dict[str, Any]:
    row = query(
        workspace,
        "SELECT id, title, body, is_private FROM entries WHERE id = ?",
        (entry_id,),
    )[0]
    assert row["is_private"] == 1, row
    private = query(
        workspace,
        "SELECT 1 FROM entry_private_mode WHERE entry_id = ?",
        (entry_id,),
    )
    assert private, "chat note is not marked private"
    for marker in markers:
        assert marker in row["body"], (marker, row["body"])
    return row


def check_original(
    workspace: Workspace, entry_id: str, source: Path, media_type: str
) -> tuple[str, bytes]:
    raw = source.read_bytes()
    digest = sha256(raw).hexdigest()
    row = query(
        workspace,
        "SELECT sha256, name, media_type, byte_size, relative_path "
        "FROM entry_originals WHERE entry_id = ?",
        (entry_id,),
    )[0]
    assert row["sha256"] == digest and row["byte_size"] == len(raw), row
    assert row["name"] == source.name, row
    assert row["media_type"] == media_type, row
    stored = workspace.data_dir / row["relative_path"]
    if workspace.vault is None:
        assert stored.read_bytes() == raw
    else:
        assert stored.read_bytes().startswith(b"ZHIJI-ORIGINAL\x01")
        assert raw == decrypt_original(
            workspace.vault.key, stored, digest, len(raw)
        )
        assert raw not in stored.read_bytes()
    return digest, stored.read_bytes()


def check_normal_library(root: Path) -> None:
    exports = root / "聊天导出 原始"
    exports.mkdir()
    data = root / "普通资料库"
    workspace = open_workspace(data)

    chatgpt = exports / "conversations.json"
    chatgpt.write_bytes(chatgpt_export(CHATGPT_MARKER, CHATGPT_DISCARDED))
    qq = exports / "qq 群聊.txt"
    qq.write_text(QQ_EXPORT, encoding="utf-8")
    wechat = exports / "微信.csv"
    wechat.write_text("\ufeff" + WECHAT_EXPORT, encoding="utf-8")

    with client_for(workspace) as client:
        chatgpt_result = post_chat(client, chatgpt, "chatgpt")
        assert chatgpt_result["status"] == "imported", chatgpt_result
        assert chatgpt_result["name"] == "conversations.json"
        assert str(exports) not in json.dumps(chatgpt_result, ensure_ascii=False)
        row = check_entry(workspace, chatgpt_result["id"], CHATGPT_MARKER)
        assert row["title"] == "ChatGPT 聊天记录：项目讨论", row["title"]
        assert "## 会话：项目讨论" in row["body"]
        assert "### 用户 · 2023-11-14 22:13:20 UTC" in row["body"]
        assert "### 助手 · 2023-11-14 22:14:20 UTC" in row["body"]
        assert "第二段回答。" in row["body"]
        assert CHATGPT_DISCARDED not in row["body"]
        assert str(exports) not in row["body"]
        assert str(exports) not in row["title"]
        check_original(workspace, chatgpt_result["id"], chatgpt, "application/json")

        found = client.post(
            "/search", json={"q": CHATGPT_MARKER}
        ).json()["results"]
        assert found and found[0]["id"] == chatgpt_result["id"], found

        duplicate = post_chat(client, chatgpt, "chatgpt")
        assert duplicate["status"] == "duplicate", duplicate
        assert duplicate["id"] == chatgpt_result["id"]
        assert len(query(
            workspace,
            "SELECT 1 FROM entry_originals WHERE sha256 = ?",
            (sha256(chatgpt.read_bytes()).hexdigest(),),
        )) == 1

        qq_result = post_chat(client, qq, "qq")
        assert qq_result["status"] == "imported", qq_result
        qq_row = check_entry(workspace, qq_result["id"], QQ_MARKER)
        assert qq_row["title"] == "QQ 聊天记录：qq 群聊", qq_row["title"]
        assert "2024-05-01 09:00:00 · 张三" in qq_row["body"]
        assert "第一行消息\n第二行消息 qqmultilinemarker2026\n第三行仍在同一条消息" in qq_row["body"]
        assert "2024-05-01 09:01:00 · 李四" in qq_row["body"]
        assert str(exports) not in qq_row["body"]
        check_original(workspace, qq_result["id"], qq, "text/plain")
        assert client.post("/search", json={"q": QQ_MARKER}).json()["results"][0][
            "id"
        ] == qq_result["id"]

        wechat_result = post_chat(client, wechat, "wechat")
        assert wechat_result["status"] == "imported", wechat_result
        wechat_row = check_entry(workspace, wechat_result["id"], WECHAT_MARKER)
        assert wechat_row["title"] == "微信聊天记录：微信", wechat_row["title"]
        assert "2024-06-01 10:00:00 · 王五" in wechat_row["body"]
        assert "2024-06-01 10:01:00 · 赵六" in wechat_row["body"]
        assert "带引号的多行内容\n第二行内容" in wechat_row["body"]
        assert str(exports) not in wechat_row["body"]
        check_original(workspace, wechat_result["id"], wechat, "text/csv")
        assert client.post("/search", json={"q": WECHAT_MARKER}).json()["results"][0][
            "id"
        ] == wechat_result["id"]

        assert len(query(workspace, "SELECT id FROM entries")) == 3
        assert list(workspace.staging_dir.iterdir()) == []

        check_failures(client, workspace, exports)

    print(
        "PASS ChatGPT branch, QQ multi-line TXT, WeChat CSV aliases, private note, "
        "original, search, dedupe and explicit failures",
        flush=True,
    )


def check_failures(client: TestClient, workspace: Workspace, exports: Path) -> None:
    empty = exports / "empty.json"
    empty.write_bytes(b"")
    malformed = exports / "malformed.json"
    malformed.write_bytes(b"{not valid json")
    wrong_extension = exports / "chatgpt.txt"
    wrong_extension.write_bytes(chatgpt_export("wrongextmarker", "unused"))
    missing = exports / "missing.json"
    multimodal = exports / "multimodal.json"
    multimodal.write_text(
        json.dumps(
            [
                {
                    "title": "图片会话",
                    "current_node": "node-1",
                    "mapping": {
                        "node-1": {
                            "id": "node-1",
                            "parent": None,
                            "message": {
                                "author": {"role": "user"},
                                "create_time": 1700000000,
                                "content": {
                                    "content_type": "multimodal_text",
                                    "parts": [
                                        "图片说明",
                                        {"content_type": "image_asset_pointer"},
                                    ],
                                },
                            },
                        }
                    },
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    qq_preamble = exports / "qq-preamble.txt"
    qq_preamble.write_text("聊天记录导出\n\n" + QQ_EXPORT, encoding="utf-8")
    wechat_missing = exports / "wechat-missing.csv"
    wechat_missing.write_text(
        "时间,发送者,备注\n2024-01-01 00:00:00,某人,没有正文列\n",
        encoding="utf-8",
    )

    cases = [
        ("relative.json", "chatgpt", "invalid_path"),
        (wrong_extension, "chatgpt", "unsupported_extension"),
        (missing, "chatgpt", "not_a_file"),
        (empty, "chatgpt", "empty_chat_export"),
        (malformed, "chatgpt", "invalid_chat_export"),
        (multimodal, "chatgpt", "unsupported_chat_export"),
        (qq_preamble, "qq", "unsupported_chat_export"),
        (wechat_missing, "wechat", "unsupported_chat_export"),
    ]
    for path, format, detail in cases:
        outcome = post_chat(client, path, format)
        assert outcome["status"] == "failed", (path, outcome)
        assert outcome["detail"] == detail, (path, detail, outcome)

    invalid_format = client.post(
        "/imports/chat", json={"path": str(malformed), "format": "slack"}
    )
    assert invalid_format.status_code == 422, invalid_format.text

    too_large = exports / "large.json"
    too_large.write_bytes(chatgpt_export("largefilemarker", "unused"))
    with patched(chat_import, "MAX_CHAT_IMPORT_BYTES", 20):
        outcome = post_chat(client, too_large, "chatgpt")
    assert outcome["detail"] == "file_too_large", outcome

    small_qq = exports / "small.txt"
    small_qq.write_text(QQ_EXPORT, encoding="utf-8")
    with patched(chat_import, "BODY_MAX_LENGTH", 40):
        outcome = post_chat(client, small_qq, "qq")
    assert outcome["detail"] == "content_too_large", outcome

    assert len(query(workspace, "SELECT id FROM entries")) == 3
    assert list(workspace.staging_dir.iterdir()) == []


def check_vault(root: Path) -> None:
    source_dir = root / "加密源库"
    source = open_workspace(source_dir)
    with closing(source.connect()) as connection:
        image = connection.serialize()
    vault_dir = root / "加密资料库"
    Vault.create(vault_dir, image)
    workspace = open_workspace(vault_dir)
    assert workspace.vault is not None

    export = root / "加密聊天.json"
    raw = chatgpt_export(VAULT_MARKER, "vaultdiscardedmarker")
    export.write_bytes(raw)

    with client_for(workspace) as client:
        result = post_chat(client, export, "chatgpt")
        assert result["status"] == "imported", result
        check_entry(workspace, result["id"], VAULT_MARKER)
        _digest, stored = check_original(
            workspace, result["id"], export, "application/json"
        )
        assert stored.startswith(b"ZHIJI-ORIGINAL\x01")
        assert VAULT_MARKER.encode() not in stored
        duplicate = post_chat(client, export, "chatgpt")
        assert duplicate["status"] == "duplicate" and duplicate["id"] == result["id"]
        assert list(workspace.staging_dir.iterdir()) == []

    assert list((vault_dir / "staging").iterdir()) == []
    for item in vault_dir.rglob("*"):
        if item.is_file():
            assert VAULT_MARKER.encode() not in item.read_bytes(), item
            assert str(root).encode() not in item.read_bytes(), item

    reopened = open_workspace(vault_dir)
    with client_for(reopened) as client:
        found = client.post("/search", json={"q": VAULT_MARKER}).json()["results"]
        assert found and found[0]["id"] == result["id"], found
        duplicate = post_chat(client, export, "chatgpt")
        assert duplicate["status"] == "duplicate" and duplicate["id"] == result["id"]

    print(
        "PASS encrypted-vault chat import, encrypted original, private note, "
        "reopen search and dedupe",
        flush=True,
    )


def verify(root: Path) -> None:
    check_normal_library(root)
    check_vault(root)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="zhiji-chat-import-") as directory:
        verify(Path(directory))
    sys.exit(0)
