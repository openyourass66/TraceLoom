"""Exercise formal memory merging through the local HTTP interface."""

from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory

from workspace_test import backend, call


def verify(command, root):
    data = root / "merge test library"
    database = data / "zhiji.sqlite3"

    def merge(
        port,
        memory_id,
        expected_version,
        other_id,
        other_version,
        *,
        trash_other=False,
        expect=200,
    ):
        payload = {
            "expected_version": expected_version,
            "other_id": other_id,
            "other_version": other_version,
        }
        if trash_other:
            payload["trash_other"] = True
        return call(
            port, "POST", f"/memories/{memory_id}/merge", payload, expect=expect
        )

    def memory(port, title, body, source, **extra):
        return call(
            port,
            "POST",
            "/memories",
            {
                "kind": "memory",
                "title": title,
                "body": body,
                "nature": "fact",
                "sources": [source],
                **extra,
            },
            expect=201,
        )

    def find(port, term):
        return [
            row["id"]
            for row in call(
                port, "POST", "/search", {"q": term, "kind": "memory"}
            )["results"]
        ]

    with backend(command, data) as port:
        note_a = call(
            port,
            "POST",
            "/entries",
            {"kind": "note", "title": "source A", "body": "source A body"},
            expect=201,
        )
        note_b = call(
            port,
            "POST",
            "/entries",
            {"kind": "note", "title": "source B", "body": "source B body"},
            expect=201,
        )
        note_private = call(
            port,
            "POST",
            "/entries",
            {
                "kind": "note",
                "title": "private source",
                "body": "private source body",
                "privacy_level": "private",
            },
            expect=201,
        )
        source_a = {"entry_id": note_a["id"], "version": 1}
        source_b = {"entry_id": note_b["id"], "version": 1}
        source_private = {"entry_id": note_private["id"], "version": 1}

        target = memory(
            port,
            "primary title",
            "primary body",
            source_a,
            memory_type="idea",
            nature="opinion",
            event_date="2026-12-01",
            category="life",
            tags=["merge", "first"],
        )
        other = memory(
            port,
            "secondary title",
            "secondary body",
            source_b,
            memory_type="state",
        )
        merged = merge(
            port, target["id"], target["version"], other["id"], other["version"]
        )
        assert merged["body"] == "primary body\n\nsecondary body"
        assert merged["version"] == target["version"] + 1
        assert merged["title"] == "primary title"
        assert merged["memory"]["memory_type"] == "idea"
        assert merged["memory"]["nature"] == "opinion"
        assert merged["event_date"] == "2026-12-01"
        assert merged["category"] == "life"
        assert merged["tags"] == ["merge", "first"]
        assert [source["entry_id"] for source in merged["memory"]["sources"]] == [
            note_a["id"],
            note_b["id"],
        ]
        assert merged["private"] is False and merged["privacy_level"] == "normal"
        assert call(port, "GET", f"/entries/{other['id']}")["deleted_at"] is None
        assert find(port, "primary body") == [target["id"]]
        assert set(find(port, "secondary body")) == {target["id"], other["id"]}
        snapshot = call(
            port,
            "POST",
            f"/memories/{target['id']}/revision",
            {"version": merged["version"]},
        )["snapshot"]
        assert snapshot["body"] == merged["body"]
        assert snapshot["merged_from"] == {
            "entry_id": other["id"],
            "version": other["version"],
        }
        history = call(port, "GET", f"/memories/{target['id']}/history")
        assert [row["version"] for row in history] == [
            merged["version"],
            target["version"],
        ]
        print("PASS merge appends bodies, keeps target fields and records history", flush=True)

        assert (
            merge(
                port,
                target["id"],
                merged["version"],
                target["id"],
                merged["version"],
                expect=422,
            )["detail"]
            == "MEMORY_MERGE_SELF"
        )
        assert (
            merge(
                port,
                target["id"],
                target["version"],
                other["id"],
                other["version"],
                expect=409,
            )["detail"]
            == "VERSION_CONFLICT"
        )
        assert (
            merge(
                port,
                target["id"],
                merged["version"],
                other["id"],
                other["version"] + 1,
                expect=409,
            )["detail"]
            == "VERSION_CONFLICT"
        )

        locked_target = call(
            port,
            "POST",
            f"/memories/{target['id']}/lock",
            {"locked": True, "expected_version": merged["version"]},
        )
        assert (
            merge(
                port,
                target["id"],
                locked_target["version"],
                other["id"],
                other["version"],
                expect=409,
            )["detail"]
            == "MEMORY_LOCKED"
        )
        unlocked_target = call(
            port,
            "POST",
            f"/memories/{target['id']}/lock",
            {"locked": False, "expected_version": locked_target["version"]},
        )
        assert unlocked_target["memory"]["locked"] is False
        locked_other = call(
            port,
            "POST",
            f"/memories/{other['id']}/lock",
            {"locked": True, "expected_version": other["version"]},
        )
        assert (
            merge(
                port,
                target["id"],
                unlocked_target["version"],
                other["id"],
                locked_other["version"],
                expect=409,
            )["detail"]
            == "MEMORY_LOCKED"
        )
        call(
            port,
            "POST",
            f"/memories/{other['id']}/lock",
            {"locked": False, "expected_version": locked_other["version"]},
        )
        print("PASS self, both versions and both locks are rechecked", flush=True)

        first = memory(
            port,
            "dedupe one",
            "same body",
            {"entry_id": note_a["id"], "version": 1, "start": 0, "end": 4},
        )
        second = memory(
            port,
            "dedupe two",
            "same body",
            {"entry_id": note_a["id"], "version": 1, "start": 0, "end": 4},
        )
        deduped = merge(
            port, first["id"], first["version"], second["id"], second["version"]
        )
        assert deduped["body"] == "same body"
        assert len(deduped["memory"]["sources"]) == 1
        retained = deduped["memory"]["sources"][0]
        assert retained["start"] == 0 and retained["end"] == 4
        assert retained["excerpt"] == "sour"
        print("PASS identical bodies and repeated source selections are kept once", flush=True)

        private_memory = memory(
            port,
            "private conclusion",
            "private body",
            source_private,
            memory_type="knowledge",
        )
        assert private_memory["privacy_level"] == "private"
        entity = call(
            port,
            "POST",
            "/relationships/entity-create",
            {
                "kind": "person",
                "name": "Merge Person",
                "description": "",
                "private": False,
            },
        )
        relation = call(
            port,
            "POST",
            "/relationships/create",
            {
                "from": {"kind": "entry", "id": target["id"]},
                "to": {"kind": "entity", "id": entity["id"]},
                "type": "related",
                "description": "",
            },
        )
        assert relation["privacy_level"] == "normal"
        privacy_merged = merge(
            port,
            target["id"],
            unlocked_target["version"],
            private_memory["id"],
            private_memory["version"],
        )
        assert privacy_merged["private"] is True
        assert privacy_merged["privacy_level"] == "private"
        assert [source["entry_id"] for source in privacy_merged["memory"]["sources"]] == [
            note_a["id"],
            note_b["id"],
            note_private["id"],
        ]
        listed = call(
            port,
            "POST",
            "/relationships/list",
            {"endpoint": {"kind": "entry", "id": target["id"]}},
        )
        assert next(row for row in listed if row["id"] == relation["id"])[
            "privacy_level"
        ] == "private"
        print("PASS strictest endpoint and source privacy tightens merged relations", flush=True)

        stale_note = call(
            port,
            "POST",
            "/entries",
            {"kind": "note", "title": "stale source", "body": "stale body"},
            expect=201,
        )
        stale_memory = memory(
            port,
            "stale memory",
            "stale memory body",
            {"entry_id": stale_note["id"], "version": 1},
        )
        stale_note = call(
            port,
            "PUT",
            f"/entries/{stale_note['id']}",
            {
                "kind": "note",
                "title": "stale source",
                "body": "stale body v2",
                "expected_version": 1,
            },
        )
        before = call(port, "GET", f"/entries/{target['id']}")
        assert (
            merge(
                port,
                target["id"],
                before["version"],
                stale_memory["id"],
                stale_memory["version"],
                expect=409,
            )["detail"]
            == "SOURCE_CHANGED"
        )
        assert call(port, "GET", f"/entries/{target['id']}") == before
        call(
            port,
            "POST",
            f"/entries/{stale_note['id']}/trash",
            {"expected_version": stale_note["version"]},
        )
        assert (
            merge(
                port,
                target["id"],
                before["version"],
                stale_memory["id"],
                stale_memory["version"],
                expect=422,
            )["detail"]
            == "SOURCE_UNAVAILABLE"
        )
        assert call(port, "GET", f"/entries/{target['id']}") == before
        print("PASS changed and unavailable cited originals block the merge", flush=True)

        rollback_target = memory(
            port, "rollback target", "rollback target body", source_a
        )
        rollback_other = memory(
            port, "rollback other", "rollback other body", source_b
        )
        entity2 = call(
            port,
            "POST",
            "/relationships/entity-create",
            {
                "kind": "person",
                "name": "Rollback Person",
                "description": "",
                "private": False,
            },
        )
        relation2 = call(
            port,
            "POST",
            "/relationships/create",
            {
                "from": {"kind": "entry", "id": rollback_other["id"]},
                "to": {"kind": "entity", "id": entity2["id"]},
                "type": "related",
                "description": "",
            },
        )
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute(
                "CREATE TRIGGER fail_merge_revision "
                "BEFORE INSERT ON memory_revisions "
                f"WHEN NEW.memory_id = '{rollback_target['id']}' "
                "BEGIN SELECT RAISE(ABORT, 'forced merge failure'); END"
            )
        failed = merge(
            port,
            rollback_target["id"],
            rollback_target["version"],
            rollback_other["id"],
            rollback_other["version"],
            trash_other=True,
            expect=500,
        )
        assert failed["detail"] == "MEMORY_WRITE_FAILED"
        assert call(port, "GET", f"/entries/{rollback_target['id']}") == rollback_target
        assert call(port, "GET", f"/entries/{rollback_other['id']}") == rollback_other
        assert len(call(port, "GET", f"/memories/{rollback_target['id']}/history")) == 1
        assert find(port, "rollback other body") == [rollback_other["id"]]
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("DROP TRIGGER fail_merge_revision")
        rolled = merge(
            port,
            rollback_target["id"],
            rollback_target["version"],
            rollback_other["id"],
            rollback_other["version"],
            trash_other=True,
        )
        assert rolled["body"] == "rollback target body\n\nrollback other body"
        trashed = next(
            row
            for row in call(port, "GET", "/entries?deleted=true")
            if row["id"] == rollback_other["id"]
        )
        assert trashed["deleted_at"]
        with closing(sqlite3.connect(database)) as connection:
            assert connection.execute(
                "SELECT COUNT(*) FROM relations WHERE "
                "(from_id = ? OR to_id = ?) AND removed_at IS NULL",
                (rollback_other["id"], rollback_other["id"]),
            ).fetchone()[0] == 1
        assert rollback_other["id"] not in [
            row["id"] for row in call(port, "GET", "/entries")
        ]
        assert find(port, "rollback other body") == [rollback_target["id"]]
        restored = call(
            port,
            "POST",
            f"/entries/{rollback_other['id']}/restore",
            {"expected_version": trashed["version"]},
        )
        assert restored["deleted_at"] is None
        assert len(call(port, "GET", f"/memories/{rollback_other['id']}/history")) == 1
        restored_relations = call(
            port,
            "POST",
            "/relationships/list",
            {"endpoint": {"kind": "entry", "id": rollback_other["id"]}},
        )
        assert any(row["id"] == relation2["id"] for row in restored_relations)
        print("PASS failed revision rolls back everything, trash is recoverable and keeps relations", flush=True)

        stay_target = memory(port, "stay target", "stay target body", source_a)
        stay_other = memory(port, "stay trashed", "stay trashed body", source_b)
        stay_merged = merge(
            port,
            stay_target["id"],
            stay_target["version"],
            stay_other["id"],
            stay_other["version"],
            trash_other=True,
        )
        assert stay_merged["body"] == "stay target body\n\nstay trashed body"
        assert next(
            row
            for row in call(port, "GET", "/entries?deleted=true")
            if row["id"] == stay_other["id"]
        )["deleted_at"]
        print("PASS optional trash keeps the other memory recoverable", flush=True)

    with backend(command, data) as port:
        persisted = call(port, "GET", f"/entries/{target['id']}")
        assert persisted["body"] == privacy_merged["body"]
        assert persisted["privacy_level"] == "private"
        assert len(persisted["memory"]["sources"]) == 3
        history = call(port, "GET", f"/memories/{target['id']}/history")
        assert history[0]["version"] == privacy_merged["version"]
        snapshot = call(
            port,
            "POST",
            f"/memories/{target['id']}/revision",
            {"version": privacy_merged["version"]},
        )["snapshot"]
        assert snapshot["merged_from"] == {
            "entry_id": private_memory["id"],
            "version": private_memory["version"],
        }
        assert call(port, "GET", f"/entries/{rollback_other['id']}")["deleted_at"] is None
        assert any(
            row["id"] == relation2["id"]
            for row in call(
                port,
                "POST",
                "/relationships/list",
                {"endpoint": {"kind": "entry", "id": rollback_other["id"]}},
            )
        )
        deleted = call(port, "GET", "/entries?deleted=true")
        assert any(row["id"] == stay_other["id"] for row in deleted)
        assert call(port, "GET", f"/memories/{stay_other['id']}/history")
        assert find(port, "stay trashed body") == [stay_target["id"]]
    print("PASS merges, history, privacy, restored and trashed memories survive restart", flush=True)


if __name__ == "__main__":
    executable = (
        Path(sys.argv[1]).resolve()
        if len(sys.argv) > 1
        else Path(__file__).with_name("main.py")
    )
    command = (
        [sys.executable, str(executable)]
        if executable.suffix == ".py"
        else [str(executable)]
    )
    with TemporaryDirectory(prefix="zhiji-memory-merge-") as scratch:
        verify(command, Path(scratch))
