from pydantic import ValidationError
import pytest

from app.models.schemas import TripRequest


def valid_request(**overrides):
    data = {
        "city": "北京",
        "start_date": "2026-06-01",
        "end_date": "2026-06-03",
        "travel_days": 3,
        "transportation": "公共交通",
        "accommodation": "经济型酒店",
        "preferences": ["历史文化", "历史文化", " 美食 "],
    }
    data.update(overrides)
    return TripRequest(**data)


def test_trip_request_normalizes_preferences():
    request = valid_request()
    assert request.preferences == ["历史文化", "美食"]


def test_trip_request_rejects_inconsistent_days():
    with pytest.raises(ValidationError, match="旅行天数应为 3"):
        valid_request(travel_days=2)


def test_trip_request_rejects_reversed_dates():
    with pytest.raises(ValidationError, match="结束日期不能早于开始日期"):
        valid_request(start_date="2026-06-04")


def test_trip_request_accepts_explicit_budget_party_and_pace():
    request = valid_request(traveler_count=3, budget_total=5000, pace="relaxed")
    assert request.traveler_count == 3
    assert request.budget_total == 5000
    assert request.pace == "relaxed"
