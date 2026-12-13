"""Local Chinese semantic search for 知迹.

The module deliberately has no import-time dependency on the model runtime.
The inference session is created only when a request first needs an embedding,
so literal search keeps working when the local model or its runtime is absent.

Only two files are read from the local model directory: ``tokenizer.json`` and
``model_quantized.onnx``.  No network download or remote model lookup happens
here, and failures are reported through a path-free :class:`SemanticUnavailable`
label.
"""

from __future__ import annotations

import sys
import threading
from pathlib import Path
from typing import Any, Callable, Sequence

QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："
MAX_TOKENS = 256
EMBED_BATCH_SIZE = 8
MAX_NEW_VECTORS = 64
TOP_RESULTS = 50
DOCUMENT_BODY_CHARS = 4096
SIMILARITY_LIMIT = 50


class SemanticUnavailable(Exception):
    """The local model, runtime, or an embedding operation is unavailable."""


def model_directory() -> Path:
    """Return the local model directory for a source checkout or frozen sidecar."""

    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "bge"
    return Path(__file__).resolve().parent / "build" / "bge"


class SemanticIndex:
    """Serialize access to one workspace's in-memory entry vectors.

    The cache deliberately lives only in process memory.  It is keyed by entry
    id and guarded by the entry version, so a content update invalidates the
    old vector without persisting a second derived index to disk.
    """

    def __init__(self, model_dir: Path | None = None) -> None:
        self._model_dir = model_dir
        self._lock = threading.Lock()
        self._vectors: dict[str, tuple[int, Any]] = {}
        self._tokenizer: Any = None
        self._session: Any = None
        self._numpy: Any = None
        self._input_names: set[str] = set()

    def rank(
        self,
        query: str,
        active_versions: dict[str, int],
        candidate_versions: dict[str, int],
        fetch_documents: Callable[[Sequence[str]], Sequence[tuple[str, int, str, str]]],
        *,
        limit: int = TOP_RESULTS,
    ) -> tuple[list[tuple[str, float]] | None, int, int]:
        """Index a bounded batch and rank candidates.

        Returns ``(ranked, done, total)``.  ``ranked`` is ``None`` while more
        vectors are still pending; the caller repeats the same request until
        every filtered candidate is ready.  The ranked list is capped at
        ``limit`` and ties are broken by entry id for stable pagination.
        """

        with self._lock:
            self._prune(active_versions)
            total = len(candidate_versions)
            done = self._ready_count(candidate_versions)
            if done < total:
                missing = [
                    entry_id
                    for entry_id, version in candidate_versions.items()
                    if self._cached_version(entry_id) != version
                ]
                batch = missing[:MAX_NEW_VECTORS]
                if batch:
                    documents = fetch_documents(batch)
                    self._load_and_store(candidate_versions, documents)
                done = self._ready_count(candidate_versions)
            if done < total:
                return None, done, total
            if total == 0:
                return [], 0, 0

            query_vector = self._embed([QUERY_PREFIX + query])[0]
            scores = [
                (entry_id, float(self._numpy.dot(query_vector, self._vectors[entry_id][1])))
                for entry_id, version in candidate_versions.items()
                if self._cached_version(entry_id) == version
            ]
            scores.sort(key=lambda item: (-item[1], item[0]))
            return scores[:limit], done, total

    def similarities(self, anchor: str, candidates: Sequence[str]) -> list[float]:
        """Return cosine similarities between one text and a bounded batch.

        The method shares the same instance lock and lazily loaded model as
        :meth:`rank`.  It deliberately compares the raw short texts rather than
        using the retrieval prefix, and raises :class:`SemanticUnavailable` when
        the local model or runtime cannot be used.  No network access is made.
        """

        if len(candidates) > SIMILARITY_LIMIT:
            raise ValueError("too many similarity candidates")
        if not candidates:
            return []
        with self._lock:
            vectors = self._embed([anchor, *candidates])
            base = vectors[0]
            return [
                float(self._numpy.dot(base, vector))
                for vector in vectors[1:]
            ]

    def _cached_version(self, entry_id: str) -> int | None:
        cached = self._vectors.get(entry_id)
        return None if cached is None else cached[0]

    def _prune(self, active_versions: dict[str, int]) -> None:
        for entry_id in list(self._vectors):
            if active_versions.get(entry_id) != self._vectors[entry_id][0]:
                del self._vectors[entry_id]

    def _ready_count(self, candidate_versions: dict[str, int]) -> int:
        return sum(
            1
            for entry_id, version in candidate_versions.items()
            if self._cached_version(entry_id) == version
        )

    def _load_and_store(
        self,
        candidate_versions: dict[str, int],
        documents: Sequence[tuple[str, int, str, str]],
    ) -> None:
        usable = [
            document
            for document in documents
            if candidate_versions.get(document[0]) == document[1]
        ]
        if not usable:
            return
        vectors = self._embed(
            [f"{title}\n{body[:DOCUMENT_BODY_CHARS]}" for _, _, title, body in usable]
        )
        for (entry_id, version, _, _), vector in zip(usable, vectors):
            self._vectors[entry_id] = (version, vector)

    def _ensure_model(self) -> None:
        if self._session is not None:
            return
        try:
            import numpy as np
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except (ImportError, OSError):
            raise SemanticUnavailable() from None

        directory = self._model_dir or model_directory()
        tokenizer_path = directory / "tokenizer.json"
        model_path = directory / "model_quantized.onnx"
        try:
            if not tokenizer_path.is_file() or not model_path.is_file():
                raise SemanticUnavailable()
            tokenizer = Tokenizer.from_file(str(tokenizer_path))
            tokenizer.enable_truncation(max_length=MAX_TOKENS)
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            session = ort.InferenceSession(
                str(model_path),
                sess_options=options,
                providers=["CPUExecutionProvider"],
            )
        except SemanticUnavailable:
            raise
        except Exception:
            raise SemanticUnavailable() from None

        self._numpy = np
        self._tokenizer = tokenizer
        self._session = session
        self._input_names = {value.name for value in session.get_inputs()}

    def _embed(self, texts: Sequence[str]) -> list[Any]:
        if not texts:
            return []
        self._ensure_model()
        try:
            encodings = self._tokenizer.encode_batch(list(texts))
            vectors: list[Any] = []
            for start in range(0, len(encodings), EMBED_BATCH_SIZE):
                batch = encodings[start:start + EMBED_BATCH_SIZE]
                width = max(len(encoding.ids) for encoding in batch)
                input_ids = self._numpy.zeros(
                    (len(batch), width), dtype=self._numpy.int64
                )
                attention_mask = self._numpy.zeros(
                    (len(batch), width), dtype=self._numpy.int64
                )
                token_type_ids = self._numpy.zeros(
                    (len(batch), width), dtype=self._numpy.int64
                )
                for row, encoding in enumerate(batch):
                    length = len(encoding.ids)
                    input_ids[row, :length] = encoding.ids
                    attention_mask[row, :length] = encoding.attention_mask
                    token_type_ids[row, :length] = encoding.type_ids
                inputs = {
                    "input_ids": input_ids,
                    "attention_mask": attention_mask,
                }
                if "token_type_ids" in self._input_names:
                    inputs["token_type_ids"] = token_type_ids
                hidden = self._session.run(None, inputs)[0]
                cls = hidden[:, 0, :].astype(self._numpy.float32, copy=False)
                norms = self._numpy.linalg.norm(cls, axis=1, keepdims=True)
                vectors.extend(cls / self._numpy.maximum(norms, 1e-12))
            return vectors
        except SemanticUnavailable:
            raise
        except Exception:
            raise SemanticUnavailable() from None
