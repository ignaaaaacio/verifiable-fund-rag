"""bge-small embeddings through fastembed. The model loads on the first call."""

from __future__ import annotations

import math
from collections.abc import Sequence

from app.config import get_settings

# bge query prefix. Passages are embedded without it.
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

_model = None


def get_model():
    """The ONNX embedder. Fastembed normalizes its vectors; we normalize again below."""
    global _model
    if _model is None:
        from fastembed import TextEmbedding

        _model = TextEmbedding(model_name=get_settings().embedding_model)
    return _model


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
