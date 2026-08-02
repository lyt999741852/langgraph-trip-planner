"""LLM JSON 响应解析。"""

import json
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)


class StructuredOutputError(ValueError):
    pass


def extract_json(response: str) -> Any:
    decoder = json.JSONDecoder()
    text = response.strip()
    for index, char in enumerate(text):
        if char not in "[{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
            return value
        except json.JSONDecodeError:
            continue
    raise StructuredOutputError("模型响应中没有完整 JSON")


def parse_model(response: str, model_type: type[T]) -> T:
    try:
        return model_type.model_validate(extract_json(response))
    except (ValidationError, TypeError, ValueError) as exc:
        raise StructuredOutputError(str(exc)) from exc
