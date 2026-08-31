from app.graph.audit import audit_plan
from app.models.schemas import (
    Attraction,
    Budget,
    DayPlan,
    Hotel,
    Location,
    Meal,
    POIInfo,
    TripPlan,
    TripRequest,
)


def test_audit_rejects_tampered_poi_facts_and_budget_overrun():
    attraction_candidate = POIInfo(
        id="P1",
        name="故宫博物院",
        address="景山前街4号",
        location=Location(longitude=116.397, latitude=39.916),
    )
    hotel_candidate = POIInfo(
        id="H1",
        name="北京测试酒店",
        address="东城区1号",
        location=Location(longitude=116.41, latitude=39.91),
    )
    request = TripRequest(
        city="北京",
        start_date="2026-06-01",
        end_date="2026-06-01",
        travel_days=1,
        transportation="公共交通",
        accommodation="经济型酒店",
        budget_total=100,
    )
    plan = TripPlan(
        city="北京",
        start_date="2026-06-01",
        end_date="2026-06-01",
        days=[DayPlan(
            date="2026-06-01",
            day_index=0,
            description="测试行程",
            transportation="公共交通",
            accommodation="经济型酒店",
            hotel=Hotel(
                poi_id="H1",
                name="被篡改的酒店名称",
                address="东城区1号",
                location=hotel_candidate.location,
                estimated_cost=300,
            ),
            attractions=[Attraction(
                poi_id="P1",
                name="故宫博物院",
                address="错误地址",
                location=attraction_candidate.location,
                visit_duration=180,
                description="历史文化景点",
            )],
            meals=[
                Meal(type="breakfast", name="早餐", estimated_cost=20),
                Meal(type="lunch", name="午餐", estimated_cost=50),
                Meal(type="dinner", name="晚餐", estimated_cost=80),
            ],
        )],
        overall_suggestions="提前预约",
        budget=Budget(total=450, total_hotels=300, total_meals=150),
    )

    report = audit_plan(plan, request, [attraction_candidate], [hotel_candidate])
    issue_types = {issue.type for issue in report.issues}

    assert report.passed is False
    assert "attraction_fact_mismatch" in issue_types
    assert "hotel_fact_mismatch" in issue_types
    assert "budget_exceeded" in issue_types

