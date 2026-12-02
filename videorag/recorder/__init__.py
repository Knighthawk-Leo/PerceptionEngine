"""Supervisor: one process per camera, restarted if it dies.

Shutdown is signal-safe: handlers only flip plain flags (no locks), the supervisor then sends SIGTERM to each
camera process, which finishes its open chunk and exits. An earlier version set a shared multiprocessing Event
from the signal handler; that deadlocked on the Event's lock and froze every camera process that polled it.
"""
from __future__ import annotations

import json
import logging
import multiprocessing as mp
import signal
import time

from videorag.config import Camera, load_cameras
from videorag.logs import setup_logging

log = logging.getLogger(__name__)

CHILD_STOP_TIMEOUT_S = 25
RELOAD_S = 5      # how often the camera list is re-read from the database


class Flag:
    """A stop flag that is safe to set from a signal handler (no locks)."""

    def __init__(self) -> None:
        self._set = False

    def set(self) -> None:
        self._set = True

    def is_set(self) -> bool:
        return self._set

    def wait(self, timeout: float) -> bool:
        end = time.monotonic() + timeout
        while not self._set and time.monotonic() < end:
            time.sleep(min(0.2, max(end - time.monotonic(), 0)))
        return self._set


def _camera_main(cam: Camera) -> None:
    setup_logging()
    import av.logging
    # FFmpeg's own C log callback: PyAV's Python callback has to take the GIL from decoder threads.
    av.logging.restore_default_callback()
    av.logging.set_level(av.logging.ERROR)
    stop = Flag()
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    from videorag.recorder.camera import CameraRecorder
    CameraRecorder(cam, stop).run_forever()


def _key(cam: Camera) -> str:
    return json.dumps([cam.rtsp_url, cam.recorder.__dict__], sort_keys=True, default=str)


def _stop_process(p: mp.Process, timeout: float = CHILD_STOP_TIMEOUT_S) -> None:
    if p.is_alive():
        p.terminate()
    p.join(timeout=timeout)
    if p.is_alive():
        log.warning("%s did not stop in time, killing it", p.name)
        p.kill()


def run(camera_ids: list[str] | None = None) -> None:
    """Keeps one process per enabled camera, reconciling with the database every RELOAD_S: cameras added in the
    console start recording, removed or paused ones stop (finishing their open chunk), changed ones restart."""
    from videorag import db
    db.sync_cameras()
    ctx = mp.get_context("spawn")
    stop = Flag()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    procs: dict[str, tuple[mp.Process, str]] = {}
    cams: dict[str, Camera] = {}
    last_reload = 0.0
    while not stop.is_set():
        if time.monotonic() - last_reload >= RELOAD_S:
            try:
                cams = {c.id: c for c in load_cameras() if not camera_ids or c.id in camera_ids}
            except Exception:
                log.exception("could not read cameras; keeping the current set")
            last_reload = time.monotonic()
        for cid, (p, key) in list(procs.items()):
            cam = cams.get(cid)
            if cam is None or _key(cam) != key:
                log.info("[%s] %s, stopping its recorder", cid, "removed or paused" if cam is None else "settings changed")
                _stop_process(p)
                del procs[cid]
        for cid, cam in cams.items():
            entry = procs.get(cid)
            if entry is None or not entry[0].is_alive():
                if entry is not None:
                    log.warning("[%s] recorder process exited (%s), restarting", cid, entry[0].exitcode)
                p = ctx.Process(target=_camera_main, args=(cam,), name=f"rec-{cid}", daemon=False)
                p.start()
                procs[cid] = (p, _key(cam))
                log.info("[%s] recorder started", cid)
        stop.wait(2)
    log.info("stopping recorders")
    for p, _ in procs.values():
        if p.is_alive():
            p.terminate()
    deadline = time.monotonic() + CHILD_STOP_TIMEOUT_S
    for p, _ in procs.values():
        _stop_process(p, max(deadline - time.monotonic(), 0.1))
    log.info("recorders stopped")
