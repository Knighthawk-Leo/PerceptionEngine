"""Turns a live packet stream plus motion samples into motion-adaptive mp4 chunks, without re-encoding.

A chunk starts at a keyframe up to pre_roll_s before motion began. While recording, its target length shrinks
as motion gets stronger (high motion -> min_chunk_s, low motion -> max_chunk_s), and it is cut at the first
keyframe after reaching that target; the next chunk then starts on that same keyframe and is linked to the
previous one. A chunk ends early once motion has been quiet for post_roll_s.
"""
from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Callable

import av
import numpy as np

from videorag.config import RecorderParams

log = logging.getLogger(__name__)

RING_EXTRA_S = 12.0
CONTINUITY_GAP_S = 10.0
INTENSITY_TAU_S = 3.0


@dataclass(slots=True)
class PacketRec:
    pts: int
    dts: int
    duration: int
    is_key: bool
    data: bytes
    wall: float


@dataclass
class ClosedChunk:
    tmp_path: Path
    started_wall: float
    ended_wall: float
    duration_s: float
    size_bytes: int
    packets: int
    cut_reason: str
    continues_previous: bool
    motion_timeline: list[float]
    motion_mean: float
    motion_peak: float
    motion_grid: list[list[float]]
    events: list[dict]


class ChunkWriter:
    def __init__(self, path: Path, template: av.video.stream.VideoStream, time_base: Fraction):
        self.path = path
        self.time_base = time_base
        self.container = av.open(str(path), mode="w", format="mp4", options={"movflags": "+faststart"})
        self.stream = self.container.add_stream_from_template(template)
        self.base: int | None = None
        self.last_dts: int | None = None
        self.first: PacketRec | None = None
        self.last: PacketRec | None = None
        self.count = 0
        self.bytes = 0

    def write(self, rec: PacketRec) -> None:
        if self.base is None:
            self.base = min(rec.dts, rec.pts)
            self.first = rec
        if self.last_dts is not None and rec.dts <= self.last_dts:
            return
        pkt = av.Packet(rec.data)
        pkt.pts = rec.pts - self.base
        pkt.dts = rec.dts - self.base
        pkt.duration = rec.duration
        pkt.time_base = self.time_base
        pkt.is_keyframe = rec.is_key
        pkt.stream = self.stream
        self.container.mux(pkt)
        self.last_dts = rec.dts
        self.last = rec
        self.count += 1
        self.bytes += len(rec.data)

    @property
    def started_wall(self) -> float:
        return self.first.wall if self.first else 0.0

    def media_duration(self) -> float:
        if not self.first or not self.last:
            return 0.0
        end = self.last.pts + (self.last.duration or 0)
        return float((end - self.first.pts) * self.time_base)

    def close(self) -> None:
        self.container.close()


@dataclass
class _Sample:
    wall: float
    score: float
    grid: np.ndarray


@dataclass
class Chunker:
    params: RecorderParams
    template: av.video.stream.VideoStream
    time_base: Fraction
    tmp_dir: Path
    on_closed: Callable[[ClosedChunk], None]
    ring: deque[PacketRec] = field(default_factory=deque)
    samples: deque[_Sample] = field(default_factory=deque)
    events: deque[tuple[float, str, dict]] = field(default_factory=deque)
    writer: ChunkWriter | None = None
    pending_start: bool = False
    continues_previous: bool = False
    above_since: float | None = None
    last_motion_wall: float = -math.inf
    last_chunk_end: float = -math.inf
    intensity: float = 0.0
    _last_sample_wall: float | None = None
    _seq: int = 0

    # ---- motion side ---------------------------------------------------------------------------

    def on_motion(self, wall: float, score: float, grid: np.ndarray) -> None:
        p = self.params
        self.samples.append(_Sample(wall, score, grid))
        horizon = wall - (p.max_chunk_s + p.pre_roll_s + RING_EXTRA_S)
        while self.samples and self.samples[0].wall < horizon:
            self.samples.popleft()

        dt = 0.0 if self._last_sample_wall is None else max(wall - self._last_sample_wall, 0.0)
        self._last_sample_wall = wall
        a = 1.0 - math.exp(-dt / INTENSITY_TAU_S) if dt else 1.0
        self.intensity += a * (score - self.intensity)

        if score >= p.stop_threshold:
            self.last_motion_wall = wall
        if self.writer is not None or self.pending_start:
            return
        if score >= p.start_threshold:
            self.above_since = self.above_since if self.above_since is not None else wall
            if wall - self.above_since >= p.start_min_s:
                self._start(self.above_since)
        else:
            self.above_since = None

    def on_event(self, wall: float, kind: str, detail: dict | None) -> None:
        """A camera-view event (possible tampering). It counts as motion, and starts a recording at once instead
        of waiting for start_min_s of sustained motion: interference with a camera is often brief."""
        self.events.append((wall, kind, detail or {}))
        horizon = wall - (self.params.max_chunk_s + self.params.pre_roll_s + RING_EXTRA_S)
        while self.events and self.events[0][0] < horizon:
            self.events.popleft()
        self.last_motion_wall = wall
        if self.writer is None and not self.pending_start:
            self._start(wall)

    def target_length(self) -> float:
        p = self.params
        lo, hi = math.log(p.low_motion), math.log(p.high_motion)
        x = (math.log(max(self.intensity, 1e-6)) - lo) / (hi - lo)
        x = min(max(x, 0.0), 1.0)
        return p.max_chunk_s - (p.max_chunk_s - p.min_chunk_s) * x

    # ---- packet side ---------------------------------------------------------------------------

    def on_packet(self, rec: PacketRec) -> None:
        p = self.params
        if self.writer is None:
            if self.pending_start and rec.is_key:
                self.pending_start = False
                self._open([rec])
                return
            self.ring.append(rec)
            horizon = rec.wall - (p.pre_roll_s + RING_EXTRA_S)
            while len(self.ring) > 1 and self.ring[0].wall < horizon:
                self.ring.popleft()
            return

        elapsed = rec.wall - self.writer.started_wall
        quiet = rec.wall - self.last_motion_wall
        if quiet >= p.post_roll_s and elapsed >= p.min_chunk_s:
            self._close("motion_end")
            self.ring.append(rec)
            return
        if rec.is_key and elapsed >= self.target_length():
            self._close("max_length" if elapsed >= p.max_chunk_s else "target_length")
            self.continues_previous = True
            self._open([rec])
            return
        self.writer.write(rec)

    def flush(self, reason: str = "stream_end") -> None:
        if self.writer is not None:
            self._close(reason)
        self.pending_start = False
        self.ring.clear()

    # ---- internals -----------------------------------------------------------------------------

    def _start(self, trigger_wall: float) -> None:
        self.above_since = None
        cutoff = trigger_wall - self.params.pre_roll_s
        keys = [i for i, r in enumerate(self.ring) if r.is_key]
        if not keys:
            self.pending_start = True
            self.continues_previous = trigger_wall - self.last_chunk_end <= CONTINUITY_GAP_S
            return
        before = [i for i in keys if self.ring[i].wall <= cutoff]
        idx = before[-1] if before else keys[0]
        start_packets = list(self.ring)[idx:]
        self.ring.clear()
        self.continues_previous = start_packets[0].wall - self.last_chunk_end <= CONTINUITY_GAP_S
        self._open(start_packets)

    def _open(self, packets: list[PacketRec]) -> None:
        self._seq += 1
        path = self.tmp_dir / f"chunk-{self._seq}.partial.mp4"
        self.writer = ChunkWriter(path, self.template, self.time_base)
        for r in packets:
            self.writer.write(r)

    def _close(self, reason: str) -> None:
        w = self.writer
        self.writer = None
        assert w is not None
        try:
            w.close()
        except Exception:
            log.exception("closing chunk writer failed")
        duration = w.media_duration()
        if w.count < 2 or duration < 1.0:
            w.path.unlink(missing_ok=True)
            self.continues_previous = False
            return
        start, end = w.started_wall, w.started_wall + duration
        self.last_chunk_end = end
        timeline, mean, peak, grid = self._motion_stats(start, end)
        closed = ClosedChunk(
            tmp_path=w.path, started_wall=start, ended_wall=end, duration_s=duration,
            size_bytes=w.path.stat().st_size, packets=w.count, cut_reason=reason,
            continues_previous=self.continues_previous, motion_timeline=timeline,
            motion_mean=mean, motion_peak=peak, motion_grid=grid, events=self._event_spans(start, end),
        )
        self.continues_previous = False
        try:
            self.on_closed(closed)
        except Exception:
            log.exception("chunk sink failed for %s", w.path)

    def _event_spans(self, start: float, end: float) -> list[dict]:
        """Collapse per-sample events into spans of one kind: {kind, start_s, end_s, samples, worst}."""
        spans: list[dict] = []
        for wall, kind, detail in self.events:
            if not (start - 1.0 <= wall <= end):
                continue
            t = round(max(wall - start, 0.0), 2)
            last = spans[-1] if spans and spans[-1]["kind"] == kind else None
            if last and t - last["end_s"] <= 1.5:
                last["end_s"] = t
                last["samples"] += 1
                for k, v in detail.items():
                    if isinstance(v, (int, float)):
                        cur = last["worst"].get(k)
                        last["worst"][k] = v if cur is None else (min(cur, v) if k.endswith("ratio") else max(cur, v))
            else:
                spans.append({"kind": kind, "start_s": t, "end_s": t, "samples": 1, "worst": dict(detail)})
        return spans

    def _motion_stats(self, start: float, end: float) -> tuple[list[float], float, float, list[list[float]]]:
        sel = [s for s in self.samples if start <= s.wall <= end]
        seconds = max(1, math.ceil(end - start))
        timeline = [0.0] * seconds
        for s in sel:
            i = min(int(s.wall - start), seconds - 1)
            timeline[i] = max(timeline[i], s.score)
        if sel:
            scores = np.array([s.score for s in sel])
            grid = np.mean([s.grid for s in sel], axis=0)
            mean, peak = float(scores.mean()), float(scores.max())
        else:
            grid = np.zeros((self.params.grid_rows, self.params.grid_cols))
            mean = peak = 0.0
        return ([round(x, 4) for x in timeline], round(mean, 5), round(peak, 5),
                np.round(grid, 4).tolist())
