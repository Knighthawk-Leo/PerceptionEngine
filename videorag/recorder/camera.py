from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import av
import cv2
import psycopg

from videorag import db
from videorag.config import Camera, settings
from videorag.recorder.chunker import Chunker, ClosedChunk, PacketRec
from videorag.recorder.motion import MotionDetector

log = logging.getLogger(__name__)

REANCHOR_DRIFT_S = 5.0
SESSION_TOUCH_S = 30.0
SNAPSHOT_AFTER_CONNECT_S = 25.0
STALL_EXIT_S = 60.0         # no packet for this long: exit so the supervisor restarts the process
DECODER_THREADS = 4


class Sink:
    """Writes recorder output to disk and Postgres. A sidecar JSON per chunk lets `videorag ingest` recover
    chunks recorded while the database was unreachable."""

    def __init__(self, cam: Camera):
        self.cam = cam
        self.tz = ZoneInfo(cam.timezone)
        self.s = settings()
        self._conn: psycopg.Connection | None = None
        self.session_id: int | None = None
        self.last_chunk_id: int | None = None

    def _db(self) -> psycopg.Connection:
        if self._conn is None or self._conn.closed or self._conn.broken:
            self._conn = db.connect()
        return self._conn

    def _safe(self, fn, *args):
        try:
            return fn(self._db(), *args)
        except Exception:
            log.exception("[%s] database write failed", self.cam.id)
            self._conn = None
            return None

    def open_session(self, width: int, height: int, fps: float, codec: str) -> None:
        now = datetime.now(timezone.utc)
        row = self._safe(lambda c: c.execute(
            "INSERT INTO stream_sessions (camera_id, started_at, last_seen_at, width, height, fps, codec) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (self.cam.id, now, now, width, height, fps, codec)).fetchone())
        self.session_id = row["id"] if row else None

    def touch_session(self) -> None:
        if self.session_id:
            self._safe(lambda c: c.execute("UPDATE stream_sessions SET last_seen_at = now() WHERE id = %s",
                                           (self.session_id,)))

    def close_session(self, reason: str) -> None:
        if self.session_id:
            sid = self.session_id
            self._safe(lambda c: c.execute(
                "UPDATE stream_sessions SET ended_at = now(), last_seen_at = now(), end_reason = %s WHERE id = %s",
                (reason[:500], sid)))
        self.session_id = None
        self.last_chunk_id = None

    def chunk_closed(self, ch: ClosedChunk, width: int, height: int, fps: float, codec: str) -> None:
        start_local = datetime.fromtimestamp(ch.started_wall, self.tz)
        day_dir = self.s.recordings_dir / self.cam.id / start_local.strftime("%Y-%m-%d")
        day_dir.mkdir(parents=True, exist_ok=True)
        stem = f"{self.cam.id}_{start_local.strftime('%Y%m%d-%H%M%S')}_{round(ch.duration_s)}s"
        final = day_dir / f"{stem}.mp4"
        n = 1
        while final.exists():
            final = day_dir / f"{stem}-{n}.mp4"
            n += 1
        shutil.move(ch.tmp_path, final)
        meta = {
            "camera_id": self.cam.id,
            "started_at": datetime.fromtimestamp(ch.started_wall, timezone.utc).isoformat(),
            "ended_at": datetime.fromtimestamp(ch.ended_wall, timezone.utc).isoformat(),
            "duration_s": round(ch.duration_s, 3),
            "path": self.s.rel(final),
            "size_bytes": ch.size_bytes,
            "width": width, "height": height, "fps": fps, "codec": codec,
            "motion_mean": ch.motion_mean, "motion_peak": ch.motion_peak,
            "motion_timeline": ch.motion_timeline, "motion_grid": ch.motion_grid,
            "cut_reason": ch.cut_reason, "continues_previous": ch.continues_previous,
            "events": ch.events,
        }
        final.with_suffix(".json").write_text(json.dumps(meta))
        cont = self.last_chunk_id if ch.continues_previous else None
        row = self._safe(lambda c: insert_chunk(c, meta, self.session_id, cont))
        self.last_chunk_id = row
        log.info("[%s] chunk %s %.1fs %s motion mean=%.4f peak=%.4f%s%s", self.cam.id, final.name, ch.duration_s,
                 ch.cut_reason, ch.motion_mean, ch.motion_peak, f" (continues {cont})" if cont else "",
                 f" events={[e['kind'] for e in ch.events]}" if ch.events else "")

    def snapshot(self, frame: av.VideoFrame, wall: float, score: float, reason: str) -> None:
        local = datetime.fromtimestamp(wall, self.tz)
        d = self.s.snapshots_dir / self.cam.id / local.strftime("%Y-%m-%d")
        d.mkdir(parents=True, exist_ok=True)
        path = d / f"{self.cam.id}_{local.strftime('%Y%m%d-%H%M%S')}.jpg"
        cv2.imwrite(str(path), frame.to_ndarray(format="bgr24"), [cv2.IMWRITE_JPEG_QUALITY, 88])
        self._safe(lambda c: c.execute(
            "INSERT INTO snapshots (camera_id, taken_at, path, motion_score, reason) VALUES (%s, %s, %s, %s, %s) "
            "ON CONFLICT (path) DO NOTHING",
            (self.cam.id, datetime.fromtimestamp(wall, timezone.utc), self.s.rel(path), score, reason)))


def insert_chunk(c: psycopg.Connection, meta: dict, session_id: int | None, continues: int | None) -> int:
    row = c.execute(
        """
        INSERT INTO chunks (camera_id, session_id, started_at, ended_at, duration_s, path, size_bytes, width,
            height, fps, codec, motion_mean, motion_peak, motion_timeline, motion_grid, cut_reason,
            continues_chunk_id, events)
        VALUES (%(camera_id)s, %(session_id)s, %(started_at)s, %(ended_at)s, %(duration_s)s, %(path)s,
            %(size_bytes)s, %(width)s, %(height)s, %(fps)s, %(codec)s, %(motion_mean)s, %(motion_peak)s,
            %(motion_timeline)s, %(motion_grid)s, %(cut_reason)s, %(continues)s, %(events)s)
        ON CONFLICT (path) DO UPDATE SET path = EXCLUDED.path
        RETURNING id
        """,
        {**meta, "session_id": session_id, "continues": continues,
         "motion_timeline": db.Jsonb(meta["motion_timeline"]), "motion_grid": db.Jsonb(meta["motion_grid"]),
         "events": db.Jsonb(meta.get("events", []))},
    ).fetchone()
    chunk_id = row["id"]
    c.execute("INSERT INTO jobs (chunk_id, stage) VALUES (%s, 'proxy') ON CONFLICT DO NOTHING", (chunk_id,))
    return chunk_id


class CameraRecorder:
    def __init__(self, cam: Camera, stop):
        self.cam = cam
        self.p = cam.recorder
        self.stop = stop
        self.last_progress = time.monotonic()
        self.sink = Sink(cam)
        self.tmp_dir = settings().recordings_dir / cam.id / ".partial"
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        for leftover in self.tmp_dir.glob("*.partial.mp4"):
            leftover.unlink()

    def _watchdog(self) -> None:
        """A stalled decoder or socket that never times out would freeze this camera silently; exit instead
        and let the supervisor start a fresh process."""
        while not self.stop.is_set():
            time.sleep(5)
            stalled = time.monotonic() - self.last_progress
            if stalled > STALL_EXIT_S and not self.stop.is_set():
                log.error("[%s] no packets for %.0f s, restarting recorder process", self.cam.id, stalled)
                os._exit(3)

    def run_forever(self) -> None:
        threading.Thread(target=self._watchdog, name=f"watchdog-{self.cam.id}", daemon=True).start()
        backoff = 2.0
        while not self.stop.is_set():
            reason = "stopped"
            started = time.time()
            try:
                self._run_session()
            except Exception as e:
                reason = f"{type(e).__name__}: {e}"
                log.warning("[%s] stream session ended: %s", self.cam.id, reason)
            finally:
                self.sink.close_session(reason)
            if self.stop.is_set():
                break
            backoff = 2.0 if time.time() - started > 60 else min(backoff * 2, 60.0)
            self.last_progress = time.monotonic() + backoff
            self.stop.wait(backoff)

    def _run_session(self) -> None:
        container = av.open(self.cam.rtsp_url, options={"rtsp_transport": "tcp", "timeout": "10000000"},
                            timeout=(15.0, 15.0))
        try:
            vs = container.streams.video[0]
            vs.thread_type = "AUTO"
            vs.codec_context.thread_count = DECODER_THREADS
            tb = vs.time_base
            fps = float(vs.average_rate or vs.guessed_rate or 25)
            width, height = vs.codec_context.width, vs.codec_context.height
            codec = vs.codec_context.name
            self.sink.open_session(width, height, fps, codec)
            log.info("[%s] connected %dx%d @ %.1f fps %s", self.cam.id, width, height, fps, codec)

            detector = MotionDetector(self.p, width, height)
            chunker = Chunker(self.p, vs, tb, self.tmp_dir,
                              lambda ch: self.sink.chunk_closed(ch, width, height, fps, codec))
            every = max(1, round(fps / self.p.analysis_fps))
            anchor: tuple[int, float] | None = None
            frame_i = 0
            connected_at = time.time()
            last_touch = connected_at
            last_snapshot = 0.0
            took_first_snapshot = False
            last_event: str | None = None

            def wall_of(pts: int) -> float:
                nonlocal anchor
                now = time.time()
                if anchor is None:
                    anchor = (pts, now)
                w = anchor[1] + float((pts - anchor[0]) * tb)
                if abs(w - now) > REANCHOR_DRIFT_S:
                    anchor = (pts, now)
                    w = now
                return w

            try:
                for packet in container.demux(vs):
                    self.last_progress = time.monotonic()
                    if self.stop.is_set():
                        break
                    if packet.pts is None or packet.dts is None:
                        continue
                    wall = wall_of(packet.pts)
                    chunker.on_packet(PacketRec(packet.pts, packet.dts, packet.duration or 0,
                                                packet.is_keyframe, bytes(packet), wall))
                    for frame in packet.decode():
                        frame_i += 1
                        if frame_i % every:
                            continue
                        fwall = wall_of(frame.pts) if frame.pts is not None else wall
                        gray = frame.reformat(width=detector.w, height=detector.h, format="gray").to_ndarray()
                        sample = detector.update(gray)
                        if sample.event:
                            chunker.on_event(fwall, sample.event, sample.detail)
                            if sample.event != last_event:
                                log.warning("[%s] camera view event: %s %s", self.cam.id, sample.event, sample.detail)
                        last_event = sample.event
                        chunker.on_motion(fwall, sample.score, sample.grid)
                        due_first = not took_first_snapshot and fwall - connected_at >= SNAPSHOT_AFTER_CONNECT_S
                        if due_first or (took_first_snapshot and fwall - last_snapshot >= self.p.heartbeat_s):
                            self.sink.snapshot(frame, fwall, sample.score,
                                               "session_start" if due_first else "heartbeat")
                            took_first_snapshot = True
                            last_snapshot = fwall
                    if time.time() - last_touch >= SESSION_TOUCH_S:
                        self.sink.touch_session()
                        last_touch = time.time()
            finally:
                chunker.flush("stopped" if self.stop.is_set() else "stream_end")
        finally:
            container.close()
