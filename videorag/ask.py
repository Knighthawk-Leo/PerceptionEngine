"""Natural-language question answering: plan -> retrieve -> VLM watches the best clips -> cited answer."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from videorag import db, inference
from videorag.config import settings
from videorag.inference import ModelError
from videorag.search import hydrate, search

log = logging.getLogger(__name__)

TIMELINE_LIMIT = 400
TIMELINE_CHARS = 6000
TIMELINE_MAX_WINDOW = timedelta(hours=2)
KNOWLEDGE_CHARS = 2200
SUMMARY_CHARS = 3500
ALERT_CHARS = 1000
WATCH_TOP = 3

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "search_query": {"type": "string"},
        "camera_ids": {"type": "array", "items": {"type": "string"}},
        "start_local": {"type": "string"},
        "end_local": {"type": "string"},
        "intent": {"enum": ["find", "describe_period", "count", "is_it_normal", "other"]},
    },
    "required": ["search_query", "camera_ids", "start_local", "end_local", "intent"],
}

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "object", "properties": {
            "chunk_id": {"type": "integer"}, "why": {"type": "string"}}, "required": ["chunk_id", "why"]}},
        "confidence": {"enum": ["low", "medium", "high"]},
    },
    "required": ["answer", "citations", "confidence"],
}


def _cameras() -> list[dict]:
    return db.fetch_all(
        """SELECT c.id, c.name, c.timezone, p.card_text FROM cameras c
           LEFT JOIN camera_profiles p ON p.camera_id = c.id AND p.valid_to IS NULL
           WHERE c.enabled ORDER BY c.id""")


def plan(question: str, cams: list[dict], tz: ZoneInfo) -> dict:
    now = datetime.now(tz)
    cam_lines = "\n".join(f"- {c['id']}: {c['name']}" + (f" — {c['card_text'][:300]}" if c["card_text"] else "")
                          for c in cams)
    msg = (f"Current local time: {now:%A %d %B %Y %H:%M} ({tz.key}).\nCameras:\n{cam_lines}\n\n"
           f"Question: {question}\n\n"
           "Turn the question into a retrieval plan. search_query: a short visual description of what to look for "
           "(no time words). camera_ids: only if the question names or clearly implies cameras, else empty. "
           "start_local/end_local: ISO local datetimes 'YYYY-MM-DDTHH:MM' if the question implies a time window "
           "(e.g. 'this morning', 'yesterday after 6pm'), else empty strings.")
    out = inference.chat(inference.chat_model_role(), [{"role": "user", "content": msg}],
                         schema=PLAN_SCHEMA, schema_name="plan", max_tokens=400)
    return out["json"]


def _parse_local(value: str, tz: ZoneInfo) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt


def _timeline(cameras: list[str] | None, start: datetime | None, end: datetime | None) -> list[dict]:
    if not start:
        return []
    end = end or datetime.now(timezone.utc)
    return db.fetch_all(
        """SELECT o.chunk_id, o.camera_id, o.started_at, o.summary, o.activity_level, o.unusual_count
           FROM observations o
           WHERE o.started_at BETWEEN %s AND %s AND (%s::text[] IS NULL OR o.camera_id = ANY(%s))
             AND o.motion_source <> 'none'
           ORDER BY o.started_at LIMIT %s""",
        (start, end, cameras or None, cameras or None, TIMELINE_LIMIT))


def _fit(rows: list[str], keep: list[bool], budget: int) -> list[str]:
    """Keep flagged rows, then evenly spaced others, in order, within a character budget."""
    if sum(len(r) + 1 for r in rows) <= budget:
        return rows
    chosen = {i for i, k in enumerate(keep) if k}
    used = sum(len(rows[i]) + 1 for i in chosen)
    others = [i for i in range(len(rows)) if i not in chosen]
    avg = max(sum(len(rows[i]) + 1 for i in others) / max(len(others), 1), 1)
    n = max(int((budget - used) / avg), 0)
    if n and others:
        step = len(others) / n if n < len(others) else 1
        chosen |= {others[min(int(k * step), len(others) - 1)] for k in range(min(n, len(others)))}
    return [rows[i] for i in sorted(chosen)]


def _knowledge(cam_ids: list[str], budget: int) -> list[str]:
    """Hindsight-style: what is already known about these cameras comes first."""
    from videorag.normality import learning_status
    out, used = [], 0
    for cid in cam_ids:
        st = learning_status(cid)
        out.append(f"{cid}: knowledge from {st['online_hours']} online hours over {st['days']} day(s)"
                   + (" (still learning, low confidence)" if st["learning"] else ""))
        for it in db.fetch_all(
                """SELECT kind, text, time_scope, status, source FROM knowledge_items WHERE camera_id = %s
                   AND status IN ('approved', 'learned') ORDER BY status = 'approved' DESC, source <> 'induced' DESC,
                   confidence DESC NULLS LAST""", (cid,)):
            tag = "operator" if it["source"] != "induced" or it["status"] == "approved" else "learned"
            line = f"  - [{it['kind']}, {tag}] {it['text']}" + (f" ({it['time_scope']})" if it["time_scope"] else "")
            if used + len(line) > budget:
                break
            out.append(line)
            used += len(line)
    return out


def _summaries(cam_ids: list[str], start: datetime | None, end: datetime | None, tz: ZoneInfo, budget: int) -> list[str]:
    if not start:
        return []
    end = end or datetime.now(timezone.utc)
    level = "day" if end - start > timedelta(days=2) else "hour"
    rows = db.fetch_all(
        """SELECT camera_id, period_start, summary FROM summaries WHERE level = %s AND camera_id = ANY(%s)
           AND period_start < %s AND period_end > %s AND summary IS NOT NULL ORDER BY period_start, camera_id""",
        (level, cam_ids, end, start))
    lines = [f"{r['camera_id']} {r['period_start'].astimezone(tz):%a %d %b{' %H:00' if level == 'hour' else ''}}: "
             f"{r['summary']}" for r in rows]
    return _fit(lines, [False] * len(lines), budget)


def _alerts(cam_ids: list[str], start: datetime | None, end: datetime | None, tz: ZoneInfo, budget: int) -> list[str]:
    rows = db.fetch_all(
        """SELECT chunk_id, camera_id, started_at, status, severity, category, explanation, feedback FROM anomalies
           WHERE camera_id = ANY(%s) AND status IN ('confirmed', 'review')
             AND (%s::timestamptz IS NULL OR started_at >= %s) AND (%s::timestamptz IS NULL OR started_at <= %s)
           ORDER BY started_at DESC LIMIT 20""", (cam_ids, start, start, end, end))
    lines = [f"[chunk {r['chunk_id']}] {r['camera_id']} {r['started_at'].astimezone(tz):%a %d %b %H:%M} "
             f"{r['status']} {r['severity'] or ''} {r['category'] or ''}: {r['explanation']}"
             + (f" (operator: {r['feedback']})" if r["feedback"] else "") for r in rows]
    return _fit(lines, [False] * len(lines), budget)


def ask(question: str, cameras: list[str] | None = None) -> dict:
    cams = _cameras()
    tz = ZoneInfo(cams[0]["timezone"]) if cams else ZoneInfo("UTC")
    p = plan(question, cams, tz)
    cam_ids = cameras or [c for c in p.get("camera_ids", []) if c in {x["id"] for x in cams}] or None
    start, end = _parse_local(p.get("start_local", ""), tz), _parse_local(p.get("end_local", ""), tz)

    found = search(p["search_query"] or question, cam_ids, start, end, limit=8)
    hits = found["hits"]
    scope = cam_ids or [c["id"] for c in cams]
    short_window = start is not None and (end or datetime.now(timezone.utc)) - start <= TIMELINE_MAX_WINDOW
    timeline = _timeline(cam_ids, start, end) if short_window else []
    timeline_ids = [t["chunk_id"] for t in timeline]
    info = hydrate(list({*timeline_ids, *[h["chunk_id"] for h in hits]}))

    lines = []
    knowledge = _knowledge(scope, KNOWLEDGE_CHARS)
    if knowledge:
        lines += ["Knowledge base (what is normal / abnormal for these cameras):"] + knowledge + [""]
    alerts = _alerts(scope, start, end, tz, ALERT_CHARS)
    if alerts:
        lines += ["Alerts raised by the anomaly system:"] + alerts + [""]
    if not short_window:
        summ = _summaries(scope, start, end, tz, SUMMARY_CHARS)
        if summ:
            lines += ["Summaries of the requested period:"] + summ + [""]
    lines.append("Retrieved clips (best first):")
    for h in hits:
        lines.append(f"[chunk {h['chunk_id']}] {h['camera_name']} {h['local_time']} ({h['duration_s']}s): {h['summary'] or '(not analysed yet)'}")
    if timeline:
        rows = [f"[chunk {t['chunk_id']}] {t['camera_id']} {t['started_at'].astimezone(tz):%a %H:%M:%S}"
                f"{' (flagged unusual)' if t['unusual_count'] else ''}: {t['summary']}" for t in timeline]
        kept = _fit(rows, [bool(t["unusual_count"]) for t in timeline], TIMELINE_CHARS)
        note = "" if len(kept) == len(rows) else f" ({len(kept)} of {len(rows)} shown, evenly spaced, all flagged ones kept)"
        lines.append(f"\nEverything recorded in the requested window, chronological{note}:")
        lines += kept
    context = "\n".join(lines)

    watch = [h for h in hits if info.get(h["chunk_id"], {}).get("_small_path")][:WATCH_TOP]
    s = settings()
    text = (f"Current local time: {datetime.now(tz):%A %d %B %Y %H:%M}.\nQuestion: {question}\n\n{context}\n\n"
            f"The attached videos are, in order: {', '.join(f'chunk {h['chunk_id']}' for h in watch) or 'none'}. "
            "Answer from what the videos and descriptions actually show. List every chunk id your answer relies on "
            "in citations. If the evidence does not answer the question, say so plainly. When the answer rests on the "
            "knowledge base (what is normal), say how much data that knowledge comes from, and if the camera is still "
            "learning, say so and keep confidence low or medium.")
    system = ("You answer questions about CCTV footage using only the knowledge base, summaries, clips and descriptions "
              "provided. For questions about what is normal, rely on the knowledge base and say how much data it is "
              "based on. Times burned into the video image may be wrong; use the times given in the text.")

    def _call(n_videos: int) -> dict:
        content = [inference.video_part(Path(s.abs(info[h["chunk_id"]]["_small_path"]))) for h in watch[:n_videos]]
        content.append({"type": "text", "text": text})
        return inference.chat("vlm_fast", [{"role": "system", "content": system}, {"role": "user", "content": content}],
                              schema=ANSWER_SCHEMA, schema_name="answer", max_tokens=1500)

    try:
        out = _call(len(watch))
    except ModelError as e:
        if "HTTP 4" not in str(e) or len(watch) <= 1:
            raise
        log.warning("multi-video answer rejected, retrying with one clip: %s", e)
        out = _call(1)

    ans = out["json"]
    seen: set[int] = set()
    cited = []
    for c in ans.get("citations", []):
        cid = c.get("chunk_id")
        if cid in info and cid not in seen:
            seen.add(cid)
            cited.append(c)
    return {
        "question": question,
        "answer": ans.get("answer", ""),
        "confidence": ans.get("confidence", "low"),
        "citations": [{**{k: v for k, v in info[c["chunk_id"]].items() if not k.startswith("_")}, "why": c["why"]}
                      for c in cited],
        "plan": {**p, "applied_cameras": cam_ids, "applied_start": start.isoformat() if start else None,
                 "applied_end": end.isoformat() if end else None},
        "watched": [h["chunk_id"] for h in watch],
        "search": {k: v for k, v in found.items() if k != "hits"},
    }
