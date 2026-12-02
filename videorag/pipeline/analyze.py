"""VLM pass over one chunk: structured, open-vocabulary facts about what happened in it."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np

from videorag import db, inference
from videorag.config import settings

log = logging.getLogger(__name__)

PROMPT_VERSION = "analyze-v4"
PREVIOUS_CONTEXT_S = 120

_str = {"type": "string"}
_strs = {"type": "array", "items": _str}
_num = {"type": "number"}

# Under schema-constrained decoding, properties are generated in this order, so the model lists what it sees
# (entities, actions, scene) before it writes the summary and picks labels.
SCHEMA = {
    "type": "object",
    "properties": {
        "entities": {"type": "array", "items": {"type": "object", "properties": {
            "ref": _str, "type": _str, "count": {"type": "integer"}, "attributes": _strs, "location": _str,
            "box": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4},
            "first_seen_s": _num, "last_seen_s": _num},
            "required": ["ref", "type", "count", "attributes", "location", "box", "first_seen_s", "last_seen_s"]}},
        "actions": {"type": "array", "items": {"type": "object", "properties": {
            "actor": _str, "verb": _str, "object": _str, "from_location": _str, "to_location": _str,
            "start_s": _num, "end_s": _num, "description": _str},
            "required": ["actor", "verb", "object", "from_location", "to_location", "start_s", "end_s",
                         "description"]}},
        "scene": {"type": "object", "properties": {
            "lighting": {"enum": ["daylight", "artificial", "night_ir", "dark", "mixed"]},
            "state_notes": _strs},
            "required": ["lighting", "state_notes"]},
        "camera_view": {"enum": ["clear", "partly_blocked", "blocked", "moved_or_tilted", "too_dark"]},
        "camera_view_note": _str,
        "summary": _str,
        "motion_source": {"enum": ["people", "vehicles", "animals", "objects", "lighting_change", "display_or_screen",
                                   "camera_artifact", "weather", "mixed", "none"]},
        "activity_level": {"enum": ["none", "low", "medium", "high"]},
        "unusual": {"type": "array", "items": {"type": "object", "properties": {
            "what": _str, "why": _str, "severity": {"enum": ["low", "medium", "high"]}},
            "required": ["what", "why", "severity"]}},
        "tags": _strs,
    },
    "required": ["entities", "actions", "scene", "camera_view", "camera_view_note", "summary", "motion_source",
                 "activity_level", "unusual", "tags"],
}

SYSTEM = """You are the perception module of a knowledge base built from a fixed CCTV camera. You watch one clip that was recorded because motion was detected, and you report what happened in it as JSON.

Rules:
- Report events and changes, not the static background. Describe the room or street only where it matters to what happened.
- Use open vocabulary for entity types and verbs (person, delivery rider, forklift, cat, door, laptop...). Prefer short, common words.
- One entity per distinct thing or group; use count for groups of identical things. Give each a ref like "p1", "v1", "o1" and use that ref as the actor in actions.
- attributes: visible, identity-free descriptors (clothing colour, carried items, vehicle colour/type, posture). Never guess names, age, ethnicity or intent.
- location: a named region from the camera card when one fits, otherwise a plain position such as "left doorway" or "bottom-right desk".
- box: [x1, y1, x2, y2] in 0-1000 coordinates of the frame, where the entity is most clearly visible; [0,0,0,0] if not localisable.
- Times are seconds from the start of the clip.
- If nothing meaningful moved (flicker, lights, screen content, noise), keep entities and actions empty and say so in the summary.
- camera_view: was the camera's own view interfered with at any moment of the clip? partly_blocked or blocked: a hand, phone, paper, cloth or any object held or placed close to the lens, someone photographing or filming the camera up close, spray or smearing; moved_or_tilted: the view shifts as if the camera was turned or knocked; too_dark: the picture goes dark or washed out. camera_view_note: one short sentence saying what you saw (empty when clear). People simply walking under or past the camera are clear.
- motion_source: what actually caused the motion, consistent with the entities you listed (people moving -> "people").
- unusual: only events visible in this clip that would concern a security guard whoever the people are: a fall or someone lying on the floor, fighting or pushing, running in panic, smoke, fire, sparks or water leak, forcing or damaging a door or equipment, anyone reaching for, covering, blocking, photographing or filming the camera up close, spraying or turning it, someone hiding, an object left behind after its owner leaves, a person carrying out equipment in a hurried or concealed way. Do NOT flag people entering, leaving, walking, sitting, working, carrying ordinary items or using any room, untidiness, or anything that depends on whether someone is authorised — you cannot know that, and a separate system learns what is normal for each camera. Usually this list is empty.
- Any date or time burned into the video image may be wrong. Ignore it and use the time given in the request.
- Be literal. If unsure, say so in the description rather than inventing details."""


def _motion_hint(chunk: dict) -> str:
    tl = chunk["motion_timeline"] or []
    if not tl:
        return "No motion profile available."
    top = sorted(range(len(tl)), key=lambda i: tl[i], reverse=True)[:3]
    grid = np.array(chunk["motion_grid"] or [[0]])
    rows = np.array_split(np.arange(grid.shape[0]), 3)
    cols = np.array_split(np.arange(grid.shape[1]), 3)
    names = [["top-left", "top-centre", "top-right"], ["middle-left", "centre", "middle-right"],
             ["bottom-left", "bottom-centre", "bottom-right"]]
    zone = {names[i][j]: float(grid[np.ix_(r, c)].sum()) for i, r in enumerate(rows) for j, c in enumerate(cols)}
    total = sum(zone.values()) or 1.0
    where = [f"{k} ({v / total:.0%})" for k, v in sorted(zone.items(), key=lambda kv: -kv[1]) if v / total >= 0.15]
    return (f"Motion strongest around t={', '.join(f'{i}s' for i in sorted(top))}; "
            f"mostly in: {', '.join(where) or 'spread out'}. Mean motion {chunk['motion_mean']:.3f}, peak {chunk['motion_peak']:.3f}.")


def _context(chunk: dict, camera: dict, profile: dict | None) -> str:
    tz = ZoneInfo(camera["timezone"])
    start = chunk["started_at"].astimezone(tz)
    lines = [
        f"Camera: {camera['name']} (id {camera['id']}).",
        f"Clip start: {start:%A %d %B %Y, %H:%M:%S} local time ({camera['timezone']}). Duration: {chunk['duration_s']:.1f}s.",
        f"Motion detector: {_motion_hint(chunk)}",
    ]
    if profile:
        lines.append(f"Camera card (what this camera normally shows):\n{profile['card_text']}")
    prev = db.fetch_one(
        """SELECT o.summary, k.ended_at FROM chunks k JOIN observations o ON o.chunk_id = k.id
           WHERE k.camera_id = %s AND k.started_at < %s AND k.ended_at >= %s
           ORDER BY k.started_at DESC LIMIT 1""",
        (chunk["camera_id"], chunk["started_at"], chunk["started_at"] - timedelta(seconds=PREVIOUS_CONTEXT_S)))
    if prev:
        gap = (chunk["started_at"] - prev["ended_at"]).total_seconds()
        rel = "continues directly from" if gap <= 1 else f"follows {gap:.0f}s after"
        lines.append(f"This clip {rel} a previous clip in which: {prev['summary']}")
    return "\n".join(lines)


_CATEGORY_WORDS = {
    "people": ("person", "man", "woman", "people", "child", "boy", "girl", "staff", "worker", "guard", "visitor",
               "employee", "pedestrian", "individual", "rider", "driver"),
    "vehicles": ("car", "vehicle", "truck", "van", "bus", "bike", "bicycle", "motorcycle", "scooter", "forklift",
                 "trolley", "cart", "auto"),
    "animals": ("dog", "cat", "bird", "animal", "monkey", "cow", "rat", "pigeon"),
}


def _entity_category(entity_type: str) -> str:
    words = entity_type.lower().replace("-", " ").split()
    for cat, keys in _CATEGORY_WORDS.items():
        if any(w.rstrip("s") in keys or w in keys for w in words):
            return cat
    return "objects"


def reconcile(facts: dict) -> dict:
    """Constrained decoding occasionally picks an enum value that contradicts the entities the model itself
    listed (e.g. 'animals' for a person carrying a box). Derive motion_source from the moving entities when they
    disagree, and keep the model's choice for audit."""
    moving = {a.get("actor") for a in facts.get("actions", [])}
    ents = [e for e in facts.get("entities", []) if e.get("ref") in moving] or facts.get("entities", [])
    cats = {_entity_category(e.get("type", "")) for e in ents}
    if not cats:
        return facts
    derived = cats.pop() if len(cats) == 1 else "mixed"
    if facts.get("motion_source") != derived and not (facts.get("motion_source") == "mixed" and len(cats) >= 1):
        facts["motion_source_model"] = facts.get("motion_source")
        facts["motion_source"] = derived
    return facts


def _flatten(facts: dict) -> str:
    parts: list[str] = []
    for e in facts.get("entities", []):
        parts += [e.get("type", ""), " ".join(e.get("attributes", [])), e.get("location", "")]
    for a in facts.get("actions", []):
        parts += [a.get("verb", ""), a.get("object", ""), a.get("description", ""),
                  a.get("from_location", ""), a.get("to_location", "")]
    parts += facts.get("scene", {}).get("state_notes", [])
    for u in facts.get("unusual", []):
        parts += [u.get("what", ""), u.get("why", "")]
    parts += facts.get("tags", [])
    return " ".join(p for p in parts if p)


def run(chunk: dict) -> str:
    from pathlib import Path
    s = settings()
    camera = db.fetch_one("SELECT * FROM cameras WHERE id = %s", (chunk["camera_id"],))
    media = db.fetch_one("SELECT * FROM chunk_media WHERE chunk_id = %s", (chunk["id"],))
    if media is None:
        raise RuntimeError("proxy missing")
    profile = db.fetch_one(
        "SELECT * FROM camera_profiles WHERE camera_id = %s AND valid_to IS NULL ORDER BY version DESC LIMIT 1",
        (chunk["camera_id"],))
    proxy = s.abs(media["proxy_path"])
    messages = [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": [
            inference.video_part(Path(proxy)),
            {"type": "text", "text": _context(chunk, camera, profile) + "\n\nReport this clip as JSON."},
        ]},
    ]
    out = inference.chat("vlm_fast", messages, schema=SCHEMA, schema_name="clip_facts", max_tokens=3000)
    facts = reconcile(out["json"])
    _store(chunk, facts, out["model"], profile)
    return f"{out['model']}|{PROMPT_VERSION}"


def _store(chunk: dict, facts: dict, model_name: str, profile: dict | None) -> None:
    cid, cam, t0 = chunk["id"], chunk["camera_id"], chunk["started_at"]
    with db.conn() as c, c.transaction():
        c.execute("DELETE FROM observation_entities WHERE chunk_id = %s", (cid,))
        c.execute("DELETE FROM observation_actions WHERE chunk_id = %s", (cid,))
        c.execute(
            """INSERT INTO observations (chunk_id, camera_id, started_at, model, prompt_version, summary,
                   activity_level, motion_source, facts, facts_text, tags, unusual_count)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
               ON CONFLICT (chunk_id) DO UPDATE SET model = EXCLUDED.model, prompt_version = EXCLUDED.prompt_version,
                   summary = EXCLUDED.summary, activity_level = EXCLUDED.activity_level,
                   motion_source = EXCLUDED.motion_source, facts = EXCLUDED.facts, facts_text = EXCLUDED.facts_text,
                   tags = EXCLUDED.tags, unusual_count = EXCLUDED.unusual_count, created_at = now()""",
            (cid, cam, t0, model_name, PROMPT_VERSION, facts.get("summary", ""), facts.get("activity_level", "none"),
             facts.get("motion_source", "none"), db.Jsonb(facts), _flatten(facts),
             [t.lower() for t in facts.get("tags", [])][:30], len(facts.get("unusual", []))))
        for e in facts.get("entities", []):
            box = e.get("box") or None
            c.execute(
                """INSERT INTO observation_entities (chunk_id, camera_id, started_at, ref, type, count, attributes,
                       location, box, first_seen_s, last_seen_s) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (cid, cam, t0, e.get("ref", ""), e.get("type", "").lower(), max(int(e.get("count", 1)), 1),
                 e.get("attributes", []), e.get("location") or None,
                 box if box and any(box) else None, e.get("first_seen_s"), e.get("last_seen_s")))
        for a in facts.get("actions", []):
            c.execute(
                """INSERT INTO observation_actions (chunk_id, camera_id, started_at, actor, verb, object,
                       from_location, to_location, start_s, end_s, description)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (cid, cam, t0, a.get("actor", ""), a.get("verb", "").lower(), a.get("object") or None,
                 a.get("from_location") or None, a.get("to_location") or None, a.get("start_s"), a.get("end_s"),
                 a.get("description", "")))
        if profile:
            c.execute("UPDATE chunks SET profile_version = %s WHERE id = %s", (profile["version"], cid))
