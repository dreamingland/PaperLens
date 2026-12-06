"""Unit tests for the tolerant LLM JSON reader (plan/selector payloads)."""

from app.llm.client import parse_json_loose


def test_think_block_with_braces_is_stripped():
    text = '<think>候选:{"a": 1} 不完整</think>\n{"keywords": ["agent"]}'
    assert parse_json_loose(text) == {"keywords": ["agent"]}


def test_unclosed_think_block_yields_nothing():
    assert parse_json_loose("<think>用户想要 2023 年以来的论文") == {}


def test_plain_json_and_fences_still_work():
    assert parse_json_loose('{"a": 1}') == {"a": 1}
    assert parse_json_loose('```json\n{"a": 1}\n```') == {"a": 1}
