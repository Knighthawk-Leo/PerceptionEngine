"""Camera management. The database is the source of truth; config/cameras.json seeds it once and supplies the
recorder defaults. The recorder re-reads the enabled cameras every few seconds, so changes apply live."""
from __future__ import annotations

import base64
import json
import logging
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit, urlunsplit

from videorag import db, vectors
from videorag.config import RecorderParams, load_camera_file, settings

log = logging.getLogger(__name__)

CLOCK_MASK = [[0.0, 0.0, 0.3, 0.1]]   # most CCTV cameras burn their clock into the top-left corner
PURGE_DELAY_S = 35                    # longer than the recorder needs to notice (5 s) and finish a chunk (<= 25 s)


def mask_url(url: str) -> str:
    """rtsp://user:secret@host/... -> rtsp://user:•••@host/... (credentials never leave the API)."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    if parts.password:
        netloc = f"{parts.username}:•••@{parts.hostname}" + (f":{parts.port}" if parts.port else "")
        return urlunsplit(parts._replace(netloc=netloc))
    return url


def _slug(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return s[:40] or "camera"


def default_params(mask_clock: bool) -> dict:
    params = {**RecorderParams().__dict__, **load_camera_file().get("recorder_defaults", {})}
    params["ignore_regions"] = CLOCK_MASK if mask_clock else []
    return params


def probe(rtsp_url: str, timeout_s: int = 20) -> dict:
    """Connect once: stream format plus one JPEG frame for the operator to check the view."""
    info = subprocess.run(
        ["ffprobe", "-v", "error", "-rtsp_transport", "tcp", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name,width,height,avg_frame_rate", "-of", "json", rtsp_url],
        capture_output=True, text=True, timeout=timeout_s)
    if info.returncode != 0:
        return {"ok": False, "error": (info.stderr or "could not open the stream").strip()[-400:]}
    streams = json.loads(info.stdout or "{}").get("streams") or []
    if not streams:
        return {"ok": False, "error": "no video stream found"}
    st = streams[0]
    num, _, den = (st.get("avg_frame_rate") or "0/1").partition("/")
    fps = round(float(num) / float(den or 1), 1) if float(den or 1) else None
    frame = subprocess.run(
        ["ffmpeg", "-v", "error", "-rtsp_transport", "tcp", "-i", rtsp_url, "-frames:v", "1",
         "-vf", "scale=640:-2", "-f", "image2", "-c:v", "mjpeg", "-q:v", "4", "pipe:1"],
        capture_output=True, timeout=timeout_s)
    snapshot = f"data:image/jpeg;base64,{base64.b64encode(frame.stdout).decode()}" if frame.returncode == 0 and frame.stdout else None
    return {"ok": True, "codec": st.get("codec_name"), "width": st.get("width"), "height": st.get("height"),
            "fps": fps, "snapshot": snapshot}


def create(name: str, rtsp_url: str, timezone: str | None, mask_clock: bool = True) -> dict:
    name = name.strip()
    if not name or not rtsp_url.strip().lower().startswith(("rtsp://", "rtsps://", "http://", "https://")):
        raise ValueError("a name and an rtsp:// URL are required")
    tz = timezone or (db.fetch_one("SELECT timezone FROM cameras ORDER BY created_at LIMIT 1") or {}).get("timezone") or "UTC"
    base, n = _slug(name), 1
    cam_id = base
    while db.fetch_one("SELECT 1 FROM cameras WHERE id = %s", (cam_id,)):
        n += 1
        cam_id = f"{base}-{n}"
    db.execute("INSERT INTO cameras (id, name, rtsp_url, timezone, enabled, config) VALUES (%s, %s, %s, %s, true, %s)",
               (cam_id, name, rtsp_url.strip(), tz, db.Jsonb(default_params(mask_clock))))
    log.info("camera %s added", cam_id)
    return get(cam_id)


def get(cam_id: str) -> dict | None:
    r = db.fetch_one("SELECT id, name, rtsp_url, timezone, enabled, config, created_at, deleted_at FROM cameras WHERE id = %s",
                     (cam_id,))
    if r:
        r["rtsp_url"] = mask_url(r["rtsp_url"])
        r["clock_masked"] = bool((r["config"] or {}).get("ignore_regions"))
    return r


def update(cam_id: str, name: str | None = None, enabled: bool | None = None, rtsp_url: str | None = None) -> dict | None:
    db.execute("""UPDATE cameras SET name = coalesce(%s, name), enabled = coalesce(%s, enabled),
                      rtsp_url = coalesce(%s, rtsp_url), updated_at = now()
                  WHERE id = %s AND deleted_at IS NULL""", (name, enabled, rtsp_url, cam_id))
    return get(cam_id)


def remove(cam_id: str, purge: bool) -> dict:
    """Stop recording at once. purge=False keeps clips, knowledge and files (history stays searchable);
    purge=True deletes everything about the camera once the recorder has let go of it."""
    if not db.fetch_one("SELECT 1 FROM cameras WHERE id = %s", (cam_id,)):
        raise KeyError(cam_id)
    db.execute("UPDATE cameras SET enabled = false, deleted_at = coalesce(deleted_at, now()), updated_at = now() WHERE id = %s",
               (cam_id,))
    if purge:
        threading.Thread(target=_purge_later, args=(cam_id,), daemon=True, name=f"purge-{cam_id}").start()
    return {"id": cam_id, "removed": True, "purge": purge}


def _purge_later(cam_id: str) -> None:
    time.sleep(PURGE_DELAY_S)
    try:
        purge_now(cam_id)
    except Exception:
        log.exception("purging camera %s failed", cam_id)


def purge_now(cam_id: str) -> dict:
    s = settings()
    ids = [r["id"] for r in db.fetch_all("SELECT id FROM chunks WHERE camera_id = %s", (cam_id,))]
    for i in range(0, len(ids), 1000):
        vectors.delete_chunk_points(ids[i:i + 1000])
    with db.conn() as c, c.transaction():
        c.execute("DELETE FROM chunks WHERE camera_id = %s", (cam_id,))
        for table in ("summaries", "knowledge_items", "knowledge_pages", "camera_profiles", "snapshots", "stream_sessions"):
            c.execute(f"DELETE FROM {table} WHERE camera_id = %s", (cam_id,))
        c.execute("DELETE FROM kv WHERE key = %s", (f"induced:{cam_id}",))
        c.execute("DELETE FROM cameras WHERE id = %s", (cam_id,))
    for d in (s.recordings_dir / cam_id, s.derived_dir / cam_id, s.snapshots_dir / cam_id):
        shutil.rmtree(d, ignore_errors=True)
    (s.data_dir / "kb" / f"{cam_id}.md").unlink(missing_ok=True)
    log.info("camera %s purged: %d clips", cam_id, len(ids))
    return {"id": cam_id, "clips_deleted": len(ids)}
