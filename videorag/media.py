"""CPU-only ffmpeg work: the small 'proxy' clip sent to the models, and thumbnails."""
from __future__ import annotations

import json
import math
import subprocess
from dataclasses import dataclass
from pathlib import Path

# Token cost on Qwen3-VL is ~172 tokens/frame at 768px and ~75 at 512px (measured). 32 frames at 768px (~5.5k)
# fits the 8192-token embedding server and leaves room for prompt and output on the 10k-token VLM.
PROXY_WIDTH = 768
FRAME_BUDGET = 32
SMALL_WIDTH = 512
SMALL_FRAMES = 16
MIN_FPS = 0.5
MAX_FPS = 4.0
PROXY_VERSION = f"proxy-v2:w{PROXY_WIDTH}:f{FRAME_BUDGET}:s{SMALL_WIDTH}x{SMALL_FRAMES}"


@dataclass
class Proxy:
    path: Path
    fps: float
    frames: int
    width: int
    height: int
    thumbs: list[dict]
    small_path: Path
    small_frames: int


def proxy_fps(duration_s: float, budget: int = FRAME_BUDGET, min_fps: float = MIN_FPS) -> float:
    """Short clips (high motion) get dense sampling, long low-motion clips sparse, within one frame budget.
    Rounded down so the whole clip is covered without exceeding the budget."""
    fps = min(max(budget / max(duration_s, 0.1), min_fps), MAX_FPS)
    return math.floor(fps * 2) / 2 if fps >= 1 else max(math.floor(fps * 100) / 100, 0.01)


def _run(args: list[str]) -> None:
    r = subprocess.run(args, capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed ({r.returncode}): {r.stderr[-1500:]}")


def probe(path: Path) -> dict:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets",
         "-show_entries", "stream=width,height,nb_read_packets,avg_frame_rate:format=duration",
         "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {r.stderr[-500:]}")
    d = json.loads(r.stdout)
    st = d["streams"][0]
    return {"width": st["width"], "height": st["height"], "frames": int(st.get("nb_read_packets", 0)),
            "duration": float(d["format"].get("duration", 0))}


def build_proxy(src: Path, out_dir: Path, duration_s: float, motion_timeline: list[float]) -> Proxy:
    out_dir.mkdir(parents=True, exist_ok=True)
    fps = proxy_fps(duration_s)
    out = out_dir / "proxy.mp4"
    _run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-an",
          "-vf", f"fps={fps},scale={PROXY_WIDTH}:-2:flags=area",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-pix_fmt", "yuv420p",
          "-movflags", "+faststart", str(out)])
    info = probe(out)
    small = out_dir / "small.mp4"
    _run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-an",
          "-vf", f"fps={proxy_fps(duration_s, SMALL_FRAMES, min_fps=0.05)},scale={SMALL_WIDTH}:-2:flags=area",
          "-frames:v", str(SMALL_FRAMES), "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
          "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(small)])
    small_info = probe(small)

    thumbs = []
    peak_s = max(range(len(motion_timeline)), key=lambda i: motion_timeline[i]) + 0.5 if motion_timeline else duration_s / 2
    picks = {"start": min(1.0, duration_s * 0.1), "peak": min(peak_s, max(duration_s - 0.5, 0)),
             "end": max(duration_s - 1.0, 0)}
    for name, t in picks.items():
        jpg = out_dir / f"thumb_{name}.jpg"
        _run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.2f}", "-i", str(src), "-frames:v", "1",
              "-vf", "scale=960:-2:flags=area", "-q:v", "3", str(jpg)])
        if jpg.exists():
            thumbs.append({"name": name, "t": round(t, 2), "file": jpg.name})
    return Proxy(out, fps, info["frames"], info["width"], info["height"], thumbs, small, small_info["frames"])


def model_image(path: Path, cache_dir: Path, width: int = PROXY_WIDTH) -> Path:
    """Downscaled copy of a still for model input: a 1080p frame costs ~2k tokens on Qwen3-VL, 768px ~340."""
    out = cache_dir / f"{path.stem}_w{width}.jpg"
    if not out.exists():
        cache_dir.mkdir(parents=True, exist_ok=True)
        _run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-vf", f"scale={width}:-2:flags=area", "-q:v", "3",
              str(out)])
    return out
