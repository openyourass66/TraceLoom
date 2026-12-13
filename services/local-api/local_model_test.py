"""Verify loopback Responses models through the managed settings workflow.

The test uses a temporary HTTP server on 127.0.0.1 so the actual generation
path, connection probe, credential isolation, response parsing and endpoint
validation are exercised without any cloud or real local model.
"""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading

from fastapi import HTTPException
from pydantic import ValidationError

from cloud_audit import create_cloud_audit_router
from entries import EntryCreate, create_entry_router, open_workspace
from model_settings import Assignment, ModelSettings, SaveProfile, test_connection
from summary import SummaryGenerateRequest, SummaryPreviewRequest, create_summary_router
from summary_deepseek import LOCAL_PROVIDER, DeepSeekConfigError, DeepSeekProfile, summarize

MODEL = "local-summary-model"
CLOUD_KEY = "zhiji-local-test-cloud-key"

LOCAL = {
    "name": "本机模型", "provider": LOCAL_PROVIDER, "model": MODEL,
    "endpoint": "http://127.0.0.1:11434/v1/responses",
    "input_price": 0, "output_price": 0, "input_limit": 8192,
}

CLOUD = {
    "name": "待转换的云端模型", "provider": "兼容 API", "model": MODEL,
    "endpoint": "https://example.invalid/v1/responses",
    "input_price": 1000, "output_price": 1000, "input_limit": 8192,
}


class SpyCredentials:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.reads: list[str] = []
        self.writes: list[tuple[str, str]] = []
        self.deletes: list[str] = []

    def read(self, alias: str) -> str | None:
        self.reads.append(alias)
        return self.values.get(alias)

    def write(self, alias: str, token: str) -> None:
        self.writes.append((alias, token))
        self.values[alias] = token

    def delete(self, alias: str) -> None:
        self.deletes.append(alias)
        self.values.pop(alias, None)


class Simulator:
    """A bounded loopback Responses server that records every request."""

    def __init__(self) -> None:
        self.requests: list[dict[str, object]] = []
        self.redirect = False
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def _handler(self):
        simulator = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args) -> None:
                pass

            def do_GET(self) -> None:
                simulator.requests.append({
                    "method": "GET", "path": self.path, "body": b"",
                    "headers": dict(self.headers),
                })
                if simulator.redirect:
                    simulator.respond(self, 302, {}, {"Location": "/v1/redirected"})
                elif self.path == "/v1/models":
                    simulator.respond(self, 200, {"data": [{"id": MODEL}]})
                else:
                    simulator.respond(self, 404, {"error": "not found"})

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                simulator.requests.append({
                    "method": "POST", "path": self.path, "body": body,
                    "headers": dict(self.headers),
                })
                if simulator.redirect:
                    simulator.respond(self, 302, {}, {"Location": "/v1/redirected"})
                elif self.path != "/v1/responses":
                    simulator.respond(self, 404, {"error": "not found"})
                else:
                    request = json.loads(body)
                    simulator.respond(self, 200, {
                        "id": "local-response",
                        "status": "completed",
                        "model": request["model"],
                        "output": [{
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "本地生成摘要"}],
                        }],
                        "usage": {
                            "input_tokens": 12,
                            "output_tokens": 4,
                            "input_tokens_details": {"cached_tokens": 0},
                        },
                    })

        return Handler

    def respond(self, handler: BaseHTTPRequestHandler, status: int, payload: dict,
                headers: dict[str, str] | None = None) -> None:
        data = json.dumps(payload).encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Connection", "close")
        for name, value in (headers or {}).items():
            handler.send_header(name, value)
        handler.end_headers()
        handler.wfile.write(data)

    def __enter__(self) -> Simulator:
        self.thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


def reject(**overrides) -> None:
    try:
        SaveProfile(**{**LOCAL, **overrides})
    except ValidationError:
        return
    raise AssertionError(f"Expected endpoint validation failure: {overrides}")


def verify_configuration() -> None:
    for overrides in (
        {"endpoint": "http://127.0.0.1/v1/responses"},
        {"endpoint": "http://localhost:11434/v1/responses"},
        {"endpoint": "http://0.0.0.0:11434/v1/responses"},
        {"endpoint": "http://example.com:11434/v1/responses"},
        {"endpoint": "https://127.0.0.1:11434/v1/responses"},
        {"endpoint": "http://127.0.0.1:0/v1/responses"},
        {"endpoint": "http://127.0.0.1:65536/v1/responses"},
        {"endpoint": "http://user:secret@127.0.0.1:11434/v1/responses"},
        {"endpoint": "http://127.0.0.1:11434/v1/responses?redirect=1"},
        {"endpoint": "http://127.0.0.1:11434/v1/responses#fragment"},
        {"endpoint": "http://127.0.0.1:11434/v1/chat/completions"},
        {"endpoint": "http://127.0.0.1:11434/v1/responses/"},
        {"provider": "兼容 API"},
        {"provider": "GPT"},
        {"input_price": 1},
        {"output_price": 1},
    ):
        reject(**overrides)
    assert SaveProfile(**LOCAL).provider == LOCAL_PROVIDER


def verify_workflow(root: Path, simulator: Simulator) -> None:
    endpoint = f"http://127.0.0.1:{simulator.port}/v1/responses"
    credentials = SpyCredentials()
    settings = ModelSettings(root / "settings", credentials=credentials)
    workspace = open_workspace(root / "workspace")

    cloud = settings.save(SaveProfile(**CLOUD, api_key=CLOUD_KEY))
    assert credentials.writes and credentials.writes[0][1] == CLOUD_KEY
    cloud_alias = credentials.writes[0][0]

    local = settings.save(SaveProfile(
        **{**LOCAL, "endpoint": endpoint},
        id=cloud["id"], revision=cloud["revision"],
    ))
    assert local["provider"] == LOCAL_PROVIDER
    assert local["input_price"] == 0 and local["output_price"] == 0
    assert credentials.reads == []
    assert cloud_alias in credentials.deletes and cloud_alias not in credentials.values
    assert CLOUD_KEY not in json.dumps(settings.list())

    profile = settings.load("summary", local["id"])
    assert profile.token == "" and profile.provider == LOCAL_PROVIDER
    assert profile.url == endpoint and profile.reservation == 0
    assert credentials.reads == []

    assert test_connection(profile) == {"available": True}
    probe = simulator.requests[-1]
    assert probe["method"] == "GET" and probe["path"] == "/v1/models"
    assert "Authorization" not in probe["headers"]

    simulator.redirect = True
    try:
        test_connection(profile)
    except HTTPException as error:
        assert error.detail == "MODEL_TEST_REJECTED"
    else:
        raise AssertionError("Expected redirect rejection")
    finally:
        simulator.redirect = False
    assert all(request["path"] != "/v1/redirected" for request in simulator.requests)

    settings.assign(Assignment(task="summary", id=local["id"]))
    create = next(
        route.endpoint for route in create_entry_router(workspace).routes
        if route.path == "/entries" and "POST" in route.methods
    )
    note = create(EntryCreate(kind="note", title="本机模型验收", body="本机模型生成的测试正文。"))
    router = create_summary_router(workspace, root / "settings", model_settings=settings)
    actions = {route.path.rsplit("/", 1)[-1]: route.endpoint for route in router.routes}

    def preview():
        return actions["preview"](SummaryPreviewRequest(
            entry_id=note["id"], version=note["version"], mode="deepseek",
        ))

    pending = preview()
    assert pending["provider"] == LOCAL_PROVIDER
    assert pending["model"] == MODEL and pending["endpoint"] == endpoint
    assert pending["estimated_points"] == 0

    before = len(simulator.requests)
    result = actions["generate"](SummaryGenerateRequest(preview_id=pending["preview_id"]))
    assert result["text"] == "本地生成摘要"
    assert result["usage"]["spent"] == 0
    assert result["token_usage"] == {
        "input_tokens": 12, "output_tokens": 4, "cached_input_tokens": 0,
    }
    generated = simulator.requests[before:]
    assert len(generated) == 1
    sent = generated[0]
    assert sent["method"] == "POST" and sent["path"] == "/v1/responses"
    assert "Authorization" not in sent["headers"]
    body = json.loads(sent["body"])
    assert body["model"] == MODEL and body["store"] is False and "reasoning" not in body
    assert credentials.reads == []
    assert CLOUD_KEY not in json.dumps(sent["headers"])

    audit = {route.path: route.endpoint for route in create_cloud_audit_router(workspace).routes}
    records = audit["/cloud-audit"]()["records"]
    assert len(records) == 1 and records[0]["provider"] == LOCAL_PROVIDER
    detail = audit["/cloud-audit/{request_id}"](records[0]["id"])
    assert detail["model"] == MODEL and CLOUD_KEY not in detail["request_body"]

    bad = DeepSeekProfile(
        token="", model=MODEL, fingerprint="test", url="http://localhost:1/v1/responses",
        provider=LOCAL_PROVIDER, input_price=0, cached_price=0, output_price=0,
        input_limit=2048, managed=True,
    )
    try:
        summarize(bad, "标题", "正文")
    except DeepSeekConfigError:
        pass
    else:
        raise AssertionError("Expected runtime loopback endpoint rejection")


if __name__ == "__main__":
    verify_configuration()
    with TemporaryDirectory(prefix="zhiji-local-model-test-") as temporary:
        with Simulator() as simulator:
            verify_workflow(Path(temporary), simulator)
    print("PASS loopback model settings, probe, generation without Authorization and endpoint validation")
