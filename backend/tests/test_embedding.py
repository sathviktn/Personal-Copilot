"""Tests for embedding generation via Ollama (nomic-embed-text, 768-dim).

All tests require a running Ollama server; CI skips them via skip_if_no_ollama.
"""

import math

import httpx


def test_ollama_connection(require_ollama) -> None:
    """Ollama server responds on its base URL."""
    from app.core.config import settings

    resp = httpx.get(settings.ollama_base_url, timeout=5)
    assert resp.status_code == 200


def test_embed_returns_vector(require_ollama) -> None:
    """Embedding a string returns a non-empty list of floats."""
    from app.services.ingestion import get_embeddings

    embeddings = get_embeddings()
    vector = embeddings.embed_query("Personal Copilot is a local RAG assistant.")

    assert isinstance(vector, list)
    assert len(vector) > 0
    assert all(isinstance(x, float) for x in vector)


def test_embed_vector_dimensions(require_ollama) -> None:
    """nomic-embed-text returns 768-dimensional vectors."""
    from app.services.ingestion import get_embeddings

    embeddings = get_embeddings()
    vector = embeddings.embed_query("any text")

    assert len(vector) == 768


def test_embed_two_similar_docs_high_cosine(require_ollama) -> None:
    """Semantically similar sentences produce highly-cosine-similar vectors."""
    from app.services.ingestion import get_embeddings

    embeddings = get_embeddings()
    v1 = embeddings.embed_query("The cat sat on the mat.")
    v2 = embeddings.embed_query("A cat is sitting on the mat.")

    dot = sum(a * b for a, b in zip(v1, v2))
    norm1 = math.sqrt(sum(a * a for a in v1))
    norm2 = math.sqrt(sum(b * b for b in v2))
    cosine = dot / (norm1 * norm2)

    assert cosine > 0.85, f"expected cosine > 0.85, got {cosine:.3f}"
