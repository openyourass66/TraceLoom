"""Verify Windows model credentials and managed workflow dispatch using synthetic keys."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from fastapi import HTTPException

from cloud_audit import create_cloud_audit_router
from entries import EntryCreate, create_entry_router, open_workspace
from model_settings import Assignment, ModelSettings, ProfileId, SaveProfile, test_connection
from summary import SummaryBudgetRequest, SummaryGenerateRequest, SummaryPreviewRequest, create_summary_router
from summary_deepseek import summarize
from workspace_test import backend, call

KEY = "zhiji-synthetic-test-key"
CUSTOM = {
    "name": "工作模型", "provider": "兼容 API", "model": "test-model",
    "endpoint": "https://example.invalid:8443/v1/responses",
    "input_price": 2400, "output_price": 9600, "input_limit": 2048,
}


class Response:
    def __init__(self, status, data):
        self.status = status
        self.body = json.dumps(data).encode()

    def read(self, size):
        return self.body[:size]

    def close(self):
        pass


def verify_workflow(root: Path) -> None:
    workspace = open_workspace(root / "workspace")
    settings = ModelSettings(root / "settings")
    profiles = []
    requests = []
    response_status = 200

    class Connection:
        def __init__(self, host, **options):
            self.host, self.options = host, options

        def connect(self):
            pass

        def request(self, method, path, body=None, headers=None):
            requests.append((self.host, self.options.get("port"), method, path, body, headers))
            self.method = method

        def getresponse(self):
            data = {"data": [{"id": "test-model"}]} if self.method == "GET" else {
                "status": "completed",
                "output": [{"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": "合成摘要"},
                ]}],
                "usage": {"input_tokens": 20, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 8}},
            }
            return Response(response_status, data)

        def close(self):
            pass

    def generate(profile, title, excerpt, *, send_guard):
        return summarize(profile, title, excerpt, send_guard=send_guard, connection_factory=Connection)

    def expect(action, detail):
        try:
            action()
        except HTTPException as error:
            assert error.detail == detail
        else:
            raise AssertionError(f"Expected {detail}")

    try:
        first = settings.save(SaveProfile(**CUSTOM, api_key=KEY))
        profiles.append(first)
        gpt = settings.save(SaveProfile(
            **{**CUSTOM, "name": "GPT 配置", "provider": "GPT",
               "endpoint": "https://api.openai.com/v1/responses", "model": "gpt-fixture"},
            api_key=KEY + "-gpt",
        ))
        profiles.append(gpt)
        settings.assign(Assignment(task="summary", id=first["id"]))
        settings.assign(Assignment(task="question", id=gpt["id"]))
        assert settings.load("summary").token == KEY
        assert settings.load("question").model == "gpt-fixture"
        assert settings.load("summary", gpt["id"]).provider == "GPT"
        assert KEY.encode() not in settings.path.read_bytes()
        assert KEY not in json.dumps(settings.list())
        settings.assign(Assignment(task="summary", id=gpt["id"], fallback=True))
        state = settings.list()
        assert state["assignments"] == {"summary": first["id"], "question": gpt["id"]}
        assert state["fallbacks"] == {"summary": gpt["id"]}
        assert settings.load("summary").token == KEY
        assert ModelSettings(root / "settings").list()["fallbacks"] == {"summary": gpt["id"]}
        expect(
            lambda: settings.assign(Assignment(task="summary", id=first["id"], fallback=True)),
            "MODEL_FALLBACK_CONFLICT",
        )
        settings.assign(Assignment(task="summary", id="cc-switch", fallback=True))
        assert settings.list()["fallbacks"] == {}
        settings.assign(Assignment(task="summary", id=gpt["id"], fallback=True))
        settings.assign(Assignment(task="summary", id=gpt["id"]))
        assert settings.list()["fallbacks"] == {}
        assert settings.load("summary").model == "gpt-fixture"
        settings.assign(Assignment(task="summary", id=first["id"]))
        assert settings.load("summary").token == KEY
        try:
            Assignment(task="organization", id=gpt["id"], fallback=True)
        except ValueError:
            pass
        else:
            raise AssertionError("Expected fallback task validation")
        expect(lambda: settings.save(SaveProfile(
            **{**first, "endpoint": "https://other.invalid/v1/responses"},
        )), "MODEL_KEY_REQUIRED")

        assert test_connection(settings.load("summary"), Connection) == {"available": True}
        assert requests[-1][:5] == ("example.invalid", 8443, "GET", "/v1/models", None)
        response_status = 302
        expect(lambda: test_connection(settings.load("summary"), Connection), "MODEL_TEST_REJECTED")
        assert len(requests) == 2
        response_status = 200

        create = next(r.endpoint for r in create_entry_router(workspace).routes if r.path == "/entries" and "POST" in r.methods)
        note = create(EntryCreate(kind="note", title="合成模型验收", body="合成测试正文"))
        router = create_summary_router(workspace, root / "settings", model_settings=settings, generate_cloud=generate)
        actions = {route.path.rsplit("/", 1)[-1]: route.endpoint for route in router.routes}

        def preview(profile_id=None):
            return actions["preview"](SummaryPreviewRequest(
                entry_id=note["id"], version=note["version"], mode="deepseek", profile_id=profile_id,
            ))

        def send(item):
            return actions["generate"](SummaryGenerateRequest(preview_id=item["preview_id"]))

        pending = preview()
        assert pending["provider"] == "兼容 API" and pending["endpoint"] == CUSTOM["endpoint"]
        assert pending["estimated_points"] == settings.load("summary").reservation
        expect(lambda: send(pending), "SUMMARY_BUDGET_EXCEEDED")
        assert len(requests) == 2
        actions["budget"](SummaryBudgetRequest(monthly_limit=100_000, mode="deepseek"))
        stale = preview()
        updated = settings.save(SaveProfile(**{**first, "model": "rotated-model"}, api_key=KEY + "-rotated"))
        expect(lambda: send(stale), "SUMMARY_CLOUD_CONFIG_CHANGED")
        assert len(requests) == 2
        result = send(preview())
        assert result["text"] == "合成摘要" and result["usage"]["spent"] == 96
        assert requests[-1][:4] == ("example.invalid", 8443, "POST", "/v1/responses")
        body = json.loads(requests[-1][4])
        assert body["model"] == "rotated-model" and body["store"] is False and "reasoning" not in body
        assert requests[-1][5]["Authorization"] == "Bearer " + KEY + "-rotated"
        assert preview(gpt["id"])["model"] == "gpt-fixture"
        audit = {r.path: r.endpoint for r in create_cloud_audit_router(workspace).routes}
        row, = audit["/cloud-audit"]()["records"]
        detail = audit["/cloud-audit/{request_id}"](row["id"])
        assert detail["provider"] == "兼容 API" and detail["model"] == updated["model"]
        assert detail["request_body"].encode() == requests[-1][4] and KEY not in detail["request_body"]
        settings.assign(Assignment(task="memory_candidate", id=gpt["id"], fallback=True))
        settings.delete(ProfileId(id=gpt["id"]))
        state = settings.list()
        assert "question" not in state["assignments"] and state["fallbacks"] == {}
        settings.delete(ProfileId(id=first["id"]))
        assert "summary" not in settings.list()["assignments"]
        print("PASS Windows credentials, model and fallback selection, connection probe, reservation, stale preview and audit")
    finally:
        for profile in profiles:
            settings.delete(ProfileId(id=profile["id"]))


def verify_sidecar(command, root: Path) -> None:
    data = root / "sidecar"
    with backend(command, data) as port:
        call(port, "GET", "/model-settings", expect=401, authorized=False)
        bad = call(port, "POST", "/model-settings/save", {**CUSTOM, "api_key": KEY, "endpoint": "http://example.invalid"}, expect=422)
        assert bad == {"detail": "MODEL_SETTINGS_INVALID"}
        created = call(port, "POST", "/model-settings/save", {**CUSTOM, "api_key": KEY})
        try:
            assert "api_key" not in created
            listed = call(port, "GET", "/model-settings")
            assert listed["assignments"] == {} and listed["fallbacks"] == {}
            with closing(sqlite3.connect(data / "model-settings.sqlite3")) as conn:
                alias = conn.execute("SELECT credential FROM profiles").fetchone()[0]
            assert ModelSettings(data).credentials.read(alias) == KEY
            backup = root / "backup.zip"
            call(port, "POST", "/backups/create", {"path": str(backup)})
            with ZipFile(backup) as archive:
                assert "model-settings.sqlite3" not in archive.namelist()
                assert KEY.encode() not in archive.read("zhiji.sqlite3")
            second = call(port, "POST", "/model-settings/save", {
                **CUSTOM, "name": "备用模型", "model": "backup-model", "api_key": KEY + "-fallback",
            })
            try:
                call(port, "POST", "/model-settings/assign", {"task": "summary", "id": created["id"]})
                conflict = call(port, "POST", "/model-settings/assign", {
                    "task": "summary", "id": created["id"], "fallback": True,
                }, expect=409)
                assert conflict == {"detail": "MODEL_FALLBACK_CONFLICT"}
                invalid = call(port, "POST", "/model-settings/assign", {
                    "task": "organization", "id": second["id"], "fallback": True,
                }, expect=422)
                assert invalid == {"detail": "MODEL_SETTINGS_INVALID"}
                call(port, "POST", "/model-settings/assign", {
                    "task": "summary", "id": second["id"], "fallback": True,
                })
                listed = call(port, "GET", "/model-settings")
                assert listed["assignments"] == {"summary": created["id"]}
                assert listed["fallbacks"] == {"summary": second["id"]}
                assert ModelSettings(data).list()["fallbacks"] == {"summary": second["id"]}
                call(port, "POST", "/model-settings/assign", {
                    "task": "summary", "id": "cc-switch", "fallback": True,
                })
                assert call(port, "GET", "/model-settings")["fallbacks"] == {}
                call(port, "POST", "/model-settings/assign", {
                    "task": "summary", "id": second["id"], "fallback": True,
                })
                call(port, "POST", "/model-settings/assign", {"task": "summary", "id": second["id"]})
                listed = call(port, "GET", "/model-settings")
                assert listed["assignments"] == {"summary": second["id"]}
                assert listed["fallbacks"] == {}
            finally:
                call(port, "POST", "/model-settings/delete", {"id": second["id"]})
        finally:
            call(port, "POST", "/model-settings/delete", {"id": created["id"]})
        assert ModelSettings(data).credentials.read(alias) is None
    print("PASS authenticated configuration API, default and fallback assignments, key-free responses and backup exclusion")


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-model-test-") as temporary:
        root = Path(temporary)
        verify_workflow(root)
        verify_sidecar(command, root)
