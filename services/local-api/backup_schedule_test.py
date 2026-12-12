"""Verify real scheduled ZIPs, privacy opt-in, and per-library persistence."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from backup_schedule import BackupSchedule, ScheduleRequest
from entries import EntryCreate, create_entry_router, open_workspace
from markdown_projection_test import wait_for
from workspace_test import backend, call


def verify_daily(root: Path) -> None:
    library = open_workspace(root / "library")
    parent = root / "daily"
    parent.mkdir()
    schedule = BackupSchedule(library)
    date = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)
    create = next(route.endpoint for route in create_entry_router(library).routes
                  if route.path == "/entries" and "POST" in route.methods)
    create(EntryCreate(kind="note", title="合成私密标题", body="本机内容", privacy_level="private"))
    assert schedule.status() == {"enabled": False}
    schedule.tick(date)
    assert not list(parent.glob("*.zip"))

    schedule.enable(ScheduleRequest(parent=str(parent)))
    schedule.tick(date)
    assert schedule.status()["last_error"] == "PRIVATE_CONFIRMATION_REQUIRED"
    assert not list(parent.glob("*.zip"))

    schedule.enable(ScheduleRequest(parent=str(parent), include_private=True))
    schedule.tick(date)
    archive = Path(schedule.status()["last_path"])
    with ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        assert "zhiji.sqlite3" in bundle.namelist() and "schedule.sqlite3" not in bundle.namelist()
    old_time = archive.stat().st_mtime_ns

    reopened = BackupSchedule(open_workspace(library.data_dir))
    reopened.tick(date + timedelta(hours=1))
    assert archive.stat().st_mtime_ns == old_time
    reopened.tick(date + timedelta(days=1))
    assert len(list(parent.glob("*.zip"))) == 2
    reopened.disable()
    reopened.tick(date + timedelta(days=2))
    assert len(list(parent.glob("*.zip"))) == 2


def verify_sidecar(command, root: Path) -> None:
    data = root / "sidecar"
    parent = root / "chosen"
    parent.mkdir()
    route = "/backup-schedule"
    with backend(command, data) as port:
        call(port, "GET", route, expect=401, authorized=False)
        assert call(port, "GET", route) == {"enabled": False}
        call(port, "POST", route + "/enable", {"parent": str(data)}, expect=400)
        call(port, "POST", route + "/enable", {"parent": str(parent)})
        wait_for(lambda: bool(call(port, "GET", route).get("last_path")))
        created = Path(call(port, "GET", route)["last_path"])
        recovered = call(port, "POST", "/backups/restore", {"path": str(created), "parent": str(parent)})
        assert BackupSchedule(open_workspace(Path(recovered["path"]))).status() == {"enabled": False}
        assert call(port, "POST", route + "/disable", {}) == {"enabled": False}
        assert created.is_file()


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve(strict=True) if len(sys.argv) == 2 else Path(__file__).with_name("main.py")
    command = [sys.executable, str(target)] if target.suffix == ".py" else [str(target)]
    with TemporaryDirectory(prefix="zhiji-backup-schedule-test-") as temporary:
        root = Path(temporary)
        verify_daily(root)
        verify_sidecar(command, root)
    print("PASS daily full backups, privacy, restart, restore and disable")
