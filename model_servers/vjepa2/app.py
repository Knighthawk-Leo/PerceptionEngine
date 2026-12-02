"""V-JEPA 2 dynamics-embedding server.

POST /v1/embed/video (multipart `file`) -> one L2-normalised vector per fixed-rate window plus their mean.

Frames are sampled at a fixed rate (VJEPA_SAMPLE_FPS) rather than spread over the clip, so a window always spans
the same real time and motion in an 8 s chunk and a 60 s chunk is measured on the same scale. Each frame is
resized to the full 256x256 input without cropping, because CCTV events often happen at the edges of the frame.
"""
from __future__ import annotations

import logging
import os
import tempfile
import time

import av
import numpy as np
import torch
from fastapi import FastAPI, File, HTTPException, UploadFile
from transformers import AutoModel

logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("vjepa2")

MODEL_ID = os.environ.get("VJEPA_MODEL", "facebook/vjepa2-vitl-fpc64-256")
DEVICE_PREF = os.environ.get("VJEPA_DEVICE", "auto")
SAMPLE_FPS = float(os.environ.get("VJEPA_SAMPLE_FPS", "4"))
FRAMES_PER_WINDOW = int(os.environ.get("VJEPA_FRAMES_PER_WINDOW", "16"))
MAX_WINDOWS = int(os.environ.get("VJEPA_MAX_WINDOWS", "16"))
BATCH = int(os.environ.get("VJEPA_BATCH", "4"))
SIZE = 256
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

if DEVICE_PREF == "auto":
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
else:
    device = torch.device(DEVICE_PREF)
dtype = torch.float16 if device.type == "cuda" else torch.float32

log.info("loading %s on %s (%s)", MODEL_ID, device, dtype)
model = AutoModel.from_pretrained(MODEL_ID, dtype=dtype).to(device).eval()
DIM = int(model.config.hidden_size)
log.info("model ready: dim=%d, %s", DIM, torch.cuda.get_device_name(0) if device.type == "cuda" else "cpu")

app = FastAPI(title="V-JEPA 2 dynamics embeddings")


def _decode(path: str) -> tuple[np.ndarray, list[float]]:
    frames, times = [], []
    with av.open(path) as c:
        stream = c.streams.video[0]
        stream.thread_type = "AUTO"
        step = 1.0 / SAMPLE_FPS
        start = None
        next_t = 0.0
        limit = MAX_WINDOWS * FRAMES_PER_WINDOW
        for frame in c.decode(stream):
            t = float(frame.pts * stream.time_base) if frame.pts is not None else len(times) * step
            start = t if start is None else start
            rel = t - start
            if rel + 1e-6 < next_t:
                continue
            frames.append(frame.to_ndarray(width=SIZE, height=SIZE, format="rgb24"))
            times.append(round(rel, 3))
            while next_t <= rel + 1e-6:
                next_t += step
            if len(frames) >= limit:
                break
    if not frames:
        raise ValueError("no decodable frames")
    return np.stack(frames), times


def _windows(frames: np.ndarray, times: list[float]) -> list[tuple[np.ndarray, float, float]]:
    out = []
    n = len(frames)
    for s in range(0, n, FRAMES_PER_WINDOW):
        chunk = frames[s:s + FRAMES_PER_WINDOW]
        if len(chunk) < FRAMES_PER_WINDOW:
            if out and len(chunk) < FRAMES_PER_WINDOW // 2:
                break
            pad = np.repeat(chunk[-1:], FRAMES_PER_WINDOW - len(chunk), axis=0)
            chunk = np.concatenate([chunk, pad])
        end_idx = min(s + FRAMES_PER_WINDOW, n) - 1
        out.append((chunk, times[s], times[end_idx] + 1.0 / SAMPLE_FPS))
    return out


@torch.inference_mode()
def _embed(windows: list[np.ndarray]) -> np.ndarray:
    vecs = []
    for i in range(0, len(windows), BATCH):
        x = np.stack(windows[i:i + BATCH]).astype(np.float32) / 255.0        # B,T,H,W,C
        x = (x - MEAN) / STD
        x = torch.from_numpy(x).permute(0, 1, 4, 2, 3).contiguous()           # B,T,C,H,W
        x = x.to(device=device, dtype=dtype)
        hidden = model.get_vision_features(pixel_values_videos=x)             # B,N,D
        v = hidden.float().mean(dim=1)
        vecs.append(torch.nn.functional.normalize(v, dim=-1).cpu().numpy())
    return np.concatenate(vecs)


@app.get("/health")
def health() -> dict:
    return {"status": "ok", "model": MODEL_ID, "device": str(device), "dim": DIM}


@app.post("/v1/embed/video")
async def embed_video(file: UploadFile = File(...)) -> dict:
    t0 = time.time()
    with tempfile.NamedTemporaryFile(suffix=".mp4") as tmp:
        tmp.write(await file.read())
        tmp.flush()
        try:
            frames, times = _decode(tmp.name)
        except Exception as e:
            raise HTTPException(400, f"could not decode video: {e}")
    t1 = time.time()
    wins = _windows(frames, times)
    vecs = _embed([w[0] for w in wins])
    pooled = vecs.mean(axis=0)
    pooled /= np.linalg.norm(pooled) or 1.0
    t2 = time.time()
    return {
        "model": MODEL_ID,
        "dim": DIM,
        "device": str(device),
        "fps": SAMPLE_FPS,
        "frames_per_window": FRAMES_PER_WINDOW,
        "frames": len(frames),
        "embedding": pooled.tolist(),
        "windows": [{"start_s": w[1], "end_s": round(w[2], 3), "embedding": v.tolist()} for w, v in zip(wins, vecs)],
        "timings_ms": {"decode": round((t1 - t0) * 1000), "inference": round((t2 - t1) * 1000)},
    }
