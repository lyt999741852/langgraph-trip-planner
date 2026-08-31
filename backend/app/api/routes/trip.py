"""旅行规划 API。"""

import asyncio
import json
import uuid

from fastapi import APIRouter, HTTPException
from sse_starlette.sse import EventSourceResponse

from ...agents.trip_planner_agent import get_trip_planner_agent
from ...graph.workflow import PlanningWorkflowError
from ...services.persistence_service import get_persistence_service
from ...models.schemas import (
    TripPlanResponse,
    TripRequest,
    TripVersionCreateRequest,
    WorkflowRunResumeRequest,
)

router = APIRouter(prefix="/trip", tags=["旅行规划"])


def _failure_event(exc: Exception) -> dict[str, object]:
    event = getattr(exc, "workflow_trace_event", None)
    if isinstance(event, dict):
        return event
    return {
        "node": "workflow", "success": False,
        "error_type": type(exc).__name__, "duration_ms": 0,
    }


def _request_memory_text(request: TripRequest) -> str:
    preferences = "、".join(request.preferences) or "未指定偏好"
    extra = f"；补充要求：{request.free_text_input}" if request.free_text_input else ""
    return f"规划 {request.city} {request.start_date} 至 {request.end_date} 的旅行，偏好：{preferences}{extra}"


@router.post(
    "/plan",
    response_model=TripPlanResponse,
    summary="生成旅行计划",
    description="通过 LangGraph 多智能体工作流生成经过审计的旅行计划",
)
async def plan_trip(request: TripRequest):
    trip_id = str(uuid.uuid4())
    persistence = get_persistence_service()
    try:
        await persistence.start_workflow_run(trip_id, request.user_id, request.model_dump(mode="json"))
        await persistence.update_task(trip_id, {"status": "running", "progress": 0, "message": "规划任务已创建"})
        await persistence.append_conversation_message(
            request.conversation_id, request.user_id, "user", _request_memory_text(request), {"trip_id": trip_id}
        )
        planner = get_trip_planner_agent()
        state = await planner.plan_trip(request, trip_id=trip_id)
        plan = state["final_plan"]
        status = state.get("status", "completed")
        await persistence.checkpoint_workflow_run(
            trip_id, status=status, current_node="persist_plan", progress=100, message="规划完成"
        )
        await persistence.update_task(trip_id, {"status": status, "progress": 100, "message": "规划完成", "persisted": state.get("metadata", {}).get("persisted", False)})
        return TripPlanResponse(
            success=True,
            message="旅行计划生成成功" if status == "completed" else "旅行计划已生成，但存在降级警告",
            data=plan,
            trip_id=trip_id,
            status=status,
            warnings=plan.warnings,
        )
    except PlanningWorkflowError as exc:
        await persistence.checkpoint_workflow_run(
            trip_id, status="failed", current_node="workflow", progress=0, failure=str(exc)
        )
        await persistence.save_workflow_trace(
            trip_id, request.user_id, [_failure_event(exc)], "failed"
        )
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        await persistence.checkpoint_workflow_run(
            trip_id, status="failed", current_node="workflow", progress=0, failure=str(exc)
        )
        await persistence.save_workflow_trace(
            trip_id, request.user_id, [_failure_event(exc)], "failed"
        )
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
            persistence = get_persistence_service()
            await persistence.start_workflow_run(trip_id, request.user_id, request.model_dump(mode="json"))
            await persistence.update_task(trip_id, {"status": "running", "progress": 0, "message": "规划任务已创建"})
            await persistence.append_conversation_message(
                request.conversation_id, request.user_id, "user", _request_memory_text(request), {"trip_id": trip_id}
            )
            planner = get_trip_planner_agent()
            async for event in planner.stream_trip(request, trip_id=trip_id):
                await persistence.update_task(trip_id, {
                    "status": event.get("status", "running" if event["event"] != "completed" else "completed"),
                    "progress": event.get("progress", 0), "message": event.get("message", ""),
                    "node": event.get("node", ""),
                })
                status = event.get("status", "running" if event["event"] != "completed" else "completed")
                await persistence.checkpoint_workflow_run(
                    trip_id,
                    status=status,
                    current_node=str(event.get("node", "")),
                    progress=int(event.get("progress", 0)),
                    message=str(event.get("message", "")),
                )
                yield {
                    "event": event["event"],
                    "data": json.dumps(event, ensure_ascii=False),
                }
        except Exception as exc:
            persistence = get_persistence_service()
            await persistence.checkpoint_workflow_run(
                trip_id, status="failed", current_node="workflow", progress=0, failure=str(exc)
            )
            await persistence.save_workflow_trace(
                trip_id, request.user_id, [_failure_event(exc)], "failed"
            )
            payload = {
                "event": "error",
                "trip_id": trip_id,
                "message": str(exc),
            }
            yield {"event": "error", "data": json.dumps(payload, ensure_ascii=False)}

    return EventSourceResponse(event_generator(), ping=15)


@router.get("/{trip_id}/run", summary="读取可恢复的工作流运行记录")
async def get_workflow_run(trip_id: str, user_id: str | None = None):
    run = await get_persistence_service().get_workflow_run(trip_id, user_id)
    if run is None:
        raise HTTPException(status_code=404, detail="运行记录不存在、用户不匹配，或 MongoDB 持久化未启用")
    return {"success": True, "data": run}


@router.post("/{trip_id}/resume", response_model=TripPlanResponse, summary="安全重放中断的规划请求")
async def resume_workflow_run(trip_id: str, payload: WorkflowRunResumeRequest):
    persistence = get_persistence_service()
    run = await persistence.get_workflow_run(trip_id, payload.user_id)
    if run is None:
        raise HTTPException(status_code=404, detail="运行记录不存在、用户不匹配，或 MongoDB 持久化未启用")
    if run.get("status") in {"completed", "degraded"}:
        raise HTTPException(status_code=409, detail="该规划已完成，无需重放")
    try:
        request = TripRequest.model_validate(run["request"])
        await persistence.start_workflow_run(
            trip_id, request.user_id, request.model_dump(mode="json"), replay=True
        )
        planner = get_trip_planner_agent()
        state = await planner.plan_trip(request, trip_id=trip_id)
        plan = state["final_plan"]
        status = state.get("status", "completed")
        await persistence.checkpoint_workflow_run(
            trip_id, status=status, current_node="persist_plan", progress=100, message="重放规划完成"
        )
        return TripPlanResponse(
            success=True,
            message="已安全重放原始旅行规划请求",
            data=plan,
            trip_id=trip_id,
            status=status,
            warnings=plan.warnings,
        )
    except Exception as exc:
        await persistence.checkpoint_workflow_run(
            trip_id, status="failed", current_node="workflow", progress=0, failure=str(exc)
        )
        raise HTTPException(status_code=502, detail=f"恢复规划工作流执行失败：{exc}") from exc


@router.get("/health", summary="旅行工作流健康检查")
async def health_check():
    try:
        planner = get_trip_planner_agent()
        infrastructure = await get_persistence_service().health()
        return {
            "status": "healthy",
            "service": "trip-planner",
            "workflow": planner.name,
            "graph_nodes": planner.graph_nodes(),
            "mcp_tools": await asyncio.to_thread(
                planner.workflow.amap_service.available_tool_names
            ),
            "infrastructure": infrastructure,
        }
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"服务不可用：{exc}") from exc


@router.get("/{trip_id}", summary="读取已保存行程")
async def get_trip(trip_id: str):
    trip = await get_persistence_service().get_trip(trip_id)
    if trip is None:
        raise HTTPException(status_code=404, detail="行程不存在，或 MongoDB 持久化未启用")
    return {"success": True, "data": trip}


@router.get("/{trip_id}/versions", summary="读取行程版本历史")
async def list_trip_versions(trip_id: str):
    versions = await get_persistence_service().list_versions(trip_id)
    if not versions:
        trip = await get_persistence_service().get_trip(trip_id)
        if trip is None:
            raise HTTPException(status_code=404, detail="行程不存在，或 MongoDB 持久化未启用")
    return {"success": True, "data": versions}


@router.post("/{trip_id}/versions", summary="保存用户编辑后的行程版本")
async def save_trip_version(trip_id: str, request: TripVersionCreateRequest):
    version = await get_persistence_service().save_version(
        trip_id, request.plan.model_dump(mode="json"), request.note
    )
    if version is None:
        raise HTTPException(status_code=404, detail="行程不存在，或 MongoDB 持久化未启用")
    return {"success": True, "data": version}


@router.get("/tasks/{trip_id}", summary="读取规划任务状态")
async def get_task_status(trip_id: str):
    task = await get_persistence_service().get_task(trip_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在、已过期，或 Redis 未启用")
    return {"success": True, "data": task}
