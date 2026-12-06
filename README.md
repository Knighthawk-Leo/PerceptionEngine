# PerceptionEngine

A standalone service that records cameras on motion, builds a knowledge base of what happens in front of each
camera, and answers natural-language questions about it. All model inference runs on a remote GPU machine
behind vLLM; this machine only decodes video on the CPU, stores data and serves the API.

```
RTSP ──▶ recorder (CPU motion detection, stream-copy mp4 chunks, heartbeat snapshots)
            │ chunk + motion timeline + motion grid
            ▼
         Postgres job queue ──▶ worker
                                 proxy        768px clip, 0.5–4 fps by chunk length, thumbnails   (CPU)
                                 analyze      VLM → structured facts: entities, actions, regions… (vlm_fast)
                                 embed_video  clip → text-aligned vector → Qdrant                 (mm_embed)
                                 embed_text   facts → caption vector → Qdrant                     (text_embed)
                                 camera card  VLM describes each camera from its snapshots         (vlm_fast)
            ▼
         API + UI  ── /api/search: video + caption vectors + full-text, fused, optional rerank
                   ── /api/ask:    plan → retrieve → VLM watches the top clips → cited answer
```

Architecture, diagrams and design notes: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Live knowledge graph and
pipeline lineage: `http://localhost:8710/graph`.

## Run it

Everything runs with Docker Compose:

```bash
docker compose up -d --build      # postgres, vjepa2, migrate, api, worker, recorder, web
```

| Service | What | Where |
|---|---|---|
| web | operator console (Next.js) | http://localhost:3000 |
| api | FastAPI backend, media, `/graph` | http://localhost:8710 |
| worker | pipeline jobs + knowledge maintenance | — |
| recorder | motion recorder, one process per camera | — |
| migrate | one-shot schema migration before the others start | — |
| postgres | VideoRAG's own database | localhost:5434 |
| vjepa2 | V-JEPA 2 dynamics embeddings on the local GPU | 127.0.0.1:8720 |

- `./data`, `models.json` and `config/` are bind-mounted, so recordings persist and endpoint edits apply without a rebuild.
- Qdrant is the host's existing instance, reached as `host.docker.internal:6333`. Override it with `DOCKER_QDRANT_URL`.
- Inside the containers, V-JEPA is addressed as `vjepa2:8000` (`VIDEORAG_MODEL_DYNAMICS_EMBED_ENDPOINT`).
- `.env` is for running on the host only. Compose variables are named `DOCKER_*` so they never pick it up.

Useful commands:

```bash
docker compose logs -f worker recorder
docker compose exec api python -m videorag.cli status
docker compose exec api python -m videorag.cli reset-stage analyze
docker compose restart recorder                         # stops cleanly, finishing open chunks
```

Running without Docker (development): `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`, then
`python -m videorag.cli setup | record | work | serve`. For the console, run `cd web && npm install && npm run dev`;
it proxies `/api` and `/media` to `http://localhost:8710`.

## Operator console

`web/` is a Next.js 16 app in the AVC console design language: Cockpit layout, Look 1 · Ikshana family, and the
shared meaning-colour table. It has dark and light themes.

| Workspace | Key | Content |
|---|---|---|
| Live | 1 | One tile per camera with the latest clip and the VLM's entity boxes in scene-box colours; single / split / quad layouts (L) |
| Clips | 2 | Every clip as a list or a grid of frames, with hybrid search, plus an inspector: what happened, entities, actions, motion, normality trace and pipeline lineage (J/K, Esc) |
| Ask | 3 | Questions answered from knowledge, then summaries, then clips, with cited clip cards and the retrieval plan |
| Alerts | 4 | "To review" queue and verdict inspector: the deep model's comparison with ordinary clips, and Real incident / This is normal feedback |
| Knowledge | 5 | Per-camera knowledge page and patterns/rules with approve, reject, edit and add, plus the knowledge graph with learning replay |
| Pipeline | 6 | Live lineage of every stage and knowledge layer |
| Settings | 7 | Theme, camera management (add, test, pause, remove), learning progress, model reachability |

The dock along the bottom is a timeline of clips (bar height is motion, colour is activity level), camera
crossings and feed health, with status at "now". Ctrl K opens "Go to or run…" (ask, search, open a clip, jump to a
workspace, re-learn). Fonts are bundled at build time, so the console works air-gapped.

## Models

[models.json](models.json) maps each role to an endpoint. The file is re-read continuously; jobs for a role
with no endpoint wait in the queue and run as soon as it is filled in.

| Role | Server | Model |
|---|---|---|
| vlm_fast | 192.168.0.153:6004 | Qwen3-VL-30B-A3B-Instruct-FP8 (10k context) |
| mm_embed | 192.168.0.210:6012 | Qwen3-VL-Embedding-8B (8k context, accepts video) |
| text_embed | 192.168.0.210:6011 | Qwen3-Embedding-4B |
| reranker | 192.168.0.153:6004 | Qwen3-VL-30B-A3B (listwise over clip descriptions, ~2s) |
| llm_agent | 192.168.0.153:7001 | Qwen3.8-27B-FP8, thinking off |
| vlm_deep | 192.168.0.153:7001 | Qwen3.8-27B-FP8, thinking on (multimodal) |
| dynamics_embed | local docker :8720 | V-JEPA 2 ViT-L |

No dedicated reranker is hosted, so `reranker` asks the fast 30B to score the top hits' descriptions in one call. `max_concurrency` in models.json caps in-flight requests per role; the video embedder is limited to 1 because it crashed under 4 concurrent video requests.
The 10k/8k context limits set the clip budgets in [videorag/media.py](videorag/media.py): 32 frames at 768px
(~5.5k tokens) for analysis and embedding, and a 16-frame 512px "small" rendition (~1.2k tokens) so Ask can
watch three clips in one request.

### V-JEPA 2 (local)

```bash
docker compose up -d vjepa2      # builds model_servers/vjepa2, weights go to ~/.cache/huggingface
curl localhost:8720/health
```

It uses the local GPU when the NVIDIA runtime is available (about 1.2 GB on the RTX 5050), else CPU
(`VJEPA_DEVICE=cpu`). Frames are sampled at a fixed 4 fps in 16-frame (4 s) windows so motion is measured on
the same time scale for every chunk length; frames are resized to 256x256 without cropping so events at the
frame edges are kept.

`VIDEORAG_MEDIA_TRANSFER=base64` (default) sends clips inline, so the GPU machine never needs to reach this one.
Set it to `url` (with `VIDEORAG_PUBLIC_BASE_URL`) to let the model servers fetch clips from `/media/...`.

## Cameras and the recorder

**Cameras are managed in the console** (Settings → Cameras):
- **Add:** a name and a stream URL. *Test connection* shows a live frame and the stream format before you save.
- **Pause / resume.**
- **Remove:** keep the history, or delete everything (clips, files, vectors, summaries, knowledge), which requires typing the camera's name.

The database is the source of truth. [config/cameras.json](config/cameras.json) seeds it once, on first start, and
supplies the recorder defaults. The recorder re-reads the camera list every 5 s, so changes apply without a restart.
Passwords in stream URLs are never returned by the API.

Motion is measured on a 320px grayscale copy at 5 fps against a background model. Each grid cell has a learned
noise floor, so constant flicker (LED strings, rack lights, on-screen clocks) stops triggering recordings.
*Ignore the on-screen clock* masks the top-left corner.

**Camera tampering.** The recorder also watches the camera's own view and records three kinds of event on the clip:
- `view_lost`: contrast or sharpness collapses (lens covered, blinded or sprayed);
- `large_occlusion`: something close to the lens fills 30% or more of the frame;
- `global_change`: most of the picture changes at once.

Any of these starts or extends a recording immediately. After a global change the background is relearned in 2 s,
so the camera is not blind just after someone interferes with it. The VLM also reports a `camera_view` (clear /
partly_blocked / blocked / moved_or_tilted / too_dark). Both feed the `camera_tamper` signal, which raises an alert
even during the learning period. On 38 minutes of normal footage from both cameras the recorder raised no events;
on the phone-in-front-of-the-lens clip it raised two. `videorag rescan-events` replays stored footage to fill these
events for clips recorded before the detector existed.

Chunks are cut without re-encoding, so boundaries fall on keyframes (every 4 s on the current cameras).
Strong motion gives short chunks (down to `min_chunk_s`), weak motion long ones (up to `max_chunk_s`);
consecutive chunks of one event are linked through `continues_chunk_id`. A heartbeat snapshot every
`heartbeat_s` records the scene when nothing moves.

The burned-in clocks on these cameras are wrong (one reads 1970), so every timestamp comes from this machine's
clock and the VLM is told to ignore the overlay.

## Data

- Postgres: cameras, camera_profiles (versioned cards), stream_sessions (online intervals, so "no chunk"
  can be told apart from "camera offline"), chunks, snapshots, jobs, chunk_media, observations (+ entities and
  actions as rows for counting), full-text index over the facts.
- Qdrant: `videorag_clip_video`, `videorag_clip_text`, created on first use with the dimension the model
  returns. Only collections with the `videorag_` prefix are ever created or written.
- Files under `data/`: recordings (+ sidecar JSON per chunk), derived proxies and thumbnails, snapshots.

## Testing without GPUs

`scripts/fake_models.py` mimics the vLLM endpoints (schema-valid JSON, deterministic vectors). Point a copy of
models.json at it together with a separate `VIDEORAG_DATABASE_URL`, `VIDEORAG_DATA_DIR` and
`VIDEORAG_COLLECTION_PREFIX`, so fake output never reaches the real knowledge base.

## Knowledge base (maintained continuously)

The worker runs a maintenance loop every minute ([videorag/kb](videorag/kb)) that keeps a layered memory per camera:

| Layer | Table | Maintained |
|---|---|---|
| Facts | `observations`, `observation_entities`, `observation_actions` | every clip |
| Vocabulary | `vocabulary`; `canonical_type` / `canonical_verb` / `canonical_location` | every minute — labels merged at embedding similarity >= 0.85, people words -> person, locations -> camera-card regions |
| Hour / day | `summaries` | each finished hour (stats + written summary); the day summary is refreshed as hours land |
| Patterns and rules | `knowledge_items` | induced from the stats and summaries every 3 h while a camera is learning, daily after; restated items are confirmed, unsupported ones retired; approved, rejected and operator items are never touched |
| Knowledge page | `knowledge_pages`, `data/kb/<camera>.md` | re-rendered whenever anything above changes |

Operators can approve, reject, edit or add patterns and rules in the UI (`/api/kb/...`). Camera-card rebuilds keep
existing region names so statistics stay continuous. Ask reads the knowledge base first, then hour/day
summaries for long windows, then individual clips.

## Normality model

Every analysed clip is scored ([videorag/normality.py](videorag/normality.py)) against its own camera's history,
with baselines looked up at the most specific slot that has enough data (weekday/weekend x hour -> hour -> part of
day -> any time):

| Signal | Meaning | Candidate when |
|---|---|---|
| activity_time | how often this slot has any motion | motion in < 5% of past hours |
| rare_fact | how often this actor / action / actor-in-region appears in the slot | < 5% of active hours |
| dynamics_novelty | V-JEPA 2 distance to the 5 nearest past clips (+-15 min excluded), as a percentile | top 1% |
| semantic_novelty | the same on caption vectors | top 1% |
| vlm_flag | the per-clip VLM saw a visibly concerning event | medium or high severity |

Until a camera has 24 online hours (`MIN_ONLINE_HOURS`) only `vlm_flag` raises candidates. Candidates are verified
by `vlm_deep`, which compares the clip with two ordinary clips from the same camera (nearest caption neighbours that
were not flagged) and the knowledge base: abnormal -> confirmed, normal -> dismissed, unclear -> review.
Operator feedback ("real incident" / "this is normal") is stored as an approved knowledge item, and clips that
closely match one marked normal (caption similarity >= 0.92) are not raised again.

## Not built yet

- Retention: recordings are kept forever for now (roughly 0.5–1 GB per camera-hour while recording).
- View-change detection (camera moved or re-pointed -> new card version and a new learning period).
- Cross-camera entity linking (same person seen on both cameras).
