"""LangGraph 旅行规划状态。"""

from __future__ import annotations

import operator
from typing import Annotated, Any, TypedDict

from ..models.schemas import AuditReport, DataSource, POIInfo, TripPlan, TripRequest, WeatherInfo


class TripGraphState(TypedDict, total=False):
    request: TripRequest
    attraction_candidates: list[POIInfo]
    hotel_candidates: list[POIInfo]
    weather_info: list[WeatherInfo]
    research_brief: str
    draft_plan: TripPlan
    audit_report: AuditReport
    final_plan: TripPlan
    revision_count: int
    status: str
    sources: Annotated[list[DataSource], operator.add]
    warnings: Annotated[list[str], operator.add]
    errors: Annotated[list[str], operator.add]
    metadata: dict[str, Any]
