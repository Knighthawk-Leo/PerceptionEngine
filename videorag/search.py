"""Hybrid clip search: video vectors + caption vectors + Postgres full-text, fused with reciprocal rank fusion,
optionally reranked by looking at the clips themselves."""
from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from videorag import db, inference, vectors
from videorag.config import model, settings

log = logging.getLogger(__name__)

RRF_K = 60
CANDIDATES = 50
RERANK_TOP = 15
WEIGHTS = {"video": 1.0, "caption": 1.0, "text": 0.7}


def _fulltext(query: str, cameras: list[str] | None, start: datetime | None, end: datetime | None,
              limit: int) -> list[tuple[int, float]]:
    rows = db.fetch_all(
        """SELECT o.chunk_id, ts_rank_cd(o.search, q) AS rank
           FROM observations o,
                to_tsquery('english', replace(plainto_tsquery('english', %(q)s)::text, '&', '|')) q
           WHERE o.search @@ q
             AND (%(cams)s::text[] IS NULL OR o.camera_id = ANY(%(cams)s))
             AND (%(start)s::timestamptz IS NULL OR o.started_at >= %(start)s)
             AND (%(end)s::timestamptz IS NULL OR o.started_at <= %(end)s)
           ORDER BY rank DESC LIMIT %(limit)s""",
        {"q": query, "cams": cameras or None, "start": start, "end": end, "limit": limit})
    return [(r["chunk_id"], float(r["rank"])) for r in rows]


def hydrate(chunk_ids: list[int]) -> dict[int, dict]:
    if not chunk_ids:
        return {}
    rows = db.fetch_all(
        """SELECT k.id, k.camera_id, c.name AS camera_name, c.timezone, k.started_at, k.ended_at, k.duration_s,
                  k.path, k.motion_mean, k.motion_peak, k.cut_reason, k.continues_chunk_id,
                  o.summary, o.activity_level, o.motion_source, o.facts->'unusual' AS unusual, o.tags,
                  o.facts_text, m.proxy_path, m.small_path, m.thumbs
           FROM chunks k JOIN cameras c ON c.id = k.camera_id
           LEFT JOIN observations o ON o.chunk_id = k.id
           LEFT JOIN chunk_media m ON m.chunk_id = k.id
           WHERE k.id = ANY(%s)""", (chunk_ids,))
    out = {}
    for r in rows:
        local = r["started_at"].astimezone(ZoneInfo(r["timezone"]))
        thumbs = r["thumbs"] or []
        peak = next((t for t in thumbs if t["name"] == "peak"), thumbs[0] if thumbs else None)
        out[r["id"]] = {
            "chunk_id": r["id"],
            "camera_id": r["camera_id"],
            "camera_name": r["camera_name"],
            "started_at": r["started_at"].isoformat(),
            "local_time": local.strftime("%a %d %b %Y %H:%M:%S"),
            "duration_s": round(r["duration_s"], 1),
            "summary": r["summary"],
            "activity_level": r["activity_level"],
            "motion_source": r["motion_source"],
            "unusual": r["unusual"] or [],
            "tags": r["tags"] or [],
            "motion_peak": r["motion_peak"],
            "cut_reason": r["cut_reason"],
            "continues_chunk_id": r["continues_chunk_id"],
            "video_url": f"/media/{r['path']}",
            "proxy_url": f"/media/{r['proxy_path']}" if r["proxy_path"] else None,
            "thumb_url": f"/media/{peak['path']}" if peak else None,
            "_proxy_path": r["proxy_path"],
            "_small_path": r["small_path"],
            "_facts_text": r["facts_text"],
        }
    return out


def search(query: str, cameras: list[str] | None = None, start: datetime | None = None,
           end: datetime | None = None, limit: int = 12, rerank: bool = True) -> dict:
    ranked: dict[str, list[tuple[int, float]]] = {}
    errors: dict[str, str] = {}
    s_ts = start.timestamp() if start else None
    e_ts = end.timestamp() if end else None

    if model("mm_embed"):
        try:
            qv = inference.embed_query_for_video(query)
            ranked["video"] = [(p.id, p.score) for p in vectors.search(vectors.CLIP_VIDEO, qv, CANDIDATES, cameras, s_ts, e_ts)]
        except Exception as e:
            errors["video"] = str(e)
    if model("text_embed"):
        try:
            [qt] = inference.embed_texts([query], query=True)
            ranked["caption"] = [(p.id, p.score) for p in vectors.search(vectors.CLIP_TEXT, qt, CANDIDATES, cameras, s_ts, e_ts)]
        except Exception as e:
            errors["caption"] = str(e)
    ranked["text"] = _fulltext(query, cameras, start, end, CANDIDATES)

    fused: dict[int, float] = {}
    per_source: dict[int, dict[str, dict]] = {}
    for src, items in ranked.items():
        for rank, (cid, score) in enumerate(items, start=1):
            fused[cid] = fused.get(cid, 0.0) + WEIGHTS[src] / (RRF_K + rank)
            per_source.setdefault(cid, {})[src] = {"rank": rank, "score": round(score, 4)}
    order = sorted(fused, key=fused.get, reverse=True)
    pool = order[: max(limit * 2, 20)]
    info = hydrate(pool)

    reranked = False
    spec = model("reranker")
    if rerank and spec and pool:
        ids, items = [], []
        for cid in pool[:RERANK_TOP]:
            h = info.get(cid)
            if not h:
                continue
            if spec.backend == "vllm_qwen3vl_reranker":
                if h["_proxy_path"]:
                    ids.append(cid)
                    items.append({"video": settings().abs(h["_proxy_path"]), "text": ""})
            elif h["summary"]:
                ids.append(cid)
                items.append({"video": None, "text": f"{h['camera_name']}, {h['local_time']}: {h['summary']} "
                                                     f"Details: {h['_facts_text'] or ''}"})
        if items:
            try:
                scores = inference.rerank(query, items)
                for cid, sc in zip(ids, scores):
                    per_source.setdefault(cid, {})["rerank"] = {"score": round(sc, 4)}
                ranked_ids = sorted(ids, key=lambda c: (per_source[c]["rerank"]["score"], fused.get(c, 0)), reverse=True)
                pool = ranked_ids + [c for c in pool if c not in ids]
                reranked = True
            except Exception as e:
                errors["rerank"] = str(e)

    hits = []
    for cid in pool[:limit]:
        if cid not in info:
            continue
        h = {k: v for k, v in info[cid].items() if not k.startswith("_")}
        h["score"] = round(fused.get(cid, 0.0), 5)
        h["sources"] = per_source.get(cid, {})
        hits.append(h)
    return {"query": query, "sources_used": sorted(ranked), "reranked": reranked, "errors": errors, "hits": hits}
