"""Stand-in for the vLLM model servers, for exercising the pipeline on a machine without GPUs.

Implements /v1/models, /v1/chat/completions (returns JSON that satisfies the requested json_schema),
/v1/embeddings (deterministic hash vectors, text or multimodal `messages`) and /v1/rerank.
Run:  .venv/bin/python scripts/fake_models.py --port 8799
Then point a *copy* of models.json at http://localhost:8799/v1 — never the real knowledge base.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math

import uvicorn
from fastapi import FastAPI, Request

app = FastAPI()
DIM = 64
STATS = {"chat": 0, "embed": 0, "rerank": 0, "videos": 0, "images": 0, "bytes": 0}


def _vec(seed: str) -> list[float]:
    raw = hashlib.sha256(seed.encode()).digest() * 2
    v = [b / 255 - 0.5 for b in raw[:DIM]]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def _instance(schema: dict, path: str = "") -> object:
    if "enum" in schema:
        return schema["enum"][0]
    t = schema.get("type")
    if t == "object":
        return {k: _instance(s, f"{path}.{k}") for k, s in schema.get("properties", {}).items()}
    if t == "array":
        n = schema.get("minItems", 1)
        return [_instance(schema["items"], path) for _ in range(max(n, 1))]
    if t == "integer":
        return 1
    if t == "number":
        return 1.0
    if t == "boolean":
        return False
    return f"fake {path.strip('.')}"


def _count_media(messages: list[dict]) -> None:
    for m in messages:
        content = m.get("content")
        if isinstance(content, list):
            for part in content:
                if part.get("type") == "video_url":
                    STATS["videos"] += 1
                    STATS["bytes"] += len(part["video_url"]["url"])
                elif part.get("type") == "image_url":
                    STATS["images"] += 1
                    STATS["bytes"] += len(part["image_url"]["url"])


@app.get("/v1/models")
def models() -> dict:
    return {"data": [{"id": "fake"}]}


@app.get("/stats")
def stats() -> dict:
    return STATS


@app.post("/v1/chat/completions")
async def chat(req: Request) -> dict:
    body = await req.json()
    STATS["chat"] += 1
    _count_media(body["messages"])
    rf = body.get("response_format") or {}
    if rf.get("type") == "json_schema":
        out = _instance(rf["json_schema"]["schema"])
        if rf["json_schema"].get("name") == "clip_facts":
            out["summary"] = "A person walks past the camera carrying a box."
            out["motion_source"] = "people"
            out["entities"][0].update(type="person", attributes=["blue shirt", "carrying box"], box=[100, 200, 300, 900])
            out["actions"][0].update(actor="p1", verb="walk", description="person walks left to right carrying a box")
        if rf["json_schema"].get("name") == "answer":
            out["citations"] = []
        content = json.dumps(out)
    else:
        content = "fake answer"
    return {"choices": [{"message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


@app.post("/v1/embeddings")
async def embeddings(req: Request) -> dict:
    body = await req.json()
    STATS["embed"] += 1
    if "messages" in body:
        _count_media(body["messages"])
        return {"data": [{"index": 0, "embedding": _vec(json.dumps(body["messages"])[:5000])}]}
    inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
    return {"data": [{"index": i, "embedding": _vec(t)} for i, t in enumerate(inputs)]}


@app.post("/v1/rerank")
async def rerank(req: Request) -> dict:
    body = await req.json()
    STATS["rerank"] += 1
    docs = body["documents"]
    docs = docs if isinstance(docs, list) else [docs]
    _count_media([{"content": d["content"]} for d in docs if isinstance(d, dict)])
    return {"results": [{"index": i, "relevance_score": round(1 / (i + 1), 3)} for i in range(len(docs))]}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8799)
    uvicorn.run(app, host="127.0.0.1", port=ap.parse_args().port, log_level="warning")
