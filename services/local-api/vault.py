"""Windows-user protected vault for the workspace SQLite image.

The random database key is wrapped with DPAPI for the current Windows user.
The committed SQLite image is kept in memory and stored on disk only as an
authenticated AES-GCM ciphertext.  A missing or damaged marker never falls
back to reading the database as plaintext.
"""

from __future__ import annotations

import ctypes
import os
import tempfile
from contextlib import suppress
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VAULT_FILENAME = "zhiji.vault"
DATABASE_FILENAME = "zhiji.sqlite3"

MARKER_MAGIC = b"ZHIJI-VAULT\x01"
DATABASE_MAGIC = b"ZHIJI-VAULT-DB\x01"
DATABASE_AAD = b"zhiji:vault:aesgcm:v1"
DPAPI_ENTROPY = b"zhiji:vault:dpapi:v1"

KEY_SIZE = 32
NONCE_SIZE = 12
TAG_SIZE = 16
SQLITE_MAGIC = b"SQLite format 3\x00"
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
    ]


def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array[ctypes.c_ubyte]]:
    buffer = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    """Wrap or unwrap a random key using the interactive Windows account."""
    if os.name != "nt":
        raise OSError("DPAPI_UNAVAILABLE")
    try:
        crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
        kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
        transform = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
        transform.argtypes = [
            ctypes.POINTER(_DataBlob),
            wintypes.LPCWSTR if protect else ctypes.POINTER(wintypes.LPWSTR),
            ctypes.POINTER(_DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(_DataBlob),
        ]
        transform.restype = wintypes.BOOL
        local_free = kernel32.LocalFree
        local_free.argtypes = [ctypes.c_void_p]
        local_free.restype = ctypes.c_void_p
    except (AttributeError, OSError):
        raise OSError("DPAPI_UNAVAILABLE") from None

    # The input buffers must stay alive until the DPAPI call returns.
    source, _source_buffer = _blob(data)
    domain, _domain_buffer = _blob(DPAPI_ENTROPY)
    output = _DataBlob()
    if not transform(
        ctypes.byref(source),
        None,
        ctypes.byref(domain),
        None,
        None,
        CRYPTPROTECT_UI_FORBIDDEN,
        ctypes.byref(output),
    ):
        code = ctypes.get_last_error()
        raise OSError(code, "DPAPI_FAILED")
    try:
        if not output.pbData or output.cbData == 0:
            raise OSError("DPAPI_FAILED")
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        if output.pbData:
            ctypes.memset(output.pbData, 0, output.cbData)
            local_free(output.pbData)


def _rollback_image(image: bytes) -> bytes:
    """Convert a serialized WAL header into a rollback image for deserialize()."""
    if (
        len(image) >= 20
        and image[:16] == SQLITE_MAGIC
        and (image[18] == 2 or image[19] == 2)
    ):
        value = bytearray(image)
        value[18:20] = b"\x01\x01"
        return bytes(value)
    return image


def _atomic_write(path: Path, payload: bytes) -> None:
    """Write a unique temporary sibling, fsync it, then replace the target."""
    descriptor, temporary_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}-", suffix=".tmp"
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        with suppress(OSError):
            temporary.unlink()
        raise


def _exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _looks_like_ciphertext(path: Path) -> bool:
    try:
        with path.open("rb") as source:
            return source.read(len(DATABASE_MAGIC)) == DATABASE_MAGIC
    except FileNotFoundError:
        return False


def _encrypt_image(image: bytes, key: bytes) -> bytes:
    nonce = os.urandom(NONCE_SIZE)
    return DATABASE_MAGIC + nonce + AESGCM(key).encrypt(nonce, image, DATABASE_AAD)


def _decrypt_image(payload: bytes, key: bytes) -> bytes:
    if not payload.startswith(DATABASE_MAGIC):
        raise OSError("E_VAULT_UNREADABLE")
    body = payload[len(DATABASE_MAGIC):]
    if len(body) < NONCE_SIZE + TAG_SIZE:
        raise OSError("E_VAULT_UNREADABLE")
    nonce = body[:NONCE_SIZE]
    try:
        image = AESGCM(key).decrypt(nonce, body[NONCE_SIZE:], DATABASE_AAD)
    except (InvalidTag, ValueError):
        raise OSError("E_VAULT_UNREADABLE") from None
    return _rollback_image(image)


def _protect_marker(key: bytes) -> bytes:
    return MARKER_MAGIC + _dpapi(key, protect=True)


def _unprotect_marker(payload: bytes) -> bytes:
    if not payload.startswith(MARKER_MAGIC):
        raise OSError("E_VAULT_UNREADABLE")
    try:
        key = _dpapi(payload[len(MARKER_MAGIC):], protect=False)
    except OSError as error:
        raise OSError("E_VAULT_UNREADABLE") from error
    if len(key) != KEY_SIZE:
        raise OSError("E_VAULT_UNREADABLE")
    return key


@dataclass
class Vault:
    """An unlocked encrypted workspace and its last committed SQLite image."""

    data_dir: Path
    database_path: Path
    marker_path: Path
    key: bytes = field(repr=False)
    image: bytes = field(repr=False)

    @classmethod
    def create(cls, data_dir: Path, image: bytes) -> "Vault":
        """Create the marker and encrypted database for a serialized image."""
        if not isinstance(image, (bytes, bytearray, memoryview)):
            raise OSError("E_VAULT_IMAGE_INVALID")
        data_dir = Path(data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        database_path = data_dir / DATABASE_FILENAME
        marker_path = data_dir / VAULT_FILENAME
        if _exists(database_path) or _exists(marker_path):
            raise FileExistsError("E_VAULT_EXISTS")
        key = os.urandom(KEY_SIZE)
        committed = _rollback_image(bytes(image))
        ciphertext = _encrypt_image(committed, key)
        marker = _protect_marker(key)
        _atomic_write(database_path, ciphertext)
        _atomic_write(marker_path, marker)
        return cls(data_dir, database_path, marker_path, key, committed)

    @classmethod
    def load(cls, data_dir: Path) -> "Vault | None":
        """Unlock an existing vault, or return None for a normal workspace."""
        data_dir = Path(data_dir)
        database_path = data_dir / DATABASE_FILENAME
        marker_path = data_dir / VAULT_FILENAME
        has_marker = _exists(marker_path)
        has_database = _exists(database_path)
        if not has_marker:
            if has_database and _looks_like_ciphertext(database_path):
                # Ciphertext without its wrapper is damaged, never plaintext.
                raise OSError("E_VAULT_UNREADABLE")
            return None
        if not has_database:
            raise OSError("E_VAULT_UNREADABLE")
        key = _unprotect_marker(marker_path.read_bytes())
        image = _decrypt_image(database_path.read_bytes(), key)
        return cls(data_dir, database_path, marker_path, key, image)

    def persist(self, image: bytes) -> None:
        """Atomically publish a new committed image and then update the cache."""
        committed = _rollback_image(bytes(image))
        ciphertext = _encrypt_image(committed, self.key)
        _atomic_write(self.database_path, ciphertext)
        self.image = committed


__all__ = [
    "DATABASE_FILENAME",
    "VAULT_FILENAME",
    "Vault",
]
