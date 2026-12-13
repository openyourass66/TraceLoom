"""Exercise crash recovery and concurrent commits for an encrypted workspace.

Runs standalone without a server, network, model or user data:

    python services/local-api/vault_recovery_test.py

The encrypted library is built from a throwaway plaintext workspace that only
contains the dedicated ``vault_recovery_test`` table.  A child process uses
``os._exit`` to simulate abrupt process loss, and every wait is bounded.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import mock

import vault as vault_module
from entries import open_workspace, read_connection, write_transaction

TABLE = "vault_recovery_test"
WAIT_TIMEOUT = 10
CHILD_TIMEOUT = 30
THREADS = 6


def _snapshot_image(workspace) -> bytes:
    """Copy the live database to memory and return its serialized image."""
    source = workspace.connect()
    try:
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as target:
            source.backup(target)
            return target.serialize()
    finally:
        source.close()


def _insert(connection: sqlite3.Connection, row_id: int, label: str) -> None:
    connection.execute(
        f"INSERT INTO {TABLE} (id, label) VALUES (?, ?)",
        (row_id, label),
    )


def _row_ids(workspace) -> set[int]:
    with read_connection(workspace) as connection:
        return {
            int(row[0])
            for row in connection.execute(f"SELECT id FROM {TABLE}")
        }


def _prepare_vault(root: Path) -> Path:
    """Create a plain workspace, snapshot it, then publish an encrypted copy."""
    plain_dir = root / "plain"
    plain_dir.mkdir()
    plain = open_workspace(plain_dir)
    with write_transaction(plain) as connection:
        connection.execute(
            f"CREATE TABLE {TABLE} (id INTEGER PRIMARY KEY, label TEXT NOT NULL)"
        )
    image = _snapshot_image(plain)

    vault_dir = root / "encrypted"
    vault_module.Vault.create(vault_dir, image)
    payload = (vault_dir / vault_module.DATABASE_FILENAME).read_bytes()
    assert payload.startswith(vault_module.DATABASE_MAGIC), "vault is not encrypted"
    assert b"SQLite format 3" not in payload, "vault leaks the plaintext header"
    return vault_dir


def _run_child(vault_dir: Path, mode: str, row_id: int) -> subprocess.CompletedProcess[str]:
    script = Path(__file__).resolve()
    return subprocess.run(
        [
            sys.executable,
            str(script),
            "--child",
            mode,
            str(vault_dir),
            str(row_id),
        ],
        capture_output=True,
        text=True,
        timeout=CHILD_TIMEOUT,
    )


def _child(mode: str, vault_dir: Path, row_id: int) -> None:
    """Child process body: commit, or exit while a transaction is open."""
    workspace = open_workspace(vault_dir)
    if mode == "commit":
        with write_transaction(workspace) as connection:
            _insert(connection, row_id, "committed child")
        print("CHILD_COMMIT_REACHED", flush=True)
        os._exit(0)
    if mode == "uncommitted":
        with write_transaction(workspace) as connection:
            _insert(connection, row_id, "uncommitted child")
            print("CHILD_UNCOMMITTED_REACHED", flush=True)
            os._exit(1)
    raise SystemExit(f"unknown child mode: {mode}")


def verify(root: Path) -> None:
    vault_dir = _prepare_vault(root)
    workspace = open_workspace(vault_dir)
    assert workspace.vault is not None, "open_workspace did not unlock the vault"
    assert _row_ids(workspace) == set(), "test table was not empty"

    # A committed transaction survives an abrupt exit after the commit.
    result = _run_child(vault_dir, "commit", 10)
    assert result.returncode == 0, (result.returncode, result.stdout, result.stderr)
    assert "CHILD_COMMIT_REACHED" in result.stdout, result.stdout
    reopened = open_workspace(vault_dir)
    assert _row_ids(reopened) == {10}, _row_ids(reopened)
    print("PASS committed child transaction survived os._exit", flush=True)

    # An open transaction disappears with the process, leaving only the
    # previously committed row.
    result = _run_child(vault_dir, "uncommitted", 20)
    assert result.returncode == 1, (result.returncode, result.stdout, result.stderr)
    assert "CHILD_UNCOMMITTED_REACHED" in result.stdout, result.stdout
    reopened = open_workspace(vault_dir)
    assert _row_ids(reopened) == {10}, _row_ids(reopened)
    print("PASS uncommitted child transaction stayed invisible", flush=True)

    # A failed atomic publish must not change the original in-memory view or
    # the encrypted file that a later reopen reads.
    workspace = open_workspace(vault_dir)
    database_path = vault_dir / vault_module.DATABASE_FILENAME
    before_payload = database_path.read_bytes()
    with mock.patch.object(
        vault_module.os, "replace", side_effect=OSError("SIMULATED_REPLACE_FAILURE")
    ):
        try:
            with write_transaction(workspace) as connection:
                _insert(connection, 30, "failed publish")
        except OSError as error:
            assert "SIMULATED_REPLACE_FAILURE" in str(error), error
        else:
            raise AssertionError("os.replace failure was not propagated")
    assert _row_ids(workspace) == {10}, "failed commit became visible"
    assert database_path.read_bytes() == before_payload, "failed publish changed the file"
    reopened = open_workspace(vault_dir)
    assert _row_ids(reopened) == {10}, _row_ids(reopened)
    print("PASS failed os.replace left the previous image intact", flush=True)

    # Serialized writers must not lose one another's transactions.
    workspace = open_workspace(vault_dir)

    def write_worker(index: int) -> None:
        with write_transaction(workspace) as connection:
            _insert(connection, 100 + index, f"thread {index}")

    expected = {10} | {100 + index for index in range(THREADS)}
    with ThreadPoolExecutor(max_workers=THREADS) as workers:
        futures = [workers.submit(write_worker, index) for index in range(THREADS)]
        for future in futures:
            future.result(timeout=WAIT_TIMEOUT)
    assert _row_ids(workspace) == expected, _row_ids(workspace)
    reopened = open_workspace(vault_dir)
    assert _row_ids(reopened) == expected, _row_ids(reopened)
    print("PASS concurrent commits were serialized without loss", flush=True)

    # Readers must not see a row while its writer transaction is still open.
    started = Event()
    release = Event()

    def slow_writer() -> None:
        with write_transaction(workspace) as connection:
            _insert(connection, 200, "open transaction")
            started.set()
            if not release.wait(WAIT_TIMEOUT):
                raise AssertionError("slow writer was not released")

    with ThreadPoolExecutor(max_workers=1) as workers:
        future = workers.submit(slow_writer)
        try:
            assert started.wait(WAIT_TIMEOUT), "slow writer did not start"
            assert 200 not in _row_ids(workspace), "uncommitted row became visible"
        finally:
            release.set()
        future.result(timeout=WAIT_TIMEOUT)
    assert 200 in _row_ids(workspace), "committed row is missing"
    reopened = open_workspace(vault_dir)
    assert 200 in _row_ids(reopened), "reopened vault lost the committed row"
    print("PASS readers cannot observe an uncommitted transaction", flush=True)


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--child":
        if len(sys.argv) != 5:
            raise SystemExit("usage: vault_recovery_test.py --child MODE DIR ID")
        _child(sys.argv[2], Path(sys.argv[3]), int(sys.argv[4]))
        return 0
    with TemporaryDirectory(prefix="zhiji-vault-recovery-") as scratch:
        verify(Path(scratch))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
