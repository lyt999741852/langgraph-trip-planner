"""高德地图 MCP 的可靠结构化适配层。"""

from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from threading import Lock
from typing import Any, Optional

from hello_agents.tools import MCPTool
from redis import Redis
from redis.exceptions import RedisError

from ..config import get_settings
from ..models.schemas import Location, POIInfo, RouteInfo, WeatherInfo


class AmapServiceError(RuntimeError):
    """高德 MCP 调用、限流或响应解析失败。"""


_amap_mcp_tool: MCPTool | None = None
_amap_mcp_lock = Lock()
_amap_service: "AmapService | None" = None


def _server_command() -> list[str]:
    """使用当前 Python 启动 uv，避免 Windows 的 uvx PATH 差异。"""
    return [sys.executable, "-m", "uv", "tool", "run", "amap-mcp-server"]


def _ensure_utf8_console() -> None:
    """HelloAgents MCP diagnostics contain emoji; GBK consoles otherwise raise before a request is sent."""
    if hasattr(sys.stdout, "reconfigure") and (sys.stdout.encoding or "").lower() != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            pass


def get_amap_mcp_tool() -> MCPTool:
    """Create the MCP client outside FastAPI's running event loop."""
    global _amap_mcp_tool
    if _amap_mcp_tool is not None:
        return _amap_mcp_tool

    with _amap_mcp_lock:
        if _amap_mcp_tool is not None:
            return _amap_mcp_tool

        _ensure_utf8_console()
        settings = get_settings()
        if not settings.amap_api_key:
            raise AmapServiceError("AMAP_API_KEY 未配置")

        def create_tool() -> MCPTool:
            return MCPTool(
                name="amap",
                description="高德地图 MCP 服务",
                server_command=_server_command(),
                env={"AMAP_MAPS_API_KEY": settings.amap_api_key},
                auto_expand=True,
            )

        # MCPTool discovers tools during construction.  Running that work in a
        # dedicated thread avoids HelloAgents nesting an event loop inside an
        # active FastAPI request loop on Windows.
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="amap-init") as executor:
            candidate = executor.submit(create_tool).result()

        if not candidate.get_expanded_tools():
            raise AmapServiceError("高德 MCP 服务已启动，但没有发现可用工具")
        _amap_mcp_tool = candidate
        return _amap_mcp_tool

def extract_json_payload(raw: Any) -> Any:
    """从 MCP 文本包装中提取第一个完整 JSON 值。"""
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
    """将 MCP 不稳定的文本响应转为可缓存、可限流的稳定业务模型。"""

    def __init__(self, mcp_tool: MCPTool | None = None, redis_client: Redis | None = None):
        settings = get_settings()
        self.mcp_tool = mcp_tool or get_amap_mcp_tool()
        self.timeout_seconds = settings.amap_timeout_seconds
        self.retry_attempts = settings.amap_retry_attempts
        self.rate_limit_per_minute = settings.amap_rate_limit_per_minute
        self.poi_detail_limit = settings.amap_poi_detail_limit
        self.cache_ttl_seconds = settings.amap_cache_ttl_seconds
        self._redis = redis_client or self._create_redis_client()
        self._local_cache: dict[str, tuple[float, Any]] = {}
        self._cache_lock = Lock()

    @staticmethod
    def _create_redis_client() -> Redis | None:
        try:
            return Redis.from_url(
                get_settings().redis_url,
                decode_responses=True,
                socket_connect_timeout=0.5,
                socket_timeout=0.8,
            )
        except RedisError:
            return None

    def available_tool_names(self) -> list[str]:
        return [tool.name for tool in self.mcp_tool.get_expanded_tools()]

    @staticmethod
    def _cache_key(tool_name: str, arguments: dict[str, Any]) -> str:
        raw = json.dumps(arguments, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(f"{tool_name}:{raw}".encode()).hexdigest()
        return f"trip:amap:cache:{digest}"

    def _cache_get(self, key: str) -> Any | None:
        now = time.monotonic()
        with self._cache_lock:
            cached = self._local_cache.get(key)
            if cached and cached[0] > now:
                return cached[1]
            self._local_cache.pop(key, None)
        if self._redis is None:
            return None
        try:
            raw = self._redis.get(key)
            if raw:
                value = json.loads(raw)
                with self._cache_lock:
                    self._local_cache[key] = (now + self.cache_ttl_seconds, value)
                return value
        except (RedisError, json.JSONDecodeError):
            pass
        return None

    def _cache_set(self, key: str, payload: Any) -> None:
        with self._cache_lock:
            self._local_cache[key] = (time.monotonic() + self.cache_ttl_seconds, payload)
        if self._redis is None:
            return
        try:
            self._redis.set(key, json.dumps(payload, ensure_ascii=False), ex=self.cache_ttl_seconds)
        except RedisError:
            return

    def _allow_request(self, tool_name: str) -> bool:
        """Redis 固定窗口限流；Redis 不可用时降级为本地调用，避免服务整体失效。"""
        if self._redis is None:
            return True
        bucket = int(time.time() // 60)
        key = f"trip:amap:rate:{tool_name}:{bucket}"
        try:
            count = self._redis.incr(key)
            if count == 1:
                self._redis.expire(key, 61)
            return count <= self.rate_limit_per_minute
        except RedisError:
            return True

    def _run_with_timeout(self, parameters: dict[str, Any]) -> Any:
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="amap-mcp")
        future = executor.submit(self.mcp_tool.run, parameters)
        try:
            return future.result(timeout=self.timeout_seconds)
        except FutureTimeout as exc:
            future.cancel()
            raise AmapServiceError(f"高德 MCP 在 {self.timeout_seconds}s 内未返回") from exc
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    def _call_tool(
        self, tool_name: str, arguments: dict[str, Any], *, cacheable: bool = True
    ) -> Any:
        cache_key = self._cache_key(tool_name, arguments)
        if cacheable:
            cached = self._cache_get(cache_key)
            if cached is not None:
                return cached

        last_error: Exception | None = None
        for attempt in range(self.retry_attempts):
            if not self._allow_request(tool_name):
                raise AmapServiceError(f"高德工具 {tool_name} 触发每分钟限流")
            try:
                raw = self._run_with_timeout(
                    {"action": "call_tool", "tool_name": tool_name, "arguments": arguments}
                )
                payload = extract_json_payload(raw)
                if isinstance(payload, dict) and payload.get("error"):
                    raise AmapServiceError(f"{tool_name} 调用失败：{payload['error']}")
                if cacheable:
                    self._cache_set(cache_key, payload)
                return payload
            except Exception as exc:
                last_error = exc
                if attempt + 1 < self.retry_attempts:
                    time.sleep(0.25 * (2**attempt))
        raise AmapServiceError(f"{tool_name} 调用失败，已重试 {self.retry_attempts} 次：{last_error}")

    def _enrich_poi(self, item: dict[str, Any], city: str) -> POIInfo | None:
        if not item.get("name"):
            return None
        detail: dict[str, Any] = {}
        poi_id = _as_text(item.get("id"))
        location = _parse_location(item.get("location"))
        if poi_id and location is None:
            try:
                candidate = self._call_tool("maps_search_detail", {"id": poi_id})
                if isinstance(candidate, dict):
                    detail = candidate
                    location = _parse_location(candidate.get("location"))
            except AmapServiceError:
                pass
        if location is None and item.get("address"):
            try:
                geo = self._call_tool("maps_geo", {"address": item["address"], "city": city})
                if isinstance(geo, dict):
                    geocodes = geo.get("geocodes", [])
                    location = _parse_location(geocodes[0].get("location")) if geocodes else _parse_location(geo.get("location"))
            except AmapServiceError:
                pass
        if location is None:
            return None

        merged = {**item, **detail}
        business = merged.get("business") if isinstance(merged.get("business"), dict) else {}
        rating = _as_number(business.get("rating", merged.get("rating")), -1)
        photos: list[str] = []
        if isinstance(merged.get("photos"), list):
            for photo in merged["photos"]:
                url = photo.get("url") if isinstance(photo, dict) else photo
                if url:
                    photos.append(str(url))
        return POIInfo(
            id=poi_id,
            name=_as_text(merged.get("name")),
            type=_as_text(merged.get("type", merged.get("typecode"))),
            address=_as_text(merged.get("address")),
            location=location,
            tel=_as_text(merged.get("tel")) or None,
            rating=rating if rating >= 0 else None,
            photos=photos,
        )

    def search_poi(self, keywords: str, city: str, citylimit: bool = True) -> list[POIInfo]:
        del citylimit
        payload = self._call_tool("maps_text_search", {"keywords": keywords, "city": city})
        raw_pois = payload.get("pois", []) if isinstance(payload, dict) else []
        candidates = [item for item in raw_pois if isinstance(item, dict)][: self.poi_detail_limit]
        if not candidates:
            return []
        with ThreadPoolExecutor(max_workers=min(4, len(candidates)), thread_name_prefix="amap-poi") as pool:
            results = list(pool.map(lambda item: self._enrich_poi(item, city), candidates))
        return [poi for poi in results if poi is not None]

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
        return [
            WeatherInfo(
                date=_as_text(item.get("date")),
                day_weather=_as_text(item.get("day_weather", item.get("dayweather"))),
                night_weather=_as_text(item.get("night_weather", item.get("nightweather"))),
                day_temp=item.get("day_temp", item.get("daytemp", 0)),
                night_temp=item.get("night_temp", item.get("nighttemp", 0)),
                wind_direction=_as_text(item.get("wind_direction", item.get("daywind", item.get("nightwind")))),
                wind_power=_as_text(item.get("wind_power", item.get("daypower", item.get("nightpower")))),
            )
            for item in casts
        ]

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
        cost = route.get("cost", {}) if isinstance(route.get("cost"), dict) else {}
        duration = int(_as_number(route.get("duration", cost.get("duration", 0))))
        steps = route.get("steps", [])
        descriptions = [
            _as_text(step.get("instruction", step.get("instruction_road", "")))
            for step in steps if isinstance(step, dict)
        ] if isinstance(steps, list) else []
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
