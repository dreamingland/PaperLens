"""CCF venue classification.

Maps venue names to a CCF research field and rank using the bundled 2026
catalog (see scripts/build_ccf_catalog.py). Matching is deliberately
conservative: when a name is ambiguous or unknown, it falls into "other"
instead of guessing.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from app.config import CCF_CATALOG_PATH

OTHER_FIELD = "other"

_PUBLISHER_PREFIX_RE = re.compile(
    r"^(?:proceedings of(?: the)?|the|acm|ieee|ieee/acm|acm/ieee|usenix|"
    r"springer|elsevier|wiley|mit press|cvf|ifip)\s+",
    re.IGNORECASE,
)
_PAREN_RE = re.compile(r"\([^)]*\)?")
_NUMBER_RE = re.compile(r"\b\d+(?:st|nd|rd|th)?\b")
_NON_WORD_RE = re.compile(r"[^a-z0-9]+")

_ALIAS_ACRONYMS = {"nips": "NeurIPS", "pvldb": "VLDB", "kdd": "SIGKDD"}
_FORCE_CONFERENCE = {"www": "WWW"}


@dataclass(frozen=True)
class CatalogEntry:
    abbr: str
    full: str
    rank: str
    field: str
    kind: str
    norm_full: str
    prefixless_full: str
    compact_full: str
    compact_abbr: str


@dataclass(frozen=True)
class FieldMeta:
    slug: str
    label: str
    name: str
    order: int


@dataclass(frozen=True)
class Catalog:
    available: bool
    fields: dict[str, FieldMeta]
    entries: tuple[CatalogEntry, ...]
    by_full: dict[str, tuple[CatalogEntry, ...]]
    by_abbr: dict[str, tuple[CatalogEntry, ...]]


def _normalize(text: str | None) -> str:
    raw = unicodedata.normalize("NFKC", str(text or "")).casefold()
    raw = _PAREN_RE.sub(" ", raw)
    raw = _NUMBER_RE.sub(" ", raw)
    raw = raw.replace("&", " and ")
    raw = _NON_WORD_RE.sub(" ", raw)
    return re.sub(r"\s+", " ", raw).strip()


def _strip_publisher_prefixes(text: str) -> str:
    previous = None
    while text and text != previous:
        previous = text
        text = _PUBLISHER_PREFIX_RE.sub("", text).strip()
    return text


def _compact(text: str) -> str:
    return text.replace(" ", "")


def _entry_from_dict(item: dict[str, Any]) -> CatalogEntry | None:
    full = str(item.get("full") or "").strip()
    rank = str(item.get("rank") or "").strip().upper()
    field = str(item.get("field") or "").strip()
    kind = str(item.get("kind") or "").strip()
    if not full or rank not in {"A", "B", "C"} or not field or kind not in {"journal", "conference"}:
        return None
    norm_full = _normalize(full)
    return CatalogEntry(
        abbr=str(item.get("abbr") or "").strip(),
        full=full,
        rank=rank,
        field=field,
        kind=kind,
        norm_full=norm_full,
        prefixless_full=_strip_publisher_prefixes(norm_full),
        compact_full=_compact(norm_full),
        compact_abbr=_compact(_normalize(item.get("abbr"))),
    )


@lru_cache(maxsize=1)
def load_catalog() -> Catalog:
    path = CCF_CATALOG_PATH
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Catalog(False, {}, (), {}, {})

    fields: dict[str, FieldMeta] = {}
    for item in payload.get("fields") or []:
        slug = str(item.get("slug") or "").strip()
        if not slug:
            continue
        fields[slug] = FieldMeta(
            slug=slug,
            label=str(item.get("label") or slug),
            name=str(item.get("name") or slug),
            order=int(item.get("order") or 999),
        )

    entries = tuple(
        entry
        for entry in (_entry_from_dict(item) for item in payload.get("entries") or [])
        if entry is not None
    )
    by_full: dict[str, list[CatalogEntry]] = {}
    by_abbr: dict[str, list[CatalogEntry]] = {}
    for entry in entries:
        for key in {entry.norm_full, entry.prefixless_full}:
            if key:
                by_full.setdefault(key, []).append(entry)
        if entry.compact_abbr:
            by_abbr.setdefault(entry.compact_abbr, []).append(entry)

    return Catalog(
        True,
        fields,
        entries,
        {key: tuple(value) for key, value in by_full.items()},
        {key: tuple(value) for key, value in by_abbr.items()},
    )


def field_meta(slug: str | None) -> FieldMeta:
    key = slug or OTHER_FIELD
    catalog = load_catalog()
    meta = catalog.fields.get(key)
    if meta:
        return meta
    return FieldMeta(key, key, key, 999)


def _pick(candidates: tuple[CatalogEntry, ...] | list[CatalogEntry]) -> tuple[str, str | None] | None:
    """Use a match only when every candidate agrees on field and rank."""
    pairs = {(entry.field, entry.rank) for entry in candidates}
    if len(pairs) == 1:
        field, rank = next(iter(pairs))
        return field, rank
    return None


def _acronym_candidates(name: str) -> list[str]:
    candidates = [_compact(_normalize(name))]
    candidates.append(_compact(_strip_publisher_prefixes(_normalize(name))))
    for match in re.finditer(r"\(([A-Za-z][A-Za-z0-9 /&.-]{1,20})\)", name or ""):
        candidates.append(_compact(_normalize(match.group(1))))
    return [value for value in dict.fromkeys(candidates) if value]


def classify_venue(name: str | None) -> tuple[str, str | None]:
    catalog = load_catalog()
    if not catalog.available or not name:
        return OTHER_FIELD, None

    normalized = _normalize(name)
    prefixless = _strip_publisher_prefixes(normalized)
    if not normalized:
        return OTHER_FIELD, None

    # Exact full-name matches (with and without publisher prefixes).
    for key in dict.fromkeys([prefixless, normalized]):
        if key and key in catalog.by_full:
            picked = _pick(catalog.by_full[key])
            if picked:
                return picked

    # Known aliases for names that are not the catalog's canonical title.
    lowered = str(name).casefold()
    if "neural information processing systems" in normalized:
        picked = _pick(catalog.by_abbr.get("neurips", ()))
        if picked:
            return picked
    if "proceedings of the vldb endowment" in lowered:
        picked = _pick(catalog.by_abbr.get("vldb", ()))
        if picked:
            return picked

    for candidate in _acronym_candidates(name):
        alias = _ALIAS_ACRONYMS.get(candidate)
        if alias:
            picked = _pick(catalog.by_abbr.get(_compact(_normalize(alias)), ()))
            if picked:
                return picked
        forced = _FORCE_CONFERENCE.get(candidate)
        if forced:
            key = _compact(_normalize(forced))
            conference = [
                entry for entry in catalog.by_abbr.get(key, ()) if entry.kind == "conference"
            ]
            picked = _pick(conference)
            if picked:
                return picked
        if candidate in catalog.by_abbr:
            picked = _pick(catalog.by_abbr[candidate])
            if picked:
                return picked

    # Last resort: strict containment for long names only, unique best.
    if len(_compact(normalized)) >= 30:
        matches: list[tuple[float, CatalogEntry]] = []
        query = _compact(normalized)
        for entry in catalog.entries:
            if len(entry.compact_full) < 30:
                continue
            if entry.compact_full in query:
                ratio = len(entry.compact_full) / len(query)
            elif query in entry.compact_full:
                ratio = len(query) / len(entry.compact_full)
            else:
                continue
            if ratio >= 0.9:
                matches.append((ratio, entry))
        if matches:
            matches.sort(key=lambda item: item[0], reverse=True)
            top = matches[0][0]
            best = [entry for ratio, entry in matches if ratio == top]
            picked = _pick(best)
            if picked:
                return picked

    return OTHER_FIELD, None


def refresh_venue_classification(conn: sqlite3.Connection) -> int:
    """Reclassify all venues; no-op when the catalog is unavailable."""
    catalog = load_catalog()
    if not catalog.available:
        return 0
    rows = conn.execute("SELECT id, name, field, ccf_rank FROM venues").fetchall()
    updates: list[tuple[str, str | None, str]] = []
    for row in rows:
        field, rank = classify_venue(row["name"])
        if row["field"] != field or row["ccf_rank"] != rank:
            updates.append((field, rank, row["id"]))
    if updates:
        conn.executemany(
            "UPDATE venues SET field = ?, ccf_rank = ? WHERE id = ?", updates
        )
    return len(updates)
