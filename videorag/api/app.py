from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import threading
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from videorag import db, inference, vectors
from videorag.config import load_models, settings
from videorag.logs import setup_logging

setup_logging()
log = logging.getLogger(__name__)

app = FastAPI(title="VideoRAG", version="0.1.0")
UI = Path(__file__).with_name("ui.html")
GRAPH_UI = Path(__file__).with_name("graph.html")
app.mount("/static", StaticFiles(directory=Path(__file__).with_name("static")), name="static")

from videorag.api.console import router as console_router  # noqa: E402

app.include_router(console_router)


class SearchIn(BaseModel):
    query: str = Field(min_length=1)
    cameras: list[str] | None = None
    start: datetime | None = None
    end: datetime | None = None
    limit: int = Field(12, ge=1, le=50)
    rerank: bool = True


class AskIn(BaseModel):
    question: str = Field(min_length=1)
    cameras: list[str] | None = None


class FeedbackIn(BaseModel):
    label: Literal["real", "normal"]
    note: str | None = None


class ItemUpdateIn(BaseModel):
    status: Literal["approved", "rejected", "learned"] | None = None
    text: str | None = Field(None, min_length=3)


class ItemNewIn(BaseModel):
    kind: Literal["pattern", "rule"]
    text: str = Field(min_length=3)
    time_scope: str | None = None


class RefreshIn(BaseModel):
    induce: bool = False


@app.get("/", response_class=HTMLResponse)
def ui() -> str:
    return UI.read_text()


@app.get("/ping")
def ping() -> dict:
    return {"ok": True}


@app.get("/graph", response_class=HTMLResponse)
def graph_ui() -> str:
    return GRAPH_UI.read_text()


@app.get("/api/graph")
def graph_api(camera: str | None = None, min_clips: int = Query(2, ge=1, le=100)) -> dict:
    from videorag.api.graph import build_graph
    return build_graph(camera, min_clips)


@app.get("/api/lineage")
def lineage_api() -> dict:
    from videorag.api.graph import lineage
    return lineage()


@app.get("/health")
def health() -> dict:
    out: dict = {"database": False, "qdrant": False, "models": {}}
    try:
        db.fetch_one("SELECT 1")
        out["database"] = True
    except Exception as e:
        out["database_error"] = str(e)
    try:
        vectors.client().get_collections()
        out["qdrant"] = True
    except Exception as e:
        out["qdrant_error"] = str(e)
    for role, spec in load_models().items():
        out["models"][role] = {"model": spec.hf_model, "configured": spec.configured,
                               **(inference.probe(spec) if spec.configured else {})}
    return out


@app.get("/api/cameras")
def cameras() -> list[dict]:
    rows = db.fetch_all(
        """SELECT c.id, c.name, c.timezone, c.enabled,
                  (SELECT count(*) FROM chunks k WHERE k.camera_id = c.id) AS chunks,
                  (SELECT max(k.ended_at) FROM chunks k WHERE k.camera_id = c.id) AS last_chunk_at,
                  (SELECT s.path FROM snapshots s WHERE s.camera_id = c.id ORDER BY s.taken_at DESC LIMIT 1) AS snapshot,
                  (SELECT row_to_json(x) FROM (SELECT ss.started_at, ss.last_seen_at, ss.ended_at, ss.end_reason
                       FROM stream_sessions ss WHERE ss.camera_id = c.id ORDER BY ss.started_at DESC LIMIT 1) x) AS session,
                  p.version AS profile_version, p.card AS profile
           FROM cameras c LEFT JOIN camera_profiles p ON p.camera_id = c.id AND p.valid_to IS NULL
           ORDER BY c.id""")
    for r in rows:
        r["snapshot_url"] = f"/media/{r.pop('snapshot')}" if r.get("snapshot") else None
    return rows


@app.get("/api/chunks")
def chunks(camera: str | None = None, start: datetime | None = None, end: datetime | None = None,
           limit: int = Query(50, ge=1, le=500), offset: int = Query(0, ge=0)) -> list[dict]:
    from videorag.search import hydrate
    rows = db.fetch_all(
        """SELECT id FROM chunks WHERE (%(cam)s::text IS NULL OR camera_id = %(cam)s)
             AND (%(start)s::timestamptz IS NULL OR started_at >= %(start)s)
             AND (%(end)s::timestamptz IS NULL OR started_at <= %(end)s)
           ORDER BY started_at DESC LIMIT %(limit)s OFFSET %(offset)s""",
        {"cam": camera, "start": start, "end": end, "limit": limit, "offset": offset})
    info = hydrate([r["id"] for r in rows])
    return [{k: v for k, v in info[r["id"]].items() if not k.startswith("_")} for r in rows if r["id"] in info]


@app.get("/api/chunks/{chunk_id}")
def chunk(chunk_id: int) -> dict:
    row = db.fetch_one("SELECT * FROM chunks WHERE id = %s", (chunk_id,))
    if row is None:
        raise HTTPException(404, "chunk not found")
    row["observation"] = db.fetch_one("SELECT * FROM observations WHERE chunk_id = %s", (chunk_id,))
    if row["observation"]:
        row["observation"].pop("search", None)
    row["media"] = db.fetch_one("SELECT * FROM chunk_media WHERE chunk_id = %s", (chunk_id,))
    row["jobs"] = db.fetch_all("SELECT stage, status, attempts, model_version, last_error, updated_at FROM jobs "
                               "WHERE chunk_id = %s ORDER BY id", (chunk_id,))
    row["video_url"] = f"/media/{row['path']}"
    return row


@app.get("/api/snapshots")
def snapshots(camera: str, limit: int = Query(20, ge=1, le=200)) -> list[dict]:
    rows = db.fetch_all("SELECT id, camera_id, taken_at, path, motion_score, reason FROM snapshots "
                        "WHERE camera_id = %s ORDER BY taken_at DESC LIMIT %s", (camera, limit))
    for r in rows:
        r["url"] = f"/media/{r['path']}"
    return rows


@app.get("/api/jobs")
def jobs() -> dict:
    return {
        "by_stage": db.fetch_all("SELECT stage, status, count(*) AS n FROM jobs GROUP BY 1, 2 ORDER BY 1, 2"),
        "recent_errors": db.fetch_all(
            "SELECT chunk_id, stage, attempts, last_error, updated_at FROM jobs WHERE last_error IS NOT NULL "
            "ORDER BY updated_at DESC LIMIT 10"),
    }


@app.post("/api/search")
def search_api(body: SearchIn) -> dict:
    from videorag.search import search
    return search(body.query, body.cameras, body.start, body.end, body.limit, body.rerank)


@app.post("/api/ask")
def ask_api(body: AskIn) -> dict:
    from videorag.ask import ask
    try:
        return ask(body.question, body.cameras)
    except inference.ModelNotConfigured as e:
        raise HTTPException(503, str(e))
    except inference.ModelError as e:
        raise HTTPException(502, str(e))


@app.get("/api/anomalies")
def anomalies(status: str | None = None, camera: str | None = None, limit: int = Query(50, ge=1, le=500)) -> list[dict]:
    from videorag.search import hydrate
    rows = db.fetch_all(
        """SELECT * FROM anomalies WHERE (%(st)s::text IS NULL OR status = %(st)s)
             AND (%(cam)s::text IS NULL OR camera_id = %(cam)s) ORDER BY started_at DESC LIMIT %(lim)s""",
        {"st": status, "cam": camera, "lim": limit})
    info = hydrate([r["chunk_id"] for r in rows])
    return [{**r, "clip": {k: v for k, v in info.get(r["chunk_id"], {}).items() if not k.startswith("_")}} for r in rows]


@app.post("/api/anomalies/{anomaly_id}/feedback")
def anomaly_feedback(anomaly_id: int, body: FeedbackIn) -> dict:
    from videorag import normality
    try:
        out = normality.feedback(anomaly_id, body.label, body.note)
    except KeyError:
        raise HTTPException(404, "anomaly not found")
    _refresh_pages_async()
    return out


def _refresh_pages_async(induce: bool = False) -> None:
    from videorag import kb
    threading.Thread(target=kb.tick, kwargs={"force_induce": induce}, daemon=True).start()


@app.get("/api/kb")
def kb_index() -> list[dict]:
    from videorag.normality import learning_status
    out = []
    for c in db.fetch_all("SELECT id, name FROM cameras ORDER BY id"):
        page = db.fetch_one("SELECT version, created_at FROM knowledge_pages WHERE camera_id = %s ORDER BY version DESC LIMIT 1",
                            (c["id"],))
        counts = db.fetch_all("SELECT kind, status, count(*) AS n FROM knowledge_items WHERE camera_id = %s GROUP BY 1, 2",
                              (c["id"],))
        out.append({**c, "learning": learning_status(c["id"]), "page": page, "items": counts})
    return out


@app.get("/api/kb/{camera_id}")
def kb_camera(camera_id: str) -> dict:
    from videorag.normality import learning_status
    page = db.fetch_one("SELECT version, markdown, created_at FROM knowledge_pages WHERE camera_id = %s "
                        "ORDER BY version DESC LIMIT 1", (camera_id,))
    if page is None and db.fetch_one("SELECT 1 FROM cameras WHERE id = %s", (camera_id,)) is None:
        raise HTTPException(404, "camera not found")
    items = db.fetch_all("SELECT * FROM knowledge_items WHERE camera_id = %s AND status <> 'retired' "
                         "ORDER BY kind, status = 'approved' DESC, confidence DESC NULLS LAST, id", (camera_id,))
    return {"camera_id": camera_id, "page": page, "items": items, "learning": learning_status(camera_id)}


@app.post("/api/kb/items/{item_id}")
def kb_item_update(item_id: int, body: ItemUpdateIn) -> dict:
    row = db.fetch_one(
        """UPDATE knowledge_items SET status = coalesce(%s, status), text = coalesce(%s, text),
               source = CASE WHEN %s::text IS NOT NULL THEN 'operator' ELSE source END, updated_at = now()
           WHERE id = %s RETURNING *""", (body.status, body.text, body.text, item_id))
    if row is None:
        raise HTTPException(404, "item not found")
    _refresh_pages_async()
    return row


@app.post("/api/kb/{camera_id}/items")
def kb_item_new(camera_id: str, body: ItemNewIn) -> dict:
    row = db.fetch_one(
        """INSERT INTO knowledge_items (camera_id, kind, text, time_scope, confidence, status, source)
           VALUES (%s, %s, %s, %s, 1.0, 'approved', 'operator') RETURNING *""",
        (camera_id, body.kind, body.text, body.time_scope))
    _refresh_pages_async()
    return row


@app.post("/api/kb/refresh")
def kb_refresh(body: RefreshIn) -> dict:
    _refresh_pages_async(induce=body.induce)
    return {"started": True, "induce": body.induce}


@app.get("/api/summaries")
def summaries(camera: str | None = None, level: Literal["hour", "day"] = "hour",
              limit: int = Query(48, ge=1, le=500)) -> list[dict]:
    return db.fetch_all(
        """SELECT camera_id, level, period_start, period_end, online_s, complete, summary,
                  stats - 'motion_grid' AS stats
           FROM summaries WHERE level = %s AND (%s::text IS NULL OR camera_id = %s)
           ORDER BY period_start DESC LIMIT %s""", (level, camera, camera, limit))


@app.get("/media/{rel_path:path}")
def media(rel_path: str) -> FileResponse:
    try:
        p = settings().abs(rel_path)
    except ValueError:
        raise HTTPException(400, "bad path")
    if not p.is_file():
        raise HTTPException(404, "not found")
    return FileResponse(p)
