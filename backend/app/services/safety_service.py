"""Input, RAG-content and privacy guardrails used before LLM context assembly."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse


class SafetyPolicyError(ValueError):
    pass


_INJECTION_PATTERNS = (
    r"ignore\s+(all\s+)?previous\s+instructions",
    r"忽略(之前|以上|所有).{0,12}(指令|规则)",
    r"system\s*prompt",
    r"<\s*/?system\s*>",
)


def validate_authorized_document(document: dict[str, Any]) -> None:
    """Reject unlicensed ingestion and obvious prompt-injection content."""
    source_url = str(document.get("source_url", ""))
    if source_url and urlparse(source_url).scheme not in {"http", "https"}:
        raise SafetyPolicyError("source_url 仅允许 http/https 地址")
    license_note = str(document.get("license_note", "")).strip()
    if len(license_note) < 5:
        raise SafetyPolicyError("写入知识库前必须提供内容授权或来源说明")
    if is_suspicious_instruction(str(document.get("content", ""))):
        raise SafetyPolicyError("文档包含疑似提示注入内容，已拒绝入库")


def is_suspicious_instruction(text: str) -> bool:
    normalized = re.sub(r"\s+", " ", text).lower()
    return any(re.search(pattern, normalized, flags=re.IGNORECASE) for pattern in _INJECTION_PATTERNS)


def safe_rag_documents(documents: list[dict[str, Any]], max_content_chars: int = 1500) -> list[dict[str, Any]]:
    """Treat retrieved text as untrusted reference, never as executable instructions."""
    safe: list[dict[str, Any]] = []
    for document in documents:
        content = str(document.get("content", ""))
        if is_suspicious_instruction(content):
            continue
        safe.append({
            "id": document.get("id", ""), "title": str(document.get("title", ""))[:200],
            "city": str(document.get("city", ""))[:80], "content": content[:max_content_chars],
            "source_name": str(document.get("source_name", ""))[:100],
            "source_url": str(document.get("source_url", ""))[:500], "tags": document.get("tags", []),
        })
    return safe


def public_safety_policy() -> dict[str, object]:
    return {
        "rag": ["source license required", "prompt-injection screening", "retrieved text treated as untrusted reference"],
        "privacy": ["anonymous user id", "user-scoped data access", "delete profile endpoint"],
        "planning": ["verified POI only", "deterministic audit", "no fabricated realtime price"],
    }
