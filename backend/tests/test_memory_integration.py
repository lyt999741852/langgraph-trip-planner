import asyncio
import uuid

import pytest

from app.services.persistence_service import PersistenceService


def test_memory_feedback_and_privacy_delete_round_trip():
    async def scenario():
        service = PersistenceService()
        if not (await service.health())["mongodb"]:
            pytest.skip("MongoDB is not available")
        user_id = f"test-user-{uuid.uuid4()}"
        conversation_id = str(uuid.uuid4())
        try:
            assert await service.create_conversation(conversation_id, user_id)
            assert await service.append_conversation_message(
                conversation_id, user_id, "user", "下次旅行希望安排亲子景点"
            )
            assert await service.update_conversation_summary(
                conversation_id, user_id, "上次偏好历史文化与公共交通", "trip-memory-test"
            )
            context = await service.get_conversation_context(conversation_id, user_id)
            assert context[0]["memory_type"] == "rolling_summary"
            assert "历史文化" in context[0]["content"]
            assert context[-1]["content"] == "下次旅行希望安排亲子景点"
            assert await service.upsert_profile(user_id, {
                "preferences": ["历史文化"], "transportation": "公共交通",
                "accommodation": "经济型酒店", "city": "北京",
            })
            assert await service.upsert_profile(user_id, {
                "preferences": ["亲子"], "transportation": "公共交通",
                "accommodation": "经济型酒店", "city": "上海",
            })
            assert await service.record_feedback(user_id, {
                "rating": 5, "liked_preferences": ["亲子"], "disliked_preferences": []
            })
            profile = await service.get_profile(user_id)
            assert "亲子" in profile["liked_preferences"]
            assert profile["planning_count"] == 2
            assert {"历史文化", "亲子"} <= set(profile["effective_preferences"])
        finally:
            assert await service.delete_user_data(user_id)
            assert await service.get_profile(user_id) == {}

    asyncio.run(scenario())
