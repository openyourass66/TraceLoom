"""Tests for weekly journal review (period_analysis.py)."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cloud_workflow import open_cloud_ledger
from entries import EntryCreate, insert_entry, open_workspace, write_transaction
from model_settings import ModelSettings
from period_analysis import create_period_analysis_router
from summary_deepseek import DeepSeekProfile, DeepSeekResult


def _profile() -> DeepSeekProfile:
    return DeepSeekProfile(
        token="test-key",
        model="deepseek-chat",
        fingerprint="fp-analysis-test",
        url="https://api.deepseek.com/responses",
        provider="DeepSeek",
        input_price=100,
        output_price=200,
        input_limit=32_000,
    )


def test_weekly_review_excludes_private_and_persists() -> None:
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
                    title="晨跑打卡",
                    body="今天早上跑了 5 公里，状态不错。",
                    event_date="2026-12-10",
                    private=False,
                ),
            )
            insert_entry(
                conn,
                EntryCreate(
                    kind="journal",
                    title="私密日记",
                    body="不该外发的私密内容。",
                    event_date="2026-12-11",
                    private=True,
                ),
            )

        def fake_generate(_profile_arg, document, *, send_guard=None):
            if send_guard is not None:
                with send_guard():
                    pass
            assert len(document["entries"]) == 1
            return DeepSeekResult(
                text=json.dumps(
                    {
                        "summary": "本周坚持晨跑，精力状态良好。",
                        "themes": ["运动与作息"],
                        "questions": ["下周能否保持每周三次晨跑？"],
                        "cited": [1],
                    },
                    ensure_ascii=False,
                ),
                input_tokens=90,
                output_tokens=110,
                cached_input_tokens=0,
                estimated_microusd=40,
            )

        app = FastAPI()
        app.include_router(
            create_period_analysis_router(
                workspace,
                usage_dir,
                load_cloud=_profile,
                model_settings=settings,
                generate_cloud=fake_generate,
            )
        )
        client = TestClient(app)

        preview = client.post(
            "/period-analyses/preview",
            json={"start": "2026-12-08", "end": "2026-12-14"},
        )
        assert preview.status_code == 200
        assert preview.json()["entry_count"] == 1
        assert preview.json()["private_count"] == 1

        created = client.post(
            "/period-analyses",
            json={"start": "2026-12-08", "end": "2026-12-14"},
        )
        assert created.status_code == 200, created.text
        row = created.json()["analysis"]
        assert row["sources"][0]["entry_id"] == e1["id"]
        assert "运动与作息" in row["themes"]

        listed = client.get("/period-analyses")
        assert listed.status_code == 200
        assert len(listed.json()["analyses"]) == 1


if __name__ == "__main__":
    test_weekly_review_excludes_private_and_persists()
    print("period_analysis_test: ok")
