"""Typed stdio MCP client built on the official Python SDK."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import timedelta
from threading import Lock
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client

from ..config import get_settings


class MCPClientError(RuntimeError):
    """MCP discovery, transport or tool execution failed."""


class StdioMCPClient:
    """Synchronous facade around the official async MCP stdio client.

    Stage one opens a fresh protocol session for each operation. A persistent
    application-scoped connection pool belongs to the next orchestration phase.
    """

    def __init__(self, command: str, args: list[str], env: dict[str, str]) -> None:
        self._parameters = StdioServerParameters(
            command=command,
            args=args,
            env=env,
            encoding="utf-8",
            encoding_error_handler="replace",
        )
        self._tool_names: list[str] | None = None
        self._tool_names_lock = Lock()

    async def _list_tools_async(self) -> list[str]:
        with open(os.devnull, "w", encoding="utf-8") as errlog:
            async with stdio_client(
                self._parameters, errlog=errlog
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.list_tools()
                    return [tool.name for tool in result.tools]

    async def _call_tool_async(
        self, tool_name: str, arguments: dict[str, Any], timeout_seconds: float
    ) -> Any:
        with open(os.devnull, "w", encoding="utf-8") as errlog:
            async with stdio_client(
                self._parameters, errlog=errlog
            ) as (read_stream, write_stream):
                async with ClientSession(read_stream, write_stream) as session:
                    await session.initialize()
                    result = await session.call_tool(
                        tool_name,
                        arguments,
                        read_timeout_seconds=timedelta(seconds=timeout_seconds),
                    )
        if result.isError:
            messages = [getattr(item, "text", str(item)) for item in result.content]
            raise MCPClientError("；".join(messages) or f"MCP 工具 {tool_name} 返回错误")
        if result.structuredContent is not None:
            return result.structuredContent
        text_blocks = [
            item.text for item in result.content
            if getattr(item, "type", None) == "text" and getattr(item, "text", None)
        ]
        if not text_blocks:
            raise MCPClientError(f"MCP 工具 {tool_name} 未返回结构化或文本内容")
        joined = "\n".join(text_blocks).strip()
        try:
            return json.loads(joined)
        except json.JSONDecodeError:
            return joined

    def list_tools(self) -> list[str]:
        if self._tool_names is not None:
            return list(self._tool_names)
        try:
            with self._tool_names_lock:
                if self._tool_names is None:
                    self._tool_names = asyncio.run(self._list_tools_async())
            return list(self._tool_names)
        except Exception as exc:
            raise MCPClientError(f"MCP 工具发现失败：{exc}") from exc

    def call_tool(
        self, tool_name: str, arguments: dict[str, Any], timeout_seconds: float
    ) -> Any:
        try:
            return asyncio.run(
                self._call_tool_async(tool_name, arguments, timeout_seconds)
            )
        except MCPClientError:
            raise
        except Exception as exc:
            raise MCPClientError(f"MCP 工具 {tool_name} 调用失败：{exc}") from exc


_amap_mcp_client: StdioMCPClient | None = None
_amap_mcp_lock = Lock()


def get_amap_mcp_client() -> StdioMCPClient:
    global _amap_mcp_client
    if _amap_mcp_client is not None:
        return _amap_mcp_client
    with _amap_mcp_lock:
        if _amap_mcp_client is None:
            settings = get_settings()
            if not settings.amap_api_key:
                raise MCPClientError("AMAP_API_KEY 未配置")
            candidate = StdioMCPClient(
                command=sys.executable,
                args=["-m", "uv", "tool", "run", "amap-mcp-server"],
                env={**get_default_environment(), "AMAP_MAPS_API_KEY": settings.amap_api_key},
            )
            # Discovery starts a child process, so it must not run while this
            # singleton is being constructed inside FastAPI's event loop.
            # The first worker-thread operation (or async health check) performs
            # discovery and caches the result.
            _amap_mcp_client = candidate
    return _amap_mcp_client
