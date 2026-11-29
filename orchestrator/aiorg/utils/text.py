from __future__ import annotations

import re
import unicodedata
from typing import Any

_SECRET_KEY_RE = re.compile(r"(token|secret|password|passwd|api[_-]?key|authorization|cookie)", re.I)
_SECRET_VALUE_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),          # clés Anthropic
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_\-]{30,}\b"),       # jetons bot Telegram
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),         # jetons GitHub
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                   # clés AWS
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def approx_tokens(text: str) -> int:
    """Estimation grossière (≈ 4 caractères / token)."""
    return max(1, len(text or "") // 4)


def truncate(text: str, limit: int, suffix: str = " […]") -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: max(0, limit - len(suffix))].rstrip() + suffix


def slugify(value: str, max_len: int = 48) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value).strip("-").lower()
    value = re.sub(r"-{2,}", "-", value)
    return value[:max_len].strip("-") or "agent"


def redact_text(text: str) -> str:
    for pat in _SECRET_VALUE_PATTERNS:
        text = pat.sub("[REDACTED]", text)
    return text


def redact(obj: Any) -> Any:
    """Masque récursivement les secrets (clés sensibles et motifs connus)."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if isinstance(k, str) and _SECRET_KEY_RE.search(k) and isinstance(v, (str, int)) and v:
                out[k] = "[REDACTED]"
            else:
                out[k] = redact(v)
        return out
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    if isinstance(obj, str):
        return redact_text(obj)
    return obj
