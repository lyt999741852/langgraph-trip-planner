from uuid import uuid4

from app.services.amap_service import AmapService, extract_json_payload
from app.models.schemas import Location


class FakeMCPClient:
    def list_tools(self):
        return ["maps_text_search", "maps_weather", "maps_direction_walking_by_address"]

    def call_tool(self, name, arguments, timeout_seconds):
        if name == "maps_text_search":
            return {
              "pois": [{
                "id": "B001", "name": "故宫博物院", "type": "风景名胜",
                "address": "景山前街4号", "location": "116.397,39.916",
                "business": {"rating": "4.9"}
              }]
            }
        if name == "maps_weather":
            return {"forecasts": [{"casts": [{
              "date": "2026-06-01", "dayweather": "晴", "nightweather": "多云",
              "daytemp": "28℃", "nighttemp": "18℃", "daywind": "南", "daypower": "1-3"
            }]}]}
        if name.startswith("maps_direction"):
            return {"route": {"paths": [{
              "distance": "1250", "duration": "900",
              "steps": [{"instruction": "向东步行"}, {"instruction": "到达终点"}]
            }]}}
        raise AssertionError(name)


def test_extract_json_from_mcp_wrapper():
    assert extract_json_payload('prefix {"ok": true}') == {"ok": True}


def test_amap_service_parses_poi_weather_and_route():
    service = AmapService(FakeMCPClient(), redis_client=None)
    pois = service.search_poi("历史文化", "北京")
    assert pois[0].name == "故宫博物院"
    assert pois[0].location.longitude == 116.397
    assert pois[0].rating == 4.9

    weather = service.get_weather("北京")
    assert weather[0].day_temp == 28
    assert weather[0].wind_direction == "南"

    route = service.plan_route("故宫", "景山", "北京", "北京", "walking")
    assert route.distance == 1250
    assert route.duration == 900
    assert "到达终点" in route.description


class DetailOnlyMCPClient:
    def __init__(self):
        self.calls = []
        self.poi_id = f"P{uuid4().hex}"

    def list_tools(self):
        return ["maps_text_search", "maps_search_detail"]

    def call_tool(self, tool_name, arguments, timeout_seconds):
        self.calls.append(tool_name)
        if tool_name == "maps_text_search":
            return {"pois": [{"id": self.poi_id, "name": "无坐标景点", "address": "北京市东城区"}]}
        if tool_name == "maps_search_detail":
            return {"id": self.poi_id, "name": "无坐标景点", "location": "116.40,39.90", "address": "北京市东城区"}
        raise AssertionError(tool_name)


def test_text_search_enriches_missing_location_and_caches_result():
    tool = DetailOnlyMCPClient()
    service = AmapService(tool, redis_client=None)
    keyword = f"测试-{uuid4()}"
    first = service.search_poi(keyword, "北京")
    second = service.search_poi(keyword, "北京")
    assert first[0].location.longitude == 116.40
    assert second[0].id == tool.poi_id
    assert tool.calls.count("maps_text_search") == 1
    assert tool.calls.count("maps_search_detail") == 1


def test_transit_coordinates_use_structured_web_fallback(monkeypatch):
    tool = FakeMCPClient()
    service = AmapService(tool, redis_client=None)
    monkeypatch.setattr(service, "_transit_rest_fallback", lambda arguments: {
        "status": "1",
        "route": {"transits": [{"distance": "3200", "duration": "1800"}]},
    })

    route = service.plan_route_by_coordinates(
        Location(longitude=116.397, latitude=39.916),
        Location(longitude=116.417, latitude=39.882),
        "北京", "北京", "transit", "故宫", "天坛",
    )

    assert route.distance == 3200
    assert route.duration == 1800
    assert route.origin_name == "故宫"
    assert route.provider == "amap_web_api"
    assert route.fallback_used is True
