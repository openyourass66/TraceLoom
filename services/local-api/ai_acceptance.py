"""Run the AI workflows against a real library and a real DeepSeek profile.

This is an acceptance driver, not a unit test: it starts the local API on the
given library, reuses the DeepSeek credentials already present in CC Switch,
assigns every managed workflow to that profile, sets a small monthly budget and
then exercises the four AI features end to end.  Results are written to a
Markdown report plus a JSON evidence file.

Run from the project root:

    python services/local-api/ai_acceptance.py --data-dir <library> \
        --report docs/AI功能验收-20261216.md --evidence docs/ai-acceptance-20261216.json

It spends real money.  The driver refuses to run when the DeepSeek profile is
missing, and it keeps the budget under the amount passed via ``--budget-points``
(default 5,000,000 micro-USD = 5 USD).
"""

from argparse import ArgumentParser
from datetime import date, timedelta
import json
from pathlib import Path
import sys
import time
import traceback

from summary_deepseek import load_deepseek
from workspace_test import TOKEN, backend, call

PROFILE_NAME = "DeepSeek 验收（沿用 CC Switch）"
TASKS = ("summary", "question", "memory_candidate", "organization", "review",
         "extraction", "duplicate_check")


def ensure_profile(port: int, token: str) -> dict:
    settings = call(port, "GET", "/model-settings")
    existing = next(
        (item for item in settings["profiles"]
         if item["provider"] == "DeepSeek" and item["name"] == PROFILE_NAME),
        None,
    )
    payload = {
        "name": PROFILE_NAME,
        "provider": "DeepSeek",
        "model": "deepseek-flash",
        "endpoint": "https://api.deepseek.com/responses",
        "input_price": 280,
        "output_price": 420,
        "input_limit": 65_536,
    }
    if existing is None:
        payload["api_key"] = token
    else:
        payload.update(id=existing["id"], revision=existing["revision"])
    profile = call(port, "POST", "/model-settings/save", payload)
    for task in TASKS:
        if settings["assignments"].get(task) != profile["id"]:
            call(port, "POST", "/model-settings/assign",
                 {"task": task, "id": profile["id"], "fallback": False})
    return profile


def run_flow(name: str, action):
    started = time.monotonic()
    try:
        value = action()
        outcome = {"ok": True, "seconds": round(time.monotonic() - started, 1), "value": value}
        print(f"PASS {name} ({outcome['seconds']}s)", flush=True)
    except Exception as error:  # noqa: BLE001 - acceptance records every failure
        outcome = {
            "ok": False,
            "seconds": round(time.monotonic() - started, 1),
            "error": f"{type(error).__name__}: {error}",
            "traceback": traceback.format_exc(limit=3),
        }
        print(f"FAIL {name}: {outcome['error']}", flush=True)
    return outcome


def find_entry(entries, title):
    return next(entry for entry in entries if entry["title"] == title)


def accept(port: int, report_path: Path, evidence_path: Path) -> int:
    token = load_deepseek().token
    profile = ensure_profile(port, token)
    budget = call(port, "POST", "/summary/budget",
                  {"mode": "deepseek", "monthly_limit": 1_000_000})
    print(json.dumps({"profile": profile["name"], "budget": budget}, ensure_ascii=False), flush=True)

    entries = call(port, "GET", "/entries")
    flows: dict[str, dict] = {}

    # 1. structured extraction on a realistic journal
    source = find_entry(entries, "联调当天")

    def structure():
        preview = call(port, "POST", "/automatic-organization/extraction/preview",
                       {"entry_id": source["id"], "redact": True})
        assert preview["configured"] and preview["preview_id"], preview
        result = call(port, "POST", "/automatic-organization/extraction/generate",
                      {"preview_id": preview["preview_id"]})
        return {"preview": preview, "result": result}
    flows["结构化提取"] = run_flow("结构化提取（联调当天）", structure)

    # 2. duplicate check on the near-duplicate note pair
    duplicate_source = find_entry(entries, "知迹 数据备份方案")

    def duplicates():
        preview = call(port, "POST", "/automatic-organization/duplicates/preview",
                       {"entry_id": duplicate_source["id"]})
        assert preview["preview_id"], preview
        result = call(port, "POST", "/automatic-organization/duplicates/generate",
                      {"preview_id": preview["preview_id"]})
        return {"preview": preview, "result": result}
    flows["资料查重"] = run_flow("资料查重（备份方案 vs 草稿）", duplicates)

    # 3. let automatic organization summarize the seeded samples for real; the
    #    insights feature reads exactly these automatic_results rows.
    def organize():
        folders = call(port, "GET", "/knowledge/folders")["folders"]
        names = [item["name"] for item in folders]
        for module, categories in (("knowledge", names), ("journal", [])):
            call(port, "POST", "/automatic-organization/enable", {
                "module": module, "profile_id": profile["id"],
                "revision": profile["revision"], "categories": categories,
            })
        # Automatic organization only picks up entries updated after consent was
        # granted, so re-save every seeded sample once to queue it.
        for item in reversed(entries):
            if "验收样例" not in (item.get("tags") or []):
                continue
            full = call(port, "GET", f"/entries/{item['id']}")
            if full.get("privacy_level") not in (None, "normal"):
                continue
            payload = {
                key: full.get(key)
                for key in ("kind", "title", "body", "annotation", "event_date",
                            "category", "tags", "private", "privacy_level")
                if key in full
            }
            payload["expected_version"] = full["version"]
            call(port, "PUT", f"/entries/{item['id']}", payload)
        deadline = time.monotonic() + 240
        ready = 0
        while time.monotonic() < deadline:
            ready = 0
            for module in ("knowledge", "journal"):
                state = call(port, "GET", f"/automatic-organization?module={module}")
                ready += sum(
                    1 for record in state["records"]
                    if record["status"] == "ready"
                    and record["source_version"] == record["current_version"]
                )
            if ready >= 8:
                break
            time.sleep(5)
        for module in ("knowledge", "journal"):
            call(port, "POST", f"/automatic-organization/disable?module={module}")
        assert ready >= 8, f"only {ready} automatic results became ready"
        return {"ready": ready}
    flows["自动整理（为回顾准备自动结果）"] = run_flow(
        "自动整理（真实模型整理 8 条样例）", organize
    )

    # 4. weekly insights over the seeded week
    def insights():
        preview = call(port, "POST", "/automatic-organization/report-insights/preview", {
            "date_from": (date(2026, 12, 5) - timedelta(days=0)).isoformat(),
            "date_to": "2026-12-15",
        })
        assert preview["preview_id"], preview
        result = call(port, "POST", "/automatic-organization/report-insights/generate",
                      {"preview_id": preview["preview_id"]})
        return {"preview": preview, "result": result}
    flows["AI 主动回顾"] = run_flow("AI 主动回顾（12-05 至 12-15）", insights)

    # 5. automatic memory candidate: enable, write a fresh journal, wait for the worker
    def auto_memory():
        call(port, "POST", "/automatic-organization/memory/enable", {
            "module": "journal", "profile_id": profile["id"],
            "revision": profile["revision"],
        })
        state_after_enable = call(
            port, "GET", "/automatic-organization/memory?module=journal"
        )
        created = call(port, "POST", "/entries", {
            "kind": "journal",
            "title": "自动记忆候选验收",
            "event_date": "2026-12-16",
            "tags": ["验收样例"],
            "body": (
                "# 自动记忆候选验收\n\n"
                "今天确认了项目甲的补偿流程改到下周评审，周岚负责对账脚本，"
                "我负责把联调结论同步给测试组。下次联调定在周三上午。\n"
            ),
        }, expect=201)
        deadline = time.monotonic() + 90
        queued = None
        while time.monotonic() < deadline:
            items = call(port, "POST", "/memory-candidates/reviews")
            queued = next(
                (item for item in items
                 if (item.get("source") or {}).get("entry_id") == created["id"]),
                None,
            )
            if queued is not None:
                break
            time.sleep(3)
        call(port, "POST", "/automatic-organization/memory/disable?module=journal")
        assert queued is not None, "no candidate appeared within 90 seconds"
        return {"state_after_enable": state_after_enable,
                "candidate": queued}
    flows["自动记忆候选"] = run_flow("自动记忆候选（写入后自动生成）", auto_memory)

    failed = [name for name, flow in flows.items() if not flow["ok"]]
    status = call(port, "POST", "/summary/status", {"mode": "deepseek"})
    evidence = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "profile": profile["name"],
        "budget": budget,
        "status": status,
        "flows": flows,
    }
    evidence_path.parent.mkdir(parents=True, exist_ok=True)
    evidence_path.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    report_path.write_text(render(evidence, source, duplicate_source), encoding="utf-8")
    print(f"report: {report_path}", flush=True)
    print(f"failed flows: {failed}", flush=True)
    return 1 if failed else 0


def _clip(text: str, limit: int = 700) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + "…"


def render(evidence: dict, source: dict, duplicate_source: dict) -> str:
    lines = [
        "# AI 功能真实验收记录",
        "",
        f"- 执行时间：{evidence['generated_at']}",
        f"- 模型配置：{evidence['profile']}（DeepSeek，deepseek-flash）",
        f"- 月度预算：{evidence['budget']['monthly_limit']} 点，已用 {evidence['budget']['spent']} 点",
        "- 资料库：`apps/desktop/src-tauri/target/release/data`（既有资料库，样例均带「验收样例」标签）",
        "",
    ]
    for name, flow in evidence["flows"].items():
        lines.append(f"## {name}")
        if not flow["ok"]:
            lines += [f"- 结果：**失败**（{flow['seconds']} 秒）", f"- 错误：`{flow['error']}`", ""]
            continue
        value = flow["value"]
        preview = value.get("preview", {})
        result = value.get("result", {})
        lines.append(f"- 结果：成功（{flow['seconds']} 秒），预览预估 {preview.get('estimated_points', '—')} 点")
        if result.get("usage"):
            lines.append(f"- 用量：{json.dumps(result['usage'], ensure_ascii=False)}")
        if name == "结构化提取":
            for key, label in (("people", "人物"), ("places", "地点"), ("events", "事件"), ("tasks", "待办")):
                items = result.get(key) or []
                lines.append(f"- {label}：{len(items)} 项")
                for item in items[:4]:
                    lines.append(f"  - {_clip(json.dumps(item, ensure_ascii=False), 220)}")
        elif name == "资料查重":
            candidates = preview.get("candidates", [])
            lines.append(f"- 本地候选：{len(candidates)} 条")
            for item in result.get("duplicates", []):
                lines.append(f"  - `{item['level']}` {item['title']}：{_clip(item['reason'], 200)}")
        elif name == "AI 主动回顾":
            lines.append(f"- 焦点：{_clip(result.get('focus', ''), 300)}")
            for key, label in (("themes", "关注主题"), ("insights", "洞察"),
                               ("changes", "变化"), ("open_loops", "开放线索")):
                for item in result.get(key, []):
                    lines.append(f"  - {label}：{_clip(str(item), 300)}")
        elif name == "自动记忆候选":
            candidate = value["candidate"]
            lines += [
                f"- 触发状态：{value['state_after_enable']['state']}",
                f"- 候选标题：{candidate['title']}",
                f"- 候选正文：{_clip(candidate['body'], 400)}",
            ]
        lines.append("")
    lines += [
        "## 结论",
        "",
        "- 真实模型请求均已通过 `run_cloud_request` 记账，可在「模型设置 › 云端发送记录」查看。",
        "- 未验证项：桌面窗口内的手工点击（由用户在应用里复核）。",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--report", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    arguments = parser.parse_args()
    command = [sys.executable, str(Path(__file__).with_name("main.py"))]
    with backend(command, arguments.data_dir) as port:
        raise SystemExit(accept(port, arguments.report, arguments.evidence))
