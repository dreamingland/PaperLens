from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from openai import AsyncOpenAI, OpenAI

from app.config import load_model_config

TEXT_PROVIDER = "deepseek"
VISION_PROVIDER = "qwen"


class LLMError(RuntimeError):
    pass


@dataclass
class LLMResponse:
    content: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: int


def _provider_config(provider: str) -> dict[str, Any]:
    config = load_model_config(redact=False)
    models = config.get("models", {})
    if provider not in models:
        raise LLMError(f"模型 provider 未配置：{provider}")
    item = models[provider]
    if not item.get("api_key"):
        raise LLMError(f"模型 provider 缺少 API key：{provider}")
    return item


def _extra_body(provider: str, cfg: dict[str, Any], thinking: bool) -> dict[str, Any]:
    extra: dict[str, Any] = dict(cfg.get("extra_params") or {})
    if provider == "deepseek":
        extra["thinking"] = {"type": "enabled" if thinking else "disabled"}
    return extra


def sync_chat(
    messages: list[dict[str, Any]],
    *,
    provider: str = TEXT_PROVIDER,
    max_tokens: int | None = None,
    temperature: float = 0.3,
    thinking: bool = False,
) -> LLMResponse:
    cfg = _provider_config(provider)
    client = OpenAI(api_key=cfg["api_key"], base_url=cfg["api_base"], timeout=600)
    started = time.time()
    try:
        response = client.chat.completions.create(
            model=cfg["model"],
            messages=messages,
            max_tokens=max_tokens or cfg.get("max_tokens", 4096),
            temperature=temperature,
            extra_body=_extra_body(provider, cfg, thinking),
        )
    except Exception as exc:
        raise LLMError(f"{cfg.get('display_name', provider)} 调用失败：{type(exc).__name__}") from exc
    latency = int((time.time() - started) * 1000)
    message = response.choices[0].message
    content = message.content or ""
    usage = response.usage
    return LLMResponse(
        content=content.strip(),
        provider=provider,
        model=cfg["model"],
        prompt_tokens=getattr(usage, "prompt_tokens", 0) or 0,
        completion_tokens=getattr(usage, "completion_tokens", 0) or 0,
        latency_ms=latency,
    )


async def stream_chat(
    messages: list[dict[str, Any]],
    *,
    provider: str = TEXT_PROVIDER,
    max_tokens: int | None = None,
    temperature: float = 0.3,
) -> AsyncIterator[dict[str, Any]]:
    cfg = _provider_config(provider)
    client = AsyncOpenAI(api_key=cfg["api_key"], base_url=cfg["api_base"], timeout=600)
    started = time.time()
    try:
        stream = await client.chat.completions.create(
            model=cfg["model"],
            messages=messages,
            max_tokens=max_tokens or cfg.get("max_tokens", 2048),
            temperature=temperature,
            stream=True,
            stream_options={"include_usage": True},
            extra_body=_extra_body(provider, cfg, False),
        )
        usage = None
        async for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            text = getattr(delta, "content", None)
            if text:
                yield {"type": "delta", "text": text}
        yield {
            "type": "usage",
            "provider": provider,
            "model": cfg["model"],
            "prompt_tokens": getattr(usage, "prompt_tokens", 0) if usage else 0,
            "completion_tokens": getattr(usage, "completion_tokens", 0) if usage else 0,
            "latency_ms": int((time.time() - started) * 1000),
        }
    except Exception as exc:
        raise LLMError(f"流式调用失败：{type(exc).__name__}") from exc


def parse_json_loose(text: str) -> dict[str, Any]:
    cleaned = re.sub(
        r"<think>.*?</think>", "", text.strip(), flags=re.DOTALL | re.IGNORECASE
    )
    # An unclosed <think> (truncated reasoning) means the rest is prose.
    cleaned = re.sub(r"<think>.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned.strip(), flags=re.IGNORECASE)
    cleaned = re.sub(r"\s*```$", "", cleaned.strip())
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start < 0 or end <= start:
        return {}
    try:
        value = json.loads(cleaned[start : end + 1])
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def _image_data_url(path: Path) -> str:
    mime = "image/jpeg" if path.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
    data = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{data}"


def vision_json(
    image_path: Path,
    *,
    caption: str,
    page: int,
    provider: str = VISION_PROVIDER,
) -> tuple[dict[str, Any], LLMResponse]:
    prompt = f"""你是论文图表分析助手。输入是一张从论文第 {page} 页裁剪出的图表，以及原图注。

原图注：{caption}

请只输出一个 JSON 对象，不要输出其他文字。字段：
{{
  "is_figure": true/false（是否确为图表而非误裁的正文）,
  "kind": "architecture|result_plot|table|example|other",
  "title": "不超过 30 字的图表标题",
  "description": "3-5 句中文：这张图展示什么、应该怎么读、能得出什么结论。只描述图中可见内容，不要编造数据。",
  "importance": 1-5 的整数（对理解论文核心方法/结果的重要程度）,
  "caption_match": 0-1 的小数（裁剪图与图注的匹配程度）
}}"""
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": _image_data_url(image_path)},
                },
            ],
        }
    ]
    response = sync_chat(
        messages,
        provider=provider,
        max_tokens=700,
        temperature=0.1,
    )
    return parse_json_loose(response.content), response
