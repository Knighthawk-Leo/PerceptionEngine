"""HTTP clients for the model servers listed in models.json."""
from __future__ import annotations

import base64
import json
import logging
import math
import re
import threading
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import httpx

from videorag.config import ModelSpec, model, settings

log = logging.getLogger(__name__)

QUERY_VIDEO_INSTRUCTION = "Given a description of an event, retrieve CCTV video clips that show it."
DOC_INSTRUCTION = "Represent the user's input."
QUERY_TEXT_TASK = "Given a question or description about CCTV footage, retrieve descriptions of clips that match it"


class ModelNotConfigured(RuntimeError):
    pass


class ModelError(RuntimeError):
    pass


class ContextTooLong(ModelError):
    pass


class ModelUnavailable(ModelError):
    """The server is down or overloaded. Jobs are rescheduled without using up their retry attempts."""


_http = httpx.Client(timeout=httpx.Timeout(connect=10, read=600, write=120, pool=30))
_limits: dict[str, threading.BoundedSemaphore] = {}
_limits_lock = threading.Lock()
_LENGTH_ERR = re.compile(r"maximum (model|context) length|longer than the maximum", re.I)


def require(role: str) -> ModelSpec:
    spec = model(role)
    if spec is None:
        raise ModelNotConfigured(f"model role '{role}' has no endpoint in models.json")
    return spec


def _headers(spec: ModelSpec) -> dict[str, str]:
    return {"Authorization": f"Bearer {spec.api_key}"} if spec.api_key else {}


def _limit(spec: ModelSpec):
    """Per-role cap on in-flight requests (models.json max_concurrency), shared by all threads in a process."""
    if not spec.max_concurrency:
        return nullcontext()
    with _limits_lock:
        sem = _limits.get(spec.role)
        if sem is None:
            sem = _limits[spec.role] = threading.BoundedSemaphore(spec.max_concurrency)
    return sem


def _post(spec: ModelSpec, path: str, payload: dict | None = None, **kw: Any) -> dict:
    url = f"{spec.endpoint}{path}"
    try:
        with _limit(spec):
            r = _http.post(url, json=payload, headers=_headers(spec), **kw)
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError) as e:
        raise ModelUnavailable(f"{spec.role}: {type(e).__name__} calling {url}: {e}") from e
    except httpx.HTTPError as e:
        raise ModelError(f"{spec.role}: {type(e).__name__} calling {url}: {e}") from e
    if r.status_code in (502, 503, 504):
        raise ModelUnavailable(f"{spec.role}: HTTP {r.status_code} from {url}")
    if r.status_code >= 400:
        err = ContextTooLong if _LENGTH_ERR.search(r.text) else ModelError
        raise err(f"{spec.role}: HTTP {r.status_code} from {url}: {r.text[:800]}")
    return r.json()


def _normalize(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def media_url(path: Path, mime: str) -> str:
    s = settings()
    if s.media_transfer == "url":
        return f"{s.public_base_url}/media/{s.rel(path)}"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def video_part(path: Path) -> dict:
    return {"type": "video_url", "video_url": {"url": media_url(path, "video/mp4")}}


def image_part(path: Path) -> dict:
    return {"type": "image_url", "image_url": {"url": media_url(path, "image/jpeg")}}


# ---- chat (VLM / LLM) ----------------------------------------------------------------------------

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def strip_reasoning(text: str) -> str:
    """Some servers return the model's reasoning inline, ending in </think> with no opening tag."""
    text = _THINK.sub("", text)
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    return text.strip()


def _parse_json(text: str) -> Any:
    text = strip_reasoning(text)
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start:end + 1])
        raise


def chat(role: str, messages: list[dict], *, schema: dict | None = None, schema_name: str = "output",
         temperature: float = 0.1, max_tokens: int = 2048) -> dict:
    """Returns {'content': str, 'json': Any|None, 'model': str, 'usage': dict}.

    With thinking enabled the schema is described in the prompt instead of enforced, because schema-constrained
    decoding starts at the first token and would suppress the model's reasoning.
    """
    spec = require(role)
    body: dict[str, Any] = {
        "model": spec.served_model_name,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    # Thinking is globally off unless VIDEORAG_ALLOW_THINKING=1; the flag is sent explicitly on every request so a
    # model that thinks by default (Qwen3.8-27B) never does. Templates without the variable ignore it.
    thinking = bool(spec.thinking) and settings().allow_thinking
    body["chat_template_kwargs"] = {"enable_thinking": thinking}
    if schema is not None:
        if thinking:
            body["messages"] = messages + [{"role": "user", "content":
                "When you have finished reasoning, reply with only a JSON object matching this JSON schema:\n"
                + json.dumps(schema)}]
        else:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": schema_name, "schema": schema}}
    data = _post(spec, "/chat/completions", body)
    choice = data["choices"][0]
    content = choice["message"].get("content") or ""
    parsed = None
    if schema is not None:
        try:
            parsed = _parse_json(content)
        except (json.JSONDecodeError, ValueError) as e:
            hint = " (reply was cut off at max_tokens)" if choice.get("finish_reason") == "length" else ""
            raise ModelError(f"{role}: response is not valid JSON{hint}: {e}: {content[-400:]}") from e
    return {"content": strip_reasoning(content), "json": parsed, "model": spec.hf_model,
            "usage": data.get("usage", {})}


def chat_model_role() -> str:
    """The text agent role, falling back to the fast VLM when no separate LLM is hosted."""
    return "llm_agent" if model("llm_agent") else "vlm_fast"


# ---- multimodal embeddings ------------------------------------------------------------------------

def _qwen_embed(spec: ModelSpec, instruction: str, user_content: list[dict]) -> list[float]:
    body = {
        "model": spec.served_model_name,
        "messages": [
            {"role": "system", "content": [{"type": "text", "text": instruction}]},
            {"role": "user", "content": user_content},
            {"role": "assistant", "content": [{"type": "text", "text": ""}]},
        ],
        "encoding_format": "float",
        "continue_final_message": True,
        "add_special_tokens": True,
    }
    data = _post(spec, "/embeddings", body)
    return _normalize(data["data"][0]["embedding"])


def _mean(vectors: list[list[float]]) -> list[float]:
    dim = len(vectors[0])
    return _normalize([sum(v[i] for v in vectors) / len(vectors) for i in range(dim)])


def embed_video(proxy: Path, small: Path | None, keyframes: list[Path]) -> tuple[list[float], str]:
    """Returns (unit vector, method). Tries the proxy, then the smaller rendition if the proxy is too long for
    the server, then averaged keyframes if the server refuses video entirely."""
    spec = require("mm_embed")
    if spec.backend == "cosmos_embed":
        with proxy.open("rb") as f:
            try:
                r = _http.post(f"{spec.endpoint}/v1/embed/upload", files={"file": (proxy.name, f, "video/mp4")},
                               headers=_headers(spec))
            except httpx.HTTPError as e:
                raise ModelError(f"mm_embed: {e}") from e
        if r.status_code >= 400:
            raise ModelError(f"mm_embed: HTTP {r.status_code}: {r.text[:500]}")
        res = r.json()["results"][0]
        if res.get("status", "ok") != "ok":
            raise ModelError(f"mm_embed: cosmos returned {res}")
        return _normalize(res["embedding"]), "cosmos_video"

    attempts = [("video", proxy)] + ([("video_small", small)] if small else [])
    last: ModelError | None = None
    for method, path in attempts:
        try:
            return _qwen_embed(spec, DOC_INSTRUCTION, [video_part(path), {"type": "text", "text": ""}]), method
        except ContextTooLong as e:
            last = e
            continue
        except ModelError as e:
            if "HTTP 4" not in str(e):
                raise
            last = e
            log.warning("mm_embed refused video input, using keyframes for this chunk: %s", e)
            break
    if not keyframes:
        raise last or ModelError("mm_embed: no input could be embedded")
    vecs = [_qwen_embed(spec, DOC_INSTRUCTION, [image_part(k), {"type": "text", "text": ""}]) for k in keyframes]
    return _mean(vecs), "keyframes"


def embed_query_for_video(text: str) -> list[float]:
    spec = require("mm_embed")
    if spec.backend == "cosmos_embed":
        data = _post(spec, "/v1/embed/text", {"texts": [text]})
        return _normalize(data["embeddings"][0])
    return _qwen_embed(spec, QUERY_VIDEO_INSTRUCTION, [{"type": "text", "text": text}])


# ---- text embeddings ------------------------------------------------------------------------------

def embed_texts(texts: list[str], *, query: bool = False) -> list[list[float]]:
    spec = require("text_embed")
    inputs = [f"Instruct: {QUERY_TEXT_TASK}\nQuery:{t}" for t in texts] if query else texts
    data = _post(spec, "/embeddings", {"model": spec.served_model_name, "input": inputs, "encoding_format": "float"})
    rows = sorted(data["data"], key=lambda d: d["index"])
    return [_normalize(d["embedding"]) for d in rows]


# ---- dynamics embeddings (V-JEPA 2, local) --------------------------------------------------------

def embed_dynamics(video: Path) -> dict:
    """Returns {'embedding': [...], 'windows': [{'start_s', 'end_s', 'embedding'}], 'model': str, ...}."""
    spec = require("dynamics_embed")
    with video.open("rb") as f:
        try:
            with _limit(spec):
                r = _http.post(f"{spec.endpoint}/v1/embed/video", files={"file": (video.name, f, "video/mp4")},
                               headers=_headers(spec))
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError) as e:
            raise ModelUnavailable(f"dynamics_embed: {type(e).__name__}: {e}") from e
        except httpx.HTTPError as e:
            raise ModelError(f"dynamics_embed: {type(e).__name__}: {e}") from e
    if r.status_code >= 400:
        raise ModelError(f"dynamics_embed: HTTP {r.status_code}: {r.text[:500]}")
    return r.json()


# ---- rerank ---------------------------------------------------------------------------------------

RERANK_SCHEMA = {
    "type": "object",
    "properties": {"scores": {"type": "array", "items": {"type": "object", "properties": {
        "i": {"type": "integer"}, "score": {"type": "integer", "minimum": 0, "maximum": 10}},
        "required": ["i", "score"]}}},
    "required": ["scores"],
}


def rerank(query: str, items: list[dict]) -> list[float]:
    """items: [{'text': description, 'video': Path|None}]. Returns one score per item (higher is better)."""
    spec = require("reranker")
    if spec.backend == "vllm_qwen3vl_reranker":
        body = {"model": spec.served_model_name, "query": query,
                "documents": [{"content": [video_part(it["video"])]} for it in items]}
        data = _post(spec, "/rerank", body)
        scores = [0.0] * len(items)
        for r in data["results"]:
            scores[r["index"]] = float(r["relevance_score"])
        return scores

    listing = "\n".join(f"[{i}] {it['text'][:600]}" for i, it in enumerate(items))
    prompt = (f"Search query about CCTV footage: {query}\n\nCandidate clips, each described by an automatic "
              f"video analyser:\n{listing}\n\nScore every candidate 0-10 for how well the clip matches the query "
              "(10 = clearly shows exactly this, 0 = unrelated). Judge by the content described, not wording.")
    out = chat("reranker", [{"role": "user", "content": prompt}], schema=RERANK_SCHEMA, schema_name="rerank",
               max_tokens=200 + 40 * len(items))
    scores = [0.0] * len(items)
    for s in out["json"].get("scores", []):
        if 0 <= s.get("i", -1) < len(items):
            scores[s["i"]] = s.get("score", 0) / 10.0
    return scores


def probe(spec: ModelSpec) -> dict:
    """Cheap reachability check for /health."""
    try:
        url = f"{spec.endpoint}/health" if spec.backend in ("cosmos_embed", "vjepa2") else f"{spec.endpoint}/models"
        r = _http.get(url, headers=_headers(spec), timeout=5)
        return {"reachable": r.status_code < 400, "status": r.status_code}
    except httpx.HTTPError as e:
        return {"reachable": False, "error": type(e).__name__}
