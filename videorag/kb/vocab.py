"""Maps the VLM's free-text labels onto a small, countable vocabulary.

Entity types and verbs are merged by embedding similarity (>= MERGE_SIM, measured: walks/walking 0.85-0.96,
sits/sitting 0.92, box/boxes 0.93, while enters/exits 0.76 and stands/sits 0.73 stay apart). People words
(man, woman, staff...) always become "person". Locations are mapped onto the camera card's named regions.
"""
from __future__ import annotations

import logging
import re
import threading

import numpy as np

from videorag import db, inference
from videorag.config import model

log = logging.getLogger(__name__)

MERGE_SIM = 0.85
REGION_SIM = 0.62
PEOPLE = {"person", "man", "woman", "people", "child", "boy", "girl", "staff", "worker", "guard", "visitor",
          "employee", "pedestrian", "individual", "persons", "men", "women", "adult", "staff member",
          "office worker", "security guard"}
_FILLER = re.compile(r"^(is|are|was|a|an|the)\s+")

_cache: dict[str, dict[str, str]] = {"entity": {}, "verb": {}}
_lock = threading.RLock()
_canon_vecs: dict[str, tuple[list[str], np.ndarray | None]] = {}


def _norm(label: str) -> str:
    s = label.strip().lower()
    while True:
        t = _FILLER.sub("", s)
        if t == s:
            return s
        s = t


def _load(kind: str) -> None:
    if not _cache[kind]:
        for r in db.fetch_all("SELECT label, canonical FROM vocabulary WHERE kind = %s", (kind,)):
            _cache[kind][r["label"]] = r["canonical"]


def _canonicals(kind: str) -> tuple[list[str], np.ndarray | None]:
    if kind not in _canon_vecs:
        names = sorted(set(_cache[kind].values()))
        vecs = np.array(inference.embed_texts(names)) if names else None
        _canon_vecs[kind] = (names, vecs)
    return _canon_vecs[kind]


def canonical(kind: str, label: str) -> str:
    """Canonical form of one label, assigning a new one if needed. Requires text_embed for unseen labels."""
    with _lock:
        return _canonical(kind, label)


def _canonical(kind: str, label: str) -> str:
    _load(kind)
    key = _norm(label)
    if not key:
        return key
    if key in _cache[kind]:
        return _cache[kind][key]
    if kind == "entity" and (key in PEOPLE or key.split()[-1] in PEOPLE):
        canon, sim = "person", 1.0
    else:
        names, vecs = _canonicals(kind)
        [v] = inference.embed_texts([key])
        canon, sim = key, None
        if vecs is not None and len(names):
            sims = vecs @ np.array(v)
            i = int(np.argmax(sims))
            if sims[i] >= MERGE_SIM:
                canon, sim = names[i], float(sims[i])
        if canon == key:
            names, vecs = _canon_vecs.get(kind, ([], None))
            _canon_vecs[kind] = (names + [key], np.vstack([vecs, v]) if vecs is not None else np.array([v]))
    db.execute("INSERT INTO vocabulary (kind, label, canonical, similarity) VALUES (%s, %s, %s, %s) "
               "ON CONFLICT (kind, label) DO NOTHING", (kind, key, canon, sim))
    _cache[kind][key] = canon
    return canon


# ---- regions ---------------------------------------------------------------------------------------

_region_vecs: dict[tuple[str, int], tuple[list[str], np.ndarray]] = {}
_region_cache: dict[tuple[str, int, str], str | None] = {}


def _regions(camera_id: str) -> tuple[int, list[dict]]:
    p = db.fetch_one("SELECT version, card FROM camera_profiles WHERE camera_id = %s AND valid_to IS NULL "
                     "ORDER BY version DESC LIMIT 1", (camera_id,))
    return (p["version"], p["card"].get("regions", [])) if p else (0, [])


def canonical_region(camera_id: str, location: str | None) -> str | None:
    if not location:
        return None
    with _lock:
        return _canonical_region(camera_id, location)


def _canonical_region(camera_id: str, location: str) -> str | None:
    version, regions = _regions(camera_id)
    if not regions:
        return None
    loc = location.strip().lower()
    key = (camera_id, version, loc)
    if key in _region_cache:
        return _region_cache[key]
    names = [r["name"].lower() for r in regions]
    hits = [(loc.find(n), n) for n in names if n in loc]
    if hits:
        result = min(hits)[1]
    else:
        vk = (camera_id, version)
        if vk not in _region_vecs:
            docs = [f"{r['name']}: {r.get('description', '')}" for r in regions]
            _region_vecs[vk] = (names, np.array(inference.embed_texts(docs)))
        rn, rv = _region_vecs[vk]
        [v] = inference.embed_texts([loc], query=True)
        sims = rv @ np.array(v)
        i = int(np.argmax(sims))
        result = rn[i] if sims[i] >= REGION_SIM else None
    _region_cache[key] = result
    return result


def canonicalize_chunk(chunk_id: int) -> None:
    ents = db.fetch_all("SELECT id, camera_id, type, location FROM observation_entities WHERE chunk_id = %s", (chunk_id,))
    acts = db.fetch_all("SELECT id, verb FROM observation_actions WHERE chunk_id = %s", (chunk_id,))
    with db.conn() as c:
        for e in ents:
            c.execute("UPDATE observation_entities SET canonical_type = %s, canonical_location = %s WHERE id = %s",
                      (canonical("entity", e["type"]), canonical_region(e["camera_id"], e["location"]), e["id"]))
        for a in acts:
            c.execute("UPDATE observation_actions SET canonical_verb = %s WHERE id = %s",
                      (canonical("verb", a["verb"]), a["id"]))


def backfill(limit: int = 2000) -> int:
    """Canonicalise observations that predate the vocabulary (or were analysed while text_embed was down)."""
    if model("text_embed") is None:
        return 0
    rows = db.fetch_all(
        """SELECT DISTINCT chunk_id FROM observation_entities WHERE canonical_type IS NULL
           UNION SELECT DISTINCT chunk_id FROM observation_actions WHERE canonical_verb IS NULL
           LIMIT %s""", (limit,))
    for r in rows:
        canonicalize_chunk(r["chunk_id"])
    db.execute("""UPDATE vocabulary v SET occurrences = x.n FROM (
                      SELECT 'entity' AS kind, lower(type) AS label, count(*) AS n FROM observation_entities GROUP BY 2
                      UNION ALL SELECT 'verb', lower(verb), count(*) FROM observation_actions GROUP BY 2) x
                  WHERE v.kind = x.kind AND v.label = x.label""")
    return len(rows)


def reset_region_cache() -> None:
    _region_vecs.clear()
    _region_cache.clear()
