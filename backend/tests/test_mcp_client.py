import asyncio

from app.services.mcp_client import PooledMCPClient, StdioMCPClient


def test_tool_discovery_is_cached_and_safe_from_async_caller(monkeypatch):
    client = StdioMCPClient("unused", [], {})
    calls = 0

    async def fake_list_tools():
        nonlocal calls
        calls += 1
        return ["maps_text_search", "maps_weather"]

    monkeypatch.setattr(client, "_list_tools_async", fake_list_tools)
    monkeypatch.setattr(
        client, "_submit", lambda coroutine, timeout: asyncio.run(coroutine)
    )

    async def discover_from_fastapi_style_caller():
        first = await asyncio.to_thread(client.list_tools)
        second = await asyncio.to_thread(client.list_tools)
        return first, second

    first, second = asyncio.run(discover_from_fastapi_style_caller())

    assert first == second == ["maps_text_search", "maps_weather"]
    assert calls == 1


def test_pool_distributes_calls_round_robin(monkeypatch):
    pool = PooledMCPClient("unused", [], {}, size=2)
    selected = []
    for index, client in enumerate(pool._clients):
        monkeypatch.setattr(
            client,
            "call_tool",
            lambda name, arguments, timeout, index=index: selected.append(index) or {"ok": True},
        )

    for _ in range(3):
        assert pool.call_tool("maps_weather", {"city": "北京"}, 1) == {"ok": True}

    assert selected == [0, 1, 0]
