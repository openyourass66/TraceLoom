"""Verify the DeepSeek summary integration with a fixture profile and fake HTTPS."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from fastapi import HTTPException

from entries import EntryCreate, EntryUpdate, create_entry_router, open_workspace
from summary import (
    _SummaryCache,
    _summary_cache_key,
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
    from cloud_audit import create_cloud_audit_router

    workspace = open_workspace(root / "workspace")
    routes = create_entry_router(workspace).routes
    create = next(route.endpoint for route in routes if route.path == "/entries" and "POST" in route.methods)
    update = next(route.endpoint for route in routes if route.path == "/entries/{entry_id}" and "PUT" in route.methods)
    entry = create(EntryCreate(kind="note", title="公开资料", body="先核对资料，再确认保存。"))
    sent = []
    request_bodies = []
    started, finish = Event(), Event()
    scenario = "normal"

    class ControlledConnection(FakeConnection):
        def connect(self):
            if scenario == "handshake":
                started.set()
                assert finish.wait(5)

        def request(self, method, url, body=None, headers=None):
            sent.append(json.loads(json.loads(body)["input"]))
            request_bodies.append(body)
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
    audit_list, audit_detail = [route.endpoint for route in create_cloud_audit_router(workspace).routes]
    mode = SummaryStatusRequest(mode="deepseek")

    def preview(item=entry, *, allow_private=False, mode="deepseek"):
        return endpoint["preview"](SummaryPreviewRequest(
            entry_id=item["id"], version=item["version"], mode=mode, allow_private=allow_private,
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
    assert audit_list()["records"] == []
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
    (record,) = audit_list()["records"]
    assert record["workflow"] == "summary" and record["status"] == "responded"
    assert not record["is_private"] and "request_body" not in record
    audited = audit_detail(record["id"])["request_body"]
    assert audited.encode() == request_bodies[0] and FIXTURE_TOKEN not in audited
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
    (private_record,) = audit_list()["records"]
    assert private_record["is_private"]
    public = update(entry["id"], EntryUpdate(
        kind="note", title=entry["title"], body=entry["body"],
        expected_version=private["version"], private=False,
    ))
    scenario = "rejected"
    expect(preview(public), "SUMMARY_CLOUD_AUTH")
    assert endpoint["status"](mode)["reserved"] == 0
    assert [record["status"] for record in audit_list()["records"]] == ["rejected", "responded"]
    assert audit_detail(record["id"])["is_private"]
    with closing(workspace.connect()) as connection:
        connection.execute("CREATE TRIGGER fail_audit BEFORE INSERT ON cloud_audit BEGIN SELECT RAISE(ABORT, 'test'); END")
    scenario = "normal"
    expect(preview(public), "CLOUD_AUDIT_UNAVAILABLE")
    assert len(sent) == 2 and endpoint["status"](mode)["reserved"] == 0
    with closing(workspace.connect()) as connection:
        connection.execute("DROP TRIGGER fail_audit")
    scenario = "uncertain"
    expect(preview(public), "SUMMARY_UNCERTAIN")
    usage = endpoint["status"](mode)
    assert usage["reserved"] == RESERVATION_MICROUSD and usage["spent"] == 47
    assert endpoint["status"]()["spent"] == 0
    restricted = create(EntryCreate(kind="note", title="合成私人记录", body="逐次授权正文", privacy_level="private"))
    try:
        preview(restricted)
    except HTTPException as error:
        assert error.detail == "SUMMARY_SOURCE_PRIVATE"
    else:
        raise AssertionError("expected a one-time private authorization")
    one_use = preview(restricted, allow_private=True)
    assert endpoint["cancel"](SummaryGenerateRequest(preview_id=one_use["preview_id"])) == {"canceled": True}
    expect(one_use, "SUMMARY_PREVIEW_EXPIRED")
    scenario = "normal"
    authorized = preview(restricted, allow_private=True)
    assert run(authorized)["source"]["entry_id"] == restricted["id"]
    expect(authorized, "SUMMARY_PREVIEW_EXPIRED")
    assert audit_list()["records"][0]["is_private"]
    highest = update(restricted["id"], EntryUpdate(
        kind="note", title=restricted["title"], body=restricted["body"],
        expected_version=restricted["version"], privacy_level="local_only",
    ))
    try:
        preview(highest, allow_private=True)
    except HTTPException as error:
        assert error.detail == "SUMMARY_SOURCE_PRIVATE"
    else:
        raise AssertionError("expected local-only restriction")
    assert preview(highest, allow_private=True, mode="simulation")["source"]["entry_id"] == highest["id"]
    print("PASS source and profile rechecks, independent cloud budget, local writes during response, settlement and uncertain reserve", flush=True)
    print("PASS exact audit payload, privacy inheritance, and audit failure blocks dispatch", flush=True)
    print("PASS private consent, explicit revocation, one-time use and local-only simulation", flush=True)


def verify_redaction(root):
    from cloud_audit import create_cloud_audit_router

    path = root / "redaction-switch.db"
    fixture_profile(path)
    workspace = open_workspace(root / "redaction-workspace")
    routes = create_entry_router(workspace).routes
    create = next(route.endpoint for route in routes if route.path == "/entries" and "POST" in route.methods)
    entry = create(EntryCreate(
        kind="note",
        title="联系 test@example.com",
        body="电话+86 138-0013-8000，证110101199003071234",
    ))
    sent = []
    request_bodies = []

    class CapturingConnection(FakeConnection):
        def request(self, method, url, body=None, headers=None):
            sent.append(json.loads(json.loads(body)["input"]))
            request_bodies.append(body)
            super().request(method, url, body, headers)

    def generate(profile, title, excerpt, *, send_guard):
        return summarize(
            profile, title, excerpt, send_guard=send_guard,
            connection_factory=lambda *a, **kw: CapturingConnection(),
        )

    router = create_summary_router(workspace, load_cloud=lambda: load_deepseek(path), generate_cloud=generate)
    endpoint = {route.path.rsplit("/", 1)[-1]: route.endpoint for route in router.routes}
    audit_list, audit_detail = [route.endpoint for route in create_cloud_audit_router(workspace).routes]
    endpoint["budget"](SummaryBudgetRequest(monthly_limit=1_000_000, mode="deepseek"))

    def preview(**options):
        return endpoint["preview"](SummaryPreviewRequest(
            entry_id=entry["id"], version=entry["version"], mode="deepseek", **options,
        ))

    def run(item):
        return endpoint["generate"](SummaryGenerateRequest(preview_id=item["preview_id"]))

    assert SummaryPreviewRequest(entry_id=entry["id"], version=entry["version"]).redact is True
    first = preview()
    assert first["source"]["title"] == entry["title"]
    assert first["source"]["excerpt"] == entry["body"]
    outbound = first["outbound"]
    assert "test@example.com" not in outbound["title"]
    assert "【邮箱】" in outbound["title"]
    assert "138-0013-8000" not in outbound["excerpt"]
    assert "110101199003071234" not in outbound["excerpt"]
    assert "【手机号】" in outbound["excerpt"] and "【身份证号】" in outbound["excerpt"]
    assert "cached_text" not in first

    first_result = run(first)
    assert len(sent) == 1
    assert sent[0] == {
        "title": outbound["title"], "excerpt": outbound["excerpt"],
    }
    for private_value in ("test@example.com", "138-0013-8000", "110101199003071234"):
        assert private_value not in json.dumps(sent[0])
    (record,) = audit_list()["records"]
    audited = audit_detail(record["id"])["request_body"]
    assert audited.encode() == request_bodies[0]
    assert "test@example.com" not in audited and "138-0013-8000" not in audited

    # The cache is keyed by the actual outbound text, so the switch cannot
    # reuse a redacted summary for a raw send or the other way around.
    raw_preview = preview(redact=False)
    assert "cached_text" not in raw_preview
    assert raw_preview["outbound"]["title"] == entry["title"]
    assert raw_preview["outbound"]["excerpt"] == entry["body"]
    raw_result = run(raw_preview)
    assert len(sent) == 2 and sent[1] == {"title": entry["title"], "excerpt": entry["body"]}

    redacted_hit = preview()
    assert redacted_hit["cached_text"] == first_result["text"]
    assert len(sent) == 2
    raw_hit = preview(redact=False)
    assert raw_hit["cached_text"] == raw_result["text"]
    assert len(sent) == 2
    print("PASS cloud summary sends and caches redacted outbound text exactly matching the audit payload", flush=True)
    print("PASS redaction switch keeps cache entries isolated and the raw preview available locally", flush=True)


def verify_cache_limits():
    cache = _SummaryCache()
    def key(index):
        return _summary_cache_key("summary", str(index), 1, None, "model", "标题", "正文")

    with patch("summary.time.monotonic", return_value=100) as clock:
        for index in range(65):
            cache.put(key(index), str(index))
        assert cache.get(key(0)) is None
        clock.return_value = 1899
        assert cache.get(key(1)) == "1"
        assert cache.get(_summary_cache_key("summary", "1", 1, None, "model", "标", "题正文")) is None
        clock.return_value = 1900
        assert cache.get(key(1)) is None and cache.get(key(64)) is None
    print("PASS bounded cache, exact content identity and fixed 30-minute expiry", flush=True)


def verify_cache(root):
    from cloud_audit import create_cloud_audit_router

    path = root / "cache-switch.db"
    fixture_profile(path)
    workspace = open_workspace(root / "cache-workspace")
    routes = create_entry_router(workspace).routes
    create = next(route.endpoint for route in routes if route.path == "/entries" and "POST" in route.methods)
    update = next(route.endpoint for route in routes if route.path == "/entries/{entry_id}" and "PUT" in route.methods)
    entry = create(EntryCreate(kind="note", title="缓存公开资料", body="可复用的普通摘要原文。"))
    invocations = []

    def generate(profile, title, excerpt, *, send_guard):
        invocations.append((title, excerpt))
        return summarize(
            profile, title, excerpt, send_guard=send_guard,
            connection_factory=lambda *a, **kw: FakeConnection(),
        )

    router = create_summary_router(workspace, load_cloud=lambda: load_deepseek(path), generate_cloud=generate)
    endpoint = {route.path.rsplit("/", 1)[-1]: route.endpoint for route in router.routes}
    audit_list, _ = [route.endpoint for route in create_cloud_audit_router(workspace).routes]
    mode = SummaryStatusRequest(mode="deepseek")
    endpoint["budget"](SummaryBudgetRequest(monthly_limit=1_000_000, mode="deepseek"))

    def preview(item=entry, *, allow_private=False, mode="deepseek"):
        return endpoint["preview"](SummaryPreviewRequest(
            entry_id=item["id"], version=item["version"], mode=mode, allow_private=allow_private,
        ))

    def run(item):
        return endpoint["generate"](SummaryGenerateRequest(preview_id=item["preview_id"]))

    def miss(item):
        assert "cached_text" not in item, item.get("cached_text")

    first = preview()
    miss(first)
    first_result = run(first)
    assert first_result["text"] and len(invocations) == 1
    spent = endpoint["status"](mode)["spent"]
    assert spent == first_result["usage"]["spent"] > 0
    audit_count = len(audit_list()["records"])
    assert audit_count == 1

    hit = preview()
    assert hit["preview_id"] != first["preview_id"]
    assert hit["cached_text"] == first_result["text"]
    assert len(invocations) == 1
    assert endpoint["status"](mode)["spent"] == spent
    assert endpoint["status"](mode)["reserved"] == 0
    assert len(audit_list()["records"]) == audit_count

    endpoint["budget"](SummaryBudgetRequest(monthly_limit=0, mode="deepseek"))
    assert preview()["cached_text"] == first_result["text"]
    assert len(invocations) == 1
    endpoint["budget"](SummaryBudgetRequest(monthly_limit=1_000_000, mode="deepseek"))

    fresh_router = create_summary_router(workspace, load_cloud=lambda: load_deepseek(path), generate_cloud=generate)
    fresh_preview = next(route.endpoint for route in fresh_router.routes if route.path == "/summary/preview")
    miss(fresh_preview(SummaryPreviewRequest(entry_id=entry["id"], version=entry["version"], mode="deepseek")))
    assert len(invocations) == 1

    rerun = run(hit)
    assert len(invocations) == 2 and rerun["text"] == first_result["text"]
    spent = endpoint["status"](mode)["spent"]
    assert spent == first_result["usage"]["spent"] * 2
    assert len(audit_list()["records"]) == 2

    changed = update(entry["id"], EntryUpdate(
        kind="note", title=entry["title"], body=entry["body"] + "修订",
        expected_version=entry["version"],
    ))
    changed_preview = preview(changed)
    miss(changed_preview)
    changed_result = run(changed_preview)
    assert preview(changed)["cached_text"] == changed_result["text"]

    private = update(changed["id"], EntryUpdate(
        kind="note", title=changed["title"], body=changed["body"],
        expected_version=changed["version"], privacy_level="private",
    ))
    private_preview = preview(private, allow_private=True)
    miss(private_preview)
    assert run(private_preview)["text"]
    assert len(invocations) == 4
    miss(preview(private, allow_private=True))
    assert len(invocations) == 4

    public = update(private["id"], EntryUpdate(
        kind="note", title=private["title"], body=private["body"],
        expected_version=private["version"], private=False,
    ))
    public_preview = preview(public)
    miss(public_preview)
    public_result = run(public_preview)
    assert preview(public)["cached_text"] == public_result["text"]

    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute(
            "UPDATE providers SET settings_config = replace(settings_config, ?, ?)",
            (FIXTURE_TOKEN, "cache-rotated-credential"),
        )
    rotated_preview = preview(public)
    miss(rotated_preview)
    rotated_result = run(rotated_preview)
    assert preview(public)["cached_text"] == rotated_result["text"]
    assert all(FIXTURE_TOKEN not in json.dumps(item) for item in (rotated_preview, rotated_result))

    assert "cached_text" not in preview(public, mode="simulation")
    print("PASS cloud summary cache hits by version and profile without calls, spending or audit writes", flush=True)
    print("PASS version, privacy and profile changes miss; private results never cache", flush=True)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="zhiji-cloud-summary-") as directory:
        root = Path(directory)
        path = verify_transport(root)
        verify_workflow(root, path)
        verify_redaction(root)
        verify_cache_limits()
        verify_cache(root)
