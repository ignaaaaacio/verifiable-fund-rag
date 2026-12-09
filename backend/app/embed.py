"""bge-small embeddings through fastembed. The model loads on the first call."""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from pathlib import Path

from app.config import get_settings

# bge query prefix. Passages are embedded without it.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "
# Fastembed reads this. A relative value is resolved inside the backend directory.
CACHE_ENV = "FASTEMBED_CACHE_PATH"

_model = None


def cache_dir() -> Path:
    """Folder for the embedding files. Created if it is missing.

    An absolute ``FASTEMBED_CACHE_PATH`` is used as given. A relative one, and the
    default ``.cache/fastembed``, are resolved from the backend directory so the
    build and the running service share the same files.
    """
    raw = os.environ.get(CACHE_ENV, "").strip()
    backend = Path(__file__).resolve().parents[1]
    path = Path(raw) if raw else Path(".cache") / "fastembed"
    if not path.is_absolute():
        path = backend / path
    path.mkdir(parents=True, exist_ok=True)
    os.environ[CACHE_ENV] = str(path)
    return path


def get_model():
    """The ONNX embedder. Fastembed normalizes its vectors; we normalize again below."""
    global _model
    if _model is None:
        from fastembed import TextEmbedding

        folder = cache_dir()
        _model = TextEmbedding(model_name=get_settings().embedding_model, cache_dir=str(folder))
    return _model


def warm_up() -> None:
    """Load bge-small and the NLI model so both are downloaded before the first request."""
    get_model()
    from app.nli import warm_up as warm_up_nli

    warm_up_nli()


def normalize(values: Sequence[float]) -> list[float]:
    numbers = [float(value) for value in values]
    norm = math.sqrt(sum(value * value for value in numbers))
    if norm == 0:
        return numbers
    return [value / norm for value in numbers]


def vector_literal(values: Sequence[float]) -> str:
    """pgvector text form, e.g. '[0.10000000,0.20000000]'."""
    return "[" + ",".join(format(float(value), ".8f") for value in values) + "]"


def embed_texts(texts: list[str]) -> list[list[float]]:
    """Embed passage or query text exactly as given. Callers add the query prefix."""
    if not texts:
        return []
    vectors = get_model().embed(texts, batch_size=64)
    return [normalize(vector.tolist()) for vector in vectors]
