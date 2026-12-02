"""Renders each camera's knowledge page (markdown) from the database. Deterministic: no model calls. A new
version is stored only when the content changes; the latest is also written to data/kb/<camera>.md."""
from __future__ import annotations

import hashlib
import logging
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import median
from zoneinfo import ZoneInfo

from videorag import db
from videorag.config import settings
from videorag.kb import slots

log = logging.getLogger(__name__)


def _items(camera_id: str, kind: str) -> list[dict]:
    return db.fetch_all(
        """SELECT * FROM knowledge_items WHERE camera_id = %s AND kind = %s AND status IN ('approved', 'learned')
           ORDER BY status = 'approved' DESC, source <> 'induced' DESC, confidence DESC NULLS LAST, id""",
        (camera_id, kind))


def _item_line(it: dict, tz: ZoneInfo) -> str:
    who = "operator" if it["source"] != "induced" else ("approved" if it["status"] == "approved" else "learned")
    meta = [m for m in (it["time_scope"], f"confidence {it['confidence']:.1f}" if it["confidence"] is not None else None,
                        who, f"since {it['first_seen'].astimezone(tz):%d %b}") if m]
    note = (it["evidence"] or {}).get("note")
    return f"- {it['text']} _({'; '.join(meta)})_" + (f"\n  - evidence: {note}" if note else "") + f" `#{it['id']}`"


def _hour_table(camera_id: str, tz: ZoneInfo) -> list[str]:
    rows = db.fetch_all(
        """SELECT period_start, online_s, stats FROM summaries WHERE camera_id = %s AND level = 'hour' AND complete
             AND online_s >= 600 AND period_start > now() - interval '28 days'""", (camera_id,))
    if not rows:
        return ["_No complete hours yet._"]
    by = defaultdict(list)
    for r in rows:
        local = r["period_start"].astimezone(tz)
        by[(slots.day_type(local), local.hour)].append(r)
    out = ["| Day type | Hour | Hours observed | Motion share | Active min/h (median) | People in busiest clip (median) | Main actions |",
           "|---|---|---|---|---|---|---|"]
    for (dt, h) in sorted(by):
        rs = by[(dt, h)]
        active = [r for r in rs if r["stats"]["chunks"] > 0]
        verbs = Counter()
        for r in active:
            verbs.update(r["stats"].get("verbs", {}))
        out.append(f"| {dt} | {h:02d}:00 | {len(rs)} | {100 * len(active) / len(rs):.0f}% | "
                   f"{median([r['stats']['active_s'] / 60 for r in active]):.0f} | "
                   f"{median([r['stats'].get('max_people', 0) for r in active]):.0f} | "
                   f"{', '.join(v for v, _ in verbs.most_common(4))} |" if active else
                   f"| {dt} | {h:02d}:00 | {len(rs)} | 0% | 0 | 0 | — |")
    return out


def render(camera_id: str) -> str:
    from videorag.normality import learning_status
    cam = db.fetch_one("SELECT * FROM cameras WHERE id = %s", (camera_id,))
    tz = ZoneInfo(cam["timezone"])
    prof = db.fetch_one("SELECT * FROM camera_profiles WHERE camera_id = %s AND valid_to IS NULL", (camera_id,))
    status = learning_status(camera_id)
    md = [f"# {cam['name']} — knowledge page", "",
          f"_Built automatically from {status['online_hours']} online hours over {status['days']} day(s) of recordings._", ""]
    if status["learning"]:
        md += [f"> **Still learning:** {status['online_hours']} of {status['needed_hours']} online hours collected. "
               "Until then only clearly visible incidents raise alerts; statistical alerts start after that.", ""]

    md += ["## What this camera sees", ""]
    if prof:
        card = prof["card"]
        md += [f"**{card.get('scene_type', '').capitalize()}.** {card.get('description', '')}", "",
               "**Regions:** " + "; ".join(f"*{r['name']}* — {r.get('description', '')}" for r in card.get("regions", [])), ""]
        if card.get("known_motion_noise"):
            md += ["**Motion that means nothing:** " + ", ".join(card["known_motion_noise"]), ""]
        md += [f"_Camera card v{prof['version']}, {prof['created_at'].astimezone(tz):%d %b %H:%M}._", ""]
    else:
        md += ["_No camera card yet._", ""]

    for kind, title in (("pattern", "Normal routine"), ("rule", "What would be abnormal here")):
        items = _items(camera_id, kind)
        md += [f"## {title}", ""] + ([_item_line(i, tz) for i in items] or ["_Nothing learned yet._"]) + [""]

    md += ["## Activity by hour (last 28 days)", ""] + _hour_table(camera_id, tz) + [""]

    days = db.fetch_all("SELECT period_start, summary, stats, complete FROM summaries WHERE camera_id = %s AND level = 'day' "
                        "ORDER BY period_start DESC LIMIT 7", (camera_id,))
    md += ["## Recent days", ""]
    for d in days:
        st = d["stats"]
        md += [f"### {d['period_start'].astimezone(tz):%A %d %B %Y}{'' if d['complete'] else ' (so far)'}",
               f"{st.get('active_s', 0) / 60:.0f} min of motion in {st.get('online_s', 0) / 3600:.1f} online hours, "
               f"{st.get('chunks', 0)} clips, busiest {st.get('busiest_hour') or '—'}, up to {st.get('max_people', 0)} people in one clip.",
               "", d["summary"] or "_No summary._", ""]
    if not days:
        md += ["_No day summaries yet._", ""]

    alerts = db.fetch_all(
        """SELECT * FROM anomalies WHERE camera_id = %s AND status IN ('confirmed', 'review') OR
                  (camera_id = %s AND feedback IS NOT NULL) ORDER BY started_at DESC LIMIT 15""", (camera_id, camera_id))
    md += ["## Recent alerts", ""]
    for a in alerts:
        fb = f" — operator: **{a['feedback']}**" if a["feedback"] else ""
        md.append(f"- {a['started_at'].astimezone(tz):%a %d %b %H:%M} · {a['status']} · {a['severity'] or '-'} · "
                  f"{a['category'] or '-'}: {a['explanation'] or a['reasons'][0]['explanation']} (clip #{a['chunk_id']}){fb}")
    if not alerts:
        md.append("_None._")
    md.append("")

    vocab_rows = db.fetch_all(
        """SELECT 'actor' AS k, canonical_type AS v, count(DISTINCT chunk_id) AS n FROM observation_entities
           WHERE camera_id = %s AND canonical_type IS NOT NULL GROUP BY 2
           UNION ALL SELECT 'action', canonical_verb, count(DISTINCT chunk_id) FROM observation_actions
           WHERE camera_id = %s AND canonical_verb IS NOT NULL GROUP BY 2 ORDER BY 3 DESC""", (camera_id, camera_id))
    md += ["## Vocabulary", ""]
    for k in ("actor", "action"):
        top = [f"{r['v']} ({r['n']})" for r in vocab_rows if r["k"] == k][:15]
        md.append(f"- **{k}s:** " + (", ".join(top) or "—"))
    md.append("")
    return "\n".join(md)


def publish(camera_id: str) -> bool:
    md = render(camera_id)
    digest = hashlib.sha256(md.encode()).hexdigest()
    prev = db.fetch_one("SELECT version, markdown FROM knowledge_pages WHERE camera_id = %s ORDER BY version DESC LIMIT 1",
                        (camera_id,))
    if prev and hashlib.sha256(prev["markdown"].encode()).hexdigest() == digest:
        return False
    version = (prev["version"] if prev else 0) + 1
    db.execute("INSERT INTO knowledge_pages (camera_id, version, markdown) VALUES (%s, %s, %s)", (camera_id, version, md))
    out = settings().data_dir / "kb"
    out.mkdir(exist_ok=True)
    (out / f"{camera_id}.md").write_text(md)
    cams = db.fetch_all("SELECT id, name FROM cameras ORDER BY id")
    now = datetime.now(timezone.utc).astimezone(ZoneInfo(db.fetch_one("SELECT timezone FROM cameras LIMIT 1")["timezone"]))
    (out / "index.md").write_text("# VideoRAG knowledge base\n\n" + "\n".join(f"- [{c['name']}]({c['id']}.md)" for c in cams)
                                  + f"\n\n_Index updated {now:%d %b %Y %H:%M}._\n")
    log.info("[%s] knowledge page v%d published", camera_id, version)
    return True
