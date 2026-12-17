"""Tests for Option C AI-summarized multi-thread event timelines."""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import date, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cloud_workflow import open_cloud_ledger
from entries import EntryCreate, insert_entry, open_workspace, write_transaction
from main import create_app
from model_settings import ModelSettings
from summary_deepseek import DeepSeekProfile, DeepSeekResult
from timeline import TimelineAnalysis, create_timeline_router


def _profile() -> DeepSeekProfile:
    return DeepSeekProfile(
        token="test-key",
        model="deepseek-chat",
        fingerprint="fp-timeline-test",
        url="https://api.deepseek.com/responses",
        provider="DeepSeek",
        input_price=100,
        output_price=200,
        input_limit=32_000,
    )


def _ok_result(payload: dict) -> DeepSeekResult:
    return DeepSeekResult(
        text=json.dumps(payload, ensure_ascii=False),
        input_tokens=120,
        output_tokens=180,
        cached_input_tokens=0,
        estimated_microusd=50,
    )


def test_incremental_extraction_privacy_and_crud() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        workspace = open_workspace(root / "data")
        usage_dir = root / "usage"
        open_cloud_ledger(usage_dir).set_monthly_limit(1_000_000)
        settings = ModelSettings(usage_dir)

        with write_transaction(workspace) as conn:
            e1 = insert_entry(
                conn,
                EntryCreate(
                    kind="journal",
                    title="量房",
                    body="今天和设计师去新房量房，敲定了基本动线。",
                    event_date="2026-12-01",
                    private=False,
                ),
            )
            e2 = insert_entry(
                conn,
                EntryCreate(
                    kind="journal",
                    title="私密心情",
                    body="这条私密日记绝不应该发送给模型。",
                    event_date="2026-12-02",
                    private=True,
                ),
            )
            e3 = insert_entry(
                conn,
                EntryCreate(
                    kind="journal",
                    title="定设计方案",
                    body="确认了客厅和书房的最终方案，下周准备开工。",
                    event_date="2026-12-08",
                    private=False,
                ),
            )

        captured: list[dict] = []

        def fake_generate(_profile_arg, document, *, send_guard=None):
            captured.append(document)
            if send_guard is not None:
                with send_guard():
                    pass
            if not document["existing_timelines"]:
                return _ok_result(
                    {
                        "updates": [],
                        "new_timelines": [
                            {
                                "title": "装修新房",
                                "summary": "从量房开始推进新房装修。",
                                "nodes": [
                                    {
                                        "date": "2026-12-01",
                                        "title": "新房量房",
                                        "detail": "和设计师完成量房并确定基本动线。",
                                        "entry_index": 1,
                                    }
                                ],
                            }
                        ],
                    }
                )
            return _ok_result(
                {
                    "updates": [
                        {
                            "timeline_id": "T1",
                            "summary": "量房并敲定设计方案，准备开工。",
                            "nodes": [
                                {
                                    "date": "2026-12-08",
                                    "title": "确认设计方案",
                                    "detail": "确定客厅和书房方案，准备下周开工。",
                                    "entry_index": 1,
                                }
                            ],
                        }
                    ],
                    "new_timelines": [],
                }
            )

        from fastapi import FastAPI

        app = FastAPI()
        app.include_router(
            create_timeline_router(
                workspace,
                usage_dir,
                load_cloud=_profile,
                model_settings=settings,
                generate_cloud=fake_generate,
            )
        )
        client = TestClient(app)

        # 1. Preview skips private journal and counts it
        preview = client.post(
            "/timelines/preview",
            json={"start": "2026-12-01", "end": "2026-12-05"},
        )
        assert preview.status_code == 200, preview.text
        pdata = preview.json()
        assert pdata["entry_count"] == 1
        assert pdata["private_count"] == 1
        assert pdata["existing_timeline_count"] == 0

        # 2. First generation creates a new timeline linked to e1
        gen1 = client.post(
            "/timelines/generate",
            json={"start": "2026-12-01", "end": "2026-12-05"},
        )
        assert gen1.status_code == 200, gen1.text
        g1 = gen1.json()
        assert g1["result"]["created_timelines"] == 1
        assert g1["result"]["added_nodes"] == 1
        assert len(g1["timelines"]) == 1
        t1 = g1["timelines"][0]
        assert t1["title"] == "装修新房"
        assert t1["nodes"][0]["source_entry_id"] == e1["id"]
        assert all(e2["title"] not in json.dumps(captured[0], ensure_ascii=False) for _ in [1])

        # 3. Second generation merges into existing timeline T1 incrementally
        gen2 = client.post(
            "/timelines/generate",
            json={"start": "2026-12-06", "end": "2026-12-10"},
        )
        assert gen2.status_code == 200, gen2.text
        g2 = gen2.json()
        assert g2["result"]["updated_timelines"] == 1
        assert g2["result"]["created_timelines"] == 0
        assert g2["result"]["added_nodes"] == 1
        assert len(captured[1]["existing_timelines"]) == 1
        assert captured[1]["existing_timelines"][0]["id"] == "T1"
        t1_after = g2["timelines"][0]
        assert len(t1_after["nodes"]) == 2
        assert t1_after["nodes"][1]["source_entry_id"] == e3["id"]
        assert t1_after["summary"] == "量房并敲定设计方案，准备开工。"

        # 4. Re-running same range deduplicates existing node
        gen2_dup = client.post(
            "/timelines/generate",
            json={"start": "2026-12-06", "end": "2026-12-10"},
        )
        assert gen2_dup.status_code == 200
        assert gen2_dup.json()["result"]["added_nodes"] == 0

        # 5. Rename, delete node, toggle settings, delete timeline
        upd = client.patch(
            f"/timelines/{t1['id']}",
            json={"title": "新家装修全记录", "summary": "装修关键节点"},
        )
        assert upd.status_code == 200
        assert upd.json()["timeline"]["title"] == "新家装修全记录"

        node_id = t1_after["nodes"][0]["id"]
        dn = client.delete(f"/timelines/nodes/{node_id}")
        assert dn.status_code == 200 and dn.json()["deleted"] is True

        st = client.put("/timelines/settings", json={"auto": False})
        assert st.status_code == 200 and st.json()["settings"]["auto"] is False

        dt = client.delete(f"/timelines/{t1['id']}")
        assert dt.status_code == 200 and dt.json()["deleted"] is True

        listed = client.get("/timelines")
        assert listed.status_code == 200
        assert listed.json()["timelines"] == []


def test_app_mounts_timeline_and_budget_routes() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        workspace = open_workspace(root / "data")
        token = b"a" * 64
        app = create_app(token, workspace, summary_usage_dir=root / "usage")
        client = TestClient(app)
        headers = {"Authorization": f"Bearer {token.decode()}"}
        assert client.get("/timelines", headers=headers).status_code == 200
        assert client.get("/period-analyses", headers=headers).status_code == 200
        assert client.post("/summary/status", json={"mode": "deepseek"}, headers=headers).status_code == 200


if __name__ == "__main__":
    test_incremental_extraction_privacy_and_crud()
    test_app_mounts_timeline_and_budget_routes()
    print("timeline_test: ok")
