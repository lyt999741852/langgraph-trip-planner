"""Async OpenAI-compatible model client used by LangGraph nodes."""

from __future__ import annotations

import os
from typing import Protocol

from openai import AsyncOpenAI

from ..config import get_settings


class LLMClient(Protocol):
    provider: str
    model: str

    async def complete(
        self, system_prompt: str, user_prompt: str, *, json_mode: bool = False
    ) -> str: ...


class OpenAICompatibleLLM:
    """Small async adapter for OpenAI-compatible chat completion endpoints."""

    def __init__(self) -> None:
        settings = get_settings()
        api_key = settings.llm_api_key or os.getenv("OPENAI_API_KEY", "")
        if not api_key:
            raise ValueError("LLM_API_KEY 未配置")
        self.model = settings.llm_model_id
        self.provider = settings.llm_base_url
        self.temperature = settings.llm_temperature
        self._client = AsyncOpenAI(
            api_key=api_key,
            base_url=settings.llm_base_url,
            timeout=settings.llm_timeout,
        )

    async def complete(
        self, system_prompt: str, user_prompt: str, *, json_mode: bool = False
    ) -> str:
        request: dict[str, object] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self.temperature,
        }
        if json_mode:
            request["response_format"] = {"type": "json_object"}
        response = await self._client.chat.completions.create(**request)  # type: ignore[arg-type]
        content = response.choices[0].message.content
        if not content:
            raise RuntimeError("LLM 返回空内容")
        return content


_llm_instance: LLMClient | None = None


def get_llm() -> LLMClient:
    global _llm_instance
    if _llm_instance is None:
        _llm_instance = OpenAICompatibleLLM()
        print("LLM服务初始化成功")
        print(f"   模型: {_llm_instance.model}")
    return _llm_instance


def reset_llm() -> None:
    global _llm_instance
    _llm_instance = None
