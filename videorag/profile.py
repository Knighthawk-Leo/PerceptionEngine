"""Camera card: what a camera looks at, learned from its own snapshots and recent activity.

Built automatically once a camera has snapshots, rebuilt on demand (`videorag profile <camera>`). Each rebuild
creates a new version and closes the previous one, so analyses can be traced to the card they were made with.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from videorag import db, inference, media
from videorag.config import model, settings

log = logging.getLogger(__name__)

PROFILE_VERSION = "profile-v1"
MAX_IMAGES = 6
REFRESH_HOURS = 12
ACTIVITY_CHARS = 3500

_str = {"type": "string"}
SCHEMA = {
    "type": "object",
    "properties": {
        "scene_type": _str,
        "description": _str,
        "regions": {"type": "array", "items": {"type": "object", "properties": {
            "name": _str, "description": _str,
            "box": {"type": "array", "items": {"type": "integer"}, "minItems": 4, "maxItems": 4}},
            "required": ["name", "description", "box"]}},
        "fixed_objects": {"type": "array", "items": _str},
        "expected_entities": {"type": "array", "items": _str},
        "expected_activity": _str,
        "known_motion_noise": {"type": "array", "items": _str},
        "watch_for": {"type": "array", "items": _str},
    },
    "required": ["scene_type", "description", "regions", "fixed_objects", "expected_entities", "expected_activity",
                 "known_motion_noise", "watch_for"],
}

SYSTEM = """You set up a fixed CCTV camera for an automatic monitoring system. From the still images (taken at different times) and the summary of recent activity, describe what this camera looks at, so later analysis of its clips can refer to it.

- regions: 4-10 named areas a person would use to say where something happened (e.g. "main door", "rack aisle", "reception desk", "corridor far end"). Short lowercase names. box in 0-1000 coordinates of the image.
- fixed_objects: notable things that are always there (racks, desks, doors, decorations, screens).
- expected_entities / expected_activity: what normally appears and happens here, based on the scene type and the activity summary. Say when you are inferring.
- known_motion_noise: things that move or flicker without meaning anything (LED lights, screens, plants in wind, reflections, on-screen clock).
- watch_for: visible events worth flagging for this kind of place that can be judged from video alone (e.g. someone lying on the floor, smoke, a door left open, equipment carried out, activity at night). Never "unauthorized access" or anything that depends on knowing who people are.
- Any date or time burned into the image may be wrong; ignore it."""


def card_text(card: dict) -> str:
    regions = "; ".join(f"{r['name']} ({r['description']})" for r in card.get("regions", []))
    parts = [
        f"Scene: {card.get('scene_type', '')}. {card.get('description', '')}",
        f"Regions: {regions}" if regions else "",
        f"Always present: {', '.join(card.get('fixed_objects', []))}" if card.get("fixed_objects") else "",
        f"Normally seen: {', '.join(card.get('expected_entities', []))}. {card.get('expected_activity', '')}",
        f"Motion that means nothing: {', '.join(card.get('known_motion_noise', []))}" if card.get("known_motion_noise") else "",
        f"Worth flagging: {', '.join(card.get('watch_for', []))}" if card.get("watch_for") else "",
    ]
    return "\n".join(p for p in parts if p)


def _pick_images(camera_id: str) -> list[dict]:
    snaps = db.fetch_all("SELECT path, taken_at FROM snapshots WHERE camera_id = %s ORDER BY taken_at", (camera_id,))
    if len(snaps) > MAX_IMAGES:
        step = (len(snaps) - 1) / (MAX_IMAGES - 1)
        snaps = [snaps[round(i * step)] for i in range(MAX_IMAGES)]
    return snaps


def _activity_summary(camera_id: str) -> str:
    rows = db.fetch_all(
        """SELECT o.summary FROM observations o WHERE o.camera_id = %s AND o.motion_source <> 'none'
           ORDER BY o.started_at DESC LIMIT 60""", (camera_id,))
    lines, used = [], 0
    for r in rows:
        line = f"- {r['summary']}"
        if line in lines or used + len(line) > ACTIVITY_CHARS:
            continue
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines) or "(no analysed activity yet)"


def build(camera_id: str) -> dict:
    s = settings()
    cam = db.fetch_one("SELECT * FROM cameras WHERE id = %s", (camera_id,))
    snaps = _pick_images(camera_id)
    if not snaps:
        raise RuntimeError(f"{camera_id}: no snapshots yet")
    tz = ZoneInfo(cam["timezone"])
    content: list[dict] = []
    for sn in snaps:
        content.append({"type": "text", "text": f"Image taken {sn['taken_at'].astimezone(tz):%a %d %b %H:%M}:"})
        img = media.model_image(s.abs(sn["path"]), s.derived_dir / camera_id / "snapshots")
        content.append(inference.image_part(img))
    current = db.fetch_one("SELECT card FROM camera_profiles WHERE camera_id = %s AND valid_to IS NULL", (camera_id,))
    keep = ""
    if current and current["card"].get("regions"):
        keep = ("\nRegions already in use (statistics are keyed on these names): "
                + "; ".join(f"{r['name']} {r['box']}" for r in current["card"]["regions"])
                + ". Keep exactly these names and roughly these boxes unless the view has clearly changed; you may "
                  "add a region only if a frequently used area has no name yet.")
    content.append({"type": "text", "text": f"Camera name: {cam['name']}.\nRecent activity seen by this camera:\n"
                                            f"{_activity_summary(camera_id)}{keep}\n\nDescribe this camera as JSON."})
    out = inference.chat("vlm_fast", [{"role": "system", "content": SYSTEM}, {"role": "user", "content": content}],
                         schema=SCHEMA, schema_name="camera_card", max_tokens=2500)
    card = out["json"]
    with db.conn() as c, c.transaction():
        prev = c.execute("SELECT coalesce(max(version), 0) AS v FROM camera_profiles WHERE camera_id = %s",
                         (camera_id,)).fetchone()["v"]
        c.execute("UPDATE camera_profiles SET valid_to = now() WHERE camera_id = %s AND valid_to IS NULL", (camera_id,))
        row = c.execute(
            """INSERT INTO camera_profiles (camera_id, version, card, card_text, source, model)
               VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, version""",
            (camera_id, prev + 1, db.Jsonb(card), card_text(card), f"auto:{PROFILE_VERSION}:{len(snaps)} images",
             out["model"])).fetchone()
    log.info("[%s] camera card v%s built from %d image(s)", camera_id, row["version"], len(snaps))
    from videorag.kb import vocab
    vocab.reset_region_cache()
    return {"camera_id": camera_id, "version": row["version"], "card": card}


def build_missing() -> list[str]:
    """Called periodically by the worker: build a card for any camera that has snapshots but no card, and rebuild
    cards older than REFRESH_HOURS so they absorb new snapshots (day/night) and analysed activity."""
    if model("vlm_fast") is None:
        return []
    todo = db.fetch_all(
        """SELECT c.id FROM cameras c WHERE c.enabled
             AND EXISTS (SELECT 1 FROM snapshots s WHERE s.camera_id = c.id)
             AND NOT EXISTS (SELECT 1 FROM camera_profiles p WHERE p.camera_id = c.id AND p.valid_to IS NULL
                               AND p.created_at > now() - make_interval(hours => %s))""", (REFRESH_HOURS,))
    built = []
    for r in todo:
        try:
            build(r["id"])
            built.append(r["id"])
        except Exception as e:
            log.warning("[%s] camera card build failed: %s", r["id"], e)
    return built
