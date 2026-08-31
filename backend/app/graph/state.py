"""LangGraph 旅行规划状态。"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from ..models.schemas import (
    AuditReport,
    DataSource,
    POIInfo,
    ResearchPlan,
    ResearchTask,
    ToolExecutionResult,
    TripPlan,
    TripRequest,
    WeatherInfo,
)


class TripGraphState(TypedDict, total=False):
    request: TripRequest
    attraction_candidates: list[POIInfo]
    hotel_candidates: list[POIInfo]
    weather_info: list[WeatherInfo]
    user_profile: dict[str, Any]
    conversation_context: list[dict[str, Any]]
    memory_snapshot: dict[str, Any]
    skill_context: dict[str, Any]
    research_plan: ResearchPlan
    research_task: ResearchTask
    tool_results: Annotated[list[ToolExecutionResult], operator.add]
    rag_documents: list[dict[str, Any]]
    research_brief: str
    draft_plan: TripPlan
    audit_report: AuditReport
    final_plan: TripPlan
    revision_count: int
    status: str
    sources: Annotated[list[DataSource], operator.add]
    warnings: Annotated[list[str], operator.add]
    errors: Annotated[list[str], operator.add]
    trace_events: Annotated[list[dict[str, Any]], operator.add]
    metadata: dict[str, Any]
