from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _path(value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (ROOT / p).resolve()


@dataclass(frozen=True)
class RecorderParams:
    analysis_fps: float = 5
    analysis_width: int = 320
    grid_rows: int = 9
    grid_cols: int = 16
    start_threshold: float = 0.006
    stop_threshold: float = 0.003
    start_min_s: float = 0.8
    warmup_s: float = 20
    pre_roll_s: float = 3
    post_roll_s: float = 4
    min_chunk_s: float = 8
    max_chunk_s: float = 60
    low_motion: float = 0.005
    high_motion: float = 0.05
    global_change_ratio: float = 0.5
    auto_mask: bool = True
    auto_mask_duty: float = 0.6
    heartbeat_s: float = 600
    ignore_regions: list[list[float]] = field(default_factory=list)


@dataclass(frozen=True)
class Camera:
    id: str
    name: str
    rtsp_url: str
    timezone: str
    enabled: bool
    recorder: RecorderParams


@dataclass(frozen=True)
class ModelSpec:
    role: str
    hf_model: str
    served_model_name: str
    endpoint: str
    api_key: str
    backend: str = "vllm"
    thinking: bool | None = None
    max_model_len: int | None = None
    max_concurrency: int | None = None

    @property
    def configured(self) -> bool:
        return bool(self.endpoint)

    @property
    def version(self) -> str:
        return f"{self.hf_model}@{self.backend}"


@dataclass(frozen=True)
class Settings:
    database_url: str
    qdrant_url: str
    qdrant_api_key: str | None
    collection_prefix: str
    data_dir: Path
    cameras_file: Path
    models_file: Path
    api_host: str
    api_port: int
    media_transfer: str
    public_base_url: str
    worker_threads: int
    allow_thinking: bool

    @property
    def recordings_dir(self) -> Path:
        return self.data_dir / "recordings"

    @property
    def derived_dir(self) -> Path:
        return self.data_dir / "derived"

    @property
    def snapshots_dir(self) -> Path:
        return self.data_dir / "snapshots"

    def rel(self, path: Path) -> str:
        return str(path.resolve().relative_to(self.data_dir))

    def abs(self, rel_path: str) -> Path:
        p = (self.data_dir / rel_path).resolve()
        if not p.is_relative_to(self.data_dir):
            raise ValueError(f"path escapes data dir: {rel_path}")
        return p


@lru_cache(maxsize=1)
def settings() -> Settings:
    _load_dotenv(ROOT / ".env")
    env = os.environ.get
    s = Settings(
        database_url=env("VIDEORAG_DATABASE_URL", "postgresql://videorag:videorag@localhost:5434/videorag"),
        qdrant_url=env("VIDEORAG_QDRANT_URL", "http://localhost:6333"),
        qdrant_api_key=env("VIDEORAG_QDRANT_API_KEY") or None,
        collection_prefix=env("VIDEORAG_COLLECTION_PREFIX", "videorag_"),
        data_dir=_path(env("VIDEORAG_DATA_DIR", "./data")),
        cameras_file=_path(env("VIDEORAG_CAMERAS_FILE", "./config/cameras.json")),
        models_file=_path(env("VIDEORAG_MODELS_FILE", "./models.json")),
        api_host=env("VIDEORAG_API_HOST", "0.0.0.0"),
        api_port=int(env("VIDEORAG_API_PORT", "8710")),
        media_transfer=env("VIDEORAG_MEDIA_TRANSFER", "base64"),
        public_base_url=env("VIDEORAG_PUBLIC_BASE_URL", "http://localhost:8710").rstrip("/"),
        worker_threads=int(env("VIDEORAG_WORKER_THREADS", "4")),
        allow_thinking=env("VIDEORAG_ALLOW_THINKING", "0").lower() in ("1", "true", "yes"),
    )
    for d in (s.data_dir, s.recordings_dir, s.derived_dir, s.snapshots_dir):
        d.mkdir(parents=True, exist_ok=True)
    return s


def load_camera_file() -> dict[str, Any]:
    return json.loads(settings().cameras_file.read_text())


def _params(defaults: dict[str, Any], overrides: dict[str, Any] | None) -> RecorderParams:
    known = set(RecorderParams.__dataclass_fields__)
    merged = {**defaults, **(overrides or {})}
    return RecorderParams(**{k: v for k, v in merged.items() if k in known})


def file_cameras() -> list[Camera]:
    """Cameras listed in config/cameras.json — used once, to seed the database."""
    raw = load_camera_file()
    defaults = raw.get("recorder_defaults", {})
    return [Camera(id=c["id"], name=c.get("name", c["id"]), rtsp_url=c["rtsp_url"], timezone=c.get("timezone", "UTC"),
                   enabled=c.get("enabled", True), recorder=_params(defaults, c.get("recorder")))
            for c in raw["cameras"]]


def load_cameras(include_disabled: bool = False) -> list[Camera]:
    """Cameras from the database (the source of truth since the console can add and remove them)."""
    from videorag import db
    defaults = load_camera_file().get("recorder_defaults", {})
    rows = db.fetch_all(
        "SELECT id, name, rtsp_url, timezone, enabled, config FROM cameras WHERE deleted_at IS NULL"
        + ("" if include_disabled else " AND enabled") + " ORDER BY created_at, id")
    return [Camera(id=r["id"], name=r["name"], rtsp_url=r["rtsp_url"], timezone=r["timezone"], enabled=r["enabled"],
                   recorder=_params(defaults, r["config"])) for r in rows]


def load_models() -> dict[str, ModelSpec]:
    """Re-read on every call so pasting an endpoint into models.json takes effect without a restart."""
    raw = json.loads(settings().models_file.read_text())
    out = {}
    for role, m in raw["models"].items():
        # VIDEORAG_MODEL_<ROLE>_ENDPOINT overrides models.json, e.g. inside docker compose the local V-JEPA
        # server is http://vjepa2:8000 rather than http://127.0.0.1:8720.
        endpoint = os.environ.get(f"VIDEORAG_MODEL_{role.upper()}_ENDPOINT") or m.get("endpoint") or ""
        out[role] = ModelSpec(
            role=role,
            hf_model=m.get("hf_model", ""),
            served_model_name=m.get("served_model_name", role),
            endpoint=endpoint.rstrip("/"),
            api_key=m.get("api_key") or "",
            backend=m.get("backend", "vllm"),
            thinking=m.get("thinking"),
            max_model_len=m.get("max_model_len"),
            max_concurrency=m.get("max_concurrency"),
        )
    return out


def model(role: str) -> ModelSpec | None:
    spec = load_models().get(role)
    return spec if spec and spec.configured else None
