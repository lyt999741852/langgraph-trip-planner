"""高德地图 MCP 的结构化适配层。"""

from __future__ import annotations

import json
import re
import sys
from typing import Any, Optional

from hello_agents.tools import MCPTool

from ..config import get_settings
from ..models.schemas import Location, POIInfo, RouteInfo, WeatherInfo


class AmapServiceError(RuntimeError):
    """高德 MCP 调用或响应解析失败。"""


_amap_mcp_tool: MCPTool | None = None
_amap_service: "AmapService | None" = None


def _server_command() -> list[str]:
    """使用当前 Python 启动 uv，避免 Windows 的 uvx PATH 差异。"""
    return [sys.executable, "-m", "uv", "tool", "run", "amap-mcp-server"]


def get_amap_mcp_tool() -> MCPTool:
    global _amap_mcp_tool
    if _amap_mcp_tool is None:
        settings = get_settings()
        if not settings.amap_api_key:
            raise AmapServiceError("AMAP_API_KEY 未配置")
        _amap_mcp_tool = MCPTool(
            name="amap",
            description="高德地图 MCP 服务",
            server_command=_server_command(),
            env={"AMAP_MAPS_API_KEY": settings.amap_api_key},
            auto_expand=True,
        )
        if not _amap_mcp_tool.get_expanded_tools():
            raise AmapServiceError("高德 MCP 服务已启动，但没有发现可用工具")
    return _amap_mcp_tool


def extract_json_payload(raw: Any) -> Any:
    """从 MCP 的文本包装中提取第一个完整 JSON 值。"""
    if isinstance(raw, (dict, list)):
        return raw
    if raw is None:
        raise AmapServiceError("MCP 返回空响应")

    text = str(raw).strip()
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char not in "[{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
            return value
        except json.JSONDecodeError:
            continue
    raise AmapServiceError(f"MCP 响应不是有效 JSON：{text[:160]}")


def _as_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        return ", ".join(str(item) for item in value if item)
    return str(value)


def _as_number(value: Any, default: float = 0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _parse_location(value: Any) -> Optional[Location]:
    if isinstance(value, dict):
        longitude = value.get("longitude", value.get("lng", value.get("lon")))
        latitude = value.get("latitude", value.get("lat"))
    elif isinstance(value, (list, tuple)) and len(value) >= 2:
        longitude, latitude = value[0], value[1]
    elif isinstance(value, str) and "," in value:
        longitude, latitude = value.split(",", 1)
    else:
        return None
    try:
        return Location(longitude=float(longitude), latitude=float(latitude))
    except (TypeError, ValueError):
        return None


def _find_first_dict(value: Any, candidate_keys: tuple[str, ...]) -> Optional[dict[str, Any]]:
    if isinstance(value, dict):
        if any(key in value for key in candidate_keys):
            return value
        for nested in value.values():
            result = _find_first_dict(nested, candidate_keys)
            if result:
                return result
    elif isinstance(value, list):
        for nested in value:
            result = _find_first_dict(nested, candidate_keys)
            if result:
                return result
    return None


class AmapService:
    """把 MCP 字符串结果转换为后端稳定的数据模型。"""

    def __init__(self, mcp_tool: MCPTool | None = None):
        self.mcp_tool = mcp_tool or get_amap_mcp_tool()

    def available_tool_names(self) -> list[str]:
        return [tool.name for tool in self.mcp_tool.get_expanded_tools()]

    def _call_tool(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        raw = self.mcp_tool.run(
            {"action": "call_tool", "tool_name": tool_name, "arguments": arguments}
        )
        payload = extract_json_payload(raw)
        if isinstance(payload, dict) and payload.get("error"):
            raise AmapServiceError(f"{tool_name} 调用失败：{payload['error']}")
        return payload

    def search_poi(self, keywords: str, city: str, citylimit: bool = True) -> list[POIInfo]:
        del citylimit  # 当前 MCP 工具不暴露该参数，城市字段本身即限定检索范围。
        payload = self._call_tool("maps_text_search", {"keywords": keywords, "city": city})
        raw_pois = payload.get("pois", []) if isinstance(payload, dict) else []
        pois: list[POIInfo] = []
        for item in raw_pois:
            if not isinstance(item, dict):
                continue
            location = _parse_location(item.get("location"))
            if location is None or not item.get("name"):
                continue
            business = item.get("business") if isinstance(item.get("business"), dict) else {}
            rating_value = business.get("rating", item.get("rating"))
            rating = _as_number(rating_value, -1)
            photos_value = item.get("photos", [])
            photos = []
            if isinstance(photos_value, list):
                for photo in photos_value:
                    url = photo.get("url") if isinstance(photo, dict) else photo
                    if url:
                        photos.append(str(url))
            pois.append(
                POIInfo(
                    id=_as_text(item.get("id")),
                    name=_as_text(item.get("name")),
                    type=_as_text(item.get("type")),
                    address=_as_text(item.get("address")),
                    location=location,
                    tel=_as_text(item.get("tel")) or None,
                    rating=rating if rating >= 0 else None,
                    photos=photos,
                )
            )
        return pois

    def get_weather(self, city: str) -> list[WeatherInfo]:
        payload = self._call_tool("maps_weather", {"city": city})
        casts: list[dict[str, Any]] = []
        if isinstance(payload, dict):
            if isinstance(payload.get("casts"), list):
                casts = payload["casts"]
            elif isinstance(payload.get("forecasts"), list):
                for forecast in payload["forecasts"]:
                    if isinstance(forecast, dict) and isinstance(forecast.get("casts"), list):
                        casts.extend(forecast["casts"])
                    elif isinstance(forecast, dict) and forecast.get("date"):
                        casts.append(forecast)
        weather = []
        for item in casts:
            weather.append(
                WeatherInfo(
                    date=_as_text(item.get("date")),
                    day_weather=_as_text(item.get("day_weather", item.get("dayweather"))),
                    night_weather=_as_text(item.get("night_weather", item.get("nightweather"))),
                    day_temp=item.get("day_temp", item.get("daytemp", 0)),
                    night_temp=item.get("night_temp", item.get("nighttemp", 0)),
                    wind_direction=_as_text(
                        item.get("wind_direction", item.get("daywind", item.get("nightwind")))
                    ),
                    wind_power=_as_text(
                        item.get("wind_power", item.get("daypower", item.get("nightpower")))
                    ),
                )
            )
        return weather

    def plan_route(
        self,
        origin_address: str,
        destination_address: str,
        origin_city: Optional[str] = None,
        destination_city: Optional[str] = None,
        route_type: str = "walking",
    ) -> RouteInfo:
        tool_map = {
            "walking": "maps_direction_walking_by_address",
            "driving": "maps_direction_driving_by_address",
            "transit": "maps_direction_transit_integrated_by_address",
        }
        if route_type not in tool_map:
            raise AmapServiceError(f"不支持的路线类型：{route_type}")

        arguments: dict[str, Any] = {
            "origin_address": origin_address,
            "destination_address": destination_address,
        }
        if origin_city:
            arguments["origin_city"] = origin_city
        if destination_city:
            arguments["destination_city"] = destination_city

        payload = self._call_tool(tool_map[route_type], arguments)
        route = _find_first_dict(payload, ("distance", "duration", "cost"))
        if not route:
            raise AmapServiceError("路线响应中没有找到距离与时长")

        distance = _as_number(route.get("distance"))
        duration = int(_as_number(route.get("duration", route.get("cost", {}).get("duration") if isinstance(route.get("cost"), dict) else 0)))
        steps = route.get("steps", [])
        descriptions = []
        if isinstance(steps, list):
            descriptions = [
                _as_text(step.get("instruction", step.get("instruction_road", "")))
                for step in steps
                if isinstance(step, dict)
            ]
        return RouteInfo(
            distance=distance,
            duration=duration,
            route_type=route_type,
            description="；".join(item for item in descriptions if item) or f"{route_type} 路线",
            origin_name=origin_address,
            destination_name=destination_address,
        )

    def geocode(self, address: str, city: Optional[str] = None) -> Optional[Location]:
        arguments: dict[str, Any] = {"address": address}
        if city:
            arguments["city"] = city
        payload = self._call_tool("maps_geo", arguments)
        if isinstance(payload, dict):
            geocodes = payload.get("geocodes", [])
            if isinstance(geocodes, list) and geocodes:
                return _parse_location(geocodes[0].get("location"))
            return _parse_location(payload.get("location"))
        return None

    def get_poi_detail(self, poi_id: str) -> dict[str, Any]:
        payload = self._call_tool("maps_search_detail", {"id": poi_id})
        if not isinstance(payload, dict):
            raise AmapServiceError("POI 详情响应不是对象")
        return payload


def get_amap_service() -> AmapService:
    global _amap_service
    if _amap_service is None:
        _amap_service = AmapService()
    return _amap_service
