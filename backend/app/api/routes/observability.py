"""Read-only workflow trace and aggregate-quality APIs."""

from fastapi import APIRouter, HTTPException, Query

from ...services.persistence_service import get_persistence_service

router = APIRouter(prefix="/observability", tags=["可观测性"])


@router.get("/traces/{trip_id}")
async def get_trace(trip_id: str):
    trace = await get_persistence_service().get_workflow_trace(trip_id)
    if trace is None:
        raise HTTPException(status_code=404, detail="未找到工作流追踪记录")
    return {"success": True, "data": trace}


@router.get("/summary")
async def get_summary(limit: int = Query(default=100, ge=1, le=500)):
    return {"success": True, "data": await get_persistence_service().get_observability_summary(limit)}
