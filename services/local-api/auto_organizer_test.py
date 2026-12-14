"""Exercise automatic sending through its real consent, audit and budget guards."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fastapi import HTTPException

from auto_organizer import AutoOrganizer, EditOrganization, EnableOrganization
from entries import EntryCreate, EntryUpdate, create_entry_router, open_workspace
from model_settings import ModelSettings, ProfileId, SaveProfile
from model_settings_test import CUSTOM, KEY
from redaction import EMAIL_MARKER, ID_CARD_MARKER, PHONE_MARKER
from summary_deepseek import DeepSeekRejected, DeepSeekResult
from workspace_test import backend, call


def verify_dispatch(root: Path) -> None:
    workspace = open_workspace(root / "library")
    settings = ModelSettings(root / "models")
    routes = create_entry_router(workspace).routes
    create = next(route.endpoint for route in routes if route.path == "/entries" and "POST" in route.methods)
    update = next(route.endpoint for route in routes if route.path == "/entries/{entry_id}" and "PUT" in route.methods)
    sent = []
    response_category = "收集箱"
    revoke_before_dispatch = False
    fail_connection = False

    def organization_audit_count() -> int:
        with closing(workspace.connect()) as connection:
            return connection.execute("SELECT COUNT(*) FROM cloud_audit WHERE workflow = 'organization'").fetchone()[0]

    def generate(_profile, title, excerpt, categories, *, send_guard):
        if fail_connection:
            raise DeepSeekRejected("SUMMARY_CLOUD_UNAVAILABLE")
        if revoke_before_dispatch:
            organizer.disable()
        with send_guard(json.dumps({"title": title, "excerpt": excerpt, "categories": categories}).encode()):
            sent.append((title, excerpt, categories))
        result = {"summary": "模拟摘要", "keywords": ["检索"], "tags": ["整理"], "category": response_category}
        return DeepSeekResult(json.dumps(result), 20, 10, 0, 144)

    organizer = AutoOrganizer(workspace, settings, root / "models", generate=generate)
    create(EntryCreate(kind="note", title="旧笔记", body="授权之前已经存在"))
    organizer.run_once()
    assert organizer.list(0)["state"] == "disabled" and not sent
    saved = settings.save(SaveProfile(**CUSTOM, api_key=KEY))
    try:
        enable = EnableOrganization(profile_id=saved["id"], revision=saved["revision"], categories=["收集箱"])
        organizer.enable(enable)
        for mode in ("private", "local_only"):
            create(EntryCreate(kind="note", title=mode, body="禁止自动发送", privacy_level=mode))
        note = create(EntryCreate(kind="note", title="普通笔记", body="合成正文"))
        organizer.run_once()
        assert organizer.list(0)["state"] == "budget" and not sent
        organizer.ledger.set_monthly_limit(1_000_000)
        organizer.run_once()
        assert sent == [("普通笔记", "合成正文", ["收集箱"])]
        ready = organizer.list(0)["records"][0]
        assert ready["status"] == "ready" and ready["result"]["category"] == "收集箱"
        with closing(workspace.connect()) as connection:
            assert connection.execute("SELECT body FROM entries WHERE id = ?", (note["id"],)).fetchone()[0] == "合成正文"
            assert tuple(connection.execute("SELECT workflow, status FROM cloud_audit").fetchone()) == ("organization", "responded")

        def edit(record, action, content=None):
            organizer.edit(EditOrganization(id=record["id"], action=action,
                                            expected_updated_at=record["updated_at"], content=content))
            return next(item for item in organizer.list(0)["records"] if item["id"] == record["id"])

        ready = edit(ready, "edit", {**ready["result"], "summary": "人工修订"})
        assert ready["result"]["summary"] == "人工修订"
        locked = edit(ready, "lock")
        note = update(note["id"], EntryUpdate(kind="note", title="普通笔记", body="更新正文", expected_version=note["version"]))
        organizer.run_once()
        assert len(sent) == 1
        edit(locked, "unlock")
        organizer.run_once()
        assert len(sent) == 2
        assert [item[1] for item in sent] == ["合成正文", "更新正文"]
        assert sorted(item["source_version"] for item in organizer.list(0)["records"]
                      if item["status"] == "ready") == [1, 2]
        # Restarting the worker must not re-send, re-audit or re-bill a version
        # whose organization result already completed.
        assert organization_audit_count() == 2
        assert organizer.ledger.get_usage()["spent"] == 288
        rebuilt = AutoOrganizer(workspace, settings, root / "models", generate=generate)
        rebuilt.run_once()
        rebuilt.run_once()
        assert len(sent) == 2 and organization_audit_count() == 2
        assert rebuilt.ledger.get_usage()["spent"] == 288
        latest = next(item for item in organizer.list(0)["records"] if item["source_version"] == note["version"])
        withdrawn = edit(latest, "withdraw")
        assert withdrawn["status"] == "withdrawn" and withdrawn["result"] is None
        # A withdrawn version stays withdrawn across polling and restarts.
        rebuilt.run_once()
        assert len(sent) == 2 and organization_audit_count() == 2
        assert rebuilt.ledger.get_usage()["spent"] == 288
        update(note["id"], EntryUpdate(kind="note", title="普通笔记", body="更新正文",
                                       privacy_level="private", expected_version=note["version"]))
        organizer.run_once()
        assert len(sent) == 2 and all(item["is_private"] for item in organizer.list(0)["records"])

        response_category = "模型提出的新分类"
        organizer.enable(EnableOrganization(
            module="journal", profile_id=saved["id"], revision=saved["revision"], categories=[],
        ))
        create(EntryCreate(kind="journal", title="合成日记", body="检查越权分类", event_date="2026-12-12"))
        organizer.run_once()
        assert response_category not in organizer.list(0)["categories"]
        assert next(
            item for item in organizer.list(0, "journal")["records"]
            if item["title"] == "合成日记"
        )["detail"] == "ORGANIZATION_INVALID_RESPONSE"
        organizer.disable("journal")

        revoke_before_dispatch = True
        create(EntryCreate(kind="note", title="撤销测试", body="撤销后必须留在本地"))
        organizer.run_once()
        assert len(sent) == 3 and organizer.list(0)["state"] == "disabled"
        assert organizer.ledger.get_usage()["spent"] == 432
        revoke_before_dispatch = False
        organizer.enable(enable)
        fail_connection = True
        retry_note = create(EntryCreate(kind="note", title="网络故障", body="连接失败后等待用户重试"))
        organizer.run_once()
        failed = next(item for item in organizer.list(0)["records"] if item["entry_id"] == retry_note["id"])
        assert failed["retryable"]
        invalid = next(
            item for item in organizer.list(0, "journal")["records"]
            if item["detail"] == "ORGANIZATION_INVALID_RESPONSE"
        )
        try:
            edit(invalid, "retry")
        except HTTPException as error:
            assert error.detail == "ORGANIZATION_RESULT_CHANGED"
        else:
            raise AssertionError("A billed invalid response cannot be retried by the worker")
        organizer.edit(EditOrganization(id=failed["id"], action="retry", expected_updated_at=failed["updated_at"]))
        fail_connection = False
        response_category = "收集箱"
        organizer.run_once()
        assert len(sent) == 4 and all(item["id"] != failed["id"] for item in organizer.list(0)["records"])
        settings.save(SaveProfile(**{**saved, "name": "更新配置"}))
        assert organizer.list(0)["state"] == "profile"
    finally:
        settings.delete(ProfileId(id=saved["id"]))


def verify_redaction(root: Path) -> None:
    workspace = open_workspace(root / "redaction-library")
    settings = ModelSettings(root / "redaction-models")
    routes = create_entry_router(workspace).routes
    create = next(route.endpoint for route in routes if route.path == "/entries" and "POST" in route.methods)
    sent = []
    response_category = "收集箱"

    def generate(_profile, title, excerpt, categories, *, send_guard):
        with send_guard(json.dumps(
            {"title": title, "excerpt": excerpt, "categories": categories}
        ).encode()):
            sent.append((title, excerpt, categories))
        result = {
            "summary": "脱敏摘要", "keywords": ["整理"], "tags": ["自动"],
            "category": response_category,
        }
        return DeepSeekResult(json.dumps(result), 20, 10, 0, 144)

    organizer = AutoOrganizer(workspace, settings, root / "redaction-models", generate=generate)
    saved = settings.save(SaveProfile(**CUSTOM, api_key=KEY))
    try:
        with closing(workspace.connect()) as connection:
            connection.execute(
                "INSERT INTO knowledge_folders "
                "(id, name, parent_id, system_key, created_at, updated_at) "
                "VALUES ('10000000-0000-4000-8000-000000000001', ?, NULL, NULL, ?, ?)",
                (
                    "联系人 test@example.com",
                    "2026-12-13T00:00:00.000000Z",
                    "2026-12-13T00:00:00.000000Z",
                ),
            )
        organizer.enable(EnableOrganization(
            profile_id=saved["id"], revision=saved["revision"],
            categories=["收集箱", "联系人 test@example.com"],
        ))
        organizer.ledger.set_monthly_limit(1_000_000)
        note = create(EntryCreate(
            kind="note",
            title="身份证110101199003071234",
            body="邮箱 test@example.com，电话 13800138000",
        ))
        organizer.run_once()
        assert len(sent) == 1
        title, excerpt, categories = sent[0]
        # A category that redaction would alter is withheld from the model.
        assert categories == ["收集箱"]
        assert ID_CARD_MARKER in title
        assert EMAIL_MARKER in excerpt and PHONE_MARKER in excerpt
        for private_value in ("test@example.com", "13800138000", "110101199003071234"):
            assert private_value not in title and private_value not in excerpt
        with closing(workspace.connect()) as connection:
            stored = connection.execute(
                "SELECT title, body FROM entries WHERE id = ?", (note["id"],)
            ).fetchone()
        assert tuple(stored) == (note["title"], note["body"])

        # The model may not choose a category outside the filtered outbound list.
        response_category = "联系人 test@example.com"
        create(EntryCreate(kind="note", title="第二篇", body="普通正文"))
        organizer.run_once()
        assert any(
            item["detail"] == "ORGANIZATION_INVALID_RESPONSE"
            for item in organizer.list(0)["records"]
        )
        print("PASS organization always redacts outbound text and withholds categories redaction would change", flush=True)
    finally:
        settings.delete(ProfileId(id=saved["id"]))


def verify_sidecar(command, root: Path) -> None:
    archive_path = root / "backup.zip"
    with backend(command, root / "sidecar") as port:
        route = "/automatic-organization"
        call(port, "GET", route, expect=401, authorized=False)
        call(port, "GET", route + "?offset=-1", expect=422)
        assert call(port, "GET", route)["state"] == "disabled"
        model = call(port, "POST", "/model-settings/save", {**CUSTOM, "api_key": KEY})
        try:
            call(port, "POST", route + "/enable", {
                "profile_id": model["id"], "revision": model["revision"], "categories": ["收集箱"],
            })
            assert call(port, "GET", route)["state"] == "budget"
            call(port, "POST", "/backups/create", {"path": str(archive_path)})
            with ZipFile(archive_path) as archive:
                snapshot = Path(archive.extract("zhiji.sqlite3", root / "snapshot"))
            with closing(sqlite3.connect(snapshot)) as connection:
                assert connection.execute("SELECT COUNT(*) FROM automatic_consent").fetchone()[0] == 0
            restore_parent = root / "restore"
            restore_parent.mkdir()
            restored = call(port, "POST", "/backups/restore", {"path": str(archive_path), "parent": str(restore_parent)})
            with closing(open_workspace(Path(restored["path"])).connect()) as connection:
                assert connection.execute("SELECT COUNT(*) FROM automatic_consent").fetchone()[0] == 0
            call(port, "POST", route + "/disable", {})
            assert call(port, "GET", route)["state"] == "disabled"
        finally:
            call(port, "POST", "/model-settings/delete", {"id": model["id"]})


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-organization-test-") as temporary:
        root = Path(temporary)
        verify_dispatch(root)
        verify_redaction(root)
        verify_sidecar(command, root)
    print("PASS organization authorization, privacy, budget, audit, edits, lock, withdrawal and restore")
