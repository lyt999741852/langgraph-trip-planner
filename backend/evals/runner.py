"""Small, reproducible workflow evaluation suite.

The suite deliberately uses deterministic adapters instead of a live LLM or
map account.  It is therefore suitable for CI and measures workflow contracts
(routing, evidence constraints, audit repair and degradation) rather than
claiming subjective itinerary quality.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict, dataclass

from app.graph.workflow import TripPlanningWorkflow
from app.models.schemas import Location, POIInfo, RouteInfo, TripRequest, WeatherInfo


@dataclass(frozen=True)
class EvaluationResult:
    name: str
    passed: bool
    status: str
    task_kinds: list[str]
    audit_score: int
    detail: str = ""


class _Amap:
    def __init__(self, weather_fails: bool = False) -> None:
        self.weather_fails = weather_fails

    def search_poi(self, keywords: str, city: str, citylimit: bool = True):
        if "酒店" in keywords:
            return [POIInfo(
                id="hotel-1", name="测试酒店", type="酒店", address="中心区",
                location=Location(longitude=116.41, latitude=39.91), rating=4.5,
            )]
        return [POIInfo(
            id="poi-1", name="故宫博物院", type="景点", address="景山前街4号",
            location=Location(longitude=116.397, latitude=39.916), rating=4.9,
        )]

    def get_weather(self, city: str):
        if self.weather_fails:
            raise RuntimeError("deterministic weather failure")
        return [WeatherInfo(date="2026-06-01", day_weather="晴", night_weather="晴", day_temp=25, night_temp=16)]

    def available_tool_names(self) -> list[str]:
        return ["maps_text_search", "maps_weather"]

    def plan_route_by_coordinates(self, origin, destination, origin_city, destination_city, route_type, origin_name="", destination_name=""):
        return RouteInfo(distance=1000, duration=900, route_type=route_type, description="评测路线")


class _Knowledge:
    async def search(self, query: str, city: str = "", size: int = 6):
        return []


class _Persistence:
    async def get_profile(self, user_id): return {}
    async def get_conversation_context(self, conversation_id, user_id, limit=12): return []
    async def save_trip(self, trip_id, user_id, request, plan, status): return True
    async def save_workflow_trace(self, trip_id, user_id, events, status): return True
    async def append_conversation_message(self, conversation_id, user_id, role, content, metadata=None): return True
    async def update_conversation_summary(self, conversation_id, user_id, summary, trip_id=""): return True


class _LLM:
    provider = "evaluation"
    model = "deterministic"

    def __init__(self, hallucinate_first: bool = False) -> None:
        self.hallucinate_first = hallucinate_first

    async def complete(self, system: str, user_prompt: str, *, json_mode: bool = False) -> str:
        if "研究任务调度" in system or "旅行研究 Supervisor" in system:
            return json.dumps({"reasoning": "评测并行研究", "attraction_queries": ["历史文化"], "include_hotels": True, "include_weather": True, "include_knowledge": False})
        if "旅行研究员" in system or "旅行研究" in system:
            return "候选景点与酒店均有工具证据。"
        if "旅行计划审计员" in system:
            return json.dumps({"passed": True, "score": 100, "issues": []})
        if "旅行规划修订专家" in system:
            return json.dumps(self._plan("故宫博物院"), ensure_ascii=False)
        if "约束驱动" in system:
            name = "不存在的模型景点" if self.hallucinate_first else "故宫博物院"
            return json.dumps(self._plan(name), ensure_ascii=False)
        raise AssertionError(f"Unexpected prompt: {system}")

    @staticmethod
    def _plan(attraction_name: str) -> dict[str, object]:
        return {
            "city": "北京", "start_date": "2026-06-01", "end_date": "2026-06-01",
            "days": [{"date": "2026-06-01", "day_index": 0, "description": "评测一日游", "transportation": "公共交通", "accommodation": "经济型酒店", "hotel": {"name": "测试酒店", "address": "中心区", "location": {"longitude": 116.41, "latitude": 39.91}, "estimated_cost": 300, "poi_id": "hotel-1"}, "attractions": [{"name": attraction_name, "address": "景山前街4号", "location": {"longitude": 116.397, "latitude": 39.916}, "visit_duration": 180, "description": "历史景点", "poi_id": "poi-1", "ticket_price": 60}], "meals": [{"type": "breakfast", "name": "早餐", "estimated_cost": 20}, {"type": "lunch", "name": "午餐", "estimated_cost": 50}, {"type": "dinner", "name": "晚餐", "estimated_cost": 80}]}],
            "weather_info": [], "overall_suggestions": "提前预约",
        }


def _request() -> TripRequest:
    return TripRequest(city="北京", start_date="2026-06-01", end_date="2026-06-01", travel_days=1, transportation="公共交通", accommodation="经济型酒店", preferences=["历史文化"])


async def _run_case(name: str, *, weather_fails: bool = False, hallucinate_first: bool = False) -> EvaluationResult:
    workflow = TripPlanningWorkflow(
        amap_service=_Amap(weather_fails), llm=_LLM(hallucinate_first),
        persistence=_Persistence(), knowledge=_Knowledge(),
    )
    state = await workflow.run(_request(), trip_id=f"eval-{name}")
    summary = state["final_plan"].execution_summary
    task_kinds = sorted(item.kind for item in summary.tasks)
    report = state["final_plan"].audit_report
    expected = {"attraction", "hotel", "weather"}
    passed = expected.issubset(task_kinds) and report is not None and report.passed
    if hallucinate_first:
        passed = passed and state["revision_count"] == 1
    if weather_fails:
        passed = passed and state["status"] == "degraded"
    return EvaluationResult(name, passed, state["status"], task_kinds, report.score if report else 0)


async def run_suite() -> list[EvaluationResult]:
    return [
        await _run_case("parallel_evidence"),
        await _run_case("audit_repair", hallucinate_first=True),
        await _run_case("tool_degradation", weather_fails=True),
    ]


def main() -> int:
    results = asyncio.run(run_suite())
    print(json.dumps({
        "passed": sum(item.passed for item in results),
        "total": len(results),
        "results": [asdict(item) for item in results],
    }, ensure_ascii=False, indent=2))
    return 0 if all(item.passed for item in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
