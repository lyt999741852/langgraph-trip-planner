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


class FakeRunPersistence:
    def __init__(self):
        self.runs = {}
        self.checkpoints = []

    async def start_workflow_run(self, trip_id, user_id, request, *, replay=False):
        self.runs[trip_id] = {
            "trip_id": trip_id, "user_id": user_id or "anonymous", "request": request,
            "status": "running", "resume_count": int(replay),
        }
        return True

    async def checkpoint_workflow_run(self, trip_id, **payload):
        self.runs.setdefault(trip_id, {"trip_id": trip_id}).update(payload)
        self.checkpoints.append((trip_id, payload))
        return True

    async def get_workflow_run(self, trip_id, user_id=None):
        run = self.runs.get(trip_id)
        if run and run.get("user_id") == (user_id or "anonymous"):
            return run
        return None

    async def update_task(self, *args, **kwargs): return True
    async def append_conversation_message(self, *args, **kwargs): return True
    async def save_workflow_trace(self, *args, **kwargs): return True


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


def test_knowledge_pipeline_contract():
    response = TestClient(app).get("/api/knowledge/pipeline")
    assert response.status_code == 200
    payload = response.json()["data"]
    assert payload["embedding"]["provider"] == "bge"
    assert payload["embedding"]["configured"] is False


def test_run_ledger_and_resume_contract(monkeypatch):
    persistence = FakeRunPersistence()
    monkeypatch.setattr(trip_routes, "get_trip_planner_agent", lambda: FakePlanner())
    monkeypatch.setattr(trip_routes, "get_persistence_service", lambda: persistence)
    payload = {**request_payload(), "user_id": "eval-user"}

    created = TestClient(app).post("/api/trip/plan", json=payload)
    assert created.status_code == 200
    trip_id = created.json()["trip_id"]
    assert persistence.runs[trip_id]["status"] == "completed"
    assert persistence.checkpoints[-1][1]["current_node"] == "persist_plan"

    persistence.runs[trip_id]["status"] = "failed"
    resumed = TestClient(app).post(
        f"/api/trip/{trip_id}/resume", json={"user_id": "eval-user"}
    )
    assert resumed.status_code == 200
    assert resumed.json()["trip_id"] == trip_id
    assert persistence.runs[trip_id]["resume_count"] == 1
