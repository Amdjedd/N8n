"""Extraction robuste d'un objet JSON depuis une sortie de modèle.

Les modèles locaux renvoient parfois du JSON entouré de texte, de balises
```json ou de blocs <think>…</think> (Qwen3). On tolère ces écarts.
"""
from __future__ import annotations

import json
import re
from typing import Any

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _balanced_objects(text: str):
    depth = 0
    start = -1
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}" and depth > 0:
            depth -= 1
            if depth == 0 and start >= 0:
                yield text[start : i + 1]
                start = -1


def extract_json(text: str) -> dict[str, Any] | None:
    """Retourne le premier objet JSON valide trouvé, sinon None."""
    if not text:
        return None
    cleaned = _THINK_RE.sub("", text).strip()
    candidates: list[str] = [cleaned]
    candidates += [m.group(1).strip() for m in _FENCE_RE.finditer(cleaned)]
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            pass
    for blob in _balanced_objects(cleaned):
        try:
            obj = json.loads(blob)
            if isinstance(obj, dict):
                return obj
        except (json.JSONDecodeError, ValueError):
            continue
    return None
