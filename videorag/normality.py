"""Normality model: score every analysed chunk against its camera's own history, verify candidates with the
deep VLM against retrieved normal clips, and learn from operator feedback."""
from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from qdrant_client.http import models as qm

from videorag import db, inference, vectors
from videorag.config import settings
from videorag.kb import slots, vocab

log = logging.getLogger(__name__)

VERSION = "score-v2"
HISTORY_DAYS = 28
MIN_ONLINE_HOURS = 24          # learning period per camera; until then only VLM flags raise candidates
MIN_SLOT_HOURS = 5             # an hour-level baseline needs this many past hours at a slot level
MIN_REF_SCORES = 50            # novelty is calibrated against at least this many past chunks
NEAR_EXCLUDE_S = 900           # neighbours within +-15 min are the same event, not history
KNN = 5
FEEDBACK_SIM = 0.92
GROUP_GAP_S = 180
THRESHOLDS = {"activity_time": 0.95, "rare_fact": 0.95, "dynamics_novelty": 0.99, "semantic_novelty": 0.99,
              "vlm_flag": 0.8, "camera_tamper": 0.85}
# Signals that may raise a candidate while a camera is still learning: they do not depend on hour-slot baselines.
LEARNING_OK = {"vlm_flag", "camera_tamper"}
EXTREME_NOVELTY = 0.995           # while learning, both novelty signals this high together raise a candidate
EXTREME_MIN_REFS = 200
TAMPER_SCORES = {"view_lost": 0.99, "large_occlusion": 0.9, "global_change": 0.9}
VIEW_SCORES = {"blocked": 0.99, "partly_blocked": 0.95, "moved_or_tilted": 0.95, "too_dark": 0.85}
SEVERITY_SCORE = {"low": 0.5, "medium": 0.85, "high": 0.97}


# ---- history ----------------------------------------------------------------------------------------

def _history(camera_id: str, before: datetime) -> list[dict]:
    return db.fetch_all(
        """SELECT period_start, online_s, stats FROM summaries
           WHERE camera_id = %s AND level = 'hour' AND complete AND online_s >= 600
             AND period_start < %s AND period_start >= %s ORDER BY period_start""",
        (camera_id, before, before - timedelta(days=HISTORY_DAYS)))


def _at_level(rows: list[dict], key: str, tz: ZoneInfo) -> list[dict]:
    return [r for r in rows if key in slots.keys_for(r["period_start"].astimezone(tz))]


def _pick(rows: list[dict], local: datetime, tz: ZoneInfo, need: int, active_only: bool) -> tuple[list[dict], str] | None:
    for key, desc in slots.levels(local):
        sel = _at_level(rows, key, tz)
        if active_only:
            sel = [r for r in sel if r["stats"]["chunks"] > 0]
        if len(sel) >= need:
            return sel, desc
    return None


def learning_status(camera_id: str) -> dict:
    r = db.fetch_one("SELECT coalesce(sum(online_s), 0) / 3600 AS h, count(DISTINCT date_trunc('day', period_start)) AS d "
                     "FROM summaries WHERE camera_id = %s AND level = 'hour' AND complete", (camera_id,))
    hours = float(r["h"])
    return {"online_hours": round(hours, 1), "days": r["d"], "needed_hours": MIN_ONLINE_HOURS,
            "learning": hours < MIN_ONLINE_HOURS}


# ---- signals ----------------------------------------------------------------------------------------

def _activity_time(rows, local, tz) -> dict | None:
    picked = _pick(rows, local, tz, MIN_SLOT_HOURS, active_only=False)
    if not picked:
        return None
    sel, desc = picked
    k = sum(1 for r in sel if r["stats"]["chunks"] > 0)
    p = (k + 0.5) / (len(sel) + 1)
    return {"value": round(p, 3), "score": round(1 - p, 3),
            "explanation": f"motion in {k} of {len(sel)} past hours {desc}"}


def _features(chunk_id: int) -> list[tuple[str, str, str]]:
    """(stats key, label, readable) for moving actors, their verbs and actor-in-region."""
    acts = db.fetch_all("SELECT actor, canonical_verb FROM observation_actions WHERE chunk_id = %s AND canonical_verb IS NOT NULL",
                        (chunk_id,))
    actors = {a["actor"] for a in acts}
    ents = db.fetch_all("SELECT ref, canonical_type, canonical_location FROM observation_entities "
                        "WHERE chunk_id = %s AND canonical_type IS NOT NULL", (chunk_id,))
    feats: set[tuple[str, str, str]] = set()
    for e in ents:
        if e["ref"] in actors:
            feats.add(("entities", e["canonical_type"], f"'{e['canonical_type']}'"))
            if e["canonical_location"]:
                feats.add(("type_region", f"{e['canonical_type']}@{e['canonical_location']}",
                           f"'{e['canonical_type']}' in '{e['canonical_location']}'"))
    for a in acts:
        feats.add(("verbs", a["canonical_verb"], f"action '{a['canonical_verb']}'"))
    return sorted(feats)


def _rare_fact(chunk_id: int, rows, local, tz) -> dict | None:
    picked = _pick(rows, local, tz, MIN_SLOT_HOURS, active_only=True)
    feats = _features(chunk_id)
    if not picked or not feats:
        return None
    sel, desc = picked
    all_active = [r for r in rows if r["stats"]["chunks"] > 0]
    worst = None
    for key, label, readable in feats:
        k = sum(1 for r in sel if label in r["stats"].get(key, {}))
        p = (k + 0.5) / (len(sel) + 1)
        if worst is None or p < worst[0]:
            ever = sum(1 for r in all_active if label in r["stats"].get(key, {}))
            worst = (p, readable, k, len(sel), ever)
    p, readable, k, n, ever = worst
    expl = f"{readable} seen in {k} of {n} active hours {desc}"
    if ever == 0:
        expl += f"; never before at this camera ({len(all_active)} active hours)"
    return {"value": round(p, 3), "score": round(1 - p, 3), "explanation": expl}


def _novelty(kind: str, chunk: dict) -> dict | None:
    name = vectors.collection_name(kind)
    c = vectors.client()
    if not c.collection_exists(name):
        return None
    got = c.retrieve(name, ids=[chunk["id"]], with_vectors=True)
    if not got:
        return None
    t = chunk["started_at"].timestamp()
    flt = qm.Filter(
        must=[qm.FieldCondition(key="camera_id", match=qm.MatchValue(value=chunk["camera_id"])),
              qm.FieldCondition(key="started_ts", range=qm.Range(gte=t - HISTORY_DAYS * 86400))],
        must_not=[qm.FieldCondition(key="started_ts", range=qm.Range(gte=t - NEAR_EXCLUDE_S, lte=t + NEAR_EXCLUDE_S))])
    hits = c.query_points(name, query=got[0].vector, limit=KNN, query_filter=flt).points
    if not hits:
        return None
    sim = float(np.mean([h.score for h in hits]))
    value = round(1 - sim, 4)
    sig_name = "dynamics_novelty" if kind == vectors.CLIP_DYNAMICS else "semantic_novelty"
    prior = db.fetch_all(
        f"""SELECT (signals->'{sig_name}'->>'value')::real AS v FROM chunk_scores
            WHERE camera_id = %s AND chunk_id <> %s AND started_at > %s AND signals ? '{sig_name}'
            ORDER BY started_at DESC LIMIT 2000""",
        (chunk["camera_id"], chunk["id"], chunk["started_at"] - timedelta(days=7)))
    vals = [r["v"] for r in prior if r["v"] is not None]
    pct = None
    if len(vals) >= MIN_REF_SCORES:
        pct = round(sum(1 for v in vals if v < value) / len(vals), 3)
    what = "motion pattern" if sig_name == "dynamics_novelty" else "described content"
    expl = f"{what} {value:.3f} from its {len(hits)} nearest past clips"
    expl += f" (more unusual than {pct:.0%} of recent clips)" if pct is not None else " (not calibrated yet)"
    return {"value": value, "score": pct, "explanation": expl, "neighbours": [h.id for h in hits], "refs": len(vals)}


def _vlm_flag(obs: dict) -> dict | None:
    flags = (obs["facts"] or {}).get("unusual", [])
    if not flags:
        return None
    top = max(flags, key=lambda f: SEVERITY_SCORE.get(f.get("severity"), 0))
    return {"value": top.get("severity"), "score": SEVERITY_SCORE.get(top.get("severity"), 0.5),
            "explanation": f"VLM flagged: {top.get('what')} ({top.get('why')})"}


def _camera_tamper(chunk: dict, obs: dict | None) -> dict | None:
    """The camera's own view was interfered with: recorder view events and/or the VLM's camera_view."""
    parts, best = [], 0.0
    for e in chunk.get("events") or []:
        sc = TAMPER_SCORES.get(e["kind"], 0.8)
        w = e.get("worst", {})
        how = {"view_lost": f"view lost (contrast x{w.get('contrast_ratio', '?')}, sharpness x{w.get('sharpness_ratio', '?')})",
               "large_occlusion": f"something close to the lens covered {round(100 * w.get('covered', 0))}% of the frame",
               "global_change": f"{round(100 * w.get('changed', 0))}% of the picture changed at once"}.get(e["kind"], e["kind"])
        parts.append(f"{how} at {e['start_s']:.0f}-{e['end_s']:.0f} s")
        best = max(best, sc)
    view = ((obs or {}).get("facts") or {}).get("camera_view")
    if view and view != "clear":
        note = ((obs or {}).get("facts") or {}).get("camera_view_note") or ""
        parts.append(f"VLM: camera view {view.replace('_', ' ')}{f' — {note}' if note else ''}")
        best = max(best, VIEW_SCORES.get(view, 0.85))
    if not parts:
        return None
    events = chunk.get("events") or []
    lighting = bool(obs) and obs["motion_source"] == "lighting_change"
    if events and all(e["kind"] == "global_change" for e in events) and (lighting or view == "clear"):
        best = min(best, 0.5)
        parts.append("probably a lighting change")
    return {"value": view or (chunk.get("events") or [{}])[0].get("kind"), "score": round(best, 3),
            "explanation": "; ".join(parts)}


def _feedback_match(chunk: dict) -> dict | None:
    """A chunk that looks like one an operator already marked normal is not raised again."""
    normal = [r["chunk_id"] for r in db.fetch_all(
        "SELECT chunk_id FROM anomalies WHERE camera_id = %s AND feedback = 'normal'", (chunk["camera_id"],))]
    if not normal:
        return None
    name = vectors.collection_name(vectors.CLIP_TEXT)
    c = vectors.client()
    got = c.retrieve(name, ids=[chunk["id"]], with_vectors=True) if c.collection_exists(name) else []
    if not got:
        return None
    hits = c.query_points(name, query=got[0].vector, limit=1, query_filter=qm.Filter(
        must=[qm.HasIdCondition(has_id=normal)])).points
    if hits and hits[0].score >= FEEDBACK_SIM:
        return {"chunk_id": hits[0].id, "similarity": round(hits[0].score, 3)}
    return None


# ---- score stage ------------------------------------------------------------------------------------

def score(chunk: dict) -> str:
    vocab.canonicalize_chunk(chunk["id"])
    cam = db.fetch_one("SELECT * FROM cameras WHERE id = %s", (chunk["camera_id"],))
    tz = ZoneInfo(cam["timezone"])
    local = chunk["started_at"].astimezone(tz)
    obs = db.fetch_one("SELECT * FROM observations WHERE chunk_id = %s", (chunk["id"],))
    from videorag.kb.hours import local_hour_start
    rows = _history(chunk["camera_id"], local_hour_start(chunk["started_at"], tz))
    status = learning_status(chunk["camera_id"])

    signals: dict[str, dict] = {}
    for name, fn in (("activity_time", lambda: _activity_time(rows, local, tz)),
                     ("rare_fact", lambda: _rare_fact(chunk["id"], rows, local, tz)),
                     ("dynamics_novelty", lambda: _novelty(vectors.CLIP_DYNAMICS, chunk)),
                     ("semantic_novelty", lambda: _novelty(vectors.CLIP_TEXT, chunk)),
                     ("vlm_flag", lambda: _vlm_flag(obs) if obs else None),
                     ("camera_tamper", lambda: _camera_tamper(chunk, obs))):
        try:
            s = fn()
        except Exception as e:
            log.warning("signal %s failed for chunk %s: %s", name, chunk["id"], e)
            s = None
        if s:
            signals[name] = s

    if obs and obs["motion_source"] in ("lighting_change", "camera_artifact", "display_or_screen", "none"):
        for k in ("activity_time", "dynamics_novelty", "semantic_novelty"):
            if k in signals:
                signals[k]["score"] = None
                signals[k]["explanation"] += " — ignored, motion was not a real event"

    triggered = {k: v for k, v in signals.items()
                 if v.get("score") is not None and v["score"] >= THRESHOLDS[k]
                 and (not status["learning"] or k in LEARNING_OK)}
    dyn, sem = signals.get("dynamics_novelty"), signals.get("semantic_novelty")
    if status["learning"] and dyn and sem and all(
            x.get("score") is not None and x["score"] >= EXTREME_NOVELTY and x.get("refs", 0) >= EXTREME_MIN_REFS
            for x in (dyn, sem)):
        # The hour-slot baselines need days, but a clip that is the most unusual one seen on this camera by both
        # what moved and what happened is worth a look now; the deep model verifies it before anyone is alerted.
        triggered.update(dynamics_novelty=dyn, semantic_novelty=sem)
    total = max((v["score"] for v in signals.values() if v.get("score") is not None), default=0.0)
    suppressed = _feedback_match(chunk) if triggered else None
    candidate = bool(triggered) and suppressed is None
    if suppressed:
        signals["feedback_suppressed"] = {"value": suppressed["similarity"], "score": None,
                                          "explanation": f"looks like chunk {suppressed['chunk_id']}, which an operator marked normal"}
    db.execute(
        """INSERT INTO chunk_scores (chunk_id, camera_id, started_at, slot, signals, score, learning, candidate, version)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (chunk_id) DO UPDATE SET slot = EXCLUDED.slot, signals = EXCLUDED.signals, score = EXCLUDED.score,
               learning = EXCLUDED.learning, candidate = EXCLUDED.candidate, version = EXCLUDED.version, created_at = now()""",
        (chunk["id"], chunk["camera_id"], chunk["started_at"], slots.slot_key(local), db.Jsonb(signals),
         round(total, 4), status["learning"], candidate, VERSION))
    if candidate:
        _raise(chunk, triggered, total)
    return VERSION


def _raise(chunk: dict, triggered: dict, total: float) -> None:
    reasons = sorted(({"signal": k, **v} for k, v in triggered.items()), key=lambda r: -r["score"])
    primary = reasons[0]["signal"]
    prev = db.fetch_one(
        """SELECT a.id, a.reasons FROM anomalies a JOIN chunks k ON k.id = a.chunk_id
           WHERE a.camera_id = %s AND a.chunk_id <> %s AND a.status IN ('candidate', 'confirmed', 'review')
             AND k.ended_at >= %s AND k.started_at <= %s ORDER BY a.started_at DESC LIMIT 1""",
        (chunk["camera_id"], chunk["id"], chunk["started_at"] - timedelta(seconds=GROUP_GAP_S), chunk["started_at"]))
    if prev and prev["reasons"] and prev["reasons"][0].get("signal") == primary:
        rs = prev["reasons"]
        rs[0].setdefault("also_chunks", []).append(chunk["id"])
        db.execute("UPDATE anomalies SET reasons = %s, updated_at = now() WHERE id = %s", (db.Jsonb(rs), prev["id"]))
        return
    db.execute(
        """INSERT INTO anomalies (chunk_id, camera_id, started_at, score, reasons, status)
           VALUES (%s, %s, %s, %s, %s, 'candidate')
           ON CONFLICT (chunk_id) DO UPDATE SET score = EXCLUDED.score, reasons = EXCLUDED.reasons,
               status = CASE WHEN anomalies.feedback IS NULL THEN 'candidate' ELSE anomalies.status END,
               updated_at = now()""",
        (chunk["id"], chunk["camera_id"], chunk["started_at"], round(total, 4), db.Jsonb(reasons)))
    db.execute("""INSERT INTO jobs (chunk_id, stage) VALUES (%s, 'verify')
                  ON CONFLICT (chunk_id, stage) DO UPDATE SET status = 'pending', attempts = 0, run_after = now()""",
               (chunk["id"],))


# ---- verify stage -----------------------------------------------------------------------------------

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "comparison": {"type": "string"},
        "verdict": {"enum": ["abnormal", "normal", "unclear"]},
        "severity": {"enum": ["low", "medium", "high"]},
        "category": {"type": "string"},
        "explanation": {"type": "string"},
        "difference_from_normal": {"type": "string"},
    },
    "required": ["comparison", "verdict", "severity", "category", "explanation", "difference_from_normal"],
}

VERIFY_SYSTEM = """You review possible anomalies from a fixed CCTV camera for a security operator. Video A is the clip the automatic system flagged. Any further videos are ordinary clips from the same camera at similar times, for comparison. Decide whether A shows something genuinely abnormal for this place — something an operator should look at — or ordinary activity that only looked statistically unusual. Judge only what is visible; you cannot know who is authorised. Times burned into the image may be wrong.
Start with `comparison`: what happens in A, what happens in the ordinary clips, and what concretely differs. Then decide."""


def _references(chunk: dict, limit: int = 2) -> list[int]:
    name = vectors.collection_name(vectors.CLIP_TEXT)
    c = vectors.client()
    if not c.collection_exists(name):
        return []
    got = c.retrieve(name, ids=[chunk["id"]], with_vectors=True)
    if not got:
        return []
    t = chunk["started_at"].timestamp()
    hits = c.query_points(name, query=got[0].vector, limit=12, query_filter=qm.Filter(
        must=[qm.FieldCondition(key="camera_id", match=qm.MatchValue(value=chunk["camera_id"]))],
        must_not=[qm.FieldCondition(key="started_ts", range=qm.Range(gte=t - 1800, lte=t + 1800))])).points
    ids = [h.id for h in hits]
    if not ids:
        return []
    ok = {r["chunk_id"] for r in db.fetch_all(
        """SELECT m.chunk_id FROM chunk_media m LEFT JOIN chunk_scores s ON s.chunk_id = m.chunk_id
           WHERE m.chunk_id = ANY(%s) AND m.small_path IS NOT NULL AND coalesce(s.candidate, false) = false""", (ids,))}
    return [i for i in ids if i in ok][:limit]


def _knowledge_text(camera_id: str, budget: int = 1800) -> str:
    items = db.fetch_all(
        """SELECT kind, text, time_scope, status, source FROM knowledge_items
           WHERE camera_id = %s AND status IN ('approved', 'learned') ORDER BY status = 'approved' DESC,
                 source = 'feedback' DESC, confidence DESC NULLS LAST""", (camera_id,))
    lines, used = [], 0
    for it in items:
        tag = "operator" if it["source"] in ("operator", "feedback") or it["status"] == "approved" else "learned"
        line = f"- [{it['kind']}, {tag}] {it['text']}" + (f" ({it['time_scope']})" if it["time_scope"] else "")
        if used + len(line) > budget:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def verify(chunk: dict) -> str:
    s = settings()
    a = db.fetch_one("SELECT * FROM anomalies WHERE chunk_id = %s", (chunk["id"],))
    if a is None:
        return "no-anomaly"
    cam = db.fetch_one("SELECT * FROM cameras WHERE id = %s", (chunk["camera_id"],))
    tz = ZoneInfo(cam["timezone"])
    card = db.fetch_one("SELECT card_text FROM camera_profiles WHERE camera_id = %s AND valid_to IS NULL", (cam["id"],))
    obs = db.fetch_one("SELECT summary FROM observations WHERE chunk_id = %s", (chunk["id"],))
    media = {r["chunk_id"]: r for r in db.fetch_all("SELECT chunk_id, small_path FROM chunk_media WHERE chunk_id = ANY(%s)",
                                                       ([chunk["id"]] + _references(chunk),))}
    refs = [i for i in media if i != chunk["id"]]
    if chunk["id"] not in media or not media[chunk["id"]]["small_path"]:
        raise RuntimeError("small rendition missing")
    ref_desc = {r["chunk_id"]: r for r in db.fetch_all(
        "SELECT o.chunk_id, o.summary, k.started_at FROM observations o JOIN chunks k ON k.id = o.chunk_id "
        "WHERE o.chunk_id = ANY(%s)", (refs,))}
    content: list[dict] = [{"type": "text", "text": "Video A (flagged):"},
                           inference.video_part(Path(s.abs(media[chunk["id"]]["small_path"])))]
    for n, rid in enumerate(refs):
        content += [{"type": "text", "text": f"Video {chr(66 + n)} (ordinary clip, "
                                             f"{ref_desc[rid]['started_at'].astimezone(tz):%a %H:%M}):"},
                    inference.video_part(Path(s.abs(media[rid]["small_path"])))]
    reasons = "\n".join(f"- {r['signal']}: {r['explanation']}" for r in a["reasons"])
    knowledge = _knowledge_text(cam["id"])
    text = (f"Camera: {cam['name']}. Video A starts {chunk['started_at'].astimezone(tz):%A %d %b %Y %H:%M:%S} local, "
            f"{chunk['duration_s']:.0f}s.\n"
            + (f"Camera card:\n{card['card_text']}\n" if card else "")
            + (f"What is known to be normal or abnormal here:\n{knowledge}\n" if knowledge else "")
            + f"Automatic description of video A: {obs['summary'] if obs else '(none)'}\n"
            f"Why the system flagged it:\n{reasons}\n\nGive your verdict.")
    content.append({"type": "text", "text": text})
    out = inference.chat("vlm_deep", [{"role": "system", "content": VERIFY_SYSTEM}, {"role": "user", "content": content}],
                         schema=VERDICT_SCHEMA, schema_name="verdict", temperature=0.2, max_tokens=1500)
    v = out["json"]
    status = {"abnormal": "confirmed", "normal": "dismissed"}.get(v.get("verdict"), "review")
    db.execute(
        """UPDATE anomalies SET status = CASE WHEN feedback IS NULL THEN %s ELSE status END, verdict = %s,
               severity = %s, category = %s, explanation = %s, references_ = %s, updated_at = now()
           WHERE id = %s""",
        (status, db.Jsonb(v), v.get("severity"), v.get("category"), v.get("explanation"), refs, a["id"]))
    log.info("anomaly %s (chunk %s) verified: %s / %s", a["id"], chunk["id"], v.get("verdict"), v.get("category"))
    return f"{out['model']}|verify-v1"


# ---- feedback ---------------------------------------------------------------------------------------

def feedback(anomaly_id: int, label: str, note: str | None = None) -> dict:
    if label not in ("real", "normal"):
        raise ValueError("label must be 'real' or 'normal'")
    a = db.fetch_one("SELECT a.*, o.summary FROM anomalies a LEFT JOIN observations o ON o.chunk_id = a.chunk_id "
                     "WHERE a.id = %s", (anomaly_id,))
    if a is None:
        raise KeyError(anomaly_id)
    tz = ZoneInfo(db.fetch_one("SELECT timezone FROM cameras WHERE id = %s", (a["camera_id"],))["timezone"])
    when = a["started_at"].astimezone(tz)
    status = "confirmed" if label == "real" else "dismissed"
    with db.conn() as c, c.transaction():
        c.execute("UPDATE anomalies SET feedback = %s, feedback_note = %s, feedback_at = now(), status = %s, "
                  "updated_at = now() WHERE id = %s", (label, note, status, anomaly_id))
        kind = "rule" if label == "real" else "pattern"
        prefix = "Abnormal per operator" if label == "real" else "Normal per operator"
        text = f"{prefix}: {a['summary'] or a['explanation'] or 'see clip'}" + (f" — {note}" if note else "")
        c.execute(
            """INSERT INTO knowledge_items (camera_id, kind, text, time_scope, confidence, evidence, status, source)
               VALUES (%s, %s, %s, %s, 1.0, %s, 'approved', 'feedback')""",
            (a["camera_id"], kind, text, f"{slots.day_type(when)} {slots.day_part(when.hour)}",
             db.Jsonb({"anomaly_id": anomaly_id, "chunk_id": a["chunk_id"]})))
    return {"anomaly_id": anomaly_id, "status": status}
