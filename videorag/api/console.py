"""Endpoints shaped for the operator console (Next.js app in web/): status for the dock, the timeline, live tiles
and a full clip inspector."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from videorag import cameras as camera_admin
from videorag import db, inference
from videorag.config import load_models

router = APIRouter(prefix="/api/console")

_probe_cache: dict = {"at": 0.0, "models": {}}
_probe_lock = threading.Lock()
PROBE_TTL_S = 60


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


def _models() -> dict:
    """Model reachability, probed at most once a minute so the dock can poll cheaply."""
    with _probe_lock:
        if time.time() - _probe_cache["at"] > PROBE_TTL_S:
            out = {}
            for role, spec in load_models().items():
                out[role] = {"model": spec.hf_model, "configured": spec.configured,
                             **(inference.probe(spec) if spec.configured else {"reachable": False})}
            _probe_cache.update(at=time.time(), models=out)
        return _probe_cache["models"]


def _media(path: str | None) -> str | None:
    return f"/media/{path}" if path else None


def _peak(thumbs: list | None) -> dict | None:
    thumbs = thumbs or []
    return next((t for t in thumbs if t["name"] == "peak"), thumbs[0] if thumbs else None)


@router.get("/status")
def status() -> dict:
    from videorag.normality import learning_status
    cams = db.fetch_all(
        """SELECT c.id, c.name, c.timezone,
                  (SELECT row_to_json(x) FROM (SELECT started_at, last_seen_at, ended_at FROM stream_sessions s
                      WHERE s.camera_id = c.id ORDER BY started_at DESC LIMIT 1) x) AS session,
                  (SELECT count(*) FROM chunks k WHERE k.camera_id = c.id AND k.started_at > now() - interval '1 hour') AS clips_1h,
                  (SELECT max(ended_at) FROM chunks k WHERE k.camera_id = c.id) AS last_clip, c.enabled
           FROM cameras c WHERE c.deleted_at IS NULL ORDER BY c.created_at, c.id""")
    now = datetime.now(timezone.utc)
    for c in cams:
        s = c["session"] or {}
        seen = datetime.fromisoformat(s["last_seen_at"]) if s.get("last_seen_at") else None
        c["online"] = bool(c["enabled"] and s and not s.get("ended_at") and seen and now - seen < timedelta(minutes=2))
        c["learning"] = learning_status(c["id"])
    totals = db.fetch_one(
        """SELECT (SELECT count(*) FROM chunks) AS clips,
                  (SELECT count(*) FROM chunks WHERE started_at > date_trunc('day', now())) AS clips_today,
                  (SELECT count(*) FROM anomalies WHERE feedback IS NULL AND status IN ('candidate', 'review', 'confirmed')) AS to_review,
                  (SELECT count(*) FROM anomalies) AS alerts,
                  (SELECT count(*) FROM jobs WHERE status IN ('pending', 'running')) AS queued,
                  (SELECT count(*) FROM jobs WHERE status = 'failed') AS failed,
                  (SELECT count(*) FROM knowledge_items WHERE status IN ('learned', 'approved')) AS knowledge_items""")
    kb = db.fetch_one("SELECT value, updated_at FROM kv WHERE key = 'kb:last_tick'")
    return {"now": now.isoformat(), "cameras": cams, "totals": totals, "models": _models(),
            "kb_tick": _iso(kb["updated_at"]) if kb else None}


@router.get("/timeline")
def timeline(minutes: int = Query(60, ge=5, le=24 * 60), camera: str | None = None) -> dict:
    now = datetime.now(timezone.utc)
    start = now - timedelta(minutes=minutes)
    chunks = db.fetch_all(
        """SELECT k.id, k.camera_id, k.started_at, k.ended_at, k.motion_peak, o.activity_level, o.motion_source,
                  coalesce(o.unusual_count, 0) > 0 AS flagged, coalesce(s.candidate, false) AS candidate
           FROM chunks k LEFT JOIN observations o ON o.chunk_id = k.id LEFT JOIN chunk_scores s ON s.chunk_id = k.id
           WHERE k.ended_at >= %s AND (%s::text IS NULL OR k.camera_id = %s) ORDER BY k.started_at""",
        (start, camera, camera))
    alerts = db.fetch_all(
        """SELECT id, chunk_id, camera_id, started_at, status, feedback FROM anomalies
           WHERE started_at >= %s AND (%s::text IS NULL OR camera_id = %s)""", (start, camera, camera))
    sessions = db.fetch_all(
        """SELECT camera_id, started_at, coalesce(ended_at, last_seen_at) AS ended_at, ended_at IS NULL AS open
           FROM stream_sessions WHERE coalesce(ended_at, last_seen_at) >= %s AND (%s::text IS NULL OR camera_id = %s)
           ORDER BY started_at""", (start, camera, camera))
    return {"start": start.isoformat(), "end": now.isoformat(),
            "chunks": [{**c, "started_at": _iso(c["started_at"]), "ended_at": _iso(c["ended_at"])} for c in chunks],
            "alerts": [{**a, "started_at": _iso(a["started_at"])} for a in alerts],
            "sessions": [{**s, "started_at": _iso(s["started_at"]), "ended_at": _iso(s["ended_at"])} for s in sessions]}


@router.get("/live")
def live() -> list[dict]:
    out = []
    for c in db.fetch_all("SELECT id, name, timezone, enabled FROM cameras WHERE deleted_at IS NULL ORDER BY created_at, id"):
        snap = db.fetch_one("SELECT path, taken_at FROM snapshots WHERE camera_id = %s ORDER BY taken_at DESC LIMIT 1", (c["id"],))
        k = db.fetch_one(
            """SELECT k.id, k.started_at, k.duration_s, k.path, k.motion_peak, o.summary, o.activity_level, o.motion_source,
                      m.thumbs, m.small_path
               FROM chunks k JOIN observations o ON o.chunk_id = k.id LEFT JOIN chunk_media m ON m.chunk_id = k.id
               WHERE k.camera_id = %s ORDER BY k.started_at DESC LIMIT 1""", (c["id"],))
        latest = None
        if k:
            peak = _peak(k["thumbs"])
            ents = db.fetch_all(
                """SELECT ref, coalesce(canonical_type, type) AS type, count, attributes, coalesce(canonical_location, location) AS location, box
                   FROM observation_entities WHERE chunk_id = %s""", (k["id"],))
            latest = {"chunk_id": k["id"], "started_at": _iso(k["started_at"]), "duration_s": round(k["duration_s"], 1),
                      "summary": k["summary"], "activity_level": k["activity_level"], "motion_source": k["motion_source"],
                      "thumb_url": _media(peak["path"]) if peak else None, "thumb_t": peak["t"] if peak else None,
                      "video_url": _media(k["path"]), "entities": ents}
        recent = db.fetch_all(
            """SELECT k.id, k.started_at, o.summary FROM chunks k JOIN observations o ON o.chunk_id = k.id
               WHERE k.camera_id = %s ORDER BY k.started_at DESC LIMIT 6""", (c["id"],))
        out.append({"id": c["id"], "name": c["name"], "timezone": c["timezone"], "enabled": c["enabled"],
                    "snapshot_url": _media(snap["path"]) if snap else None, "snapshot_at": _iso(snap["taken_at"]) if snap else None,
                    "latest": latest,
                    "recent": [{"chunk_id": r["id"], "started_at": _iso(r["started_at"]), "summary": r["summary"]} for r in recent]})
    return out


@router.get("/clips")
def clips(camera: str | None = None, flagged: bool = False, minutes: int | None = Query(None, ge=1),
          limit: int = Query(100, ge=1, le=500), before_id: int | None = None) -> dict:
    where = ["(%(cam)s::text IS NULL OR k.camera_id = %(cam)s)"]
    if flagged:
        where.append("(coalesce(o.unusual_count, 0) > 0 OR coalesce(s.candidate, false) OR a.id IS NOT NULL)")
    if minutes:
        where.append("k.started_at > now() - make_interval(mins => %(min)s)")
    if before_id:
        where.append("k.id < %(before)s")
    rows = db.fetch_all(
        f"""SELECT k.id, k.camera_id, c.name AS camera_name, c.timezone, k.started_at, k.duration_s, k.motion_peak,
                   o.summary, o.activity_level, o.motion_source, coalesce(o.unusual_count, 0) AS unusual,
                   s.score, coalesce(s.candidate, false) AS candidate, a.id AS alert_id, a.status AS alert_status,
                   (SELECT array_agg(DISTINCT coalesce(e.canonical_type, e.type)) FROM observation_entities e
                      JOIN observation_actions x ON x.chunk_id = e.chunk_id AND x.actor = e.ref WHERE e.chunk_id = k.id) AS actors,
                   (SELECT coalesce(sum(e.count), 0) FROM observation_entities e WHERE e.chunk_id = k.id
                      AND coalesce(e.canonical_type, e.type) = 'person') AS people,
                   (SELECT m.thumbs FROM chunk_media m WHERE m.chunk_id = k.id) AS thumbs, k.events
            FROM chunks k JOIN cameras c ON c.id = k.camera_id
            LEFT JOIN observations o ON o.chunk_id = k.id LEFT JOIN chunk_scores s ON s.chunk_id = k.id
            LEFT JOIN anomalies a ON a.chunk_id = k.id
            WHERE {' AND '.join(where)} ORDER BY k.id DESC LIMIT %(lim)s""",
        {"cam": camera, "min": minutes, "before": before_id, "lim": limit})
    counts = db.fetch_one(
        """SELECT count(*) AS all, count(*) FILTER (WHERE coalesce(o.unusual_count, 0) > 0 OR coalesce(s.candidate, false)
                  OR a.id IS NOT NULL) AS flagged
           FROM chunks k LEFT JOIN observations o ON o.chunk_id = k.id LEFT JOIN chunk_scores s ON s.chunk_id = k.id
           LEFT JOIN anomalies a ON a.chunk_id = k.id
           WHERE (%(cam)s::text IS NULL OR k.camera_id = %(cam)s)
             AND (%(min)s::int IS NULL OR k.started_at > now() - make_interval(mins => %(min)s))""",
        {"cam": camera, "min": minutes})
    out = []
    for r in rows:
        peak = _peak(r.pop("thumbs"))
        out.append({**r, "started_at": _iso(r["started_at"]), "duration_s": round(r["duration_s"], 1),
                    "actors": [a for a in (r["actors"] or []) if a], "thumb_url": _media(peak["path"]) if peak else None,
                    "events": [e["kind"] for e in (r["events"] or [])]})
    return {"counts": counts, "rows": out}


@router.get("/clips/{chunk_id}")
def clip(chunk_id: int) -> dict:
    k = db.fetch_one(
        """SELECT k.*, c.name AS camera_name, c.timezone FROM chunks k JOIN cameras c ON c.id = k.camera_id WHERE k.id = %s""",
        (chunk_id,))
    if k is None:
        raise HTTPException(404, "clip not found")
    obs = db.fetch_one("SELECT summary, activity_level, motion_source, facts, model, prompt_version, created_at "
                       "FROM observations WHERE chunk_id = %s", (chunk_id,))
    media = db.fetch_one("SELECT * FROM chunk_media WHERE chunk_id = %s", (chunk_id,))
    ents = db.fetch_all("""SELECT ref, type, canonical_type, count, attributes, location, canonical_location, box,
                                  first_seen_s, last_seen_s FROM observation_entities WHERE chunk_id = %s ORDER BY ref""", (chunk_id,))
    acts = db.fetch_all("""SELECT actor, verb, canonical_verb, object, from_location, to_location, start_s, end_s, description
                           FROM observation_actions WHERE chunk_id = %s ORDER BY start_s NULLS LAST""", (chunk_id,))
    score = db.fetch_one("SELECT slot, signals, score, learning, candidate, version FROM chunk_scores WHERE chunk_id = %s", (chunk_id,))
    alert = db.fetch_one("SELECT * FROM anomalies WHERE chunk_id = %s", (chunk_id,))
    jobs = db.fetch_all("SELECT stage, status, attempts, model_version, last_error, updated_at FROM jobs WHERE chunk_id = %s "
                        "ORDER BY id", (chunk_id,))
    nav = db.fetch_one(
        """SELECT (SELECT max(id) FROM chunks WHERE id < %(id)s AND camera_id = %(c)s) AS prev,
                  (SELECT min(id) FROM chunks WHERE id > %(id)s AND camera_id = %(c)s) AS next""",
        {"id": chunk_id, "c": k["camera_id"]})
    thumbs = [{**t, "url": _media(t["path"])} for t in (media["thumbs"] if media else [])]
    return {
        "id": k["id"], "camera_id": k["camera_id"], "camera_name": k["camera_name"], "timezone": k["timezone"],
        "started_at": _iso(k["started_at"]), "ended_at": _iso(k["ended_at"]), "duration_s": round(k["duration_s"], 2),
        "size_bytes": k["size_bytes"], "width": k["width"], "height": k["height"], "fps": k["fps"],
        "motion": {"mean": k["motion_mean"], "peak": k["motion_peak"], "timeline": k["motion_timeline"],
                   "grid": k["motion_grid"], "cut_reason": k["cut_reason"]},
        "continues_chunk_id": k["continues_chunk_id"], "profile_version": k["profile_version"], "events": k["events"],
        "video_url": _media(k["path"]), "proxy_url": _media(media["proxy_path"]) if media else None,
        "small_url": _media(media["small_path"]) if media else None, "thumbs": thumbs,
        "proxy": {"fps": media["proxy_fps"], "frames": media["proxy_frames"]} if media else None,
        "observation": {**obs, "created_at": _iso(obs["created_at"])} if obs else None,
        "entities": ents, "actions": acts,
        "score": score, "alert": {**alert, "started_at": _iso(alert["started_at"]), "created_at": _iso(alert["created_at"]),
                                  "updated_at": _iso(alert["updated_at"]), "feedback_at": _iso(alert["feedback_at"])} if alert else None,
        "jobs": [{**j, "updated_at": _iso(j["updated_at"])} for j in jobs],
        "nav": nav,
    }


# ---- camera management --------------------------------------------------------------------------

class CameraIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    rtsp_url: str = Field(min_length=8)
    timezone: str | None = None
    mask_clock: bool = True


class CameraPatch(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    enabled: bool | None = None
    rtsp_url: str | None = Field(None, min_length=8)


class ProbeIn(BaseModel):
    rtsp_url: str = Field(min_length=8)


@router.get("/cameras")
def list_cameras() -> list[dict]:
    rows = db.fetch_all(
        """SELECT c.id, (SELECT count(*) FROM chunks k WHERE k.camera_id = c.id) AS clips,
                  (SELECT coalesce(sum(size_bytes), 0) FROM chunks k WHERE k.camera_id = c.id) AS bytes
           FROM cameras c WHERE c.deleted_at IS NULL ORDER BY c.created_at, c.id""")
    return [{**camera_admin.get(r["id"]), "clips": r["clips"], "bytes": r["bytes"]} for r in rows]


@router.post("/cameras/probe")
def probe_camera(body: ProbeIn) -> dict:
    try:
        return camera_admin.probe(body.rtsp_url)
    except Exception as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


@router.post("/cameras")
def add_camera(body: CameraIn) -> dict:
    try:
        return camera_admin.create(body.name, body.rtsp_url, body.timezone, body.mask_clock)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.patch("/cameras/{cam_id}")
def patch_camera(cam_id: str, body: CameraPatch) -> dict:
    cam = camera_admin.update(cam_id, body.name, body.enabled, body.rtsp_url)
    if cam is None:
        raise HTTPException(404, "camera not found")
    return cam


@router.delete("/cameras/{cam_id}")
def delete_camera(cam_id: str, purge: bool = False) -> dict:
    try:
        return camera_admin.remove(cam_id, purge)
    except KeyError:
        raise HTTPException(404, "camera not found")
