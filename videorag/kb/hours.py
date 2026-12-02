"""Hourly and daily roll-ups per camera: statistics (the unit baselines are built from) plus a written summary."""
from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import numpy as np

from videorag import db, inference
from videorag.config import model
from videorag.kb import slots

log = logging.getLogger(__name__)

HOUR = timedelta(hours=1)
SETTLE = timedelta(minutes=3)
WAIT_FOR_ANALYSIS = timedelta(minutes=30)
MAX_HOURS_PER_TICK = 8
SUMMARY_CHARS = 6000


def local_hour_start(t: datetime, tz: ZoneInfo) -> datetime:
    """Hour buckets follow the camera's local clock (IST is UTC+5:30, so UTC-aligned hours would run :30 to :30)."""
    return t.astimezone(tz).replace(minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def _online_s(camera_id: str, start: datetime, end: datetime) -> float:
    r = db.fetch_one(
        """SELECT coalesce(sum(extract(epoch FROM least(%(end)s,
                     CASE WHEN ended_at IS NULL AND last_seen_at > now() - interval '2 minutes' THEN now()
                          ELSE coalesce(ended_at, last_seen_at) END) - greatest(%(start)s, started_at))), 0) AS s
           FROM stream_sessions
           WHERE camera_id = %(cam)s AND started_at < %(end)s
             AND coalesce(ended_at, last_seen_at) > %(start)s""",
        {"cam": camera_id, "start": start, "end": end})
    return max(float(r["s"] or 0), 0.0)


def hour_stats(camera_id: str, start: datetime) -> tuple[dict, list[dict]]:
    end = start + HOUR
    chunks = db.fetch_all(
        """SELECT k.id, k.started_at, k.ended_at, k.duration_s, k.motion_mean, k.motion_peak, k.motion_grid,
                  o.summary, o.motion_source, o.unusual_count, o.activity_level
           FROM chunks k LEFT JOIN observations o ON o.chunk_id = k.id
           WHERE k.camera_id = %s AND k.started_at >= %s AND k.started_at < %s ORDER BY k.started_at""",
        (camera_id, start, end))
    ids = [c["id"] for c in chunks]
    ents = db.fetch_all("SELECT chunk_id, canonical_type, canonical_location, count FROM observation_entities "
                        "WHERE chunk_id = ANY(%s) AND canonical_type IS NOT NULL", (ids,)) if ids else []
    acts = db.fetch_all("SELECT chunk_id, canonical_verb FROM observation_actions "
                        "WHERE chunk_id = ANY(%s) AND canonical_verb IS NOT NULL", (ids,)) if ids else []

    active_s, weights, grids = 0.0, [], []
    for c in chunks:
        overlap = (min(c["ended_at"], end) - max(c["started_at"], start)).total_seconds()
        active_s += max(overlap, 0)
        weights.append(c["duration_s"])
        grids.append(np.array(c["motion_grid"]))
    entity_chunks, verb_chunks, type_region = Counter(), Counter(), Counter()
    people_per_chunk: dict[int, int] = {}
    for e in ents:
        entity_chunks[(e["chunk_id"], e["canonical_type"])] = 1
        if e["canonical_location"]:
            type_region[(e["chunk_id"], f"{e['canonical_type']}@{e['canonical_location']}")] = 1
        if e["canonical_type"] == "person":
            people_per_chunk[e["chunk_id"]] = people_per_chunk.get(e["chunk_id"], 0) + (e["count"] or 1)
    for a in acts:
        verb_chunks[(a["chunk_id"], a["canonical_verb"])] = 1

    def per_label(counter: Counter) -> dict[str, int]:
        out: Counter = Counter()
        for (_, label) in counter:
            out[label] += 1
        return dict(out.most_common())

    w = np.array(weights) if weights else np.array([])
    stats = {
        "chunks": len(chunks),
        "analysed": sum(1 for c in chunks if c["summary"] is not None),
        "active_s": round(active_s, 1),
        "motion_mean": round(float(np.average([c["motion_mean"] for c in chunks], weights=w)), 5) if chunks else 0.0,
        "motion_peak": round(max((c["motion_peak"] for c in chunks), default=0.0), 5),
        "motion_grid": np.round(np.average(np.stack(grids), axis=0, weights=w), 4).tolist() if chunks else None,
        "entities": per_label(entity_chunks),
        "verbs": per_label(verb_chunks),
        "type_region": per_label(type_region),
        "max_people": max(people_per_chunk.values(), default=0),
        "motion_sources": dict(Counter(c["motion_source"] for c in chunks if c["motion_source"])),
        "unusual_chunks": sum(1 for c in chunks if (c["unusual_count"] or 0) > 0),
    }
    return stats, chunks


def _sample_lines(lines: list[str], budget: int) -> list[str]:
    if sum(len(l) + 1 for l in lines) <= budget:
        return lines
    avg = sum(len(l) + 1 for l in lines) / len(lines)
    n = max(int(budget / avg), 1)
    step = len(lines) / n
    return [lines[int(i * step)] for i in range(n)]


def _llm_summary(prompt: str) -> tuple[str | None, str | None]:
    role = inference.chat_model_role()
    if model(role) is None:
        return None, None
    out = inference.chat(role, [{"role": "user", "content": prompt}], temperature=0.2, max_tokens=500)
    return out["content"].strip(), out["model"]


def summarize_hour(camera: dict, start: datetime, stats: dict, chunks: list[dict], online_s: float) -> tuple[str, str | None]:
    tz = ZoneInfo(camera["timezone"])
    if online_s < 60:
        return "Camera offline for this hour.", None
    if not chunks:
        return "No motion recorded.", None
    lines = [f"{c['started_at'].astimezone(tz):%H:%M:%S} ({c['duration_s']:.0f}s): {c['summary']}"
             for c in chunks if c["summary"]]
    if not lines:
        return f"{len(chunks)} motion clips recorded, not analysed yet.", None
    lines = _sample_lines(lines, SUMMARY_CHARS)
    local = start.astimezone(tz)
    prompt = (f"Camera: {camera['name']}. Hour: {local:%A %d %b %Y, %H:00}-{(local + HOUR):%H:00} local.\n"
              f"Motion was recorded for {stats['active_s'] / 60:.0f} of {online_s / 60:.0f} online minutes. "
              f"Clip descriptions in order:\n" + "\n".join(lines) +
              "\n\nWrite a 2-4 sentence summary of this hour for a security log: how busy it was, who was there "
              "(by visible appearance, never names), what they mainly did and where, and anything out of the "
              "ordinary. Plain prose, no lists, no speculation.")
    text, m = _llm_summary(prompt)
    return text or "; ".join(lines[:3]), m


def _upsert(camera_id: str, level: str, start: datetime, end: datetime, slot: str | None, online_s: float,
            stats: dict, summary: str | None, model_name: str | None, complete: bool) -> None:
    db.execute(
        """INSERT INTO summaries (camera_id, level, period_start, period_end, slot, online_s, stats, summary, model, complete)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (camera_id, level, period_start) DO UPDATE SET period_end = EXCLUDED.period_end,
               slot = EXCLUDED.slot, online_s = EXCLUDED.online_s, stats = EXCLUDED.stats, summary = EXCLUDED.summary,
               model = EXCLUDED.model, complete = EXCLUDED.complete, updated_at = now()""",
        (camera_id, level, start, end, slot, online_s, db.Jsonb(stats), summary, model_name, complete))


def consolidate_hours(now: datetime | None = None) -> list[tuple[str, datetime]]:
    """Roll up every finished hour that has no complete summary yet. Waits (up to WAIT_FOR_ANALYSIS) for the
    hour's chunks to be analysed so the summary reflects them."""
    now = now or datetime.now(timezone.utc)
    done = []
    for cam in db.fetch_all("SELECT * FROM cameras WHERE enabled"):
        first = db.fetch_one("SELECT least((SELECT min(started_at) FROM stream_sessions WHERE camera_id = %(c)s),"
                             " (SELECT min(started_at) FROM chunks WHERE camera_id = %(c)s)) AS t", {"c": cam["id"]})["t"]
        if first is None:
            continue
        last = db.fetch_one("SELECT max(period_start) AS t FROM summaries WHERE camera_id = %s AND level = 'hour' "
                            "AND complete", (cam["id"],))["t"]
        tz = ZoneInfo(cam["timezone"])
        hour = (last + HOUR) if last else local_hour_start(first, tz)
        n = 0
        while hour + HOUR + SETTLE <= now and n < MAX_HOURS_PER_TICK:
            online = _online_s(cam["id"], hour, hour + HOUR)
            stats, chunks = hour_stats(cam["id"], hour)
            pending = stats["chunks"] - stats["analysed"]
            if pending and now - (hour + HOUR) < WAIT_FOR_ANALYSIS:
                break
            summary, m = summarize_hour(cam, hour, stats, chunks, online)
            stats["online_s"] = round(online, 1)
            _upsert(cam["id"], "hour", hour, hour + HOUR, slots.slot_key(hour.astimezone(tz)), online, stats,
                    summary, m, True)
            done.append((cam["id"], hour))
            log.info("[%s] hour %s summarised (%d chunks)", cam["id"], hour.astimezone(tz).strftime("%d %b %H:00"),
                     stats["chunks"])
            hour += HOUR
            n += 1
    return done


def current_hour_snapshot(camera_id: str) -> None:
    """Keep a provisional row for the running hour so 'today so far' questions and the UI see it."""
    now = datetime.now(timezone.utc)
    cam = db.fetch_one("SELECT * FROM cameras WHERE id = %s", (camera_id,))
    start = local_hour_start(now, ZoneInfo(cam["timezone"]))
    db.execute("DELETE FROM summaries WHERE camera_id = %s AND level = 'hour' AND NOT complete AND period_start <> %s",
               (camera_id, start))
    stats, _ = hour_stats(camera_id, start)
    online = _online_s(camera_id, start, now)
    stats["online_s"] = round(online, 1)
    _upsert(camera_id, "hour", start, start + HOUR, slots.slot_key(start.astimezone(ZoneInfo(cam["timezone"]))),
            online, stats, None, None, False)


def refresh_day(camera_id: str, local_day: datetime) -> None:
    cam = db.fetch_one("SELECT * FROM cameras WHERE id = %s", (camera_id,))
    tz = ZoneInfo(cam["timezone"])
    day_start = local_day.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    day_end = day_start + timedelta(days=1)
    hours = db.fetch_all("SELECT * FROM summaries WHERE camera_id = %s AND level = 'hour' AND complete "
                         "AND period_start >= %s AND period_start < %s ORDER BY period_start",
                         (camera_id, day_start, day_end))
    if not hours:
        return
    agg: dict = {"hours": len(hours), "online_s": round(sum(h["online_s"] for h in hours), 1),
                 "active_s": round(sum(h["stats"]["active_s"] for h in hours), 1),
                 "chunks": sum(h["stats"]["chunks"] for h in hours),
                 "max_people": max(h["stats"].get("max_people", 0) for h in hours),
                 "busiest_hour": None, "entities": Counter(), "verbs": Counter()}
    busiest = max(hours, key=lambda h: h["stats"]["active_s"])
    agg["busiest_hour"] = busiest["period_start"].astimezone(tz).strftime("%H:00") if busiest["stats"]["active_s"] else None
    for h in hours:
        agg["entities"].update(h["stats"].get("entities", {}))
        agg["verbs"].update(h["stats"].get("verbs", {}))
    agg["entities"], agg["verbs"] = dict(agg["entities"].most_common(15)), dict(agg["verbs"].most_common(15))
    active = [h for h in hours if h["stats"]["chunks"]]
    lines = [f"{h['period_start'].astimezone(tz):%H:00}: {h['summary']}" for h in active if h["summary"]]
    complete = datetime.now(timezone.utc) >= day_end + SETTLE
    summary, m = None, None
    if lines:
        prompt = (f"Camera: {cam['name']}. Day: {day_start:%A %d %B %Y}{'' if complete else ' (so far)'}.\n"
                  f"Hourly log:\n" + "\n".join(_sample_lines(lines, SUMMARY_CHARS)) +
                  "\n\nWrite a 3-5 sentence summary of this day for a security log: when activity started and "
                  "ended, the busiest periods, what normally went on, and anything out of the ordinary. Plain prose.")
        summary, m = _llm_summary(prompt)
    elif agg["online_s"]:
        summary = "No motion recorded all day."
    _upsert(camera_id, "day", day_start, day_end, None, agg["online_s"], agg, summary, m, complete)
