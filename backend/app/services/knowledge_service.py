"""Elasticsearch knowledge retrieval with a future-safe RAG document contract."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from typing import Any

from elasticsearch import Elasticsearch
from ..config import settings

logger = logging.getLogger(__name__)


class KnowledgeService:
    """Stores only user-authorized travel content and performs lexical retrieval.

    `content_vector` is deliberately not populated here: an embedding provider
    can be attached later without changing the document or API contract.
    """

    def __init__(self, url: str | None = None, index: str | None = None) -> None:
        self.url = url or settings.elasticsearch_url
        self.index = index or settings.elasticsearch_index
        self._client: Elasticsearch | None = None
        self._ready: bool | None = None
        self._last_check = 0.0

    def _get_client(self) -> Elasticsearch:
        if self._client is None:
            self._client = Elasticsearch(self.url, request_timeout=1)
        return self._client

    def _ensure_sync(self) -> bool:
        now = time.monotonic()
        if (
            self._ready is False
            and now - self._last_check < settings.infrastructure_recheck_seconds
        ):
            return False
        self._last_check = now
        try:
            client = self._get_client()
            if not client.ping():
                self._ready = False
                return False
            if not client.indices.exists(index=self.index):
                client.indices.create(
                    index=self.index,
                    mappings={
                        "properties": {
                            "title": {"type": "text"}, "city": {"type": "keyword"},
                            "content": {"type": "text"}, "source_name": {"type": "keyword"},
                            "source_url": {"type": "keyword", "index": False}, "license_note": {"type": "keyword", "index": False},
                            "document_id": {"type": "keyword"}, "parent_id": {"type": "keyword"}, "chunk_id": {"type": "keyword"},
                            "chunk_index": {"type": "integer"}, "ingestion_status": {"type": "keyword"}, "content_hash": {"type": "keyword"},
                            "tags": {"type": "keyword"}, "updated_at": {"type": "date"},
                            "content_vector": {"type": "dense_vector", "dims": 1024, "index": False},
                        }
                    },
                )
            self._ready = True
            return True
        except Exception as exc:
            self._ready = False
            logger.warning("Elasticsearch unavailable; RAG retrieval disabled: %s", exc)
            return False

    async def available(self) -> bool:
        return await asyncio.to_thread(self._ensure_sync)

    async def upsert(self, document: dict[str, Any]) -> dict[str, Any] | None:
        if not await self.available():
            return None
        payload = {
            "title": document["title"], "city": document.get("city", ""),
            "content": document["content"], "source_name": document.get("source_name", "user_upload"),
            "source_url": document.get("source_url", ""), "license_note": document.get("license_note", ""),
            "document_id": document.get("document_id", document.get("id", "")), "parent_id": document.get("parent_id", ""),
            "chunk_id": document.get("chunk_id", document.get("id", "")), "chunk_index": document.get("chunk_index", 0),
            "ingestion_status": document.get("ingestion_status", "approved"), "content_hash": document.get("content_hash", ""),
            "tags": document.get("tags", []), "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            result = await asyncio.to_thread(
                self._get_client().index, index=self.index, id=document.get("id"), document=payload, refresh="wait_for"
            )
            return {"id": result["_id"], **payload}
        except Exception as exc:
            logger.warning("Could not index RAG document: %s", exc)
            return None

    async def search(self, query: str, city: str = "", limit: int = 5) -> list[dict[str, Any]]:
        if not query or not await self.available():
            return []
        must = [{"multi_match": {"query": query, "fields": ["title^3", "content", "tags^2"], "type": "best_fields"}}]
        filters = [{"term": {"city": city}}] if city else []
        try:
            result = await asyncio.to_thread(
                self._get_client().search, index=self.index,
                query={"bool": {"must": must, "filter": filters}}, size=min(max(limit, 1), 10),
                source=["title", "city", "content", "source_name", "source_url", "tags", "updated_at"],
            )
            return [{"id": hit["_id"], "score": hit.get("_score", 0), **hit["_source"]} for hit in result["hits"]["hits"]]
        except Exception as exc:
            logger.warning("Could not retrieve RAG documents: %s", exc)
            return []


_knowledge_service: KnowledgeService | None = None


def get_knowledge_service() -> KnowledgeService:
    global _knowledge_service
    if _knowledge_service is None:
        _knowledge_service = KnowledgeService()
    return _knowledge_service
