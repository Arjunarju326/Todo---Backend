"""Native pgvector + PostgreSQL full-text search backend for AssistantChunk.

Uses pgvector's ``vector(768)`` + HNSW cosine index whenever the Postgres
server has the ``vector`` extension installed, and falls back cleanly to
Postgres FTS + JSON cosine when running on a Postgres instance without the
``vector`` C extension.
"""

from __future__ import annotations

import logging
from typing import Any

from django.db import connection
from django.db.models import Q

logger = logging.getLogger("niva.pgvector")

VECTOR_DIMS = 768


def fit_vector_dims(vec: list[float] | None, dims: int = VECTOR_DIMS) -> list[float]:
    """Ensure vector fits target ``dims`` (L2-normalized truncation when larger)."""
    if not vec:
        return []
    vals = [float(x) for x in vec]
    if len(vals) == dims:
        return vals
    if len(vals) > dims:
        sliced = vals[:dims]
        norm = sum(x * x for x in sliced) ** 0.5
        return [x / norm for x in sliced] if norm > 0 else sliced
    return vals + [0.0] * (dims - len(vals))


def pgvector_extension_available() -> bool:
    """True when the Postgres server has the ``vector`` extension compiled."""
    try:
        if connection.vendor != "postgresql":
            return False
        with connection.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM pg_available_extensions WHERE name = %s",
                ["vector"],
            )
            return cur.fetchone() is not None
    except Exception:
        return False


def pgvector_column_ready() -> bool:
    """True if ``api_assistantchunk.embedding_vec`` exists on Postgres."""
    try:
        if connection.vendor != "postgresql":
            return False
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT 1 FROM information_schema.columns
                WHERE table_name = 'api_assistantchunk' AND column_name = 'embedding_vec'
                """
            )
            return cur.fetchone() is not None
    except Exception:
        return False


def ensure_pgvector_column() -> dict[str, Any]:
    """Enable pgvector extension, add ``embedding_vec vector(768)`` & HNSW index if supported."""
    if not pgvector_extension_available():
        return {"supported": False, "reason": "pgvector_extension_not_installed_on_server"}
    try:
        with connection.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS vector;")
            cur.execute(
                f"ALTER TABLE api_assistantchunk ADD COLUMN IF NOT EXISTS embedding_vec vector({VECTOR_DIMS});"
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS chunk_vec_hnsw
                ON api_assistantchunk
                USING hnsw (embedding_vec vector_cosine_ops)
                WITH (m = 16, ef_construction = 64);
                """
            )
        return {"supported": True, "ready": True}
    except Exception as exc:
        logger.warning("ensure_pgvector_column failed: %s", exc)
        return {"supported": False, "error": str(exc)[:200]}


def sync_chunk_vector(chunk_id: int, embedding: list[float] | None) -> bool:
    """Write ``embedding_vec`` when the pgvector column exists."""
    if not embedding or not pgvector_column_ready():
        return False
    vec = fit_vector_dims(embedding, VECTOR_DIMS)
    literal = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
    try:
        with connection.cursor() as cur:
            cur.execute(
                "UPDATE api_assistantchunk SET embedding_vec = %s::vector WHERE id = %s",
                [literal, chunk_id],
            )
        return True
    except Exception as exc:
        logger.debug("sync_chunk_vector failed: %s", exc)
        return False


def vector_candidates(
    user,
    qvec: list[float],
    source_types: list[str],
    *,
    k: int = 40,
    include_shared_kb: bool = False,
) -> list[tuple[int, float]]:
    """Return ``[(chunk_id, cosine_similarity), ...]`` from pgvector HNSW when ready."""
    if not qvec or not pgvector_column_ready():
        return []
    vec = fit_vector_dims(qvec, VECTOR_DIMS)
    literal = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"
    uid = getattr(user, "id", None) if user is not None else None
    try:
        with connection.cursor() as cur:
            if include_shared_kb and uid is not None:
                cur.execute(
                    """
                    SELECT id, 1.0 - (embedding_vec <=> %s::vector) AS sim
                    FROM api_assistantchunk
                    WHERE source_type = ANY(%s)
                      AND embedding_vec IS NOT NULL
                      AND (user_id = %s OR (user_id IS NULL AND source_type = 'KNOWLEDGE'))
                    ORDER BY embedding_vec <=> %s::vector
                    LIMIT %s
                    """,
                    [literal, list(source_types), uid, literal, int(k)],
                )
            elif uid is not None:
                cur.execute(
                    """
                    SELECT id, 1.0 - (embedding_vec <=> %s::vector) AS sim
                    FROM api_assistantchunk
                    WHERE source_type = ANY(%s)
                      AND embedding_vec IS NOT NULL
                      AND user_id = %s
                    ORDER BY embedding_vec <=> %s::vector
                    LIMIT %s
                    """,
                    [literal, list(source_types), uid, literal, int(k)],
                )
            else:
                cur.execute(
                    """
                    SELECT id, 1.0 - (embedding_vec <=> %s::vector) AS sim
                    FROM api_assistantchunk
                    WHERE source_type = ANY(%s)
                      AND embedding_vec IS NOT NULL
                      AND user_id IS NULL
                    ORDER BY embedding_vec <=> %s::vector
                    LIMIT %s
                    """,
                    [literal, list(source_types), literal, int(k)],
                )
            return [(int(row[0]), float(row[1] or 0.0)) for row in cur.fetchall()]
    except Exception as exc:
        logger.debug("pgvector query failed: %s", exc)
        return []


def fts_candidates(
    user,
    query: str,
    source_types: list[str],
    *,
    k: int = 40,
    include_shared_kb: bool = False,
) -> list[int]:
    """Postgres full-text search candidate chunk IDs using ``SearchVector`` & ``SearchRank``."""
    from api.models import AssistantChunk

    q = (query or "").strip()
    if not q or connection.vendor != "postgresql":
        return []
    try:
        from django.contrib.postgres.search import SearchQuery, SearchRank, SearchVector

        scope = Q(user=user) if user is not None else Q(user__isnull=True)
        if include_shared_kb and user is not None:
            scope = Q(user=user) | Q(user__isnull=True, source_type="KNOWLEDGE")
        sv = SearchVector("title", weight="A") + SearchVector("content", weight="B")
        sq = SearchQuery(q)
        rows = (
            AssistantChunk.objects.filter(scope, source_type__in=source_types)
            .annotate(rank=SearchRank(sv, sq))
            .filter(rank__gt=0.0)
            .order_by("-rank")
            .values_list("id", flat=True)[:k]
        )
        return list(rows)
    except Exception:
        return []


def backfill_chunk_vectors(*, batch_size: int = 500, user=None) -> dict[str, Any]:
    """Ensure pgvector column and backfill ``embedding_vec`` from stored JSON embeddings."""
    from api.models import AssistantChunk

    setup = ensure_pgvector_column()
    if not setup.get("ready"):
        return {"updated": 0, **setup}
    qs = AssistantChunk.objects.exclude(embedding=[])
    if user is not None:
        qs = qs.filter(user=user)
    updated = 0
    for chunk in qs.iterator(chunk_size=batch_size):
        if isinstance(chunk.embedding, list) and chunk.embedding:
            if sync_chunk_vector(chunk.id, chunk.embedding):
                updated += 1
    return {"updated": updated, **setup}
