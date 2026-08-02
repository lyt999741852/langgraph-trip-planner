"""Authorized travel-knowledge (RAG) APIs."""

from fastapi import APIRouter, HTTPException, Query

from ...models.schemas import TravelKnowledgeDocument
from ...rag.pipeline import RAGPipelinePlan
from ...config import get_settings
from ...services.safety_service import SafetyPolicyError, public_safety_policy, validate_authorized_document
from ...services.knowledge_service import get_knowledge_service

router = APIRouter(prefix="/knowledge", tags=["旅行知识库"])


@router.get("/pipeline", summary="查看 RAG 管线配置")
async def rag_pipeline_config():
    """仅返回接入契约；不会下载模型、嵌入或写入任何文档。"""
    return {"success": True, "data": RAGPipelinePlan().public_config()}


@router.get("/health", summary="RAG 检索健康检查")
async def knowledge_health():
    available = await get_knowledge_service().available()
    return {"status": "healthy" if available else "degraded", "service": "elasticsearch", "available": available}


@router.post("/documents", summary="写入授权旅行知识")
async def upsert_document(document: TravelKnowledgeDocument):
    if not get_settings().rag_enabled:
        raise HTTPException(status_code=409, detail="RAG 入库尚未启用；请先完成授权文档准备与模型服务配置")
    try:
        validate_authorized_document(document.model_dump())
    except SafetyPolicyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    saved = await get_knowledge_service().upsert(document.model_dump())
    if saved is None:
        raise HTTPException(status_code=503, detail="知识库不可用，请确认 Elasticsearch 已启动")
    return {"success": True, "data": saved}


@router.get("/search", summary="检索授权旅行知识")
async def search_documents(
    query: str = Query(..., min_length=1, max_length=500),
    city: str = Query(default="", max_length=80),
    limit: int = Query(default=5, ge=1, le=10),
):
    service = get_knowledge_service()
    if not await service.available():
        raise HTTPException(status_code=503, detail="知识库不可用，请确认 Elasticsearch 已启动")
    return {"success": True, "data": await service.search(query, city, limit)}

@router.get("/policy", summary="查看知识库与隐私安全策略")
async def knowledge_policy():
    return {"success": True, "data": public_safety_policy()}
