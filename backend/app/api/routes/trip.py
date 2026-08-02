"""旅行规划 API。"""

import json
import uuid

from fastapi import APIRouter, HTTPException
from sse_starlette.sse import EventSourceResponse

from ...agents.trip_planner_agent import get_trip_planner_agent
from ...graph.workflow import PlanningWorkflowError
from ...models.schemas import TripPlanResponse, TripRequest

router = APIRouter(prefix="/trip", tags=["旅行规划"])


@router.post(
    "/plan",
    response_model=TripPlanResponse,
    summary="生成旅行计划",
    description="通过 LangGraph 多智能体工作流生成经过审计的旅行计划",
)
async def plan_trip(request: TripRequest):
    trip_id = str(uuid.uuid4())
    try:
        planner = get_trip_planner_agent()
        state = await planner.plan_trip(request, trip_id=trip_id)
        plan = state["final_plan"]
        status = state.get("status", "completed")
        return TripPlanResponse(
            success=True,
            message="旅行计划生成成功" if status == "completed" else "旅行计划已生成，但存在降级警告",
            data=plan,
            trip_id=trip_id,
            status=status,
            warnings=plan.warnings,
        )
    except PlanningWorkflowError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"旅行规划工作流执行失败：{exc}") from exc


@router.post(
    "/plan/stream",
    summary="流式生成旅行计划",
    description="通过 SSE 返回 LangGraph 节点的真实执行进度",
)
async def plan_trip_stream(request: TripRequest):
    trip_id = str(uuid.uuid4())

    async def event_generator():
        try:
            planner = get_trip_planner_agent()
            async for event in planner.stream_trip(request, trip_id=trip_id):
                yield {
                    "event": event["event"],
                    "data": json.dumps(event, ensure_ascii=False),
                }
        except Exception as exc:
            payload = {
                "event": "error",
                "trip_id": trip_id,
                "message": str(exc),
            }
            yield {"event": "error", "data": json.dumps(payload, ensure_ascii=False)}

    return EventSourceResponse(event_generator(), ping=15)


@router.get("/health", summary="旅行工作流健康检查")
async def health_check():
    try:
        planner = get_trip_planner_agent()
        return {
            "status": "healthy",
            "service": "trip-planner",
            "workflow": planner.name,
            "graph_nodes": planner.graph_nodes(),
            "mcp_tools": planner.workflow.amap_service.available_tool_names(),
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"服务不可用：{exc}") from exc
