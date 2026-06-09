"""ORM model registry. Importing this package registers all models on Base."""

from app.models.chunk import ChunkRecord

__all__ = ["ChunkRecord"]
