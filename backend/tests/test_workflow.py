import asyncio
import json
import threading
import time

from app.graph.workflow import TripPlanningWorkflow
from app.models.schemas import Location, POIInfo, RouteInfo, TripRequest


class FakeAmapService:
    def __init__(self):
        self.started = []
        self.lock = threading.Lock()

    def _record(self, name):
        with self.lock:
            self.started.append((name, time.perf_counter()))
        time.sleep(0.05)

    def search_poi(self, keywords, city, citylimit=True):
        self._record(f"search:{keywords}")
        if "酒店" in keywords:
            return [POIInfo(
                id="H1", name="北京测试酒店", type="酒店", address="东城区1号",
                location=Location(longitude=116.41, latitude=39.91), rating=4.5,
            )]
        return [POIInfo(
            id="P1", name="故宫博物院", type="景点", address="景山前街4号",
            location=Location(longitude=116.397, latitude=39.916), rating=4.9,
        )]

    def get_weather(self, city):
        self._record("weather")
        return []

    def plan_route(self, origin, destination, origin_city, destination_city, route_type):
        return RouteInfo(
            distance=1000, duration=900, route_type=route_type,
            description="测试路线", origin_name=origin, destination_name=destination,
        )

    def plan_route_by_coordinates(
        self, origin, destination, origin_city, destination_city, route_type,
        origin_name="", destination_name="",
    ):
        return RouteInfo(
            distance=1000, duration=900, route_type=route_type,
            description="测试路线", origin_name=origin_name, destination_name=destination_name,
        )

    def available_tool_names(self):
        return ["maps_text_search", "maps_weather"]


class WeatherFailureAmapService(FakeAmapService):
    def get_weather(self, city):
        self._record("weather")
        raise RuntimeError("weather unavailable")


class FakeLLM:
    provider = "fake"
    model = "fake"

    def __init__(self, first_plan_is_invalid=False):
        self.first_plan_is_invalid = first_plan_is_invalid

    async def complete(self, system, user_prompt, *, json_mode=False):
        if "研究任务调度" in system or "旅行研究 Supervisor" in system:
            return json.dumps({
                "reasoning": "并行查询景点、酒店和天气",
                "attraction_queries": ["历史文化"],
                "include_hotels": True,
                "include_weather": True,
                "include_knowledge": True,
            }, ensure_ascii=False)
        if "旅行研究员" in system or "旅行研究" in system:
            return "故宫与酒店均位于北京核心区域。"
        if "旅行计划审计员" in system:
            return json.dumps({"passed": True, "score": 100, "issues": []}, ensure_ascii=False)
        if "旅行规划修订专家" in system:
            return json.dumps(self._plan("故宫博物院"), ensure_ascii=False)
        if "约束驱动" in system:
            name = "模型编造景点" if self.first_plan_is_invalid else "故宫博物院"
            return json.dumps(self._plan(name), ensure_ascii=False)
        raise AssertionError(system)

    @staticmethod
    def _plan(attraction_name):
        return {
            "city": "北京", "start_date": "2026-06-01", "end_date": "2026-06-01",
            "days": [{
                "date": "2026-06-01", "day_index": 0, "description": "历史文化一日游",
                "transportation": "公共交通", "accommodation": "经济型酒店",
                "hotel": {
                    "name": "北京测试酒店", "address": "东城区1号",
                    "location": {"longitude": 116.41, "latitude": 39.91},
                    "estimated_cost": 300, "poi_id": "H1"
                },
                "attractions": [{
                    "name": attraction_name, "address": "景山前街4号",
                    "location": {"longitude": 116.397, "latitude": 39.916},
                    "visit_duration": 180, "description": "历史文化景点",
                    "category": "景点", "poi_id": "P1", "ticket_price": 60
                }],
                "meals": [
                    {"type": "breakfast", "name": "早餐", "estimated_cost": 20},
                    {"type": "lunch", "name": "午餐", "estimated_cost": 50},
                    {"type": "dinner", "name": "晚餐", "estimated_cost": 80}
                ]
            }],
            "weather_info": [], "overall_suggestions": "提前预约",
            "budget": {"total_attractions": 999, "total": 999}
        }


class FakeKnowledgeService:
    async def search(self, query, city="", size=6):
        return []


class FakePersistenceService:
    def __init__(self, save_succeeds=True):
        self.save_succeeds = save_succeeds
        self.saved_trip_ids = []

    async def get_profile(self, user_id):
        return {}

    async def get_conversation_context(self, conversation_id, user_id, limit=12):
        return []

    async def save_trip(self, trip_id, user_id, request, plan, status):
        self.saved_trip_ids.append(trip_id)
        return self.save_succeeds

    async def save_workflow_trace(self, trip_id, user_id, events, status):
        return True

    async def append_conversation_message(
        self, conversation_id, user_id, role, content, metadata=None
    ):
        return True

    async def update_conversation_summary(
        self, conversation_id, user_id, summary, trip_id=""
    ):
        return True


class FakeMemoryPersistenceService(FakePersistenceService):
    async def get_profile(self, user_id):
        return {"effective_preferences": ["历史文化", "亲子"]}

    async def get_conversation_context(self, conversation_id, user_id, limit=12):
        return [
            {"role": "system", "content": "历史会话摘要：上次选择公共交通", "memory_type": "rolling_summary"},
            {"role": "user", "content": "这次节奏宽松一些"},
        ]


def make_workflow(*, llm=None, persistence=None):
    return TripPlanningWorkflow(
        amap_service=FakeAmapService(),
        llm=llm or FakeLLM(),
        persistence=persistence or FakePersistenceService(),
        knowledge=FakeKnowledgeService(),
    )


def make_request():
    return TripRequest(
        city="北京", start_date="2026-06-01", end_date="2026-06-01", travel_days=1,
        transportation="公共交通", accommodation="经济型酒店", preferences=["历史文化"],
    )


def test_graph_runs_parallel_research_and_recalculates_budget():
    service = FakeAmapService()
    workflow = TripPlanningWorkflow(
        amap_service=service,
        llm=FakeLLM(),
        persistence=FakePersistenceService(),
        knowledge=FakeKnowledgeService(),
    )
    state = asyncio.run(workflow.run(make_request(), trip_id="parallel-test"))

    starts = [timestamp for _, timestamp in service.started[:3]]
    assert max(starts) - min(starts) < 0.04
    assert state["final_plan"].budget.total == 150
    assert len(state["final_plan"].sources) == 3
    assert state["final_plan"].execution_summary.parallel_task_count == 3
    assert {item.kind for item in state["final_plan"].execution_summary.tasks} == {
        "attraction", "hotel", "weather"
    }
    assert all(not item.data for item in state["final_plan"].execution_summary.tasks)
    assert "validate_request" in workflow.graph.get_graph().nodes


def test_audit_routes_invalid_plan_back_to_revision():
    workflow = make_workflow(llm=FakeLLM(first_plan_is_invalid=True))
    state = asyncio.run(workflow.run(make_request(), trip_id="revision-test"))
    assert state["revision_count"] == 1
    assert state["final_plan"].days[0].attractions[0].name == "故宫博物院"
    assert state["audit_report"].passed is True


def test_stream_exposes_real_graph_nodes():
    persistence = FakePersistenceService()
    workflow = make_workflow(persistence=persistence)

    async def collect():
        return [event async for event in workflow.stream(make_request(), trip_id="stream-test")]

    events = asyncio.run(collect())
    nodes = {event.get("node") for event in events}
    assert {
        "supervise_research", "aggregate_research", "audit_plan",
        "worker:attraction", "worker:hotel", "worker:weather",
    } <= nodes
    assert events[-1]["event"] == "completed"
    assert events[-1]["data"]["city"] == "北京"
    assert events[-1]["node"] == "persist_plan"
    assert events[-1]["persisted"] is True
    assert persistence.saved_trip_ids == ["stream-test"]


def test_stream_reports_degraded_when_persistence_fails():
    workflow = make_workflow(persistence=FakePersistenceService(save_succeeds=False))

    async def collect():
        return [event async for event in workflow.stream(make_request(), trip_id="no-db")]

    events = asyncio.run(collect())
    completed = events[-1]
    assert completed["event"] == "completed"
    assert completed["persisted"] is False
    assert completed["status"] == "degraded"
    assert any("仅保留在当前会话" in item for item in completed["data"]["warnings"])


def test_worker_failure_is_normalized_and_plan_degrades():
    workflow = TripPlanningWorkflow(
        amap_service=WeatherFailureAmapService(),
        llm=FakeLLM(),
        persistence=FakePersistenceService(),
        knowledge=FakeKnowledgeService(),
    )
    state = asyncio.run(workflow.run(make_request(), trip_id="worker-error"))

    weather_result = next(
        item for item in state["final_plan"].execution_summary.tasks
        if item.kind == "weather"
    )
    assert weather_result.status == "error"
    assert weather_result.tool_name == "maps_weather"
    assert "weather unavailable" in weather_result.error
    assert state["status"] == "degraded"


def test_execution_summary_reports_memory_used():
    request = make_request().model_copy(update={
        "user_id": "memory-user", "conversation_id": "memory-conversation"
    })
    workflow = make_workflow(persistence=FakeMemoryPersistenceService())
    state = asyncio.run(workflow.run(request, trip_id="memory-summary"))

    summary = state["final_plan"].execution_summary
    assert summary.memory_profile_used is True
    assert summary.memory_turns_used == 2
