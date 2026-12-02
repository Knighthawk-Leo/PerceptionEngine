"""Qdrant access. Only collections named with the configured prefix are ever created or written."""
from __future__ import annotations

import logging
import threading
from datetime import datetime
from functools import lru_cache

from qdrant_client import QdrantClient
from qdrant_client.http import models as qm
from qdrant_client.http.exceptions import UnexpectedResponse

from videorag.config import settings

log = logging.getLogger(__name__)

CLIP_VIDEO = "clip_video"
CLIP_TEXT = "clip_text"
CLIP_DYNAMICS = "clip_dynamics"


@lru_cache(maxsize=1)
def client() -> QdrantClient:
    s = settings()
    return QdrantClient(url=s.qdrant_url, api_key=s.qdrant_api_key, timeout=30)


def collection_name(kind: str) -> str:
    return f"{settings().collection_prefix}{kind}"


_known: dict[str, int] = {}
_create_lock = threading.Lock()


def ensure_collection(kind: str, dim: int) -> str:
    name = collection_name(kind)
    if _known.get(name) == dim:
        return name
    with _create_lock:
        c = client()
        if not c.collection_exists(name):
            try:
                _create(c, name, dim)
            except UnexpectedResponse as e:
                if e.status_code != 409:
                    raise
        existing = c.get_collection(name).config.params.vectors
        size = existing.size if isinstance(existing, qm.VectorParams) else None
        if size != dim:
            raise RuntimeError(
                f"Qdrant collection {name} has dim {size} but the model now returns {dim}. "
                f"Change VIDEORAG_COLLECTION_PREFIX or drop {name} and re-run the stage."
            )
        _known[name] = dim
    return name


def _create(c: QdrantClient, name: str, dim: int) -> None:
    c.create_collection(name, vectors_config=qm.VectorParams(size=dim, distance=qm.Distance.COSINE))
    for field_name, schema in (
        ("camera_id", qm.PayloadSchemaType.KEYWORD),
        ("started_ts", qm.PayloadSchemaType.FLOAT),
        ("hour", qm.PayloadSchemaType.INTEGER),
        ("weekday", qm.PayloadSchemaType.INTEGER),
    ):
        c.create_payload_index(name, field_name, field_schema=schema)
    log.info("created qdrant collection %s (dim=%d)", name, dim)


def chunk_payload(chunk: dict, local_start: datetime, model: str) -> dict:
    return {
        "chunk_id": chunk["id"],
        "camera_id": chunk["camera_id"],
        "started_ts": chunk["started_at"].timestamp(),
        "ended_ts": chunk["ended_at"].timestamp(),
        "hour": local_start.hour,
        "weekday": local_start.weekday(),
        "duration_s": chunk["duration_s"],
        "model": model,
    }


def upsert(kind: str, point_id: int, vector: list[float], payload: dict) -> None:
    name = ensure_collection(kind, len(vector))
    client().upsert(name, points=[qm.PointStruct(id=point_id, vector=vector, payload=payload)], wait=True)


def search(kind: str, vector: list[float], limit: int, cameras: list[str] | None = None,
           start_ts: float | None = None, end_ts: float | None = None) -> list[qm.ScoredPoint]:
    name = collection_name(kind)
    c = client()
    if not c.collection_exists(name):
        return []
    must: list[qm.Condition] = []
    if cameras:
        must.append(qm.FieldCondition(key="camera_id", match=qm.MatchAny(any=cameras)))
    if start_ts is not None or end_ts is not None:
        must.append(qm.FieldCondition(key="started_ts", range=qm.Range(gte=start_ts, lte=end_ts)))
    return c.query_points(
        name, query=vector, limit=limit, with_payload=True,
        query_filter=qm.Filter(must=must) if must else None,
    ).points


def delete_chunk_points(chunk_ids: list[int]) -> None:
    c = client()
    for kind in (CLIP_VIDEO, CLIP_TEXT, CLIP_DYNAMICS):
        name = collection_name(kind)
        if c.collection_exists(name):
            c.delete(name, points_selector=qm.PointIdsList(points=chunk_ids))
