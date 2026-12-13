"""Versioned, password-protected envelope around the complete backup ZIP."""

import os
import tempfile
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.ciphers.algorithms import AES
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"ZHIJI-BACKUP\x01"
SALT_SIZE = 16
NONCE_SIZE = 12
TAG_SIZE = 16
HEADER_SIZE = len(MAGIC) + SALT_SIZE + NONCE_SIZE
BLOCK_SIZE = 1024 * 1024
MAX_BYTES = (1 << 36) - 32  # Single-message AES-GCM limit.


def _key(password: str, salt: bytes) -> bytes:
    return Scrypt(salt=salt, length=32, n=2**16, r=8, p=1).derive(password.encode("utf-8"))


def decrypt_archive(path: Path, password: str, output: BinaryIO | None) -> None:
    """Authenticate the entire envelope before the caller can parse its contents."""
    with path.open("rb") as source:
        size = os.fstat(source.fileno()).st_size - HEADER_SIZE - TAG_SIZE
        header = source.read(HEADER_SIZE)
        if not 0 < size <= MAX_BYTES or not header.startswith(MAGIC) or len(header) != HEADER_SIZE:
            raise InvalidTag
        salt = header[len(MAGIC):-NONCE_SIZE]
        nonce = header[-NONCE_SIZE:]
        decryptor = Cipher(AES(_key(password, salt)), modes.GCM(nonce)).decryptor()
        decryptor.authenticate_additional_data(header)
        while size:
            block = source.read(min(BLOCK_SIZE, size))
            if not block:
                raise InvalidTag
            size -= len(block)
            plaintext = decryptor.update(block)
            if output is not None:
                output.write(plaintext)
        tag = source.read(TAG_SIZE + 1)
        if len(tag) != TAG_SIZE:
            raise InvalidTag
        decryptor.finalize_with_tag(tag)
        if output is not None:
            output.seek(0)


def publish_encrypted(archive: Path, destination: Path, password: str) -> None:
    if not 0 < archive.stat().st_size <= MAX_BYTES:
        raise ValueError("BACKUP_SIZE_INVALID")
    salt = os.urandom(SALT_SIZE)
    nonce = os.urandom(NONCE_SIZE)
    header = MAGIC + salt + nonce
    encryptor = Cipher(AES(_key(password, salt)), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(header)
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".zhiji-encrypted-") as folder:
        pending = Path(folder) / "backup.zjb"
        with archive.open("rb") as source, pending.open("xb") as output:
            output.write(header)
            while block := source.read(BLOCK_SIZE):
                output.write(encryptor.update(block))
            output.write(encryptor.finalize())
            output.write(encryptor.tag)
            output.flush()
            os.fsync(output.fileno())
        decrypt_archive(pending, password, None)
        os.replace(pending, destination)
