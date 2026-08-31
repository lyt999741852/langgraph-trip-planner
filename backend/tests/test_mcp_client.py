import asyncio

from app.services.mcp_client import StdioMCPClient


def test_tool_discovery_is_cached_and_safe_from_async_caller(monkeypatch):
    client = StdioMCPClient("unused", [], {})
    calls = 0

    async def fake_list_tools():
        nonlocal calls
        calls += 1
        return ["maps_text_search", "maps_weather"]

    monkeypatch.setattr(client, "_list_tools_async", fake_list_tools)

    async def discover_from_fastapi_style_caller():
        first = await asyncio.to_thread(client.list_tools)
        second = await asyncio.to_thread(client.list_tools)
        return first, second

    first, second = asyncio.run(discover_from_fastapi_style_caller())

    assert first == second == ["maps_text_search", "maps_weather"]
    assert calls == 1

