from app.models.schemas import TripRequest
from app.skills.travel_skills import travel_skill_registry


def test_skill_registry_turns_explicit_constraints_into_context():
    request = TripRequest(
        city="北京",
        start_date="2026-06-01",
        end_date="2026-06-01",
        travel_days=1,
        transportation="公共交通",
        accommodation="经济型酒店",
        preferences=["亲子", "预算"],
        free_text_input="需要无障碍设施，海鲜过敏",
    )

    context = travel_skill_registry.as_context(request)

    assert {"accessibility", "family", "food_safety", "budget"} <= set(
        context["enabled_skills"]
    )
    assert context["planning_constraints"]
    assert context["audit_hints"]
