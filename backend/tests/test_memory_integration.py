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
            context = await service.get_conversation_context(conversation_id, user_id)
            assert context[-1]["content"] == "下次旅行希望安排亲子景点"
            assert await service.record_feedback(user_id, {
                "rating": 5, "liked_preferences": ["亲子"], "disliked_preferences": []
            })
            profile = await service.get_profile(user_id)
            assert "亲子" in profile["liked_preferences"]
        finally:
            assert await service.delete_user_data(user_id)
            assert await service.get_profile(user_id) == {}

    asyncio.run(scenario())
