"""Durable, user-scoped conversation memory and feedback APIs."""

import uuid

from fastapi import APIRouter, HTTPException, Query, Response

from ...models.schemas import (
    ConversationCreateRequest,
    ConversationMessageCreateRequest,
    FeedbackCreateRequest,
)
from ...services.persistence_service import get_persistence_service

router = APIRouter(prefix="/memory", tags=["多轮记忆"])


@router.post("/conversations")
async def create_conversation(request: ConversationCreateRequest):
    conversation_id = str(uuid.uuid4())
    data = await get_persistence_service().create_conversation(
        conversation_id, request.user_id, request.title
    )
    if data is None:
        raise HTTPException(status_code=503, detail="MongoDB 不可用，无法创建持久会话")
    return {"success": True, "data": data}


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: str,
    user_id: str = Query(..., min_length=1, max_length=128),
    limit: int = Query(default=30, ge=1, le=100),
):
    data = await get_persistence_service().get_conversation(conversation_id, user_id, limit)
    if data is None:
        raise HTTPException(status_code=404, detail="会话不存在，或不属于当前用户")
    return {"success": True, "data": data}


@router.post("/conversations/{conversation_id}/messages")
async def append_message(conversation_id: str, request: ConversationMessageCreateRequest):
    saved = await get_persistence_service().append_conversation_message(
        conversation_id, request.user_id, request.role, request.content, request.metadata
    )
    if not saved:
        raise HTTPException(status_code=503, detail="会话消息保存失败")
    return {"success": True}


@router.get("/profiles/{user_id}")
async def get_profile(user_id: str):
    return {"success": True, "data": await get_persistence_service().get_profile(user_id)}


@router.post("/feedback")
async def record_feedback(request: FeedbackCreateRequest):
    saved = await get_persistence_service().record_feedback(
        request.user_id, request.model_dump(exclude={"user_id"})
    )
    if not saved:
        raise HTTPException(status_code=503, detail="反馈保存失败")
    return {"success": True}


@router.delete("/profiles/{user_id}", status_code=204)
async def delete_profile(user_id: str):
    deleted = await get_persistence_service().delete_user_data(user_id)
    if not deleted:
        raise HTTPException(status_code=503, detail="删除用户数据失败")
    return Response(status_code=204)
