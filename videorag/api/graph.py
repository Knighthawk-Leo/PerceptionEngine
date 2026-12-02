"""Data for the /graph page: the knowledge graph (with first-seen / retired times so the UI can replay how the
knowledge grew) and the live lineage view of the pipeline."""
from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import datetime, timezone

from videorag import db, vectors
from videorag.config import load_models, settings
from videorag.pipeline.stages import STAGES

MIN_CLIPS = 2
MAX_ACTIONS = 18
EXAMPLES = 3


def _size(n: int) -> float:
    """Log-scaled node size, so 'person' (in nearly every clip) does not dwarf everything else."""
    return round(4 + 4 * math.log2(1 + n), 1)


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


def _thumbs(chunk_ids: list[int]) -> dict[int, dict]:
    if not chunk_ids:
        return {}
    rows = db.fetch_all(
        """SELECT k.id, k.camera_id, k.started_at, k.path, m.thumbs, o.summary FROM chunks k
           LEFT JOIN chunk_media m ON m.chunk_id = k.id LEFT JOIN observations o ON o.chunk_id = k.id
           WHERE k.id = ANY(%s)""", (chunk_ids,))
    out = {}
    for r in rows:
        thumbs = r["thumbs"] or []
        peak = next((t for t in thumbs if t["name"] == "peak"), thumbs[0] if thumbs else None)
        out[r["id"]] = {"chunk_id": r["id"], "camera_id": r["camera_id"], "started_at": _iso(r["started_at"]),
                        "summary": r["summary"], "video_url": f"/media/{r['path']}",
                        "thumb_url": f"/media/{peak['path']}" if peak else None}
    return out


def build_graph(camera: str | None = None, min_clips: int = MIN_CLIPS) -> dict:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    examples_wanted: dict[str, list[int]] = {}

    def node(nid: str, **kw) -> None:
        if nid not in nodes:
            nodes[nid] = {"id": nid, **kw}

    def edge(a: str, b: str, kind: str, created: datetime | None, value: float = 1, retired=None, label=None) -> None:
        if a in nodes and b in nodes:
            edges.append({"id": f"{a}|{kind}|{b}", "from": a, "to": b, "kind": kind, "created": _iso(created),
                          "retired": _iso(retired), "value": value, "label": label})

    cams = db.fetch_all(
        """SELECT c.id, c.name, least(c.created_at, (SELECT min(started_at) FROM stream_sessions s WHERE s.camera_id = c.id)) AS t,
                  (SELECT count(*) FROM chunks k WHERE k.camera_id = c.id) AS clips
           FROM cameras c WHERE %s::text IS NULL OR c.id = %s ORDER BY c.id""", (camera, camera))
    cam_ids = [c["id"] for c in cams]
    for c in cams:
        node(f"cam:{c['id']}", label=c["name"], group="camera", created=_iso(c["t"]), value=30,
             detail={"clips": c["clips"]})

    # Camera cards: each version is a step in learning the environment; regions hang off the camera.
    profiles = db.fetch_all("SELECT camera_id, version, card, created_at, valid_to FROM camera_profiles "
                            "WHERE camera_id = ANY(%s) ORDER BY camera_id, version", (cam_ids,))
    region_first: dict[tuple[str, str], datetime] = {}
    for p in profiles:
        cid = f"card:{p['camera_id']}:{p['version']}"
        node(cid, label=f"card v{p['version']}", group="card", created=_iso(p["created_at"]), retired=_iso(p["valid_to"]),
             value=8, detail={"scene": p["card"].get("scene_type"), "description": p["card"].get("description")})
        edge(f"cam:{p['camera_id']}", cid, "described by", p["created_at"], retired=p["valid_to"])
        if p["version"] > 1:
            edge(f"card:{p['camera_id']}:{p['version'] - 1}", cid, "refined into", p["created_at"])
        for r in p["card"].get("regions", []):
            key = (p["camera_id"], r["name"].lower())
            region_first.setdefault(key, p["created_at"])
    current_regions = {(p["camera_id"], r["name"].lower()): r for p in profiles if p["valid_to"] is None
                       for r in p["card"].get("regions", [])}
    for (cam, name), t in region_first.items():
        if (cam, name) not in current_regions:
            continue
        rid = f"region:{cam}:{name}"
        node(rid, label=name, group="region", created=_iso(t), value=10,
             detail={"camera": cam, "description": current_regions[(cam, name)].get("description")})
        edge(f"cam:{cam}", rid, "has region", t)

    # Actors (entity types that do something), actions and where actors are seen.
    actors = db.fetch_all(
        """SELECT e.camera_id, e.canonical_type AS t, count(DISTINCT e.chunk_id) AS n, min(e.started_at) AS first,
                  (array_agg(DISTINCT e.chunk_id ORDER BY e.chunk_id DESC))[1:%s] AS ex
           FROM observation_entities e JOIN observation_actions a ON a.chunk_id = e.chunk_id AND a.actor = e.ref
           WHERE e.camera_id = ANY(%s) AND e.canonical_type IS NOT NULL GROUP BY 1, 2""", (EXAMPLES, cam_ids))
    actor_total: dict[str, dict] = defaultdict(lambda: {"n": 0, "first": None, "ex": []})
    for a in actors:
        if a["n"] < min_clips:
            continue
        tot = actor_total[a["t"]]
        tot["n"] += a["n"]
        tot["first"] = min(filter(None, [tot["first"], a["first"]]))
        tot["ex"] += a["ex"]
    for t, tot in actor_total.items():
        node(f"actor:{t}", label=t, group="actor", created=_iso(tot["first"]), value=_size(tot["n"]), detail={"clips": tot["n"]})
        examples_wanted[f"actor:{t}"] = tot["ex"][:EXAMPLES]
    for a in actors:
        if a["n"] >= min_clips:
            edge(f"cam:{a['camera_id']}", f"actor:{a['t']}", "sees", a["first"], a["n"], label=str(a["n"]))

    verbs = db.fetch_all(
        """SELECT canonical_verb AS v, count(DISTINCT chunk_id) AS n, min(started_at) AS first,
                  (array_agg(DISTINCT chunk_id ORDER BY chunk_id DESC))[1:%s] AS ex
           FROM observation_actions WHERE camera_id = ANY(%s) AND canonical_verb IS NOT NULL
           GROUP BY 1 HAVING count(DISTINCT chunk_id) >= %s ORDER BY 2 DESC LIMIT %s""",
        (EXAMPLES, cam_ids, min_clips, MAX_ACTIONS))
    for v in verbs:
        node(f"action:{v['v']}", label=v["v"], group="action", created=_iso(v["first"]), value=_size(v["n"]),
             detail={"clips": v["n"]})
        examples_wanted[f"action:{v['v']}"] = v["ex"]
    for r in db.fetch_all(
            """SELECT e.canonical_type AS t, a.canonical_verb AS v, count(DISTINCT a.chunk_id) AS n, min(a.started_at) AS first
               FROM observation_actions a JOIN observation_entities e ON e.chunk_id = a.chunk_id AND e.ref = a.actor
               WHERE a.camera_id = ANY(%s) AND a.canonical_verb IS NOT NULL AND e.canonical_type IS NOT NULL
               GROUP BY 1, 2 HAVING count(DISTINCT a.chunk_id) >= %s""", (cam_ids, min_clips)):
        edge(f"actor:{r['t']}", f"action:{r['v']}", "does", r["first"], r["n"], label=str(r["n"]))
    for r in db.fetch_all(
            """SELECT e.camera_id, e.canonical_type AS t, e.canonical_location AS l, count(DISTINCT e.chunk_id) AS n,
                      min(e.started_at) AS first
               FROM observation_entities e JOIN observation_actions a ON a.chunk_id = e.chunk_id AND a.actor = e.ref
               WHERE e.camera_id = ANY(%s) AND e.canonical_location IS NOT NULL GROUP BY 1, 2, 3
               HAVING count(DISTINCT e.chunk_id) >= %s""", (cam_ids, min_clips)):
        edge(f"actor:{r['t']}", f"region:{r['camera_id']}:{r['l']}", "seen in", r["first"], r["n"], label=str(r["n"]))

    # Hour and day roll-ups.
    days = db.fetch_all("SELECT camera_id, period_start, created_at, summary, stats FROM summaries WHERE level = 'day' "
                        "AND camera_id = ANY(%s) ORDER BY period_start", (cam_ids,))
    tzs = {r["id"]: r["timezone"] for r in db.fetch_all("SELECT id, timezone FROM cameras")}
    from zoneinfo import ZoneInfo
    for d in days:
        local = d["period_start"].astimezone(ZoneInfo(tzs[d["camera_id"]]))
        did = f"day:{d['camera_id']}:{local:%Y-%m-%d}"
        node(did, label=f"{local:%a %d %b}", group="day", created=_iso(d["created_at"]), value=12,
             detail={"summary": d["summary"], "clips": d["stats"].get("chunks"), "active_min": round(d["stats"].get("active_s", 0) / 60)})
        edge(did, f"cam:{d['camera_id']}", "summarises", d["created_at"])
    hours = db.fetch_all(
        """SELECT camera_id, period_start, created_at, summary, stats FROM summaries WHERE level = 'hour' AND complete
           AND camera_id = ANY(%s) AND period_start > now() - interval '3 days' ORDER BY period_start""", (cam_ids,))
    for h in hours:
        local = h["period_start"].astimezone(ZoneInfo(tzs[h["camera_id"]]))
        hid = f"hour:{h['camera_id']}:{local:%Y-%m-%dT%H}"
        node(hid, label=f"{local:%H}:00", group="hour", created=_iso(h["created_at"]), value=_size(h["stats"].get("chunks", 0)),
             detail={"summary": h["summary"], "clips": h["stats"].get("chunks"), "active_min": round(h["stats"].get("active_s", 0) / 60)})
        edge(hid, f"day:{h['camera_id']}:{local:%Y-%m-%d}", "part of", h["created_at"])

    # Learned knowledge: patterns and rules, linked to what they talk about and the days they were learned from.
    items = db.fetch_all("SELECT * FROM knowledge_items WHERE camera_id = ANY(%s) AND status <> 'rejected' ORDER BY id",
                         (cam_ids,))
    concept_patterns = [(nid, re.compile(rf"\b{re.escape(n['label'].rstrip('s'))}(s|es|ing|ed)?\b", re.I))
                        for nid, n in nodes.items() if n["group"] in ("actor", "action")]
    for it in items:
        iid = f"item:{it['id']}"
        retired = it["updated_at"] if it["status"] == "retired" else None
        node(iid, label=(it["text"][:48] + "…") if len(it["text"]) > 48 else it["text"], group=it["kind"],
             created=_iso(it["first_seen"]), retired=_iso(retired), value=6 + 10 * (it["confidence"] or 0.5),
             detail={"text": it["text"], "status": it["status"], "source": it["source"], "time_scope": it["time_scope"],
                     "confidence": it["confidence"], "evidence": (it["evidence"] or {}).get("note"),
                     "last_confirmed": _iso(it["last_confirmed"])})
        edge(iid, f"cam:{it['camera_id']}", "about", it["first_seen"], retired=retired)
        text = it["text"].lower()
        for (cam, name) in current_regions:
            if cam == it["camera_id"] and name in text:
                edge(iid, f"region:{cam}:{name}", "mentions", it["first_seen"], retired=retired)
        for nid, rx in concept_patterns:
            if rx.search(text):
                edge(iid, nid, "mentions", it["first_seen"], retired=retired)
        for d in days:
            if d["camera_id"] == it["camera_id"] and d["period_start"] <= it["last_confirmed"]:
                local = d["period_start"].astimezone(ZoneInfo(tzs[d["camera_id"]]))
                edge(f"day:{d['camera_id']}:{local:%Y-%m-%d}", iid, "learned from", it["first_seen"], retired=retired)

    # Alerts and what operators taught the system through them.
    alerts = db.fetch_all("SELECT * FROM anomalies WHERE camera_id = ANY(%s) ORDER BY started_at", (cam_ids,))
    for a in alerts:
        aid = f"alert:{a['id']}"
        node(aid, label=a["category"] or a["reasons"][0]["signal"], group=f"alert_{a['status']}", created=_iso(a["created_at"]),
             value=10, detail={"status": a["status"], "severity": a["severity"], "explanation": a["explanation"],
                               "reasons": [r["explanation"] for r in a["reasons"]], "feedback": a["feedback"]})
        examples_wanted[aid] = [a["chunk_id"]]
        edge(aid, f"cam:{a['camera_id']}", "raised on", a["created_at"])
        for r in db.fetch_all(
                """SELECT DISTINCT e.canonical_type AS t FROM observation_entities e JOIN observation_actions x
                   ON x.chunk_id = e.chunk_id AND x.actor = e.ref WHERE e.chunk_id = %s""", (a["chunk_id"],)):
            edge(aid, f"actor:{r['t']}", "involves", a["created_at"])
    for it in items:
        an = (it["evidence"] or {}).get("anomaly_id")
        if an:
            edge(f"alert:{an}", f"item:{it['id']}", "taught", it["first_seen"])

    thumbs = _thumbs(sorted({c for ids in examples_wanted.values() for c in ids}))
    for nid, ids in examples_wanted.items():
        if nid in nodes:
            nodes[nid]["examples"] = [thumbs[c] for c in ids if c in thumbs]

    events = _events(cam_ids)
    times = [n["created"] for n in nodes.values() if n.get("created")]
    return {"nodes": list(nodes.values()), "edges": edges, "events": events,
            "range": {"start": min(times) if times else None, "end": datetime.now(timezone.utc).isoformat()}}


def _events(cam_ids: list[str]) -> list[dict]:
    rows = db.fetch_all(
        """SELECT created_at AS t, 'card' AS kind, camera_id, 'camera card v' || version || ' learned' AS text
               FROM camera_profiles WHERE camera_id = ANY(%(c)s)
           UNION ALL SELECT first_seen, 'item', camera_id, 'learned ' || kind || ': ' || left(text, 90)
               FROM knowledge_items WHERE camera_id = ANY(%(c)s) AND source = 'induced'
           UNION ALL SELECT updated_at, 'retired', camera_id, 'retired ' || kind || ': ' || left(text, 80)
               FROM knowledge_items WHERE camera_id = ANY(%(c)s) AND status = 'retired'
           UNION ALL SELECT created_at, 'operator', camera_id, 'operator added ' || kind || ': ' || left(text, 80)
               FROM knowledge_items WHERE camera_id = ANY(%(c)s) AND source <> 'induced'
           UNION ALL SELECT s.created_at, 'hour', s.camera_id, 'summarised ' || to_char(s.period_start AT TIME ZONE c.timezone,
                         'Dy HH24:00') || ' (' || (s.stats->>'chunks') || ' clips)'
               FROM summaries s JOIN cameras c ON c.id = s.camera_id
               WHERE s.camera_id = ANY(%(c)s) AND s.level = 'hour' AND s.complete
           UNION ALL SELECT created_at, 'alert', camera_id, 'alert ' || status || coalesce(': ' || category, '')
               FROM anomalies WHERE camera_id = ANY(%(c)s)
           UNION ALL SELECT min(created_at), 'vocab', NULL, count(*) || ' labels merged into ' || count(DISTINCT canonical)
                         || ' ' || kind || ' concepts'
               FROM vocabulary GROUP BY kind
           ORDER BY 1""", {"c": cam_ids})
    return [{"t": _iso(r["t"]), "kind": r["kind"], "camera_id": r["camera_id"], "text": r["text"]} for r in rows if r["t"]]


# ---- lineage ----------------------------------------------------------------------------------------

def lineage() -> dict:
    s = settings()
    models = load_models()
    jobs = db.fetch_all("SELECT stage, status, count(*) AS n, max(updated_at) FILTER (WHERE status = 'done') AS last_done "
                        "FROM jobs GROUP BY 1, 2")
    stages = {}
    for name, st in STAGES.items():
        rows = [j for j in jobs if j["stage"] == name]
        spec = models.get(st.model_role) if st.model_role else None
        stages[name] = {
            "counts": {j["status"]: j["n"] for j in rows},
            "last_done": _iso(max((j["last_done"] for j in rows if j["last_done"]), default=None)),
            "model_role": st.model_role,
            "model": spec.hf_model if spec else ("CPU ffmpeg" if name == "proxy" else None),
            "next": list(st.next) + (["verify"] if name == "score" else []),
        }
    counts = db.fetch_one(
        """SELECT (SELECT count(*) FROM chunks) AS chunks, (SELECT coalesce(sum(size_bytes), 0) FROM chunks) AS bytes,
                  (SELECT coalesce(sum(duration_s), 0) FROM chunks) AS seconds,
                  (SELECT count(*) FROM snapshots) AS snapshots,
                  (SELECT count(*) FROM observations) AS observations,
                  (SELECT count(*) FROM observation_entities) AS entities,
                  (SELECT count(*) FROM observation_actions) AS actions,
                  (SELECT count(*) FROM chunk_scores) AS scores,
                  (SELECT count(*) FROM anomalies) AS anomalies,
                  (SELECT count(*) FROM anomalies WHERE status = 'confirmed') AS confirmed,
                  (SELECT count(*) FROM vocabulary) AS vocab_labels,
                  (SELECT count(DISTINCT (kind, canonical)) FROM vocabulary) AS vocab_concepts,
                  (SELECT count(*) FROM summaries WHERE level = 'hour' AND complete) AS hours,
                  (SELECT count(*) FROM summaries WHERE level = 'day') AS days,
                  (SELECT count(*) FROM knowledge_items WHERE status IN ('learned', 'approved')) AS items,
                  (SELECT count(*) FROM knowledge_items WHERE status = 'retired') AS items_retired,
                  (SELECT count(*) FROM knowledge_pages) AS page_versions,
                  (SELECT count(*) FROM camera_profiles) AS card_versions,
                  (SELECT max(created_at) FROM chunks) AS last_chunk,
                  (SELECT max(created_at) FROM observations) AS last_observation,
                  (SELECT max(updated_at) FROM summaries) AS last_summary,
                  (SELECT max(updated_at) FROM knowledge_items) AS last_item,
                  (SELECT max(created_at) FROM knowledge_pages) AS last_page,
                  (SELECT max(created_at) FROM vocabulary) AS last_vocab""")
    qd = {}
    c = vectors.client()
    for kind in (vectors.CLIP_VIDEO, vectors.CLIP_TEXT, vectors.CLIP_DYNAMICS):
        name = vectors.collection_name(kind)
        qd[kind] = c.count(name, exact=False).count if c.collection_exists(name) else 0
    cams = db.fetch_all(
        """SELECT c.id, c.name, (SELECT row_to_json(x) FROM (SELECT started_at, last_seen_at, ended_at FROM stream_sessions s
                  WHERE s.camera_id = c.id ORDER BY started_at DESC LIMIT 1) x) AS session,
                  (SELECT count(*) FROM chunks k WHERE k.camera_id = c.id AND k.started_at > now() - interval '1 hour') AS clips_1h
           FROM cameras c ORDER BY c.id""")
    recent = db.fetch_all(
        """SELECT j.stage, j.chunk_id, k.camera_id, j.updated_at FROM jobs j JOIN chunks k ON k.id = j.chunk_id
           WHERE j.status = 'done' ORDER BY j.updated_at DESC LIMIT 12""")
    kb = db.fetch_one("SELECT value, updated_at FROM kv WHERE key = 'kb:last_tick'")
    return {
        "now": datetime.now(timezone.utc).isoformat(),
        "cameras": [{**cm, "online": bool(cm["session"] and not cm["session"].get("ended_at"))} for cm in cams],
        "stages": stages,
        "stores": {**{k: (_iso(v) if isinstance(v, datetime) else v) for k, v in counts.items()}, "qdrant": qd},
        "recent": [{**r, "updated_at": _iso(r["updated_at"])} for r in recent],
        "kb_tick": {"at": _iso(kb["updated_at"]), **(kb["value"] or {})} if kb else None,
    }
