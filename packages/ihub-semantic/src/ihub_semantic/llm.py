"""Minimal OpenAI-compatible chat client (works with OpenAI, Azure OpenAI v1 endpoints, vLLM, Ollama, etc.).

Configure with LLM_BASE_URL, LLM_API_KEY, LLM_MODEL. Without configuration the app uses deterministic
fallbacks, so the prototype runs fully offline.
"""

from __future__ import annotations

import os
import hashlib

import httpx


def configured() -> bool:
    return bool(os.environ.get("LLM_BASE_URL") and os.environ.get("LLM_MODEL"))


def info() -> dict:
    return {"configured": configured(), "model": os.environ.get("LLM_MODEL") if configured() else None,
            "embeddings_configured": embeddings_configured()}


def embeddings_configured() -> bool:
    return bool(os.environ.get("EMBEDDING_MODEL") and
                (os.environ.get("EMBEDDING_BASE_URL") or os.environ.get("LLM_BASE_URL")))


def embedding_namespace() -> str:
    base = os.environ.get("EMBEDDING_BASE_URL") or os.environ.get("LLM_BASE_URL", "")
    return hashlib.sha256(f"{base.rstrip('/')}:{os.environ.get('EMBEDDING_MODEL')}".encode()).hexdigest()


def embed(texts: list[str]) -> list[list[float]]:
    base = (os.environ.get("EMBEDDING_BASE_URL") or os.environ["LLM_BASE_URL"]).rstrip("/")
    key = os.environ.get("EMBEDDING_API_KEY") or os.environ.get("LLM_API_KEY")
    headers = {"Authorization": f"Bearer {key}", "api-key": key} if key else {}
    response = httpx.post(f"{base}/embeddings", json={"model": os.environ["EMBEDDING_MODEL"], "input": texts},
                          headers=headers, timeout=30)
    response.raise_for_status()
    rows = sorted(response.json()["data"], key=lambda row: row["index"])
    if [row["index"] for row in rows] != list(range(len(texts))):
        raise ValueError("Embedding response indexes do not match the request")
    return [row["embedding"] for row in rows]


def chat(messages: list[dict], tools: list[dict] | None = None, json_mode: bool = False) -> dict:
    base = os.environ["LLM_BASE_URL"].rstrip("/")
    headers = {"Content-Type": "application/json"}
    key = os.environ.get("LLM_API_KEY")
    if key:
        headers["Authorization"] = f"Bearer {key}"
        headers["api-key"] = key
    body: dict = {"model": os.environ["LLM_MODEL"], "messages": messages, "temperature": 0}
    if tools:
        body["tools"] = tools
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    r = httpx.post(f"{base}/chat/completions", json=body, headers=headers, timeout=90)
    r.raise_for_status()
    return r.json()["choices"][0]["message"]


def complete(messages: list[dict], json_mode: bool = False) -> str:
    return chat(messages, json_mode=json_mode).get("content") or ""
