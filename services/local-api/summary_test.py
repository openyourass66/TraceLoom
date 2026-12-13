"""Exercise the simulated summary from preview through an explicitly saved draft."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from fastapi import HTTPException

from entries import EntryCreate, create_entry_router, open_workspace
from summary import (
    SummaryBudgetRequest,
    SummaryGenerateRequest,
    SummaryPreviewRequest,
    create_summary_router,
)
from summary_usage import SummaryUsageStore
from workspace_test import backend, call


def verify(command: list[str], root: Path) -> None:
    library = root / "摘要测试库"
    usage_dir = root / "共用演练额度"
    usage_dir.mkdir()
    command = [*command, "--summary-usage-dir", str(usage_dir)]

    with backend(command, library) as port:
        def summary(action, payload=None, **expectation):
            return call(port, "POST", f"/summary/{action}", payload or {}, **expectation)

        def preview(entry, **expectation):
            return summary("preview", {
                "entry_id": entry["id"], "version": entry["version"],
            }, **expectation)

        def generate(item, **expectation):
            return summary("generate", {"preview_id": item["preview_id"]}, **expectation)

        def note(title, **fields):
            return call(port, "POST", "/entries", {
                "kind": "note", "title": title, "body": "用于演练的公开原文", **fields,
            }, expect=201)

        rejected = (400, 403, 404, 409, 410, 422, 429)
        sentinel = "公开测试原文甲😀乙\n"
        original = note("备忘录", body=sentinel + "后续资料" * 1100)
        private = note("私密笔记", private=True)
        summary("status", expect=401, authorized=False)
        initial = summary("status")
        assert initial["monthly_limit"] == initial["spent"] == initial["reserved"] == 0
        summary("budget", {"monthly_limit": -1}, expect=422)
        summary("budget", {"monthly_limit": 1_000_001}, expect=422)
        first = preview(original)
        source = first["source"]
        assert source["title"] == original["title"] and source["status"] == "current"
        assert source["start"] == 0 and source["end"] == 4000
        assert source["excerpt"] == original["body"][:4000]
        assert first["provider"] == "知迹模拟服务" and first["model"] == "本地摘要演练"
        assert generate(first, expect=rejected)["detail"] == "SUMMARY_BUDGET_EXCEEDED"
        assert summary("status") == initial
        assert preview(private, expect=rejected)["detail"] == "SUMMARY_SOURCE_PRIVATE"
        empty = note("空白样本", body=" \n ")
        assert preview(empty, expect=rejected)["detail"] == "SUMMARY_SOURCE_EMPTY"
        journal = call(port, "POST", "/entries", {
            "kind": "journal", "title": "日记样本", "body": "可预览的日记", "event_date": "2026-12-11",
        }, expect=201)
        assert preview(journal)["source"]["excerpt"] == journal["body"]
        print("PASS authenticated preview, exact Unicode excerpt, private block and zero default budget", flush=True)

        changing = note("将改为私密")
        stale = preview(changing)
        updated = call(port, "PUT", f"/entries/{changing['id']}", {
            "kind": "note", "title": changing["title"], "body": changing["body"],
            "expected_version": changing["version"], "private": True,
        })
        assert updated["private"]
        blocked = generate(stale, expect=rejected)["detail"]
        assert blocked in {"SUMMARY_SOURCE_PRIVATE", "SUMMARY_SOURCE_CHANGED"}
        changing = note("将修改正文")
        stale = preview(changing)
        call(port, "PUT", f"/entries/{changing['id']}", {
            "kind": "note", "title": changing["title"], "body": "改版后的正文",
            "expected_version": changing["version"],
        })
        assert generate(stale, expect=rejected)["detail"] == "SUMMARY_SOURCE_CHANGED"
        removed = note("将移至废纸篓")
        stale = preview(removed)
        call(port, "POST", f"/entries/{removed['id']}/trash", {"expected_version": removed["version"]})
        assert generate(stale, expect=rejected)["detail"] == "SUMMARY_SOURCE_UNAVAILABLE"
        assert summary("status") == initial
        print("PASS changes to version, visibility or privacy between preview and generation block the call", flush=True)

        pending = [preview(original), preview(original)]
        quote = pending[0]["estimated_points"]
        assert quote == pending[1]["estimated_points"] > 0
        assert summary("budget", {"monthly_limit": quote})["available"] == quote
        before = call(port, "GET", "/entries")
        with ThreadPoolExecutor(max_workers=2) as workers:
            responses = list(workers.map(lambda item: generate(item, expect=(200, *rejected)), pending))
        (draft,) = [response for response in responses if "text" in response]
        (denied,) = [response for response in responses if "detail" in response]
        assert denied["detail"] == "SUMMARY_BUDGET_EXCEEDED"
        assert draft["source"] == source
        assert sentinel.strip() in draft["text"] and len(draft["text"]) <= 400
        assert call(port, "GET", "/entries") == before
        settled = summary("status")
        assert settled["spent"] == quote and settled["reserved"] == settled["available"] == 0
        print("PASS concurrent generation respects the monthly limit and leaves business data untouched", flush=True)

        summary("budget", {"monthly_limit": quote * 3})
        retry = preview(original)
        assert generate(retry)["text"]
        assert generate(retry, expect=rejected)["detail"] == "SUMMARY_PREVIEW_EXPIRED"
        settled = summary("status")
        assert settled["spent"] == quote * 2 and settled["available"] == quote
        source_request = {key: draft["source"][key] for key in ("entry_id", "version", "start", "end")}
        memory = call(port, "POST", "/memories", {
            "kind": "memory", "title": "确认保存的摘要", "body": draft["text"],
            "nature": "inference", "sources": [source_request],
        }, expect=201)
        assert memory["memory"]["sources"][0]["excerpt"] == source["excerpt"]
        assert preview(memory, expect=rejected)["detail"] == "SUMMARY_SOURCE_UNAVAILABLE"
        call(port, "PUT", f"/entries/{original['id']}", {
            "kind": "note", "title": original["title"], "body": original["body"],
            "expected_version": original["version"], "private": True,
        })
        stored = call(port, "GET", f"/entries/{memory['id']}")
        assert stored["private"]
        print("PASS a preview is used once and a manually saved summary inherits source privacy", flush=True)

    with backend(command, root / "切换到另一个资料库") as port:
        assert call(port, "POST", "/summary/status", {}) == settled
        assert call(port, "GET", "/entries") == []
    ledger = usage_dir / "summary-usage.sqlite3"
    assert ledger.is_file() and sentinel.encode() not in ledger.read_bytes()
    print("PASS usage survives restart and library switching without storing the excerpt", flush=True)


def verify_simulator_failure(root: Path) -> None:
    workspace = open_workspace(root / "故障演练资料库")
    entry = next(route.endpoint for route in create_entry_router(workspace).routes
                 if route.path == "/entries" and "POST" in route.methods)
    original = entry(EntryCreate(kind="note", title="故障公开样本", body="带😀字符的原文片段"))
    observed = []

    def simulator(title: str, excerpt: str) -> str:
        observed.append((title, excerpt))
        if len(observed) == 1:
            raise TimeoutError
        if len(observed) == 2:
            raise RuntimeError
        return excerpt

    router = create_summary_router(workspace, generate=simulator)
    endpoints = {route.path.rsplit("/", 1)[-1]: route.endpoint for route in router.routes}
    source_request = SummaryPreviewRequest(entry_id=original["id"], version=original["version"])
    first = endpoints["preview"](source_request)
    quote = first["estimated_points"]
    endpoints["budget"](SummaryBudgetRequest(monthly_limit=quote * 2))

    def expect_error(item, code):
        try:
            endpoints["generate"](SummaryGenerateRequest(preview_id=item["preview_id"]))
        except HTTPException as error:
            assert error.detail == code
        else:
            raise AssertionError(f"Expected {code}")

    expect_error(first, "SUMMARY_UNCERTAIN")
    usage = endpoints["status"]()
    assert usage["reserved"] == usage["available"] == quote and usage["spent"] == 0
    expect_error(first, "SUMMARY_PREVIEW_EXPIRED")
    expect_error(endpoints["preview"](source_request), "SUMMARY_FAILED")
    assert endpoints["status"]() == usage
    third = endpoints["preview"](source_request)
    endpoints["generate"](SummaryGenerateRequest(preview_id=third["preview_id"]))
    usage = endpoints["status"]()
    assert usage["spent"] == usage["reserved"] == quote and usage["available"] == 0
    expect_error(endpoints["preview"](source_request), "SUMMARY_BUDGET_EXCEEDED")
    assert observed == [(first["source"]["title"], first["source"]["excerpt"])] * 3
    print("PASS simulator receives the preview verbatim, timeout holds points, known failure releases points and no call retries", flush=True)


def verify_unavailable_ledger(command: list[str], root: Path) -> None:
    invalid = root / "演练账本路径不可用"
    invalid.write_text("test", encoding="utf-8")
    with backend([*command, "--summary-usage-dir", str(invalid)], root / "仍可使用的资料库") as port:
        assert call(port, "POST", "/summary/status", {}, expect=(409, 500, 503))["detail"] == "SUMMARY_USAGE_UNAVAILABLE"
        entry = call(port, "POST", "/entries", {"kind": "note", "title": "仍可保存笔记"}, expect=201)
        assert call(port, "GET", f"/entries/{entry['id']}") == entry
    print("PASS an unavailable summary ledger leaves ordinary workspace operations usable", flush=True)


def verify_shared_budget(command: list[str], root: Path) -> None:
    usage_dir = root / "跨库演练额度"
    command = [*command, "--summary-usage-dir", str(usage_dir)]
    with (
        backend(command, root / "并发资料库甲") as left,
        backend(command, root / "并发资料库乙") as right,
    ):
        previews = []
        for port in (left, right):
            entry = call(port, "POST", "/entries", {
                "kind": "note", "title": "并发预算", "body": "公开样本",
            }, expect=201)
            preview = call(port, "POST", "/summary/preview", {
                "entry_id": entry["id"], "version": entry["version"],
            })
            previews.append((port, preview["preview_id"]))
            points = preview["estimated_points"]
        call(left, "POST", "/summary/budget", {"monthly_limit": points})

        def generate(item):
            port, preview_id = item
            return call(port, "POST", "/summary/generate", {"preview_id": preview_id}, expect=(200, 409))

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = list(workers.map(generate, previews))
        assert sum("text" in item for item in results) == 1
        assert sum(item.get("detail") == "SUMMARY_BUDGET_EXCEEDED" for item in results) == 1
        assert call(right, "POST", "/summary/status", {})["spent"] == points
    ledger = SummaryUsageStore(usage_dir)
    ledger.set_monthly_limit(3, "2030-01")
    ledger.reserve("previous-month", 3, "2030-01")
    ledger.mark_uncertain("previous-month")
    assert ledger.get_usage("2030-01")["reserved"] == 3
    later = ledger.get_usage("2030-02")
    assert later["monthly_limit"] == later["spent"] == later["reserved"] == 0
    print("PASS independent libraries share one hard cap and UTC months have separate allowances", flush=True)


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-summary-test-") as directory:
        root = Path(directory)
        verify(command, root)
        verify_simulator_failure(root)
        verify_unavailable_ledger(command, root)
        verify_shared_budget(command, root)
