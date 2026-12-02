# VideoRAG architecture

VideoRAG watches fixed CCTV cameras, records only when something moves, and turns those recordings into a
knowledge base that answers questions in plain language: *what happened*, *when*, *is this normal here*. It learns
each camera's normal routine on its own and raises alerts when something departs from it.

This document explains how the pieces fit together. To install and run it, see [README.md](../README.md).
Diagram sources are in [diagrams/](diagrams/) (Mermaid); re-render them with `scripts/render_diagrams.sh`.

## Deployment and console (current)

Everything runs as one Docker Compose project (see [README.md](../README.md#run-it)):
- `api`, `worker`, `recorder` and a one-shot `migrate` share one Python image.
- `web` is the Next.js operator console on :3000; it proxies `/api` and `/media` to `api`.
- `postgres` and `vjepa2` are separate containers. Qdrant stays the host's instance.

The console follows the AVC console design canvas: Cockpit layout, Look 1 · Ikshana family, and the shared
meaning-colour table. Its workspaces are Live, Clips, Ask, Alerts, Knowledge, Pipeline and Settings, with a
timeline dock and a Ctrl K command palette. The system diagram below shows the same components; on this host they
now run as containers rather than separate processes.

Shutdown is signal-safe throughout. Signal handlers only flip plain flags; the recorder supervisor stops each
camera process with SIGTERM, and each process finishes its open chunk. A per-camera watchdog restarts a camera
process that has received no packets for 60 s.

## Design principles

| Principle | What it means in practice |
|---|---|
| **On-prem, air-gapped** | Every model is self-hosted behind vLLM (or a local container) and reached over HTTP. Clips are sent inline as base64, so model servers never need to reach back into this host. |
| **VLM-only, no tracking** | There is no detector, tracker or ReID model. Motion comes from a cheap CPU motion detector plus V-JEPA 2 embeddings; *what* happened comes from a vision-language model's structured output. |
| **Motion-adaptive chunks** | The recorder writes clips only while there is motion. Strong motion gives short clips (8 s), weak motion long ones (up to 60 s), so a clip roughly holds one "event". |
| **Any scene** | Nothing is domain-specific. Each camera's environment (scene, named regions, what normally happens) is learned from its own snapshots and history. |
| **CocoIndex-style lineage** | Each processing step is a job keyed by `(chunk, stage)` and records the `model_version` that produced its output. Swapping a model re-runs only that stage and everything downstream of it. |
| **Hindsight-style layered memory** | Raw facts are consolidated into vocabulary, hourly and daily summaries, then patterns and rules, then a readable page per camera. Questions are answered from the top layer down. |
| **Thinking mode off** | Every chat request sends `enable_thinking: false` unless `VIDEORAG_ALLOW_THINKING=1`. Reasoning is instead requested as the first field of a JSON answer, which proved far faster on these servers. |

## 1. System and deployment

![System and deployment](diagrams/system.svg)

Three kinds of process run on the VideoRAG host:

- **recorder**: one process per camera.
- **worker**: four job threads, a knowledge-base thread, and a camera-card check every 5 minutes.
- **API + UI** on port 8710.

State lives in VideoRAG's own Postgres container (port 5434). Vectors live in the existing local Qdrant (6333); only collections with the `videorag_` prefix are ever created or written. Files live under `data/`.

The only GPU work on this host is V-JEPA 2 in its own container. Everything else runs on two GPU servers, mapped per role in [models.json](../models.json):

| Role | Server | Model | Used for |
|---|---|---|---|
| `vlm_fast` | 192.168.0.153:6004 | Qwen3-VL-30B-A3B-FP8 | per-clip analysis, camera cards, final answers |
| `reranker` | 192.168.0.153:6004 | same | listwise scoring of search hits |
| `llm_agent` | 192.168.0.153:7001 | Qwen3.8-27B-FP8 | query plans, summaries, pattern/rule induction |
| `vlm_deep` | 192.168.0.153:7001 | same | second opinion on candidate anomalies |
| `mm_embed` | 192.168.0.210:6012 | Qwen3-VL-Embedding-8B | clip and query vectors in one video–text space (max 1 request in flight) |
| `text_embed` | 192.168.0.210:6011 | Qwen3-Embedding-4B | caption vectors, vocabulary and region matching |
| `dynamics_embed` | local :8720 | V-JEPA 2 ViT-L | motion "fingerprints" for novelty scoring |

**Limits that shaped the design:**
- **Context:** the chat servers allow 10k tokens and the embedders 8,192.
- **Video cost:** Qwen3-VL uses about 172 tokens per frame at 768px.
- **Clip renditions:** two are made per clip. A 32-frame 768px "proxy" (~5.5k tokens) is used for analysis and embedding. A 16-frame 512px "small" rendition (~1.2k tokens) lets three clips fit into one answer or verification request.
- **Truncation:** these servers shorten a reply instead of rejecting an over-long prompt, so every prompt is budgeted well under the limit.

## 2. Motion recorder

![Recorder state machine](diagrams/recorder.svg)

The recorder decodes each 1080p stream on the CPU and analyses every 5th frame as a 320px grayscale image (under 10% of one core per camera, decode included).

**Motion detection.** A MOG2 background model marks changed pixels, and the frame is split into a 9×16 grid. Each cell has its own noise floor, tracked as its 75th percentile. Blinking rack LEDs, festival lights and the ticking on-screen clock raise their cells' floors and stop triggering recordings. A person walking through still jumps far above the floor. If more than half the frame changes at once (lights switching to IR, camera knocked), the background is relearned.

**Writing clips.** Packets are written without re-encoding, so cuts fall on keyframes (every 4 s on these cameras):
- A clip starts at the last keyframe up to 3 s before motion began.
- Each clip's target length shrinks as motion gets stronger.
- A clip cut while motion continues is linked to the next one through `continues_chunk_id`.
- Every clip also gets a sidecar JSON. If Postgres was unreachable, `videorag ingest` recovers from it.
- A snapshot every 10 minutes records the scene even when nothing moves.
- `stream_sessions` records when each camera was online, so "no clips" can be told apart from "camera offline".

The burned-in clocks on these cameras are wrong (one reads 1970). All times come from the host clock.

## 3. Per-clip pipeline

![Pipeline](diagrams/pipeline.svg)

Every closed clip enters a Postgres-backed job queue: one row per `(chunk, stage)`, claimed with `FOR UPDATE SKIP LOCKED`, oldest clip first.

**Rules:**
- When a stage finishes, its downstream stages are (re-)queued.
- A role with no endpoint in models.json simply leaves its jobs waiting.
- A server that is down reschedules the job in 120 s without using up an attempt, and the worker stops claiming that stage for a minute.
- Ordinary failures back off exponentially, up to 6 attempts.

**Typical timings:**

| Stage | Time |
|---|---|
| proxy (CPU) | ~0.6–1 s |
| analyze | 14–17 s |
| embed_video | ~1–2 s |
| embed_dynamics (V-JEPA 2) | 0.3 s for an 8 s clip, 2.7 s for a 44 s clip (RTX 5050, ~1.2 GB VRAM) |
| embed_text | ~0.1–0.5 s |
| score | ~0.2 s |
| verify (only for candidates) | ~23 s |

`analyze` asks for entities, actions, scene, summary, labels and "unusual" events, in that order. Schema-constrained decoding generates fields in schema order, so the model lists what it sees before it summarises. The camera card and the previous clip's summary are given as context.

## 4. Knowledge base and continuous learning

![Knowledge base](diagrams/knowledge.svg)

The knowledge base is a layered memory per camera, kept current by a tick that runs every 60 s inside the worker:

1. **Facts:** what each clip contains (`observations`, `observation_entities`, `observation_actions`).
2. **Vocabulary:** the VLM's free-text labels merged into countable ones by embedding similarity (≥ 0.85).
   - Merged: walks / walking / walk; sits / sitting / is sitting; box / boxes / cardboard box.
   - Kept apart: enters / exits (0.76).
   - People words always become *person*.
   - Free-text locations are mapped onto the camera card's named regions.
3. **Summaries:** each finished *local* hour gets statistics (motion minutes, actors, actions, actor-in-region) and a written summary. Hours follow the camera's own clock; IST is UTC+5:30. Each day gets a summary that updates as its hours land.
4. **Patterns and rules:** an LLM derives "what normally happens here" and "what would be abnormal here", each with evidence and confidence.
   - It runs every 3 h while a camera is learning and daily after.
   - Items still supported are confirmed, new ones added, unsupported ones retired.
   - Items an operator approved, rejected, edited, added or created through alert feedback are fixed: induction never overwrites them.
5. **Knowledge page:** a markdown page per camera (`knowledge_pages`, also `data/kb/<camera>.md`), re-rendered whenever anything above changes.

The **camera card**, i.e. what the camera looks at and its named regions, is built from up to six downscaled snapshots and refreshed every 12 hours. It keeps existing region names so statistics stay continuous.

## 5. Normality model

![Normality](diagrams/normality.svg)

Every analysed clip is scored against its own camera's history. Baselines use the most specific time slot that has at least 5 past hours of data: weekday/weekend × hour, then hour, then part of day, then any time.

| Signal | Meaning | Raises a candidate when |
|---|---|---|
| `activity_time` | how often this slot has any motion | motion in < 5% of past hours |
| `rare_fact` | how often this moving actor / action / actor-in-region appears in the slot | < 5% of active hours |
| `dynamics_novelty` | V-JEPA distance to the 5 nearest past clips (±15 min excluded), as a percentile of the last 7 days | top 1% (needs ≥ 50 past clips) |
| `semantic_novelty` | the same on caption vectors | top 1% |
| `vlm_flag` | the per-clip VLM saw a visibly concerning event | medium or high severity |

**The learning gate.** A camera needs 24 online hours before statistics can raise anything. Until then only `vlm_flag` counts.

**Before an alert is raised:**
- Clips whose captions closely match one an operator marked normal (cosine ≥ 0.92) are suppressed.
- Repeats of the same signal within 180 s join the open alert instead of creating a new one.

**Verification.** `vlm_deep` gets:
- the flagged clip;
- the two most similar ordinary clips from the same camera (not flagged, at least 30 min away);
- the camera card and the learned patterns and rules.

It writes its comparison first and then decides: *confirmed*, *dismissed* or *review*. Operator feedback ("real incident" / "this is normal") becomes an approved knowledge item.

## 6. Answering questions

![Ask](diagrams/ask.svg)

`/api/ask` follows Hindsight's order: what is already known comes first, then summaries, then individual clips.

1. **Plan.** The LLM turns the question into a JSON plan: search text, cameras and time window.
2. **Gather context:**
   - the cameras' patterns and rules, with how much data they rest on;
   - any confirmed or review alerts;
   - for windows over 2 hours, hour or day summaries; for shorter windows, a clip-by-clip timeline.
3. **Hybrid search.** Video vectors, caption vectors and Postgres full-text results are combined by reciprocal rank fusion. The fast VLM then scores the top 15 descriptions.
4. **Answer.** The fast VLM watches the small renditions of the top 3 clips and answers with citations and a confidence. While a camera is still learning, answers about what is normal say so and keep confidence low.

## 7. Data model

![Data model](diagrams/datamodel.svg)

Postgres holds everything except vectors. Qdrant holds three collections whose point id is the chunk id: `videorag_clip_video` (4096-d), `videorag_clip_text` (2560-d) and `videorag_clip_dynamics` (1024-d). Each collection is created on first use with the dimension the model returns. Migrations are in [sql/](../sql/) and applied by `videorag setup`.

## Knowledge graph and lineage views

Open `http://<host>:8710/graph` (also linked from the main UI). Both views read live data and need no internet:
the graph library ([vis-network](https://visjs.github.io/vis-network/) 9.1.9) is vendored in
`videorag/api/static/`.

- **Knowledge graph** (`#graph`, data from `GET /api/graph`). Hindsight-style memory graph:
  - Cameras link to their camera-card versions (chained "refined into") and named regions.
  - Actors link to the actions they perform and the regions they are seen in. Edges are weighted by clip count, node sizes are log-scaled.
  - Hour and day roll-ups link to their camera.
  - Patterns (green) and rules (red) link to the camera, to the regions, actors and actions they mention, and to the days they were learned from.
  - Alerts link to the actors involved; feedback links an alert to the knowledge item it taught.
  - Every node and edge carries first-seen and retired times. **Replay learning** animates the graph from the first clip to now, with a feed of learning events: cards learned, items induced or retired, hours summarised, alerts, operator input.
  - With **live** on, the graph re-fetches every 30 s. Clicking a node shows its details and example clips.
- **Learning pipeline** (`#pipeline`, data from `GET /api/lineage`, polled every 4 s). CocoIndex-style lineage:
  - Top row: cameras → recorder → proxy → analyze / embed_video / embed_dynamics → embed_text → score → verify. Each box shows its model, done / queued / failed counts, what it wrote, and when it last ran.
  - Bottom row: the knowledge layers in consolidation order: facts → vocabulary → hour/day summaries → patterns & rules → pages → Ask / operators.
  - Green dashed arrows are the feedback loop: learned knowledge sets scoring baselines and verification context, and operator feedback becomes fixed knowledge.
  - An arrow animates when data has just flowed through it.

### Who maintains the knowledge base

The worker's knowledge thread ticks every 60 s. The API also triggers a tick after operator feedback or edits, and
when **Re-learn** is pressed. A Postgres advisory lock (`kb.ADVISORY_LOCK`) makes sure only one process maintains
the knowledge base at a time, so two concurrent inductions cannot create duplicate items. A forced re-learn
requested while another process holds the lock is handed over through the `kv` row `kb:force_induce`, and the
holder's next tick runs it.

## Where to look in the code

| Component | Files |
|---|---|
| Configuration, model roles | [videorag/config.py](../videorag/config.py), [models.json](../models.json), [config/cameras.json](../config/cameras.json) |
| Recorder | [videorag/recorder/](../videorag/recorder/): `motion.py`, `chunker.py`, `camera.py`, `__init__.py` (supervisor) |
| Proxy and thumbnails | [videorag/media.py](../videorag/media.py) |
| Job queue and stages | [videorag/pipeline/worker.py](../videorag/pipeline/worker.py), [videorag/pipeline/stages.py](../videorag/pipeline/stages.py) |
| Clip analysis prompt and schema | [videorag/pipeline/analyze.py](../videorag/pipeline/analyze.py) |
| Model clients (chat, embeddings, rerank, V-JEPA) | [videorag/inference.py](../videorag/inference.py) |
| V-JEPA 2 server | [model_servers/vjepa2/](../model_servers/vjepa2/) |
| Qdrant access | [videorag/vectors.py](../videorag/vectors.py) |
| Camera cards | [videorag/profile.py](../videorag/profile.py) |
| Knowledge base | [videorag/kb/](../videorag/kb/): `vocab.py`, `slots.py`, `hours.py`, `patterns.py`, `page.py`, `__init__.py` (tick) |
| Normality model, verification, feedback | [videorag/normality.py](../videorag/normality.py) |
| Search and Ask | [videorag/search.py](../videorag/search.py), [videorag/ask.py](../videorag/ask.py) |
| API and UI | [videorag/api/app.py](../videorag/api/app.py), [videorag/api/ui.html](../videorag/api/ui.html) |
| Knowledge graph and lineage views | [videorag/api/graph.py](../videorag/api/graph.py) (data), [videorag/api/graph.html](../videorag/api/graph.html) (page), [videorag/api/static/](../videorag/api/static/) (vendored vis-network) |
| Schema | [sql/](../sql/) |
| Diagram sources | [docs/diagrams/](diagrams/), rendered by [scripts/render_diagrams.sh](../scripts/render_diagrams.sh) |
