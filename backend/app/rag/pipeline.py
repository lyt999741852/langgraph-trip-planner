"""Document-governance and chunking contracts; model inference is opt-in."""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from typing import Literal

from ..config import get_settings


class RAGIntegrationNotConfigured(RuntimeError):
    """Raised only when an unconfigured embedding/rerank implementation is invoked."""


@dataclass(frozen=True)
class IngestionManifest:
    document_id: str
    title: str
    source_name: str
    source_url: str
    city: str
    license_note: str
    content_hash: str
    parser: str = "text"
    status: Literal["draft", "approved", "rejected"] = "draft"


@dataclass(frozen=True)
class KnowledgeChunk:
    chunk_id: str
    document_id: str
    parent_id: str
    chunk_index: int
    content: str


class RecursiveChunker:
    """Deterministic recursive splitter for future authorized document ingestion."""

    separators = ("\n\n", "\n", "。", "！", "？", "；", "，", " ")

    def __init__(self, chunk_size: int, overlap: int) -> None:
        self.chunk_size = chunk_size
        self.overlap = overlap

    def split(self, content: str) -> list[str]:
        text = re.sub(r"\s+", " ", content).strip()
        if not text:
            return []
        parts = [text]
        for separator in self.separators:
            next_parts: list[str] = []
            for part in parts:
                if len(part) <= self.chunk_size:
                    next_parts.append(part)
                    continue
                pieces = [piece.strip() for piece in part.split(separator) if piece.strip()]
                if len(pieces) <= 1:
                    next_parts.append(part)
                    continue
                buffer = ""
                for piece in pieces:
                    candidate = f"{buffer}{separator if buffer else ''}{piece}"
                    if buffer and len(candidate) > self.chunk_size:
                        next_parts.append(buffer)
                        buffer = buffer[-self.overlap :] + piece if self.overlap else piece
                    else:
                        buffer = candidate
                if buffer:
                    next_parts.append(buffer)
            parts = next_parts
        chunks: list[str] = []
        for part in parts:
            if len(part) <= self.chunk_size:
                chunks.append(part)
                continue
            start = 0
            while start < len(part):
                chunks.append(part[start : start + self.chunk_size])
                start += max(self.chunk_size - self.overlap, 1)
        return chunks


class RAGPipelinePlan:
    """Creates a dry-run, reviewable ingestion plan without embedding or indexing data."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.chunker = RecursiveChunker(self.settings.rag_chunk_size, self.settings.rag_chunk_overlap)

    def manifest(self, *, title: str, content: str, source_name: str, source_url: str = "", city: str = "", license_note: str = "") -> IngestionManifest:
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        return IngestionManifest(
            document_id=digest[:24], title=title, source_name=source_name,
            source_url=source_url, city=city, license_note=license_note,
            content_hash=digest,
        )

    def preview(self, manifest: IngestionManifest, content: str) -> list[KnowledgeChunk]:
        chunks = self.chunker.split(content)
        parent_size = max(self.settings.rag_parent_chunk_size, self.settings.rag_chunk_size)
        result: list[KnowledgeChunk] = []
        for index, chunk in enumerate(chunks):
            parent_id = f"{manifest.document_id}:p{(index * self.settings.rag_chunk_size) // parent_size}"
            result.append(KnowledgeChunk(
                chunk_id=f"{manifest.document_id}:c{index}", document_id=manifest.document_id,
                parent_id=parent_id, chunk_index=index, content=chunk,
            ))
        return result

    def public_config(self) -> dict[str, object]:
        return {
            "enabled": self.settings.rag_enabled,
            "ingestion": {
                "strategy": self.settings.rag_chunking_strategy,
                "default_status": "draft",
                "governance": ["deduplication", "source_license", "parser_metadata", "quality_review"],
                "parent_child": self.settings.rag_chunking_strategy == "parent_child",
            },
            "chunking": {
                "child_size": self.settings.rag_chunk_size,
                "overlap": self.settings.rag_chunk_overlap,
                "parent_size": self.settings.rag_parent_chunk_size,
            },
            "embedding": {"provider": "bge", "model": self.settings.rag_embedding_model, "configured": False},
            "retrieval": {
                "mode": self.settings.rag_retrieval_mode,
                "keyword_weight": self.settings.rag_keyword_weight,
                "vector_weight": self.settings.rag_vector_weight,
                "top_k": self.settings.rag_retrieval_top_k,
            },
            "rerank": {"provider": "cross_encoder", "model": self.settings.rag_reranker_model, "top_n": self.settings.rag_rerank_top_n, "configured": False},
            "note": "未导入已授权文档且未配置模型服务，当前不会执行向量检索或重排。",
        }
