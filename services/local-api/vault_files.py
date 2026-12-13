"""Streaming AES-GCM envelope for original bytes inside an encrypted vault.

Layout: ``MAGIC || nonce(12) || ciphertext || tag(16)``.  The header (magic and
nonce) is authenticated as additional data, and the tag is the final 16 bytes.
The plaintext SHA-256 is never stored here: callers keep it in the database and
verify it before publishing decrypted bytes.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, modes
from cryptography.hazmat.primitives.ciphers.algorithms import AES

MAGIC = b"ZHIJI-ORIGINAL\x01"
NONCE_SIZE = 12
TAG_SIZE = 16
HEADER_SIZE = len(MAGIC) + NONCE_SIZE
BLOCK_SIZE = 1024 * 1024
INVALID = "INVALID_ORIGINAL"

__all__ = [
    "decrypt_original",
    "decrypt_original_to",
    "encrypt_original",
    "encrypt_original_stream",
    "iter_original",
]


def _cipher(key: bytes, nonce: bytes) -> Cipher:
    if not isinstance(key, bytes) or len(key) != 32:
        raise OSError("invalid vault key")
    try:
        return Cipher(AES(key), modes.GCM(nonce))
    except ValueError:
        raise OSError("invalid vault key") from None


def encrypt_original_stream(
    key: bytes, source: BinaryIO, target: Path, sha256: str, size: int
) -> None:
    """Stream plaintext bytes from an open binary stream into a ciphertext file.

    This is the same envelope as ``encrypt_original``.  It lets callers that
    already hold original bytes in memory (for example a fetched web page)
    avoid writing a plaintext staging file before encryption.
    """

    if size < 0 or len(sha256) != 64:
        raise OSError(INVALID)
    nonce = os.urandom(NONCE_SIZE)
    header = MAGIC + nonce
    encryptor = _cipher(key, nonce).encryptor()
    encryptor.authenticate_additional_data(header)
    digest = hashlib.sha256()
    copied = 0
    with target.open("xb") as output_file:
        output_file.write(header)
        for block in iter(lambda: source.read(BLOCK_SIZE), b""):
            copied += len(block)
            if copied > size:
                raise OSError(INVALID)
            digest.update(block)
            output_file.write(encryptor.update(block))
        if copied != size or digest.hexdigest() != sha256:
            raise OSError(INVALID)
        output_file.write(encryptor.finalize())
        output_file.write(encryptor.tag)
        output_file.flush()
        os.fsync(output_file.fileno())


def encrypt_original(
    key: bytes, source: Path, target: Path, sha256: str, size: int
) -> None:
    """Stream a plain source into an exclusively created ciphertext target.

    The source hash and byte count are re-checked while encrypting, so a source
    that changes between the caller's hash pass and this call is rejected.
    Callers own cleanup of a partially written target.
    """

    with source.open("rb") as input_file:
        encrypt_original_stream(key, input_file, target, sha256, size)


def iter_original(key: bytes, source: Path) -> Iterator[bytes]:
    """Yield authenticated plaintext chunks from a ciphertext original.

    The GCM tag is verified after the last chunk is yielded; a caller that
    consumes the whole iterator gets an OSError on truncation or tampering.
    """

    with source.open("rb") as handle:
        total = os.fstat(handle.fileno()).st_size
        header = handle.read(HEADER_SIZE)
        if (
            len(header) != HEADER_SIZE
            or not header.startswith(MAGIC)
            or total < HEADER_SIZE + TAG_SIZE
        ):
            raise OSError(INVALID)
        nonce = header[len(MAGIC):]
        decryptor = _cipher(key, nonce).decryptor()
        decryptor.authenticate_additional_data(header)
        remaining = total - HEADER_SIZE - TAG_SIZE
        try:
            while remaining:
                block = handle.read(min(BLOCK_SIZE, remaining))
                if not block:
                    raise OSError(INVALID)
                remaining -= len(block)
                plaintext = decryptor.update(block)
                if plaintext:
                    yield plaintext
            tag = handle.read(TAG_SIZE + 1)
            if len(tag) != TAG_SIZE:
                raise OSError(INVALID)
            decryptor.finalize_with_tag(tag)
        except InvalidTag:
            raise OSError(INVALID) from None


def decrypt_original(
    key: bytes, source: Path, sha256: str, size: int
) -> bytes:
    """Decrypt a small original into memory, verifying tag, size and hash."""

    if size < 0:
        raise OSError(INVALID)
    digest = hashlib.sha256()
    plaintext = bytearray()
    copied = 0
    for block in iter_original(key, source):
        copied += len(block)
        if copied > size:
            raise OSError(INVALID)
        digest.update(block)
        plaintext.extend(block)
    if copied != size or digest.hexdigest() != sha256:
        raise OSError(INVALID)
    return bytes(plaintext)


def decrypt_original_to(
    key: bytes, source: Path, output: BinaryIO, sha256: str, size: int
) -> None:
    """Stream a verified plaintext original into an already open output."""

    if size < 0:
        raise OSError(INVALID)
    digest = hashlib.sha256()
    copied = 0
    for block in iter_original(key, source):
        copied += len(block)
        if copied > size:
            raise OSError(INVALID)
        digest.update(block)
        output.write(block)
    if copied != size or digest.hexdigest() != sha256:
        raise OSError(INVALID)
