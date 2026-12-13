"""Fetch the fixed offline BGE small Chinese model used by the local API.

The sidecar bundles a quantized ONNX model and its tokenizer so semantic
search works without network access. This script runs at build time only and
uses the standard library so it does not add runtime dependencies.
"""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen

BASE_URL = (
    "https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/"
    "75c43b069aac4d136ba6bc1122f995fedcfd2781/"
)
FILES = (
    (
        "onnx/model_quantized.onnx",
        "model_quantized.onnx",
        "15B717C382BCB518BA457B93EA6850EDE7F4F1CD8937454AA06972366CD19BCC",
    ),
    (
        "tokenizer.json",
        "tokenizer.json",
        "48CEA5D44424912A6FD1EA647BF4FE50B55AB8B1E5879C3275F80E339E8FAE26",
    ),
)
DESTINATION = Path(__file__).resolve().parent / "build" / "bge"
TIMEOUT_SECONDS = 300
CHUNK_SIZE = 1024 * 1024


class FetchError(Exception):
    pass


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def fetch_file(source: str, name: str, expected_sha256: str) -> None:
    target = DESTINATION / name
    if target.is_file() and file_sha256(target).lower() == expected_sha256.lower():
        print(f"{name} is already up to date.")
        return

    url = BASE_URL + source
    print(f"Downloading {url}")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{name}.", suffix=".part", dir=DESTINATION
    )
    temporary = Path(temporary_name)
    try:
        digest = hashlib.sha256()
        request = Request(url, headers={"User-Agent": "zhiji-build"})
        with os.fdopen(descriptor, "wb") as stream, urlopen(
            request, timeout=TIMEOUT_SECONDS
        ) as response:
            for chunk in iter(lambda: response.read(CHUNK_SIZE), b""):
                stream.write(chunk)
                digest.update(chunk)
            stream.flush()
            os.fsync(stream.fileno())

        actual_sha256 = digest.hexdigest()
        if actual_sha256.lower() != expected_sha256.lower():
            raise FetchError(
                f"SHA256 mismatch for {name}: expected {expected_sha256}, "
                f"got {actual_sha256}"
            )
        os.replace(temporary, target)
        print(f"Verified and saved {name}.")
    except Exception:
        if temporary.exists():
            temporary.unlink()
        raise


def main() -> int:
    DESTINATION.mkdir(parents=True, exist_ok=True)
    try:
        for source, name, expected_sha256 in FILES:
            fetch_file(source, name, expected_sha256)
    except (FetchError, OSError) as error:
        print(f"Unable to fetch the semantic model: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
