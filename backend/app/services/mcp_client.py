"""Persistent typed stdio MCP client built on the official Python SDK."""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import sys
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import timedelta
from threading import Event, Lock, Thread, current_thread
from typing import Any, Coroutine

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import get_default_environment, stdio_client

from ..config import get_settings


class MCPClientError(RuntimeError):
    """MCP discovery, transport or tool execution failed."""


class StdioMCPClient:
    """Thread-safe sync facade over one application-scoped MCP session.

    The official client is asynchronous and its stdio streams belong to one
    event loop. A dedicated background loop owns that session while FastAPI
    worker threads submit typed tool calls through ``run_coroutine_threadsafe``.
    """

    def __init__(
        self,
        command: str,
        args: list[str],
        env: dict[str, str],
        startup_timeout_seconds: float = 30.0,
    ) -> None:
        self._parameters = StdioServerParameters(
            command=command,
            args=args,
            env=env,
            encoding="utf-8",
            encoding_error_handler="replace",
        )
        self._startup_timeout_seconds = startup_timeout_seconds
        self._loop: asyncio.AbstractEventLoop | None = None
        self._session: ClientSession | None = None
        self._stop_event: asyncio.Event | None = None
        self._protocol_lock: asyncio.Lock | None = None
        self._thread: Thread | None = None
        self._ready = Event()
        self._start_lock = Lock()
        self._tool_names_lock = Lock()
        self._tool_names: list[str] | None = None
        self._start_error: BaseException | None = None
        atexit.register(self.close)

    async def _serve(self) -> None:
        self._stop_event = asyncio.Event()
        self._protocol_lock = asyncio.Lock()
        try:
            with open(os.devnull, "w", encoding="utf-8") as errlog:
                async with stdio_client(
                    self._parameters, errlog=errlog
                ) as (read_stream, write_stream):
                    async with ClientSession(read_stream, write_stream) as session:
                        await session.initialize()
                        self._session = session
                        self._ready.set()
                        await self._stop_event.wait()
        except BaseException as exc:
            self._start_error = exc
            self._ready.set()
        finally:
            self._session = None
            self._protocol_lock = None

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        finally:
            pending = asyncio.all_tasks(loop)
            for task in pending:
                task.cancel()
            if pending:
                loop.run_until_complete(
                    asyncio.gather(*pending, return_exceptions=True)
                )
            loop.close()

    def _ensure_started(self) -> None:
        if self._thread and self._thread.is_alive() and self._session is not None:
            return
        with self._start_lock:
            if self._thread and self._thread.is_alive() and self._session is not None:
                return
            self.close()
            self._ready.clear()
            self._start_error = None
            self._thread = Thread(
                target=self._thread_main,
                name="amap-mcp-session",
                daemon=True,
            )
            self._thread.start()
            if not self._ready.wait(self._startup_timeout_seconds):
                self.close()
                raise MCPClientError("MCP 服务启动超时")
            if self._start_error is not None or self._session is None:
                error = self._start_error or RuntimeError("会话未初始化")
                self.close()
                raise MCPClientError(f"MCP 服务启动失败：{error}") from error

    def _submit(self, coroutine: Coroutine[Any, Any, Any], timeout: float) -> Any:
        try:
            self._ensure_started()
        except BaseException:
            coroutine.close()
            raise
        if self._loop is None:
            coroutine.close()
            raise MCPClientError("MCP 事件循环不可用")
        future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            future.cancel()
            raise MCPClientError(f"MCP 调用在 {timeout:g}s 内未完成") from exc

    async def _list_tools_async(self) -> list[str]:
        if self._session is None or self._protocol_lock is None:
            raise MCPClientError("MCP 会话未连接")
        async with self._protocol_lock:
            result = await self._session.list_tools()
        return [tool.name for tool in result.tools]

    async def _call_tool_async(
        self, tool_name: str, arguments: dict[str, Any], timeout_seconds: float
    ) -> Any:
        if self._session is None or self._protocol_lock is None:
            raise MCPClientError("MCP 会话未连接")
        async with self._protocol_lock:
            result = await self._session.call_tool(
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
            item.text
            for item in result.content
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
                    self._tool_names = self._submit(
                        self._list_tools_async(), self._startup_timeout_seconds
                    )
            return list(self._tool_names)
        except MCPClientError:
            raise
        except Exception as exc:
            raise MCPClientError(f"MCP 工具发现失败：{exc}") from exc

    def call_tool(
        self, tool_name: str, arguments: dict[str, Any], timeout_seconds: float
    ) -> Any:
        try:
            return self._submit(
                self._call_tool_async(tool_name, arguments, timeout_seconds),
                timeout_seconds + self._startup_timeout_seconds,
            )
        except MCPClientError:
            raise
        except Exception as exc:
            raise MCPClientError(f"MCP 工具 {tool_name} 调用失败：{exc}") from exc

    def close(self) -> None:
        loop, stop_event, thread = self._loop, self._stop_event, self._thread
        if loop and stop_event and thread and thread.is_alive():
            try:
                loop.call_soon_threadsafe(stop_event.set)
                if thread is not current_thread():
                    thread.join(timeout=5)
            except RuntimeError:
                pass
        self._loop = None
        self._stop_event = None
        self._protocol_lock = None
        self._thread = None
        self._session = None


class PooledMCPClient:
    """Bounded pool: protocol-safe within a session, concurrent across sessions."""

    def __init__(
        self,
        command: str,
        args: list[str],
        env: dict[str, str],
        size: int = 3,
    ) -> None:
        self._clients = [
            StdioMCPClient(command, args, env)
            for _ in range(max(1, min(size, 6)))
        ]
        self._next_index = 0
        self._selection_lock = Lock()

    def list_tools(self) -> list[str]:
        return self._clients[0].list_tools()

    def call_tool(
        self, tool_name: str, arguments: dict[str, Any], timeout_seconds: float
    ) -> Any:
        with self._selection_lock:
            client = self._clients[self._next_index]
            self._next_index = (self._next_index + 1) % len(self._clients)
        return client.call_tool(tool_name, arguments, timeout_seconds)

    def close(self) -> None:
        for client in self._clients:
            client.close()


_amap_mcp_client: PooledMCPClient | None = None
_amap_mcp_lock = Lock()


def get_amap_mcp_client() -> PooledMCPClient:
    global _amap_mcp_client
    if _amap_mcp_client is not None:
        return _amap_mcp_client
    with _amap_mcp_lock:
        if _amap_mcp_client is None:
            settings = get_settings()
            if not settings.amap_api_key:
                raise MCPClientError("AMAP_API_KEY 未配置")
            _amap_mcp_client = PooledMCPClient(
                command=sys.executable,
                args=["-m", "uv", "tool", "run", "amap-mcp-server"],
                env={
                    **get_default_environment(),
                    "AMAP_MAPS_API_KEY": settings.amap_api_key,
                },
                size=settings.amap_mcp_pool_size,
            )
    return _amap_mcp_client


def close_amap_mcp_client() -> None:
    """Close the application-scoped stdio process during FastAPI shutdown."""
    global _amap_mcp_client
    with _amap_mcp_lock:
        if _amap_mcp_client is not None:
            _amap_mcp_client.close()
            _amap_mcp_client = None
