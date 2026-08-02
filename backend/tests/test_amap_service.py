from types import SimpleNamespace
from uuid import uuid4
import json

from app.services.amap_service import AmapService, extract_json_payload


class FakeMCPTool:
    def get_expanded_tools(self):
        return [SimpleNamespace(name="maps_text_search")]

    def run(self, parameters):
        name = parameters["tool_name"]
        if name == "maps_text_search":
            return '''工具执行结果:\n{
              "pois": [{
                "id": "B001", "name": "故宫博物院", "type": "风景名胜",
                "address": "景山前街4号", "location": "116.397,39.916",
                "business": {"rating": "4.9"}
              }]
            }'''
        if name == "maps_weather":
            return '''结果:\n{"forecasts":[{"casts":[{
              "date":"2026-06-01","dayweather":"晴","nightweather":"多云",
              "daytemp":"28℃","nighttemp":"18℃","daywind":"南","daypower":"1-3"
            }]}]}'''
        if name.startswith("maps_direction"):
            return '''结果:\n{"route":{"paths":[{
              "distance":"1250","duration":"900",
              "steps":[{"instruction":"向东步行"},{"instruction":"到达终点"}]
            }]}}'''
        raise AssertionError(name)


def test_extract_json_from_mcp_wrapper():
    assert extract_json_payload('prefix {"ok": true}') == {"ok": True}


def test_amap_service_parses_poi_weather_and_route():
    service = AmapService(FakeMCPTool())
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


class DetailOnlyMCPTool:
    def __init__(self):
        self.calls = []
        self.poi_id = f"P{uuid4().hex}"

    def get_expanded_tools(self):
        return [SimpleNamespace(name="maps_text_search")]

    def run(self, parameters):
        self.calls.append(parameters["tool_name"])
        if parameters["tool_name"] == "maps_text_search":
            return json.dumps({"pois": [{"id": self.poi_id, "name": "无坐标景点", "address": "北京市东城区"}]})
        if parameters["tool_name"] == "maps_search_detail":
            return json.dumps({"id": self.poi_id, "name": "无坐标景点", "location": "116.40,39.90", "address": "北京市东城区"})
        raise AssertionError(parameters["tool_name"])


def test_text_search_enriches_missing_location_and_caches_result():
    tool = DetailOnlyMCPTool()
    service = AmapService(tool, redis_client=None)
    keyword = f"测试-{uuid4()}"
    first = service.search_poi(keyword, "北京")
    second = service.search_poi(keyword, "北京")
    assert first[0].location.longitude == 116.40
    assert second[0].id == tool.poi_id
    assert tool.calls.count("maps_text_search") == 1
    assert tool.calls.count("maps_search_detail") == 1
