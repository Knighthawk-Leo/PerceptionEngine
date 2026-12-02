"""Stage registry. Each stage is idempotent and returns the model_version string that produced its output.

Chunk -> proxy -> analyze -> embed_text -> score -> (verify, only for anomaly candidates)
              |-> embed_video
              \\-> embed_dynamics   (V-JEPA 2 on the original chunk)
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from videorag import db, inference, media, normality, vectors
from videorag.config import model, settings
from videorag.pipeline import analyze


@dataclass(frozen=True)
class Stage:
    name: str
    model_role: str | None
    run: Callable[[dict], str]
    next: tuple[str, ...]


def _local_start(chunk: dict) -> datetime:
    tz = db.fetch_one("SELECT timezone FROM cameras WHERE id = %s", (chunk["camera_id"],))["timezone"]
    return chunk["started_at"].astimezone(ZoneInfo(tz))


def run_proxy(chunk: dict) -> str:
    s = settings()
    src = s.abs(chunk["path"])
    out_dir = s.derived_dir / chunk["camera_id"] / str(chunk["id"])
    p = media.build_proxy(src, out_dir, chunk["duration_s"], chunk["motion_timeline"] or [])
    thumbs = [{**t, "path": s.rel(out_dir / t["file"])} for t in p.thumbs]
    db.execute(
        """INSERT INTO chunk_media (chunk_id, proxy_path, proxy_fps, proxy_frames, proxy_width, proxy_height, thumbs,
               small_path, small_frames)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (chunk_id) DO UPDATE SET proxy_path = EXCLUDED.proxy_path, proxy_fps = EXCLUDED.proxy_fps,
               proxy_frames = EXCLUDED.proxy_frames, proxy_width = EXCLUDED.proxy_width,
               proxy_height = EXCLUDED.proxy_height, thumbs = EXCLUDED.thumbs, small_path = EXCLUDED.small_path,
               small_frames = EXCLUDED.small_frames, created_at = now()""",
        (chunk["id"], s.rel(p.path), p.fps, p.frames, p.width, p.height, db.Jsonb(thumbs), s.rel(p.small_path),
         p.small_frames))
    return media.PROXY_VERSION


def _media(chunk: dict) -> tuple[Path, Path | None, list[Path]]:
    s = settings()
    m = db.fetch_one("SELECT * FROM chunk_media WHERE chunk_id = %s", (chunk["id"],))
    if m is None:
        raise RuntimeError("proxy missing")
    small = s.abs(m["small_path"]) if m.get("small_path") else None
    return s.abs(m["proxy_path"]), small, [s.abs(t["path"]) for t in m["thumbs"]]


def run_embed_video(chunk: dict) -> str:
    proxy, small, thumbs = _media(chunk)
    vec, method = inference.embed_video(proxy, small, thumbs)
    spec = model("mm_embed")
    payload = vectors.chunk_payload(chunk, _local_start(chunk), spec.hf_model)
    payload["method"] = method
    vectors.upsert(vectors.CLIP_VIDEO, chunk["id"], vec, payload)
    return f"{spec.version}|{method}"


def caption_document(obs: dict) -> str:
    return f"{obs['summary']}\n{obs['facts_text']}".strip()


def run_embed_text(chunk: dict) -> str:
    obs = db.fetch_one("SELECT summary, facts_text, activity_level, motion_source FROM observations WHERE chunk_id = %s",
                       (chunk["id"],))
    if obs is None:
        raise RuntimeError("observation missing")
    [vec] = inference.embed_texts([caption_document(obs)])
    spec = model("text_embed")
    payload = vectors.chunk_payload(chunk, _local_start(chunk), spec.hf_model)
    payload.update(activity_level=obs["activity_level"], motion_source=obs["motion_source"])
    vectors.upsert(vectors.CLIP_TEXT, chunk["id"], vec, payload)
    return spec.version


def run_embed_dynamics(chunk: dict) -> str:
    out = inference.embed_dynamics(settings().abs(chunk["path"]))
    spec = model("dynamics_embed")
    payload = vectors.chunk_payload(chunk, _local_start(chunk), out.get("model", spec.hf_model))
    payload.update(windows=len(out.get("windows", [])), sample_fps=out.get("fps"))
    vectors.upsert(vectors.CLIP_DYNAMICS, chunk["id"], out["embedding"], payload)
    return f"{spec.version}|fps{out.get('fps')}x{out.get('frames_per_window')}"


STAGES: dict[str, Stage] = {
    "proxy": Stage("proxy", None, run_proxy, ("analyze", "embed_video", "embed_dynamics")),
    "analyze": Stage("analyze", "vlm_fast", analyze.run, ("embed_text",)),
    "embed_video": Stage("embed_video", "mm_embed", run_embed_video, ()),
    "embed_text": Stage("embed_text", "text_embed", run_embed_text, ("score",)),
    "score": Stage("score", "text_embed", normality.score, ()),
    "verify": Stage("verify", "vlm_deep", normality.verify, ()),
    "embed_dynamics": Stage("embed_dynamics", "dynamics_embed", run_embed_dynamics, ()),
}
