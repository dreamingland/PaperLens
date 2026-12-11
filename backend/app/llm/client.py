from __future__ import annotations

import base64
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from openai import AsyncOpenAI, OpenAI

from app import config
from app.config import load_model_config

# Task keys in api_models.json (roles, not model/vendor names).
TEXT_PROVIDER = "main"
VISION_PROVIDER = "vision"

# 任务 → 槽位路由，仅供 /api/health 的 models.tasks 只读展示（§模型设置弹窗）。
# slot 取值：None = sync_chat/stream_chat 的默认 provider（TEXT_PROVIDER）；
# "config:NAME" = 取 app.config 里同名常量（BUCKET_PROVIDER 默认空串，即预分桶
# 关闭）；其它字符串 = api_models.json 的任务键（如 "vision"）。
# 改任何 provider 路由时同步此表，展示才不会说谎。
LLM_TASK_ROUTES: list[tuple[str, str, str | None]] = [
    ("检索规划", "discovery_plan", None),
    ("智能排序 Selector", "discovery_rerank", None),
    ("会话内追问分析", "discovery_analysis", None),
    ("阅读台对话", "chat", None),
    ("参考文献解析", "discovery_reference_parse", None),
    ("导读撰写 · 章节摘要", "guide_compose / section_digest", None),
    ("爬虫子查询 · 追问补漏", "discovery_crawler / discovery_followup", "config:CRAWLER_PROVIDER"),
    ("图表识别", "figure_vision", "vision"),
    ("预分桶", "discovery_bucket", "config:BUCKET_PROVIDER"),
]


def resolve_task_models(models: dict[str, Any]) -> list[dict[str, Any]]:
    """把 LLM_TASK_ROUTES 解析成展示行；模型名来自活配置，绝不包含 api_key。"""
    rows: list[dict[str, Any]] = []
    for task, purpose, slot_spec in LLM_TASK_ROUTES:
        if slot_spec is None:
            slot: str | None = TEXT_PROVIDER
        elif slot_spec.startswith("config:"):
            slot = str(getattr(config, slot_spec.split(":", 1)[1], "") or "") or None
        else:
            slot = slot_spec
        if not slot:
            rows.append(
                {"task": task, "purpose": purpose, "slot": None,
                 "model": None, "enabled": False}
            )
            continue
        cfg = models.get(slot) or {}
        rows.append(
            {"task": task, "purpose": purpose, "slot": slot,
             "model": cfg.get("model"), "enabled": bool(cfg.get("configured"))}
        )
    return rows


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
    # DeepSeek 上下文缓存的命中/未命中输入 token 数；其它 provider 缺省为 0。
    prompt_cache_hit_tokens: int = 0
    prompt_cache_miss_tokens: int = 0


def _usage_int(usage: Any, key: str) -> int:
    """取 usage 上的数值字段。DeepSeek 的缓存字段不在 OpenAI SDK 的 typed 模型
    上，通常落在 ``model_extra`` 里，两种取法都试；缺失/异常一律按 0。"""
    value = getattr(usage, key, None)
    if value is None:
        extra = getattr(usage, "model_extra", None) or {}
        value = extra.get(key) if isinstance(extra, dict) else None
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _provider_config(provider: str) -> dict[str, Any]:
    config = load_model_config(redact=False)
    models = config.get("models", {})
    if provider not in models:
        raise LLMError(f"模型 provider 未配置：{provider}")
    item = models[provider]
    if not item.get("api_key"):
        raise LLMError(f"模型 provider 缺少 API key：{provider}")
    return item


# How each vendor's chat API toggles chain-of-thought reasoning. Structured
# JSON tasks run with reasoning OFF by default; a caller opts back in via
# sync_chat(..., thinking=True). Keyed on the *underlying vendor* (the
# ``provider`` field in api_models.json), not the task key name.
_REASONING_TOGGLE: dict[str, dict[str, dict[str, Any]]] = {
    "deepseek": {
        "on": {"thinking": {"type": "enabled"}},
        "off": {"thinking": {"type": "disabled"}},
    },
    "alibaba": {"off": {"enable_thinking": False}},
}


def _extra_body(cfg: dict[str, Any], thinking: bool) -> dict[str, Any]:
    extra: dict[str, Any] = dict(cfg.get("extra_params") or {})
    toggle = _REASONING_TOGGLE.get(cfg.get("provider"))
    if not toggle:
        return extra
    if thinking and "on" in toggle:
        extra.update(toggle["on"])
    else:
        extra.update(toggle.get("off", {}))
    return extra


def sync_chat(
    messages: list[dict[str, Any]],
    *,
    provider: str = TEXT_PROVIDER,
    max_tokens: int | None = None,
    temperature: float = 0.3,
    thinking: bool = False,
    json_mode: bool = False,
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
            extra_body=_extra_body(cfg, thinking),
            **({"response_format": {"type": "json_object"}} if json_mode else {}),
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
        prompt_cache_hit_tokens=_usage_int(usage, "prompt_cache_hit_tokens"),
        prompt_cache_miss_tokens=_usage_int(usage, "prompt_cache_miss_tokens"),
    )


async def stream_chat(
    messages: list[dict[str, Any]],
    *,
    provider: str = TEXT_PROVIDER,
    max_tokens: int | None = None,
    temperature: float = 0.3,
    tools: list[dict[str, Any]] | None = None,
    tool_choice: str = "auto",
) -> AsyncIterator[dict[str, Any]]:
    """流式对话。``tools`` 非空时开启 function calling：除 delta/usage 外还会
    产出 tool_delta（按 index 分片的调用片段，由调用方累积）与 finish 事件；
    不传 tools 时事件序列与旧版完全一致。"""
    cfg = _provider_config(provider)
    client = AsyncOpenAI(api_key=cfg["api_key"], base_url=cfg["api_base"], timeout=600)
    started = time.time()
    try:
        kwargs: dict[str, Any] = {}
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = tool_choice
        stream = await client.chat.completions.create(
            model=cfg["model"],
            messages=messages,
            max_tokens=max_tokens or cfg.get("max_tokens", 2048),
            temperature=temperature,
            stream=True,
            stream_options={"include_usage": True},
            extra_body=_extra_body(cfg, False),
            **kwargs,
        )
        usage = None
        async for chunk in stream:
            if getattr(chunk, "usage", None):
                usage = chunk.usage
            if not chunk.choices:
                continue
            choice = chunk.choices[0]
            delta = choice.delta
            text = getattr(delta, "content", None) if delta else None
            if text:
                yield {"type": "delta", "text": text}
            if tools and delta is not None:
                for tc in delta.tool_calls or []:
                    function = getattr(tc, "function", None)
                    yield {
                        "type": "tool_delta",
                        "index": tc.index if tc.index is not None else 0,
                        "id": getattr(tc, "id", None),
                        "name": getattr(function, "name", None),
                        "arguments": getattr(function, "arguments", None) or "",
                    }
            if tools and choice.finish_reason:
                yield {"type": "finish", "reason": choice.finish_reason}
        yield {
            "type": "usage",
            "provider": provider,
            "model": cfg["model"],
            "prompt_tokens": getattr(usage, "prompt_tokens", 0) if usage else 0,
            "completion_tokens": getattr(usage, "completion_tokens", 0) if usage else 0,
            "prompt_cache_hit_tokens": _usage_int(usage, "prompt_cache_hit_tokens"),
            "prompt_cache_miss_tokens": _usage_int(usage, "prompt_cache_miss_tokens"),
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
