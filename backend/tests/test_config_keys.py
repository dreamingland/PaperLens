"""Unit tests for the config/api_keys.json loader (§12).

Key values come ONLY from the JSON file: a missing file, malformed JSON,
a non-dict document, or an empty/whitespace entry must all degrade to
anonymous access instead of raising or reading the environment.
"""

from __future__ import annotations

from app.config import _load_search_api_keys


def _write_keys(tmp_path, text: str):
    path = tmp_path / "api_keys.json"
    path.write_text(text, encoding="utf-8")
    return path


def test_missing_file_degrades_to_empty(tmp_path):
    assert _load_search_api_keys(tmp_path / "absent.json") == {}


def test_malformed_json_degrades_to_empty(tmp_path):
    assert _load_search_api_keys(_write_keys(tmp_path, "{not json")) == {}


def test_non_dict_document_degrades_to_empty(tmp_path):
    assert _load_search_api_keys(_write_keys(tmp_path, '["openalex"]')) == {}


def test_empty_and_whitespace_entries_dropped(tmp_path):
    keys = _load_search_api_keys(
        _write_keys(tmp_path, '{"openalex": "  ", "semantic_scholar": "k2"}')
    )
    assert keys == {"semantic_scholar": "k2"}


def test_values_are_stripped(tmp_path):
    keys = _load_search_api_keys(_write_keys(tmp_path, '{"openalex": "  abc  "}'))
    assert keys == {"openalex": "abc"}


def test_non_string_values_ignored(tmp_path):
    keys = _load_search_api_keys(
        _write_keys(tmp_path, '{"openalex": 123, "semantic_scholar": "k"}')
    )
    assert keys == {"semantic_scholar": "k"}


def test_contact_email_passes_through(tmp_path):
    keys = _load_search_api_keys(
        _write_keys(tmp_path, '{"openalex": "k", "contact_email": " me@example.com "}'),
    )
    assert keys["contact_email"] == "me@example.com"
