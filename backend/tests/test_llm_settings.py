"""LLM 任务路由表 → /api/health models.tasks 展示行的解析测试。

只验证路由解析与脱敏，不打真实 LLM。
"""

from app import config
from app.llm.client import LLM_TASK_ROUTES, resolve_task_models

MODEL_CFG = {
    "main": {"display_name": "DeepSeek", "model": "deepseek-v4-pro", "configured": True},
    "subquery": {"display_name": "DeepSeek", "model": "deepseek-flash", "configured": True},
    "vision": {"display_name": "DeepSeek", "model": "deepseek-flash", "configured": True},
}

DEFAULT_MAIN_TASKS = (
    "检索规划",
    "智能排序 Selector",
    "会话内追问分析",
    "阅读台对话",
    "参考文献解析",
    "导读撰写 · 章节摘要",
)


def rows_by_task(**overrides: str) -> dict[str, dict]:
    """resolve_task_models 的便捷包装；overrides 用于 monkeypatch config 常量。"""
    return {row["task"]: row for row in resolve_task_models(MODEL_CFG)}


def test_route_count_and_keys():
    rows = resolve_task_models(MODEL_CFG)
    assert len(rows) == len(LLM_TASK_ROUTES) == 9
    for row in rows:
        assert set(row) == {"task", "purpose", "slot", "model", "enabled"}


def test_default_tasks_use_main_slot():
    rows = rows_by_task()
    for task in DEFAULT_MAIN_TASKS:
        assert rows[task]["slot"] == "main"
        assert rows[task]["model"] == "deepseek-v4-pro"
        assert rows[task]["enabled"] is True


def test_vision_and_crawler_routing():
    rows = rows_by_task()
    assert rows["图表识别"]["slot"] == "vision"
    assert rows["爬虫子查询 · 追问补漏"]["slot"] == "subquery"


def test_bucket_disabled_when_provider_empty(monkeypatch):
    monkeypatch.setattr(config, "BUCKET_PROVIDER", "")
    bucket = rows_by_task()["预分桶"]
    assert bucket == {
        "task": "预分桶",
        "purpose": "discovery_bucket",
        "slot": None,
        "model": None,
        "enabled": False,
    }


def test_bucket_enabled_when_provider_set(monkeypatch):
    monkeypatch.setattr(config, "BUCKET_PROVIDER", "subquery")
    bucket = rows_by_task()["预分桶"]
    assert bucket["slot"] == "subquery"
    assert bucket["model"] == "deepseek-flash"
    assert bucket["enabled"] is True


def test_crawler_falls_back_to_default_when_unset(monkeypatch):
    """CRAWLER_PROVIDER 没配成合法槽位时按空处理，行如实显示未启用。"""
    monkeypatch.setattr(config, "CRAWLER_PROVIDER", "")
    crawler = rows_by_task()["爬虫子查询 · 追问补漏"]
    assert crawler["slot"] is None
    assert crawler["enabled"] is False


def test_unconfigured_slot_reports_disabled():
    rows = resolve_task_models({"main": {"model": "deepseek-v4-pro", "configured": False}})
    assert rows[0]["enabled"] is False


def test_rows_never_carry_api_key():
    leaked = {"main": {"model": "m", "configured": True, "api_key": "sk-secret"}}
    rows = resolve_task_models(leaked)
    assert all("api_key" not in row and "sk-secret" not in str(row) for row in rows)
