"""MongoDB/Redis-backed durable memory and task-state services.

All public methods are async and intentionally degrade to a no-op when the
optional local infrastructure is unavailable.  This keeps planning usable in
development while making persistence an explicit, observable capability.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from pymongo import ASCENDING, DESCENDING, MongoClient
from pymongo.errors import PyMongoError
from redis import Redis
from redis.exceptions import RedisError

from ..config import settings

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class PersistenceService:
    """Stores user preferences, generated plans, versions and live task state."""

    def __init__(
        self,
        mongo_url: str | None = None,
        database: str | None = None,
        redis_url: str | None = None,
    ) -> None:
        self._mongo_url = mongo_url or settings.mongodb_url
        self._database_name = database or settings.mongodb_database
        self._redis_url = redis_url or settings.redis_url
        self._mongo: MongoClient | None = None
        self._redis: Redis | None = None
        self._mongo_ready: bool | None = None
        self._redis_ready: bool | None = None
        self._mongo_last_check = 0.0
        self._redis_last_check = 0.0

    def _mongo_db(self):
        if self._mongo is None:
            self._mongo = MongoClient(self._mongo_url, serverSelectionTimeoutMS=800)
        return self._mongo[self._database_name]

    def _redis_client(self) -> Redis:
        if self._redis is None:
            self._redis = Redis.from_url(
                self._redis_url, decode_responses=True, socket_connect_timeout=0.8
            )
        return self._redis

    def _ensure_mongo_sync(self) -> bool:
        now = time.monotonic()
        if (
            self._mongo_ready is False
            and now - self._mongo_last_check < settings.infrastructure_recheck_seconds
        ):
            return False
        self._mongo_last_check = now
        try:
            db = self._mongo_db()
            db.command("ping")
            db.user_profiles.create_index([("user_id", ASCENDING)], unique=True)
            db.trips.create_index([("trip_id", ASCENDING)], unique=True)
            db.trips.create_index([("user_id", ASCENDING), ("updated_at", DESCENDING)])
            db.trip_versions.create_index([("trip_id", ASCENDING), ("version", DESCENDING)])
            db.conversations.create_index([("conversation_id", ASCENDING)], unique=True)
            db.conversations.create_index([("user_id", ASCENDING), ("updated_at", DESCENDING)])
            db.conversation_messages.create_index([("conversation_id", ASCENDING), ("created_at", DESCENDING)])
            db.feedback.create_index([("user_id", ASCENDING), ("created_at", DESCENDING)])
            db.workflow_traces.create_index([("trip_id", ASCENDING)], unique=True)
            db.workflow_traces.create_index([("created_at", DESCENDING)])
            db.workflow_runs.create_index([("trip_id", ASCENDING)], unique=True)
            db.workflow_runs.create_index([("user_id", ASCENDING), ("updated_at", DESCENDING)])
            self._mongo_ready = True
            return True
        except PyMongoError as exc:
            self._mongo_ready = False
            logger.warning("MongoDB unavailable; durable memory disabled: %s", exc)
            return False

    def _ensure_redis_sync(self) -> bool:
        now = time.monotonic()
        if (
            self._redis_ready is False
            and now - self._redis_last_check < settings.infrastructure_recheck_seconds
        ):
            return False
        self._redis_last_check = now
        try:
            self._redis_client().ping()
            self._redis_ready = True
            return True
        except RedisError as exc:
            self._redis_ready = False
            logger.warning("Redis unavailable; task persistence disabled: %s", exc)
            return False

    async def health(self) -> dict[str, bool]:
        mongo, redis = await asyncio.gather(
            asyncio.to_thread(self._ensure_mongo_sync),
            asyncio.to_thread(self._ensure_redis_sync),
        )
        return {"mongodb": mongo, "redis": redis}

    async def get_profile(self, user_id: str | None) -> dict[str, Any]:
        if not user_id or not await asyncio.to_thread(self._ensure_mongo_sync):
            return {}
        try:
            profile = await asyncio.to_thread(
                self._mongo_db().user_profiles.find_one, {"user_id": user_id}, {"_id": 0}
            )
            if not profile:
                return {}
            disliked = set(profile.get("disliked_preferences", []))
            combined = [
                *profile.get("liked_preferences", []),
                *profile.get("preferences", []),
                *profile.get("history_preferences", []),
            ]
            profile["effective_preferences"] = [
                item for item in dict.fromkeys(combined)
                if item and item not in disliked
            ]
            return profile
        except PyMongoError as exc:
            logger.warning("Could not read user profile: %s", exc)
            return {}

    async def upsert_profile(self, user_id: str | None, request: dict[str, Any]) -> bool:
        if not user_id or not await asyncio.to_thread(self._ensure_mongo_sync):
            return False
        profile = {
            "user_id": user_id,
            "preferences": request.get("preferences", []),
            "transportation": request.get("transportation", ""),
            "accommodation": request.get("accommodation", ""),
            "last_city": request.get("city", ""),
            "updated_at": _now(),
        }
        try:
            await asyncio.to_thread(
                self._mongo_db().user_profiles.update_one,
                {"user_id": user_id},
                {
                    "$set": profile,
                    "$setOnInsert": {
                        "liked_preferences": [],
                        "disliked_preferences": [],
                        "created_at": _now(),
                    },
                    "$addToSet": {
                        "history_preferences": {
                            "$each": request.get("preferences", [])
                        }
                    },
                    "$inc": {"planning_count": 1},
                },
                upsert=True,
            )
            return True
        except PyMongoError as exc:
            logger.warning("Could not write user profile: %s", exc)
            return False

    async def save_trip(
        self, trip_id: str, user_id: str | None, request: dict[str, Any], plan: dict[str, Any], status: str
    ) -> bool:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return False
        document = {
            "trip_id": trip_id, "user_id": user_id or "anonymous", "request": request,
            "plan": plan, "status": status, "updated_at": _now(),
        }
        try:
            db = self._mongo_db()
            await asyncio.to_thread(
                db.trips.update_one, {"trip_id": trip_id},
                {"$set": document, "$setOnInsert": {"created_at": _now()}}, upsert=True,
            )
            await asyncio.to_thread(
                db.trip_versions.update_one,
                {"trip_id": trip_id, "version": 1},
                {"$setOnInsert": {**document, "version": 1, "source": "generated", "created_at": _now()}},
                upsert=True,
            )
            await self.upsert_profile(user_id, request)
            return True
        except PyMongoError as exc:
            logger.warning("Could not save trip: %s", exc)
            return False

    async def get_trip(self, trip_id: str) -> dict[str, Any] | None:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return None
        try:
            return await asyncio.to_thread(
                self._mongo_db().trips.find_one, {"trip_id": trip_id}, {"_id": 0}
            )
        except PyMongoError as exc:
            logger.warning("Could not read trip: %s", exc)
            return None

    async def list_versions(self, trip_id: str) -> list[dict[str, Any]]:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return []
        try:
            cursor = self._mongo_db().trip_versions.find({"trip_id": trip_id}, {"_id": 0}).sort("version", DESCENDING)
            return await asyncio.to_thread(list, cursor)
        except PyMongoError as exc:
            logger.warning("Could not list trip versions: %s", exc)
            return []

    async def save_version(self, trip_id: str, plan: dict[str, Any], note: str = "") -> dict[str, Any] | None:
        trip = await self.get_trip(trip_id)
        if trip is None:
            return None
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return None
        try:
            db = self._mongo_db()
            last = await asyncio.to_thread(
                db.trip_versions.find_one, {"trip_id": trip_id}, sort=[("version", DESCENDING)]
            )
            version = int((last or {}).get("version", 0)) + 1
            document = {"trip_id": trip_id, "version": version, "source": "user_edit", "note": note, "plan": plan, "created_at": _now()}
            await asyncio.to_thread(db.trip_versions.insert_one, document)
            await asyncio.to_thread(db.trips.update_one, {"trip_id": trip_id}, {"$set": {"plan": plan, "updated_at": _now()}})
            document.pop("_id", None)
            return document
        except PyMongoError as exc:
            logger.warning("Could not save trip version: %s", exc)
            return None

    async def create_conversation(self, conversation_id: str, user_id: str, title: str = "旅行规划会话") -> dict[str, Any] | None:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return None
        document = {"conversation_id": conversation_id, "user_id": user_id, "title": title, "updated_at": _now()}
        try:
            await asyncio.to_thread(
                self._mongo_db().conversations.update_one,
                {"conversation_id": conversation_id, "user_id": user_id},
                {"$set": {"title": title, "updated_at": _now()}, "$setOnInsert": {"conversation_id": conversation_id, "user_id": user_id, "created_at": _now(), "summary": ""}},
                upsert=True,
            )
            return document
        except PyMongoError as exc:
            logger.warning("Could not create conversation: %s", exc)
            return None

    async def append_conversation_message(
        self, conversation_id: str | None, user_id: str | None, role: str, content: str, metadata: dict[str, Any] | None = None
    ) -> bool:
        if not conversation_id or not user_id or not content or not await asyncio.to_thread(self._ensure_mongo_sync):
            return False
        conversation = await self.create_conversation(conversation_id, user_id)
        if conversation is None:
            return False
        message = {
            "message_id": str(uuid.uuid4()), "conversation_id": conversation_id, "user_id": user_id,
            "role": role, "content": content[:4000], "metadata": metadata or {}, "created_at": _now(),
        }
        try:
            db = self._mongo_db()
            await asyncio.to_thread(db.conversation_messages.insert_one, message)
            await asyncio.to_thread(db.conversations.update_one, {"conversation_id": conversation_id, "user_id": user_id}, {"$set": {"updated_at": _now()}})
            return True
        except PyMongoError as exc:
            logger.warning("Could not append conversation message: %s", exc)
            return False

    async def get_conversation_context(self, conversation_id: str | None, user_id: str | None, limit: int = 8) -> list[dict[str, Any]]:
        if not conversation_id or not user_id or not await asyncio.to_thread(self._ensure_mongo_sync):
            return []
        try:
            db = self._mongo_db()
            owner = await asyncio.to_thread(db.conversations.find_one, {"conversation_id": conversation_id, "user_id": user_id}, {"_id": 0, "summary": 1})
            if owner is None:
                return []
            cursor = db.conversation_messages.find(
                {"conversation_id": conversation_id, "user_id": user_id}, {"_id": 0, "role": 1, "content": 1, "created_at": 1}
            ).sort("created_at", DESCENDING).limit(limit)
            messages = await asyncio.to_thread(list, cursor)
            context = list(reversed(messages))
            summary = str(owner.get("summary", "")).strip()
            if summary:
                context.insert(0, {
                    "role": "system",
                    "content": f"历史会话摘要：{summary}",
                    "memory_type": "rolling_summary",
                })
            return context
        except PyMongoError as exc:
            logger.warning("Could not read conversation context: %s", exc)
            return []

    async def update_conversation_summary(
        self,
        conversation_id: str | None,
        user_id: str | None,
        summary: str,
        trip_id: str = "",
    ) -> bool:
        if (
            not conversation_id
            or not user_id
            or not summary.strip()
            or not await asyncio.to_thread(self._ensure_mongo_sync)
        ):
            return False
        try:
            result = await asyncio.to_thread(
                self._mongo_db().conversations.update_one,
                {"conversation_id": conversation_id, "user_id": user_id},
                {"$set": {
                    "summary": summary.strip()[:1500],
                    "last_trip_id": trip_id,
                    "updated_at": _now(),
                }},
            )
            return result.matched_count == 1
        except PyMongoError as exc:
            logger.warning("Could not update conversation summary: %s", exc)
            return False

    async def get_conversation(self, conversation_id: str, user_id: str, limit: int = 50) -> dict[str, Any] | None:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return None
        try:
            db = self._mongo_db()
            conversation = await asyncio.to_thread(db.conversations.find_one, {"conversation_id": conversation_id, "user_id": user_id}, {"_id": 0})
            if conversation is None:
                return None
            conversation["messages"] = await self.get_conversation_context(conversation_id, user_id, limit)
            return conversation
        except PyMongoError as exc:
            logger.warning("Could not read conversation: %s", exc)
            return None

    async def record_feedback(self, user_id: str, feedback: dict[str, Any]) -> bool:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return False
        document = {"feedback_id": str(uuid.uuid4()), "user_id": user_id, **feedback, "created_at": _now()}
        try:
            db = self._mongo_db()
            await asyncio.to_thread(db.feedback.insert_one, document)
            update: dict[str, Any] = {"$set": {"last_feedback_at": _now(), "updated_at": _now()}, "$setOnInsert": {"user_id": user_id, "created_at": _now()}}
            if feedback.get("liked_preferences"):
                update["$addToSet"] = {"liked_preferences": {"$each": feedback["liked_preferences"]}}
            if feedback.get("disliked_preferences"):
                update.setdefault("$addToSet", {})["disliked_preferences"] = {"$each": feedback["disliked_preferences"]}
            await asyncio.to_thread(db.user_profiles.update_one, {"user_id": user_id}, update, upsert=True)
            return True
        except PyMongoError as exc:
            logger.warning("Could not record feedback: %s", exc)
            return False

    async def delete_user_data(self, user_id: str) -> bool:
        """Privacy endpoint: removes profile, trips, feedback and all conversation turns."""
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return False
        try:
            db = self._mongo_db()
            conversation_cursor = db.conversations.find({"user_id": user_id}, {"conversation_id": 1})
            trip_cursor = db.trips.find({"user_id": user_id}, {"trip_id": 1})
            conversation_ids = [item["conversation_id"] for item in await asyncio.to_thread(list, conversation_cursor)]
            trip_ids = [item["trip_id"] for item in await asyncio.to_thread(list, trip_cursor)]
            await asyncio.gather(
                asyncio.to_thread(db.user_profiles.delete_many, {"user_id": user_id}),
                asyncio.to_thread(db.trips.delete_many, {"user_id": user_id}),
                asyncio.to_thread(db.trip_versions.delete_many, {"trip_id": {"$in": trip_ids}}),
                asyncio.to_thread(db.workflow_traces.delete_many, {"user_id": user_id}),
                asyncio.to_thread(db.workflow_runs.delete_many, {"user_id": user_id}),
                asyncio.to_thread(db.feedback.delete_many, {"user_id": user_id}),
                asyncio.to_thread(db.conversations.delete_many, {"user_id": user_id}),
                asyncio.to_thread(db.conversation_messages.delete_many, {"conversation_id": {"$in": conversation_ids}}),
            )
            if trip_ids and await asyncio.to_thread(self._ensure_redis_sync):
                await asyncio.to_thread(self._redis_client().delete, *(f"trip:task:{trip_id}" for trip_id in trip_ids))
            return True
        except PyMongoError as exc:
            logger.warning("Could not delete user data: %s", exc)
            return False

    async def start_workflow_run(
        self,
        trip_id: str,
        user_id: str | None,
        request: dict[str, Any],
        *,
        replay: bool = False,
    ) -> bool:
        """Create or restart a durable run ledger without storing raw tool payloads.

        LangGraph's in-memory checkpoint remains useful while a process is
        alive.  This record makes an interrupted request observable and lets
        the API safely replay the original validated request after a restart.
        """
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return False
        try:
            now = _now()
            update: dict[str, Any] = {
                "$set": {
                    "trip_id": trip_id,
                    "user_id": user_id or "anonymous",
                    "request": request,
                    "status": "running",
                    "current_node": "created",
                    "progress": 0,
                    "message": "规划任务已创建" if not replay else "正在安全重放原始规划请求",
                    "updated_at": now,
                    "completed_at": None,
                    "failure": "",
                },
                "$setOnInsert": {"created_at": now, "resume_count": 0},
            }
            if replay:
                update["$inc"] = {"resume_count": 1}
            await asyncio.to_thread(
                self._mongo_db().workflow_runs.update_one,
                {"trip_id": trip_id}, update, upsert=True,
            )
            return True
        except PyMongoError as exc:
            logger.warning("Could not start workflow run ledger: %s", exc)
            return False

    async def checkpoint_workflow_run(
        self,
        trip_id: str,
        *,
        status: str,
        current_node: str,
        progress: int,
        message: str = "",
        failure: str = "",
    ) -> bool:
        """Persist a compact progress checkpoint emitted by the API/SSE layer."""
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return False
        try:
            fields: dict[str, Any] = {
                "status": status,
                "current_node": current_node[:120],
                "progress": max(0, min(int(progress), 100)),
                "message": message[:500],
                "updated_at": _now(),
            }
            if failure:
                fields["failure"] = failure[:1000]
            if status in {"completed", "degraded", "failed"}:
                fields["completed_at"] = _now()
            result = await asyncio.to_thread(
                self._mongo_db().workflow_runs.update_one,
                {"trip_id": trip_id}, {"$set": fields},
            )
            return result.matched_count == 1
        except PyMongoError as exc:
            logger.warning("Could not checkpoint workflow run: %s", exc)
            return False

    async def get_workflow_run(
        self, trip_id: str, user_id: str | None = None
    ) -> dict[str, Any] | None:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return None
        try:
            owner = user_id or "anonymous"
            return await asyncio.to_thread(
                self._mongo_db().workflow_runs.find_one,
                {"trip_id": trip_id, "user_id": owner}, {"_id": 0},
            )
        except PyMongoError as exc:
            logger.warning("Could not read workflow run: %s", exc)
            return None

    async def save_workflow_trace(self, trip_id: str, user_id: str | None, events: list[dict[str, Any]], status: str) -> bool:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return False
        durations = [float(event.get("duration_ms", 0)) for event in events]
        document = {
            "trip_id": trip_id, "user_id": user_id or "anonymous", "events": events,
            "status": status, "total_duration_ms": round(sum(durations), 2), "updated_at": _now(),
        }
        try:
            await asyncio.to_thread(
                self._mongo_db().workflow_traces.update_one, {"trip_id": trip_id},
                {"$set": document, "$setOnInsert": {"created_at": _now()}}, upsert=True,
            )
            return True
        except PyMongoError as exc:
            logger.warning("Could not save workflow trace: %s", exc)
            return False

    async def get_workflow_trace(self, trip_id: str) -> dict[str, Any] | None:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return None
        try:
            return await asyncio.to_thread(self._mongo_db().workflow_traces.find_one, {"trip_id": trip_id}, {"_id": 0})
        except PyMongoError as exc:
            logger.warning("Could not read workflow trace: %s", exc)
            return None

    async def get_observability_summary(self, limit: int = 100) -> dict[str, Any]:
        if not await asyncio.to_thread(self._ensure_mongo_sync):
            return {"sample_size": 0, "status": "unavailable"}
        try:
            cursor = self._mongo_db().workflow_traces.find({}, {"_id": 0, "total_duration_ms": 1, "status": 1, "events": 1}).sort("created_at", DESCENDING).limit(limit)
            traces = await asyncio.to_thread(list, cursor)
            durations = sorted(float(item.get("total_duration_ms", 0)) for item in traces)
            p95_index = max(int(len(durations) * 0.95) - 1, 0)
            node_counts: dict[str, int] = {}
            node_failures: dict[str, int] = {}
            for trace in traces:
                for event in trace.get("events", []):
                    name = str(event.get("node", "unknown"))
                    node_counts[name] = node_counts.get(name, 0) + 1
                    if not event.get("success", True):
                        node_failures[name] = node_failures.get(name, 0) + 1
            return {
                "sample_size": len(traces),
                "completed": sum(item.get("status") == "completed" for item in traces),
                "degraded": sum(item.get("status") == "degraded" for item in traces),
                "p95_duration_ms": durations[p95_index] if durations else 0,
                "node_counts": node_counts,
                "node_failures": node_failures,
            }
        except PyMongoError as exc:
            logger.warning("Could not aggregate observability summary: %s", exc)
            return {"sample_size": 0, "status": "unavailable"}
    async def update_task(self, trip_id: str, payload: dict[str, Any], ttl_seconds: int = 86400) -> bool:
        if not await asyncio.to_thread(self._ensure_redis_sync):
            return False
        data = {**payload, "trip_id": trip_id, "updated_at": _now()}
        try:
            await asyncio.to_thread(self._redis_client().set, f"trip:task:{trip_id}", json.dumps(data, ensure_ascii=False, default=str), ex=ttl_seconds)
            return True
        except RedisError as exc:
            logger.warning("Could not save task state: %s", exc)
            return False

    async def get_task(self, trip_id: str) -> dict[str, Any] | None:
        if not await asyncio.to_thread(self._ensure_redis_sync):
            return None
        try:
            raw = await asyncio.to_thread(self._redis_client().get, f"trip:task:{trip_id}")
            return json.loads(raw) if raw else None
        except (RedisError, json.JSONDecodeError) as exc:
            logger.warning("Could not read task state: %s", exc)
            return None


_persistence_service: PersistenceService | None = None


def get_persistence_service() -> PersistenceService:
    global _persistence_service
    if _persistence_service is None:
        _persistence_service = PersistenceService()
    return _persistence_service
