"""Induces patterns (what normally happens) and rules (what would be abnormal) per camera from its statistics
and summaries, and keeps them consolidated: restated items are confirmed, unsupported learned items retired,
operator-approved or rejected items never touched."""
from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

from videorag import db, inference
from videorag.config import model
from videorag.kb import slots

log = logging.getLogger(__name__)

INDUCE_VERSION = "induce-v1"
SUMMARY_CHARS = 3500

ITEMS_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
        "kind": {"enum": ["pattern", "rule"]},
        "text": {"type": "string"},
        "time_scope": {"type": "string"},
        "confidence": {"type": "number"},
        "evidence": {"type": "string"},
        "keeps_id": {"type": "integer"},
    }, "required": ["kind", "text", "time_scope", "confidence", "evidence", "keeps_id"]}}},
    "required": ["items"],
}

SYSTEM = """You maintain the knowledge base of one fixed CCTV camera. From statistics and summaries of what it has recorded, write:
- patterns: what normally happens here, when and where (e.g. "On weekday afternoons 1-2 people usually work at the desk area").
- rules: specific, visually checkable things that would be abnormal for THIS camera given its patterns (e.g. "Anyone in the server room between 22:00 and 07:00", "A person lying on the floor").
Ground every item in the evidence given; state percentages or counts in `evidence`. confidence 0-1 reflects how much data supports it — little data means low confidence. Prefer 4-10 patterns and 3-8 rules. Never refer to identity, names or authorisation. If an existing item still holds, restate it (you may sharpen the wording) and set keeps_id to its id; otherwise keeps_id 0. Do not restate rejected items. Approved and operator items are fixed facts: stay consistent with them and do not duplicate them."""


def slot_profile(camera_id: str, tz: ZoneInfo, days: int = 28) -> tuple[str, dict]:
    rows = db.fetch_all(
        """SELECT period_start, online_s, stats FROM summaries WHERE camera_id = %s AND level = 'hour' AND complete
             AND online_s >= 600 AND period_start > now() - make_interval(days => %s) ORDER BY period_start""",
        (camera_id, days))
    groups: dict[str, list[dict]] = defaultdict(list)
    by_hour: dict[tuple[str, int], list[dict]] = defaultdict(list)
    for r in rows:
        local = r["period_start"].astimezone(tz)
        groups[f"{slots.day_type(local)} {slots.day_part(local.hour)}"].append(r)
        by_hour[(slots.day_type(local), local.hour)].append(r)

    def pct(n: int, d: int) -> str:
        return f"{100 * n / d:.0f}%" if d else "-"

    lines = []
    for name in sorted(groups, key=lambda g: (g.split()[0], [p for _, _, p in slots.DAY_PARTS].index(g.split()[1]))):
        rs = groups[name]
        active = [r for r in rs if r["stats"]["chunks"] > 0]
        ent, verb, place = Counter(), Counter(), Counter()
        for r in active:
            ent.update(set(r["stats"].get("entities", {})))
            verb.update(set(r["stats"].get("verbs", {})))
            place.update(set(r["stats"].get("type_region", {})))
        mins = [r["stats"]["active_s"] / 60 for r in active]
        people = [r["stats"].get("max_people", 0) for r in active]
        top = lambda c: ", ".join(f"{k} {pct(v, len(active))}" for k, v in c.most_common(6)) or "-"
        lines.append(
            f"{name}: {len(rs)} online hours over {len({r['period_start'].astimezone(tz).date() for r in rs})} day(s); "
            f"motion in {pct(len(active), len(rs))} of hours"
            + (f", median {median(mins):.0f} min of motion per hour, median {median(people):.0f} people visible in the "
                 f"busiest single clip of an hour (people passing through, not necessarily present together)" if active else "")
            + (f"\n  actors: {top(ent)}\n  actions: {top(verb)}\n  where: {top(place)}" if active else ""))
    hourly = []
    for dt in ("weekday", "weekend"):
        cells = [f"{h:02d}:{pct(sum(1 for r in by_hour[(dt, h)] if r['stats']['chunks'] > 0), len(by_hour[(dt, h)]))}"
                 for h in range(24) if by_hour[(dt, h)]]
        if cells:
            hourly.append(f"{dt} share of hours with motion: " + " ".join(cells))
    meta = {"online_hours": round(sum(r["online_s"] for r in rows) / 3600, 1),
            "days": len({r["period_start"].astimezone(tz).date() for r in rows}), "hour_rows": len(rows)}
    return "\n".join(lines + hourly), meta


def _summaries_text(camera_id: str, tz: ZoneInfo) -> str:
    days = db.fetch_all("SELECT period_start, summary FROM summaries WHERE camera_id = %s AND level = 'day' "
                        "AND summary IS NOT NULL ORDER BY period_start DESC LIMIT 7", (camera_id,))
    hours = db.fetch_all("SELECT period_start, summary FROM summaries WHERE camera_id = %s AND level = 'hour' AND complete "
                         "AND summary IS NOT NULL AND (stats->>'chunks')::int > 0 ORDER BY period_start DESC LIMIT 24",
                         (camera_id,))
    out, used = [], 0
    for r in days:
        line = f"Day {r['period_start'].astimezone(tz):%a %d %b}: {r['summary']}"
        out.append(line)
        used += len(line)
    for r in hours:
        line = f"{r['period_start'].astimezone(tz):%a %d %b %H:00}: {r['summary']}"
        if used + len(line) > SUMMARY_CHARS:
            break
        out.append(line)
        used += len(line)
    return "\n".join(out)


def induce(camera_id: str) -> dict:
    cam = db.fetch_one("SELECT * FROM cameras WHERE id = %s", (camera_id,))
    tz = ZoneInfo(cam["timezone"])
    profile_text, meta = slot_profile(camera_id, tz)
    if not meta["hour_rows"]:
        return {"camera_id": camera_id, "skipped": "no complete hours yet"}
    card = db.fetch_one("SELECT card_text FROM camera_profiles WHERE camera_id = %s AND valid_to IS NULL", (camera_id,))
    existing = db.fetch_all("SELECT id, kind, text, time_scope, status, source FROM knowledge_items "
                            "WHERE camera_id = %s AND status <> 'retired' ORDER BY id", (camera_id,))
    ex_lines = [f"#{e['id']} [{e['kind']}, {e['status']}{', operator' if e['source'] != 'induced' else ''}] {e['text']}"
                + (f" ({e['time_scope']})" if e["time_scope"] else "") for e in existing]
    prompt = (f"Camera: {cam['name']} (timezone {cam['timezone']}).\n"
              + (f"Camera card:\n{card['card_text']}\n\n" if card else "")
              + f"Data so far: {meta['online_hours']} online hours over {meta['days']} day(s).\n\n"
              f"Statistics by time of day:\n{profile_text}\n\n"
              f"Recent summaries:\n{_summaries_text(camera_id, tz) or '(none)'}\n\n"
              f"Existing knowledge items:\n" + ("\n".join(ex_lines) or "(none)") +
              "\n\nWrite the updated set of patterns and rules.")
    role = inference.chat_model_role()
    msgs = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]
    try:
        out = inference.chat(role, msgs, schema=ITEMS_SCHEMA, schema_name="knowledge", temperature=0.3, max_tokens=3500)
    except inference.ModelError as e:
        log.warning("[%s] induction with %s failed (%s), retrying with %s", camera_id, role, e, inference.chat_model_role())
        out = inference.chat(inference.chat_model_role(), msgs, schema=ITEMS_SCHEMA, schema_name="knowledge",
                             temperature=0.3, max_tokens=3000)
    items = out["json"].get("items", [])
    fixed = {e["id"] for e in existing if e["status"] in ("approved", "rejected") or e["source"] != "induced"}
    learned = {e["id"] for e in existing if e["id"] not in fixed}
    kept, added = set(), 0
    now = datetime.now(timezone.utc)
    with db.conn() as c, c.transaction():
        for it in items:
            text = (it.get("text") or "").strip()
            if not text:
                continue
            ev = {"note": it.get("evidence", ""), "online_hours": meta["online_hours"], "days": meta["days"],
                  "induced_by": out["model"], "version": INDUCE_VERSION}
            kid = it.get("keeps_id") or 0
            if kid in learned:
                c.execute("""UPDATE knowledge_items SET text = %s, time_scope = %s, confidence = %s, evidence = %s,
                                 last_confirmed = %s, updated_at = now() WHERE id = %s""",
                          (text, it.get("time_scope"), it.get("confidence"), db.Jsonb(ev), now, kid))
                kept.add(kid)
            elif kid in fixed:
                continue
            else:
                c.execute("""INSERT INTO knowledge_items (camera_id, kind, text, time_scope, confidence, evidence, source)
                             VALUES (%s, %s, %s, %s, %s, %s, 'induced')""",
                          (camera_id, it.get("kind", "pattern"), text, it.get("time_scope"), it.get("confidence"),
                           db.Jsonb(ev)))
                added += 1
        retired = learned - kept
        if retired:
            c.execute("UPDATE knowledge_items SET status = 'retired', updated_at = now() WHERE id = ANY(%s)",
                      (list(retired),))
        c.execute("INSERT INTO kv (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, "
                  "updated_at = now()", (f"induced:{camera_id}", db.Jsonb({"at": now.isoformat(), **meta})))
    log.info("[%s] knowledge induced: %d kept, %d added, %d retired", camera_id, len(kept), added, len(retired))
    return {"camera_id": camera_id, "kept": len(kept), "added": added, "retired": len(retired), "model": out["model"]}
