"""Shared OpenAlex helpers used by discovery search and citation lookup.

Kept in a standalone module so discovery_service and citations can both depend
on it without importing each other.
"""

from __future__ import annotations

import re
from html import unescape
from typing import Any

import httpx

from app.config import CONTACT_EMAIL, OPENALEX_API_KEY
from app.seed.common import clean_markdown

OPENALEX_API = "https://api.openalex.org"
OPENALEX_SELECT = (
    "id,doi,title,publication_year,authorships,primary_location,"
    "best_oa_location,cited_by_count,abstract_inverted_index"
)
ABSTRACT_STORE_CHARS = 4000
DOI_PREFIX_RE = re.compile(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)


def openalex_request(
    client: httpx.Client, path: str, params: dict[str, Any]
) -> Any:
    query = dict(params)
    if CONTACT_EMAIL:
        query["mailto"] = CONTACT_EMAIL
    if OPENALEX_API_KEY:
        query["api_key"] = OPENALEX_API_KEY
    response = client.get(OPENALEX_API + path, params=query)
    response.raise_for_status()
    return response.json()


def http_reason(exc: BaseException) -> str:
    """Short reason for degraded-mode warnings: ``HTTP 429: Rate limit
    exceeded`` for HTTP errors (the API's error field preferred over the raw
    body, truncated), the exception class name otherwise."""
    if isinstance(exc, httpx.HTTPStatusError):
        detail = ""
        try:
            payload = exc.response.json()
            detail = str(payload.get("error") or payload.get("message") or "")
        except ValueError:
            detail = ""
        detail = (detail or (exc.response.text or "")).strip()
        if len(detail) > 60:
            detail = detail[:59] + "…"
        suffix = f": {detail}" if detail else ""
        return f"HTTP {exc.response.status_code}{suffix}"
    return type(exc).__name__


def budget_exhausted(exc: BaseException) -> bool:
    """True for OpenAlex 429 "Insufficient budget" replies: the per-UTC-day
    allowance (keyed or anonymous per-IP) is spent, so every further call
    fails the same way until midnight — callers trip a per-job breaker."""
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response.status_code == 429
        and "insufficient budget" in (exc.response.text or "").casefold()
    )


def normalize_doi(value: str | None) -> str | None:
    if not value:
        return None
    text = DOI_PREFIX_RE.sub("", str(value).strip()).strip().lower()
    return text or None


def to_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def clean_title(text: str | None) -> str:
    raw = unescape(clean_markdown(str(text or "")))
    raw = re.sub(r"<[^>]+>", " ", raw)
    raw = re.sub(r"\s+", " ", raw).strip()
    return raw.rstrip(".").strip()


def abstract_from_inverted_index(index: Any) -> str | None:
    if not isinstance(index, dict) or not index:
        return None
    positions: list[tuple[int, str]] = []
    for word, spots in index.items():
        if not isinstance(spots, list):
            continue
        for spot in spots:
            if isinstance(spot, int):
                positions.append((spot, str(word)))
    if not positions:
        return None
    positions.sort()
    return " ".join(word for _, word in positions)[:ABSTRACT_STORE_CHARS]


def filter_safe(text: str) -> str:
    """Strip characters that OpenAlex/S2 use as filter separators."""
    return re.sub(r"[|,&:\n\r\t]+", " ", text).strip()


def candidate_from_openalex_work(work: dict[str, Any]) -> dict[str, Any] | None:
    title = clean_title(work.get("title") or work.get("display_name"))
    if not title:
        return None
    authors = [
        str((item.get("author") or {}).get("display_name") or "").strip()
        for item in work.get("authorships") or []
    ]
    authors = [name for name in authors if name][:50]
    abstract = abstract_from_inverted_index(work.get("abstract_inverted_index"))
    primary = work.get("primary_location") or {}
    source = primary.get("source") or {}
    raw_venue = primary.get("raw_source_name") or source.get("display_name")
    doi = normalize_doi(work.get("doi"))
    landing = primary.get("landing_page_url")
    if not landing:
        landing = f"https://doi.org/{doi}" if doi else str(work.get("id") or "")
    pdf_url = (work.get("best_oa_location") or {}).get("pdf_url")
    return {
        "title": title,
        "authors": authors,
        "abstract": abstract,
        "venue": str(raw_venue).strip() if raw_venue else None,
        "venue_name": None,
        "year": to_int(work.get("publication_year")),
        "doi": doi,
        "arxiv_id": None,
        "url": landing,
        "pdf_url": pdf_url,
        "citation_count": to_int(work.get("cited_by_count")),
        "source": "openalex",
    }
