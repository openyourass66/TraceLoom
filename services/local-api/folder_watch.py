"""One explicitly selected tree per running library. No paths in backups."""
import asyncio
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import APIRouter, HTTPException

from entries import Workspace, utc_now
from workspace_files import (
    DUPLICATE, FAILED, IMPORTED, RESTORE_NEEDED, FolderImportRequest,
    _import_one, file_signature, list_folder_files,
)

INTERVAL = 15
BATCH = 20


class FolderWatch:
    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.lock = threading.Lock()
        self.scanning = threading.Lock()
        self.root: Path | None = None
        self.state = {"enabled": False}
        self.seen = {}
        self.done = {}
        self.errors = set()

    def status(self):
        with self.lock:
            return dict(self.state)

    def stop(self):
        # Wait for the current original only. Invalidate any enumeration in flight.
        with self.lock:
            summary = {**self.state, "enabled": False, "pending": 0}
            summary.pop("path", None)
            self.root = None
            self.seen.clear()
            self.done.clear()
            self.errors.clear()
            self.state = {"enabled": False}
            return summary

    def start(self, payload: FolderImportRequest):
        path = Path(payload.path)
        try:
            if not path.is_absolute() or path.is_symlink() or path.is_junction():
                raise OSError
            root = path.resolve(strict=True)
            files = list_folder_files(self.workspace, root)
            seen = self.snapshot(root, files)
        except (OSError, ValueError, RuntimeError):
            raise HTTPException(400, "IMPORT_FOLDER_INVALID") from None
        with self.lock:
            self.root = root
            self.seen = seen
            self.done = {}
            self.errors = set()
            self.state = dict(enabled=True, path=str(root), pending=len(seen),
                              imported=0, duplicates=0, failed=0, restore_needed=0,
                              last_scan=utc_now(), last_error=None)
            return dict(self.state)

    @staticmethod
    def snapshot(root, files):
        result = {}
        for raw in files:
            path = Path(raw)
            if path.name.startswith(("~$", ".~lock.")):
                continue
            try:
                if path.is_file() and path.resolve(strict=True) == path and path.is_relative_to(root):
                    result[path] = (file_signature(path), time.monotonic())
            except FileNotFoundError:
                continue
        return result

    def scan(self, manual: bool = True):
        if not self.scanning.acquire(blocking=False):
            return self.status()
        try:
            with self.lock:
                root = self.root
            if root is not None:
                try:
                    if root.resolve(strict=True) != root:
                        raise OSError
                    current = self.snapshot(root, list_folder_files(self.workspace, root))
                    self.process(root, current, manual)
                except Exception as exc:
                    with self.lock:
                        if self.root is root:
                            self.state["last_error"] = (
                                "too_many" if isinstance(exc, HTTPException) and exc.status_code == 422
                                else "unavailable"
                            )
            return self.status()
        finally:
            self.scanning.release()

    def process(self, root, current, manual):
        with self.lock:
            if self.root is not root:
                return
            self.done = {p: sig for p, sig in self.done.items() if p in current}
            self.errors.intersection_update(current)
            if manual:
                for path in self.errors:
                    self.done.pop(path, None)
            ready = []
            for path, (sig, now) in current.items():
                old = self.seen.get(path)
                if old and old[0] == sig:
                    current[path] = old
                    if now - old[1] >= 1 and self.done.get(path) != sig:
                        ready.append(path)
                else:
                    self.done.pop(path, None)
                    self.errors.discard(path)
            self.seen = current
            self.state.update(last_error=None, last_scan=utc_now(), pending=len(current) - len(self.done))
        completed = 0
        for path in ready:
            if completed >= BATCH:
                break
            with self.lock:
                if self.root is not root:
                    return
                sig = current[path][0]
                if path.resolve(strict=True) != path or file_signature(path) != sig:
                    continue
                outcome = _import_one(self.workspace, str(path), watched_signature=sig)
                if outcome["detail"] in ("source_changed", "not_a_file"):
                    continue
                if outcome["detail"] == "read_failed":
                    self.state["last_error"] = "unavailable"
                    continue
                completed += 1
                self.done[path] = sig
                self.errors.discard(path)
                if outcome["status"] == FAILED:
                    self.errors.add(path)
                counter = {IMPORTED: "imported", DUPLICATE: "duplicates",
                           RESTORE_NEEDED: "restore_needed", FAILED: "failed"}[outcome["status"]]
                self.state[counter] += 1
                self.state["pending"] -= 1

    @asynccontextmanager
    async def lifespan(self):
        shutdown = threading.Event()

        def run():
            while not shutdown.wait(INTERVAL):
                self.scan(manual=False)

        worker = threading.Thread(target=run, name="folder-watch", daemon=True)
        worker.start()
        try:
            yield
        finally:
            shutdown.set()
            await asyncio.to_thread(self.stop)
            await asyncio.to_thread(worker.join, 1)

    def router(self):
        router = APIRouter(prefix="/imports/watch")
        router.get("")(self.status)
        router.post("/start")(self.start)
        router.post("/stop")(self.stop)

        @router.post("/scan")
        def scan_now():
            return self.scan()

        return router
