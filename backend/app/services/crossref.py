"""Crossref REST helpers (docs/DESIGN_DISCOVERY.md §8.5).

Two roles only:
  * ``container_title_enum`` — degenerate venue enumeration when neither the
    DBLP index nor OpenAlex can list a venue's papers (exact container-title
    filter + publication-date window, cursor pagination);
  * ``works_by_dois`` — batched DOI lookups that backfill abstracts / authors
    / citation counts at the tail of the enrichment cascade (§7.3).

Crossref name *search* was measured unreliable for venue resolution
(``query.container-title`` returns adjacent-name junk), so only the exact
``container-title`` filter is used here. Metadata is open; requests carry the
polite-pool ``mailto`` when configured.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.config import CONTACT_EMAIL
from app.services.openalex import clean_title, normalize_doi, to_int

CROSSREF_API = "https://api.crossref.org"
_HTTP_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")

# /works ``select`` limits payload size; these cover every field we read.
_WORKS_SELECT = (
    "DOI,title,author,issued,container-title,abstract,URL,resource,"
    "is-referenced-by-count"
)


def _mailto_params(params: dict[str, Any]) -> dict[str, Any]:
    if CONTACT_EMAIL:
        params = {**params, "mailto": CONTACT_EMAIL}
    return params


def _year_from_issued(item: dict[str, Any]) -> int | None:
    issued = item.get("issued") or {}
    parts = issued.get("date-parts") or []
    if parts and parts[0]:
        return to_int(parts[0][0])
    return None


def _authors(item: dict[str, Any]) -> list[str]:
    names: list[str] = []
    for author in item.get("author") or []:
        given = str(author.get("given") or "").strip()
        family = str(author.get("family") or "").strip()
        name = f"{given} {family}".strip()
        if name:
            names.append(name)
    return names[:50]


def _abstract(item: dict[str, Any]) -> str | None:
    """JATS-tagged Crossref abstracts become plain text."""
    raw = str(item.get("abstract") or "")
    if not raw:
        return None
    text = _WHITESPACE_RE.sub(" ", _HTTP_RE.sub(" ", raw)).strip()
    return text[:4000] or None


def _landing_url(item: dict[str, Any]) -> str | None:
    resource = item.get("resource") or {}
    url = str((resource.get("primary") or {}).get("URL") or "").strip()
    return url or (str(item.get("URL") or "").strip() or None)


def _work_basics(item: dict[str, Any]) -> dict[str, Any]:
    doi = normalize_doi(str(item.get("DOI") or ""))
    titles = item.get("title") or []
    return {
        "doi": doi,
        "title": clean_title(titles[0] if titles else None),
        "authors": _authors(item),
        "abstract": _abstract(item),
        "year": _year_from_issued(item),
        "container_title": (
            str((item.get("container-title") or [""])[0]).strip() or None
        ),
        "citation_count": to_int(item.get("is-referenced-by-count")),
        "url": _landing_url(item),
    }


def crossref_request(client: httpx.Client, path: str, params: dict[str, Any]) -> Any:
    response = client.get(CROSSREF_API + path, params=_mailto_params(params))
    response.raise_for_status()
    return response.json()


def container_title_enum(
    client: httpx.Client,
    container_title: str,
    *,
    year_from: int | None = None,
    year_to: int | None = None,
    max_records: int = 100,
) -> list[dict[str, Any]]:
    """Papers whose container title matches exactly (Crossref's filter is
    case-insensitive exact-ish), newest window first, cursor paginated.

    Returns the ``_work_basics`` shape; empty when the title matches nothing.
    """
    query = _WHITESPACE_RE.sub(" ", str(container_title or "")).strip()
    if not query:
        return []
    filters = [f"container-title:{query}"]
    if year_from is not None:
        filters.append(f"from-pub-date:{year_from}-01-01")
    if year_to is not None:
        filters.append(f"until-pub-date:{year_to}-12-31")
    params: dict[str, Any] = {
        "filter": ",".join(filters),
        "rows": 50,
        "cursor": "*",
        "select": _WORKS_SELECT,
    }
    results: list[dict[str, Any]] = []
    for _page in range(4):  # 4 pages × 50 rows is already generous for a fallback
        payload = crossref_request(client, "/works", params)
        message = payload.get("message") or {}
        items = message.get("items") or []
        results.extend(_work_basics(item) for item in items)
        next_cursor = str(message.get("next-cursor") or "")
        if len(results) >= max_records or not next_cursor or not items:
            break
        params["cursor"] = next_cursor
    return results[:max_records]


def works_by_dois(
    client: httpx.Client, dois: list[str] | tuple[str, ...]
) -> dict[str, dict[str, Any]]:
    """Batched ``/works`` by DOI (50 per call, the filter's hard limit).

    Each filter value needs its own ``doi:`` prefix — ``doi:A,doi:B``; a
    single shared prefix (``doi:A,B``) is rejected by Crossref with HTTP 400.

    Returns normalized-DOI → enriched fields; missing DOIs are simply absent.
    """
    wanted: list[str] = []
    seen: set[str] = set()
    for doi in dois:
        normalized = normalize_doi(str(doi or ""))
        if normalized and normalized not in seen:
            seen.add(normalized)
            wanted.append(normalized)
    found: dict[str, dict[str, Any]] = {}
    for start in range(0, len(wanted), 50):
        chunk = wanted[start : start + 50]
        payload = crossref_request(
            client,
            "/works",
            {
                "filter": ",".join(f"doi:{doi}" for doi in chunk),
                "rows": len(chunk),
                "select": _WORKS_SELECT,
            },
        )
        for item in (payload.get("message") or {}).get("items") or []:
            basics = _work_basics(item)
            if basics["doi"]:
                found[basics["doi"]] = basics
    return found
