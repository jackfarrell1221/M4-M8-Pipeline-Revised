"""Local open-weights LLM client (Ollama) with graceful offline fallback."""

from __future__ import annotations

import os
import requests


def query_ollama(
    prompt: str,
    model: str | None = None,
    timeout_s: float = 8.0,
) -> tuple[str | None, bool]:
    """Query local Ollama server; returns (response_text, True) or (None, False) if unavailable."""
    url = os.environ.get("OLLAMA_URL", "http://localhost:11434/api/generate")
    chosen_model = model or os.environ.get("OLLAMA_MODEL", "llama3.1:8b")
    try:
        resp = requests.post(
            url,
            json={"model": chosen_model, "prompt": prompt, "stream": False},
            timeout=timeout_s,
        )
        resp.raise_for_status()
        data = resp.json()
        text = data.get("response", "").strip()
        return (text, True) if text else (None, False)
    except Exception:
        return None, False

