"""Knowledge-base maintenance. `tick()` runs every minute in the worker (its own thread):

- vocabulary: canonicalise new labels
- hourly: roll up each finished hour (stats + summary), keep a provisional row for the running hour
- daily: refresh the day summary whenever an hour of it is added
- induction: (re)derive patterns and rules once a camera has data, then every INDUCE_EVERY
- pages: re-render each camera's knowledge page when anything above changed
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

from videorag import db
from videorag.config import model

log = logging.getLogger(__name__)

ADVISORY_LOCK = 0x5644524B   # one knowledge-base maintainer at a time, across worker and API processes
INDUCE_EVERY = timedelta(hours=24)
INDUCE_EVERY_LEARNING = timedelta(hours=3)   # knowledge changes fast in the first days
FIRST_INDUCE_MIN_ACTIVE_HOURS = 1
TICK_S = 60
_lock = threading.Lock()


def _last_induced(camera_id: str) -> datetime | None:
    r = db.fetch_one("SELECT value FROM kv WHERE key = %s", (f"induced:{camera_id}",))
    return datetime.fromisoformat(r["value"]["at"]) if r else None


def _active_hours(camera_id: str) -> int:
    return db.fetch_one("SELECT count(*) AS n FROM summaries WHERE camera_id = %s AND level = 'hour' AND complete "
                        "AND (stats->>'chunks')::int > 0", (camera_id,))["n"]


def request_induction() -> None:
    """Ask whichever process holds the lock to re-learn on its next tick."""
    db.execute("INSERT INTO kv (key, value) VALUES ('kb:force_induce', 'true') ON CONFLICT (key) DO UPDATE SET "
               "value = 'true', updated_at = now()")


def _take_forced() -> bool:
    r = db.fetch_one("DELETE FROM kv WHERE key = 'kb:force_induce' RETURNING value")
    return bool(r)


def tick(force_induce: bool = False) -> dict:
    """Runs one maintenance pass if no other process is doing so (Postgres advisory lock); otherwise a forced
    re-learn is handed to the running maintainer through kv 'kb:force_induce'."""
    if not _lock.acquire(blocking=False):
        if force_induce:
            request_induction()
        return {"skipped": "already running in this process"}
    try:
        with db.connect() as lock_conn:
            if not lock_conn.execute("SELECT pg_try_advisory_lock(%s) AS ok", (ADVISORY_LOCK,)).fetchone()["ok"]:
                if force_induce:
                    request_induction()
                return {"skipped": "another process is maintaining the knowledge base"}
            try:
                return _tick(force_induce or _take_forced())
            finally:
                lock_conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK,))
    finally:
        _lock.release()


def _tick(force_induce: bool) -> dict:
    from videorag.kb import hours, page, patterns, vocab
    if True:
        report: dict = {}
        report["vocab_chunks"] = vocab.backfill()
        done = hours.consolidate_hours()
        report["hours"] = len(done)
        cams = [c["id"] for c in db.fetch_all("SELECT id FROM cameras WHERE enabled ORDER BY id")]
        for cam in cams:
            hours.current_hour_snapshot(cam)
        for cam, hour in set(done):
            hours.refresh_day(cam, hour)
        induced = []
        if model("vlm_deep") or model("llm_agent") or model("vlm_fast"):
            now = datetime.now(timezone.utc)
            from videorag.normality import learning_status
            for cam in cams:
                last = _last_induced(cam)
                every = INDUCE_EVERY_LEARNING if learning_status(cam)["learning"] else INDUCE_EVERY
                due = force_induce or (last is None and _active_hours(cam) >= FIRST_INDUCE_MIN_ACTIVE_HOURS) \
                    or (last is not None and now - last >= every)
                if due:
                    try:
                        induced.append(patterns.induce(cam))
                    except Exception as e:
                        log.warning("[%s] induction failed: %s", cam, e)
        report["induced"] = induced
        report["pages"] = [cam for cam in cams if page.publish(cam)]
        db.execute("INSERT INTO kv (key, value) VALUES ('kb:last_tick', %s) ON CONFLICT (key) DO UPDATE SET "
                   "value = EXCLUDED.value, updated_at = now()",
                   (db.Jsonb({"hours": report["hours"], "induced": len(induced), "pages": len(report["pages"]),
                              "vocab_chunks": report["vocab_chunks"]}),))
        return report


def run_forever(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            r = tick()
            if r.get("hours") or r.get("induced") or r.get("pages"):
                log.info("knowledge base tick: %s", {k: v for k, v in r.items() if v})
        except Exception:
            log.exception("knowledge base tick failed")
        stop.wait(TICK_S)
