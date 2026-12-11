"""Verify the DeepSeek summary integration with a fixture profile and fake HTTPS."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event

from fastapi import HTTPException

from entries import EntryCreate, EntryUpdate, create_entry_router, open_workspace
from summary import (
    SummaryBudgetRequest,
    SummaryGenerateRequest,
    SummaryPreviewRequest,
    SummaryStatusRequest,
    create_summary_router,
)
from summary_deepseek import (
    RESERVATION_MICROUSD,
    DeepSeekConfigError,
    DeepSeekRejected,
    DeepSeekUncertain,
    load_deepseek,
    summarize,
)

FIXTURE_TOKEN = "fixture-credential"
CONFIG = """
model = "deepseek-flash"
model_provider = "deepseek"
[model_providers.deepseek]
base_url = "https://api.deepseek.com"
wire_api = "responses"
"""


def fixture_profile(path: Path) -> None:
    settings = json.dumps({"auth": {"OPENAI_API_KEY": FIXTURE_TOKEN}, "config": CONFIG})
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "CREATE TABLE providers (app_type TEXT, name TEXT, settings_config TEXT)"
        )
        connection.execute("INSERT INTO providers VALUES ('codex', 'DeepSeek', ?)", (settings,))


def response(text="先核对资料，再确认保存。", status="completed"):
    return {
        "status": status,
        "output": [{
            "type": "message", "role": "assistant",
            "content": [{"type": "output_text", "text": text}],
        }],
        "usage": {
            "input_tokens": 100,
            "output_tokens": 20,
            "input_tokens_details": {"cached_tokens": 25},
        },
    }


class FakeConnection:
    def __init__(self, http_status=200, body=None):
        self.http_status = http_status
        self.body = response() if body is None else body
        self.request_args = None
        self.closed = False

    def connect(self):
        pass

    def request(self, method, url, body=None, headers=None):
        self.request_args = (method, url, body, headers)

    def getresponse(self):
        return FakeResponse(self.http_status, self.body)

    def close(self):
        self.closed = True


class FakeResponse:
    def __init__(self, status, body):
        self.status = status
        self.body = body

    def read(self, size):
        return json.dumps(self.body).encode()[:size]


def verify_transport(root):
    path = root / "cc-switch.db"
    fixture_profile(path)
    profile = load_deepseek(path)
    assert profile.model == "deepseek-flash" and FIXTURE_TOKEN not in repr(profile)
    fake = FakeConnection()
    endpoint_args = []

    def connect(*args, **kwargs):
        endpoint_args.append((args, kwargs))
        return fake

    result = summarize(profile, "原文标题", "需要核对的原文 😀", connection_factory=connect)
    assert endpoint_args and "api.deepseek.com" in str(endpoint_args[0])
    method, url, raw, headers = fake.request_args
    assert method == "POST" and url == "/responses" and fake.closed
    assert {name.lower(): value for name, value in headers.items()}["authorization"] == f"Bearer {FIXTURE_TOKEN}"
    payload = json.loads(raw)
    assert payload["model"] == "deepseek-flash" and payload["max_output_tokens"] == 512
    assert payload.get("tool_choice") == "none" and not payload.get("tools")
    assert "需要核对的原文 😀" in str(payload["input"])
    assert result.text == response()["output"][0]["content"][0]["text"]
    assert (result.input_tokens, result.output_tokens, result.cached_input_tokens) == (100, 20, 25)
    assert result.estimated_microusd == 47

    for http_status, expected in ((401, DeepSeekRejected), (302, DeepSeekUncertain), (503, DeepSeekUncertain)):
        rejected = FakeConnection(http_status)
        try:
            summarize(profile, "标题", "原文", connection_factory=lambda *a, **kw: rejected)
        except expected as error:
            assert FIXTURE_TOKEN not in str(error)
            assert rejected.closed
        else:
            raise AssertionError(f"Unexpected successful response {http_status}")
    result = summarize(profile, "标题", "内容", connection_factory=lambda *a, **kw:
                       FakeConnection(body=response(status="incomplete")))
    assert result.text == "" and result.estimated_microusd == 47
    bad = root / "invalid.db"
    fixture_profile(bad)
    with closing(sqlite3.connect(bad)) as connection, connection:
        connection.execute(
            "UPDATE providers SET settings_config = replace(settings_config, ?, ?)",
            ("api.deepseek.com", "somewhere.example"),
        )
    try:
        load_deepseek(bad)
    except DeepSeekConfigError:
        pass
    else:
        raise AssertionError("accepted an unapproved endpoint")
    print("PASS readonly fixture profile, fixed authenticated request, token pricing, HTTP errors and no redirects", flush=True)
    return path


def verify_workflow(root, path):
    workspace = open_workspace(root / "workspace")
    routes = create_entry_router(workspace).routes
    create = next(route.endpoint for route in routes if route.path == "/entries" and "POST" in route.methods)
    update = next(route.endpoint for route in routes if route.path == "/entries/{entry_id}" and "PUT" in route.methods)
    entry = create(EntryCreate(kind="note", title="公开资料", body="先核对资料，再确认保存。"))
    sent = []
    started, finish = Event(), Event()
    scenario = "normal"

    class ControlledConnection(FakeConnection):
        def connect(self):
            if scenario == "handshake":
                started.set()
                assert finish.wait(5)

        def request(self, method, url, body=None, headers=None):
            sent.append(json.loads(json.loads(body)["input"]))
            super().request(method, url, body, headers)

        def getresponse(self):
            if scenario == "slow":
                started.set()
                assert finish.wait(5)
            return super().getresponse()

    def generate(profile, title, excerpt, *, send_guard):
        if scenario == "uncertain":
            raise DeepSeekUncertain()
        return summarize(
            profile, title, excerpt, send_guard=send_guard,
            connection_factory=lambda *a, **kw: ControlledConnection(
                401 if scenario == "rejected" else 200
            ),
        )

    router = create_summary_router(workspace, load_cloud=lambda: load_deepseek(path), generate_cloud=generate)
    endpoint = {route.path.rsplit("/", 1)[-1]: route.endpoint for route in router.routes}
    mode = SummaryStatusRequest(mode="deepseek")

    def preview(item=entry):
        return endpoint["preview"](SummaryPreviewRequest(
            entry_id=item["id"], version=item["version"], mode="deepseek",
        ))

    def run(item):
        return endpoint["generate"](SummaryGenerateRequest(preview_id=item["preview_id"]))

    def expect(item, code):
        try:
            run(item)
        except HTTPException as error:
            assert error.detail == code, error.detail
        else:
            raise AssertionError(f"Expected {code}")

    initial = preview()
    assert FIXTURE_TOKEN not in json.dumps(initial) and initial["provider"] == "DeepSeek"
    assert initial["estimated_points"] == RESERVATION_MICROUSD
    expect(initial, "SUMMARY_BUDGET_EXCEEDED")
    assert not sent
    endpoint["budget"](SummaryBudgetRequest(monthly_limit=1_000_000, mode="deepseek"))
    assert endpoint["status"]()["monthly_limit"] == 0
    assert endpoint["status"](mode)["monthly_limit"] == 1_000_000

    old = preview()
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "UPDATE providers SET settings_config = replace(settings_config, ?, ?)",
            (FIXTURE_TOKEN, "rotated-fixture-credential"),
        )
    expect(old, "SUMMARY_CLOUD_CONFIG_CHANGED")
    prior = preview()
    private = update(entry["id"], EntryUpdate(
        kind="note", title=entry["title"], body=entry["body"],
        expected_version=entry["version"], private=True,
    ))
    expect(prior, "SUMMARY_SOURCE_PRIVATE")
    assert not sent
    public = update(entry["id"], EntryUpdate(
        kind="note", title=entry["title"], body=entry["body"],
        expected_version=private["version"], private=False,
    ))
    fresh = preview(public)
    scenario = "slow"
    with ThreadPoolExecutor(max_workers=2) as workers:
        running = workers.submit(run, fresh)
        assert started.wait(5)
        try:
            saved = workers.submit(create, EntryCreate(kind="note", title="并发本地保存")).result(timeout=2)
            assert saved["title"] == "并发本地保存"
        finally:
            finish.set()
        result = running.result(timeout=5)
    assert result["usage"]["spent"] == 47 and result["usage"]["reserved"] == 0
    assert result["source"] == fresh["source"]
    assert len(sent) == 1
    assert set(sent[0].values()) == {fresh["source"]["title"], fresh["source"]["excerpt"]}
    awaiting = preview(public)
    scenario = "handshake"
    started.clear()
    finish.clear()
    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = workers.submit(expect, awaiting, "SUMMARY_SOURCE_PRIVATE")
        assert started.wait(5)
        try:
            private = update(entry["id"], EntryUpdate(
                kind="note", title=entry["title"], body=entry["body"],
                expected_version=public["version"], private=True,
            ))
        finally:
            finish.set()
        pending.result(timeout=5)
    assert len(sent) == 1 and endpoint["status"](mode)["reserved"] == 0
    public = update(entry["id"], EntryUpdate(
        kind="note", title=entry["title"], body=entry["body"],
        expected_version=private["version"], private=False,
    ))
    scenario = "rejected"
    expect(preview(public), "SUMMARY_CLOUD_AUTH")
    assert endpoint["status"](mode)["reserved"] == 0
    scenario = "uncertain"
    expect(preview(public), "SUMMARY_UNCERTAIN")
    usage = endpoint["status"](mode)
    assert usage["reserved"] == RESERVATION_MICROUSD and usage["spent"] == 47
    assert endpoint["status"]()["spent"] == 0
    print("PASS source and profile rechecks, independent cloud budget, local writes during response, settlement and uncertain reserve", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="zhiji-cloud-summary-") as directory:
        root = Path(directory)
        path = verify_transport(root)
        verify_workflow(root, path)
