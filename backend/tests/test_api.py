import json

from fastapi.testclient import TestClient

from app.api.main import app
from app.api.routes import trip as trip_routes
from app.models.schemas import AuditReport, DayPlan, TripPlan


PLAN = TripPlan(
    city="北京", start_date="2026-06-01", end_date="2026-06-01",
    days=[DayPlan(
        date="2026-06-01", day_index=0, description="测试行程",
        transportation="步行", accommodation="经济型酒店",
    )],
    overall_suggestions="测试建议",
    audit_report=AuditReport(passed=True, score=100),
)


class FakePlanner:
    async def plan_trip(self, request, trip_id=None):
        return {"final_plan": PLAN, "status": "completed"}

    async def stream_trip(self, request, trip_id=None):
        yield {"event": "started", "trip_id": trip_id, "progress": 0, "message": "开始"}
        yield {
            "event": "completed", "trip_id": trip_id, "progress": 100,
            "message": "完成", "status": "completed", "data": PLAN.model_dump(mode="json"),
        }


def request_payload():
    return {
        "city": "北京", "start_date": "2026-06-01", "end_date": "2026-06-01",
        "travel_days": 1, "transportation": "步行", "accommodation": "经济型酒店",
        "preferences": [], "free_text_input": "",
    }


def test_plan_api_contract(monkeypatch):
    monkeypatch.setattr(trip_routes, "get_trip_planner_agent", lambda: FakePlanner())
    response = TestClient(app).post("/api/trip/plan", json=request_payload())
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "completed"
    assert payload["data"]["audit_report"]["score"] == 100
    assert payload["trip_id"]


def test_stream_api_contract(monkeypatch):
    monkeypatch.setattr(trip_routes, "get_trip_planner_agent", lambda: FakePlanner())
    response = TestClient(app).post("/api/trip/plan/stream", json=request_payload())
    assert response.status_code == 200
    assert "event: completed" in response.text
    data_lines = [line[6:] for line in response.text.splitlines() if line.startswith("data: ")]
    events = [json.loads(line) for line in data_lines]
    assert events[-1]["data"]["city"] == "北京"


def test_rag_pipeline_contract_is_configuration_only():
    response = TestClient(app).get("/api/knowledge/pipeline")
    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["embedding"]["provider"] == "bge"
    assert payload["embedding"]["configured"] is False
