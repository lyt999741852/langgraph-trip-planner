"""LangGraph 旅行规划工作流的兼容门面。"""

from __future__ import annotations

from typing import Any, AsyncIterator

from ..graph.workflow import TripPlanningWorkflow
from ..models.schemas import TripRequest


class MultiAgentTripPlanner:
    """保留原类名，对外暴露真实 LangGraph 工作流。"""

    name = "LangGraph多智能体旅行规划系统"

    def __init__(self):
        self.workflow = TripPlanningWorkflow()

    async def plan_trip(self, request: TripRequest, trip_id: str | None = None):
        return await self.workflow.run(request, trip_id=trip_id)

    async def stream_trip(
        self, request: TripRequest, trip_id: str | None = None
    ) -> AsyncIterator[dict[str, Any]]:
        async for event in self.workflow.stream(request, trip_id=trip_id):
            yield event

    def graph_nodes(self) -> list[str]:
        return sorted(self.workflow.graph.get_graph().nodes.keys())


_multi_agent_planner: MultiAgentTripPlanner | None = None


def get_trip_planner_agent() -> MultiAgentTripPlanner:
    global _multi_agent_planner
    if _multi_agent_planner is None:
        _multi_agent_planner = MultiAgentTripPlanner()
    return _multi_agent_planner
