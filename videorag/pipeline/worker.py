"""Postgres-backed job runner. Stages whose model has no endpoint yet are simply not claimed, so their jobs wait
until the endpoint is pasted into models.json."""
from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time

from videorag import db, kb, profile
from videorag.config import model, settings
from videorag.inference import ModelNotConfigured, ModelUnavailable
from videorag.pipeline.stages import STAGES

log = logging.getLogger(__name__)

MAX_ATTEMPTS = 6
STALE_LOCK_MIN = 20
IDLE_SLEEP_S = 2.0
UNAVAILABLE_RETRY_S = 120
ROLE_COOLDOWN_S = 60
_role_down_until: dict[str, float] = {}
PROFILE_CHECK_S = 300


def runnable_stages(allowed: list[str] | None) -> list[str]:
    out = []
    for name, st in STAGES.items():
        if allowed and name not in allowed:
            continue
        if st.model_role is None:
            out.append(name)
        elif model(st.model_role) is not None and _role_down_until.get(st.model_role, 0) < time.time():
            out.append(name)
    return out


def claim(worker_id: str, stages: list[str]) -> dict | None:
    if not stages:
        return None
    return db.fetch_one(
        """UPDATE jobs SET status = 'running', locked_by = %s, locked_at = now(), attempts = attempts + 1,
                  updated_at = now()
           WHERE id = (SELECT id FROM jobs WHERE status = 'pending' AND run_after <= now() AND stage = ANY(%s)
                       ORDER BY chunk_id, id FOR UPDATE SKIP LOCKED LIMIT 1)
           RETURNING id, chunk_id, stage, attempts""",
        (worker_id, stages))


def complete(job: dict, model_version: str) -> None:
    with db.conn() as c, c.transaction():
        c.execute("UPDATE jobs SET status = 'done', model_version = %s, locked_by = NULL, last_error = NULL, "
                  "updated_at = now() WHERE id = %s", (model_version, job["id"]))
        for nxt in STAGES[job["stage"]].next:
            # Re-running a stage re-queues everything downstream of it.
            c.execute("""INSERT INTO jobs (chunk_id, stage) VALUES (%s, %s)
                         ON CONFLICT (chunk_id, stage) DO UPDATE SET status = 'pending', attempts = 0,
                             run_after = now(), last_error = NULL, updated_at = now()""",
                      (job["chunk_id"], nxt))


def fail(job: dict, err: str, *, count_attempt: bool = True, delay: float | None = None) -> None:
    attempts = job["attempts"] if count_attempt else job["attempts"] - 1
    final = attempts >= MAX_ATTEMPTS
    delay = delay if delay is not None else min(30 * 2 ** max(attempts - 1, 0), 1800)
    db.execute(
        """UPDATE jobs SET status = %s, attempts = %s, run_after = now() + make_interval(secs => %s),
                  locked_by = NULL, last_error = %s, updated_at = now() WHERE id = %s""",
        ("failed" if final else "pending", attempts, delay, err[:4000], job["id"]))


def recover_stale() -> None:
    db.execute(f"""UPDATE jobs SET status = 'pending', locked_by = NULL, updated_at = now()
                   WHERE status = 'running' AND locked_at < now() - interval '{STALE_LOCK_MIN} minutes'""")


def process(job: dict) -> None:
    chunk = db.fetch_one("SELECT * FROM chunks WHERE id = %s", (job["chunk_id"],))
    if chunk is None:
        fail(job, "chunk deleted", count_attempt=True)
        return
    stage = STAGES[job["stage"]]
    t0 = time.time()
    try:
        version = stage.run(chunk)
    except ModelNotConfigured as e:
        fail(job, str(e), count_attempt=False)
        return
    except ModelUnavailable as e:
        if stage.model_role:
            _role_down_until[stage.model_role] = time.time() + ROLE_COOLDOWN_S
        log.warning("job %s %s chunk %s: %s unavailable, retrying in %ss", job["id"], job["stage"],
                    job["chunk_id"], stage.model_role, UNAVAILABLE_RETRY_S)
        fail(job, f"unavailable: {e}", count_attempt=False, delay=UNAVAILABLE_RETRY_S)
        return
    except Exception as e:
        log.warning("job %s %s chunk %s failed (attempt %s): %s", job["id"], job["stage"], job["chunk_id"],
                    job["attempts"], e)
        fail(job, f"{type(e).__name__}: {e}")
        return
    complete(job, version)
    log.info("job %s %s chunk %s done in %.1fs", job["id"], job["stage"], job["chunk_id"], time.time() - t0)


def _loop(worker_id: str, allowed: list[str] | None, stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            job = claim(worker_id, runnable_stages(allowed))
        except Exception:
            log.exception("claim failed")
            stop.wait(5)
            continue
        if job is None:
            stop.wait(IDLE_SLEEP_S)
            continue
        process(job)


def run(stages: list[str] | None = None, threads: int | None = None) -> None:
    unknown = set(stages or []) - set(STAGES)
    if unknown:
        raise SystemExit(f"unknown stage(s): {sorted(unknown)}; known: {sorted(STAGES)}")
    n = threads or settings().worker_threads
    stop = threading.Event()
    # Signal handlers only flip a plain flag; setting the Event from a handler can deadlock on its lock.
    stopping = {"flag": False}
    signal.signal(signal.SIGINT, lambda *_: stopping.__setitem__("flag", True))
    signal.signal(signal.SIGTERM, lambda *_: stopping.__setitem__("flag", True))
    base = f"{socket.gethostname()}:{os.getpid()}"
    log.info("worker starting: %d thread(s); runnable now: %s", n, runnable_stages(stages))
    pool = [threading.Thread(target=_loop, args=(f"{base}:{i}", stages, stop), daemon=True) for i in range(n)]
    for t in pool:
        t.start()
    kb_thread = threading.Thread(target=kb.run_forever, args=(stop,), name="knowledge-base", daemon=True)
    kb_thread.start()
    last_recover = last_profile = 0.0
    while not stopping["flag"]:
        if time.time() - last_recover > 60:
            try:
                recover_stale()
            except Exception:
                log.exception("stale-lock recovery failed")
            last_recover = time.time()
        if time.time() - last_profile > PROFILE_CHECK_S:
            try:
                profile.build_missing()
            except Exception:
                log.exception("camera card check failed")
            last_profile = time.time()
        for _ in range(10):
            if stopping["flag"]:
                break
            time.sleep(0.5)
    log.info("worker stopping")
    stop.set()
    for t in pool:
        t.join(timeout=30)
