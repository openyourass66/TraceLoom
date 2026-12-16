"""Verify authorized background memory-candidate generation."""

from __future__ import annotations

import argparse
import sqlite3
import sys
import uuid
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from auto_memory import AutoMemory, EnableMemory
from cloud_workflow import open_cloud_ledger
from entries import open_workspace, utc_now, write_transaction
from summary_deepseek import DeepSeekProfile, DeepSeekResult

REVISION = "a" * 32
FINGERPRINT = "b" * 64
PROFILE_ID = "8d0f0f4f-7f0e-4a80-9f6b-2b1a3c4d5e6f"


class _Settings:
    """A settings double exposing exactly the load contract AutoMemory uses."""

    def __init__(self, profile: DeepSeekProfile):
        self.profile = profile

    def load(self, task: str, profile_id: str) -> DeepSeekProfile:
        assert task == "memory_candidate", task
        assert profile_id == PROFILE_ID, profile_id
        return self.profile


def _profile() -> DeepSeekProfile:
    return DeepSeekProfile(
        token="sk-test", model="deepseek-v4-flash",
        fingerprint=FINGERPRINT, revision=REVISION, managed=True,
    )


def _insert(workspace, kind: str, title: str, body: str) -> str:
    entry_id = str(uuid.uuid4())
    with write_transaction(workspace) as connection:
        connection.execute(
            "INSERT INTO entries (id, kind, title, body, event_date, category, tags, "
            "is_private, version, created_at, updated_at, deleted_at) "
            "VALUES (?, ?, ?, ?, ?, NULL, '[]', 0, 1, ?, ?, NULL)",
            (entry_id, kind, title, body,
             utc_now()[:10] if kind == "journal" else None, utc_now(), utc_now()),
        )
    return entry_id


def _enable(memory: AutoMemory, module: str) -> None:
    memory.enable(EnableMemory(module=module, profile_id=PROFILE_ID, revision=REVISION))


def verify() -> None:
    with TemporaryDirectory() as directory:
        root = Path(directory)
        workspace = open_workspace(root)
        ledger = open_cloud_ledger(root)
        ledger.set_monthly_limit(1_000_000_000, daily_limit=None)
        calls: list[tuple[str, str]] = []

        def generate(profile, title, excerpt, *, send_guard=None):
            calls.append((title, excerpt))
            if send_guard is not None:
                send_guard(b"{}")
            return DeepSeekResult(
                text='{"candidate":{"title":"生成的记忆","body":"生成的正文"}}',
                input_tokens=10, output_tokens=5, cached_input_tokens=0,
                estimated_microusd=1,
            )

        memory = AutoMemory(workspace, _Settings(_profile()), root, generate=generate)

        try:
            memory.enable(EnableMemory(module="knowledge", profile_id=PROFILE_ID, revision="c" * 32))
        except Exception as error:
            assert getattr(error, "status_code", None) == 409, error
            assert getattr(error, "detail", None) == "MODEL_SETTINGS_CHANGED", error
        else:
            raise AssertionError("wrong revision must be rejected")
        print("PASS wrong revision is rejected", flush=True)

        _enable(memory, "knowledge")
        assert memory.state("knowledge")["state"] == "active"
        # Cursor position is bound to the consent, so entries written before
        # enabling are out of scope.
        before = _insert(workspace, "note", "旧的笔记", "旧正文")
        _enable(memory, "knowledge")
        note = _insert(workspace, "note", "新笔记", "第一句。" + "正文" * 1200)
        journal = _insert(workspace, "journal", "日记", "日记正文")

        memory.run_once()
        assert len(calls) == 1, calls
        assert calls[0][0] == "新笔记"
        assert len(calls[0][1]) == 2000

        with closing(sqlite3.connect(workspace.database_path)) as connection:
            connection.row_factory = sqlite3.Row
            reviews = connection.execute("SELECT * FROM memory_reviews").fetchall()
            logs = connection.execute("SELECT * FROM auto_memory_log").fetchall()
        assert len(reviews) == 1, reviews
        assert reviews[0]["entry_id"] == note
        assert reviews[0]["title"] == "生成的记忆"
        assert reviews[0]["body"] == "生成的正文"
        assert (reviews[0]["start"], reviews[0]["end"]) == (0, 2000)
        assert logs[0]["entry_id"] == note and logs[0]["review_id"] == reviews[0]["id"]
        assert all(row["entry_id"] != before for row in logs)
        assert all(row["entry_id"] != journal for row in logs)
        print("PASS one eligible note becomes one review", flush=True)

        memory.run_once()
        assert len(calls) == 1, "a generated review is never regenerated"
        print("PASS generated source is not regenerated", flush=True)

        second = _insert(workspace, "note", "空候选", "会被忽略")
        calls.clear()

        def null_generate(profile, title, excerpt, *, send_guard=None):
            calls.append((title, excerpt))
            if send_guard is not None:
                send_guard(b"{}")
            return DeepSeekResult(
                text='{"candidate":null}', input_tokens=5, output_tokens=2,
                cached_input_tokens=0, estimated_microusd=1,
            )

        memory.generate = null_generate
        memory.run_once()
        with closing(sqlite3.connect(workspace.database_path)) as connection:
            queued = connection.execute(
                "SELECT count(*) FROM memory_reviews WHERE entry_id = ?", (second,)
            ).fetchone()[0]
            logged = connection.execute(
                "SELECT count(*) FROM auto_memory_log WHERE entry_id = ?", (second,)
            ).fetchone()[0]
        assert queued == 0 and logged == 1
        memory.run_once()
        assert len(calls) == 1, "an empty answer is not retried"
        print("PASS empty candidate is logged and not retried", flush=True)

        memory.disable("knowledge")
        assert memory.state("knowledge")["state"] == "disabled"
        print("PASS disable removes the consent", flush=True)

        calls.clear()
        _enable(memory, "journal")
        memory.generate = generate
        _insert(workspace, "journal", "新日记", "新日记正文")
        memory.run_once()
        assert len(calls) == 1 and calls[0][0] == "新日记", calls
        print("PASS journal module only takes journals", flush=True)

        memory.stop.set()


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser().parse_args(argv)
    verify()
    return 0


if __name__ == "__main__":
    sys.exit(main())
