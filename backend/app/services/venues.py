"""Venue registry: resolve venue names to catalog entries.

Design: docs/DESIGN_DISCOVERY.md §6.1 / §6.6 / §8.2 / §17.1.

Resolution has two levels:
  1. alias match against ``seed/venues.json`` (+ ``config/venues.local.json``),
     case-insensitive, with sibling-volume guards (``SIGMOD Record`` must not
     resolve to SIGMOD, ``ICSE Companion`` must not resolve to ICSE);
  2. OpenAlex ``/sources`` name match that must hit: a result counts only when
     its parenthetical acronym or full name equals the query. No fuzzy scoring.
     (Crossref was measured unreliable here: ``query.container-title`` returns
     adjacent-name junk, so the DOI-majority vote lives only in the registry
     *generation* script, which anchors on DBLP booktitles first.)

Level-2 hits are cached in-process and persisted in ``venue_resolve_cache``
(TTL 90 days). A miss returns ``None`` so the caller downgrades to topic
search instead of guessing — the old ``_resolve_openalex_source`` scored
candidates and resolved ICSE to SNPD that way.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from app.config import VENUE_LOCAL_PATH, VENUE_REGISTRY_PATH
from app.db import db_session
from app.services.openalex import openalex_request

VENUE_RESOLVE_TTL_DAYS = 90

_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_PAREN_RE = re.compile(r"\(([^()]{1,40})\)")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_ORDINAL_RE = re.compile(r"\b\d{1,2}(?:st|nd|rd|th)\b", re.IGNORECASE)
_COMPANION_RE = re.compile(
    r"companion|workshop|poster|demo|tutorial|doctoral|findings|abstract|junior",
    re.IGNORECASE,
)
_JOURNAL_RE = re.compile(r"journal|transactions|letters|review|magazine", re.IGNORECASE)
# Words that follow an alias inside a *different* venue's name, e.g. ICSE's full
# name inside SEKE's "... Software Engineering and Knowledge Engineering".
_AND_TAIL_RE = re.compile(r"^\s*(?:and\b|&)")
_UPPER_SHORT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]{1,11}$")


def norm(text: str | None) -> str:
    """Lowercase, punctuation → single spaces (``&`` → ``and``)."""
    raw = unicodedata.normalize("NFKC", str(text or "")).casefold()
    raw = raw.replace("&", " and ")
    return re.sub(r"\s+", " ", _NON_ALNUM_RE.sub(" ", raw)).strip()


def compact(text: str | None) -> str:
    return _NON_ALNUM_RE.sub("", str(text or "").casefold())


def _strip_noise(text: str) -> str:
    """Drop years/ordinals so "46th ICSE 2024" still resolves."""
    cleaned = _YEAR_RE.sub(" ", text)
    cleaned = _ORDINAL_RE.sub(" ", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


@dataclass(frozen=True)
class RegistryVenue:
    key: str
    abbr: str
    full: str
    kind: str = "conference"
    ccf_rank: str | None = None
    ccf_field: str | None = None
    aliases: tuple[str, ...] = ()
    dblp_venue_keys: tuple[str, ...] = ()
    dblp_volumes: tuple[str, ...] = ()
    dblp_year_offset: int = 0
    openalex_source_id: str | None = None
    openalex_confidence: float | None = None
    crossref_container_title_prefix: str | None = None
    excludes: tuple[str, ...] = ()
    in_registry: bool = True

    def as_plan_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "abbr": self.abbr,
            "full": self.full,
            "kind": self.kind,
            "ccf_rank": self.ccf_rank,
            "ccf_field": self.ccf_field,
            "dblp_venue_keys": list(self.dblp_venue_keys),
            "openalex_source_id": self.openalex_source_id,
            "in_registry": self.in_registry,
        }


@dataclass(frozen=True)
class Registry:
    version: int = 0
    generated_at: str | None = None
    venues: tuple[RegistryVenue, ...] = ()
    by_alias: dict[str, RegistryVenue] | None = None

    def lookup(self, name: str | None) -> RegistryVenue | None:
        """Level 1 only (no network): exact alias, parenthetical acronym, or a
        bounded alias inside a longer name with sibling-volume guards."""
        if self.by_alias is None:
            return None
        text = _strip_noise(str(name or "").strip())
        if not text:
            return None
        name_norm, name_compact = norm(text), compact(text)
        for candidate in (name_norm, name_compact):
            hit = self.by_alias.get(candidate)
            if hit:
                return hit
        for inner in _PAREN_RE.findall(text):
            hit = self.by_alias.get(norm(inner)) or self.by_alias.get(compact(inner))
            if hit:
                return hit
        if len(name_norm) < 6:
            return None
        best: tuple[int, RegistryVenue] | None = None
        for hit in self.venues:
            if any(phrase in name_norm for phrase in hit.excludes):
                continue
            if is_sibling_volume(hit, name_norm):
                continue
            for alias in hit.aliases:
                token = norm(alias)
                if len(token) < 4:
                    continue
                match = re.search(
                    rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", name_norm
                )
                if not match or _AND_TAIL_RE.match(name_norm[match.end():]):
                    continue
                if best is None or len(token) > best[0]:
                    best = (len(token), hit)
        return best[1] if best else None


def is_sibling_volume(venue: RegistryVenue, text: str) -> bool:
    """``ICSE poster`` / ``SIGMOD workshops`` name a volume next to ``venue``,
    not ``venue`` itself (main conference only unless asked for explicitly)."""
    if venue.kind in {"companion", "workshop"}:
        return False
    match = _COMPANION_RE.search(text)
    if not match:
        return False
    return not any(_COMPANION_RE.search(alias) for alias in venue.aliases)


_REGISTRY: Registry | None = None
_RESOLVE_CACHE: dict[str, RegistryVenue | None] = {}


def _entry_from_dict(item: dict[str, Any], *, in_registry: bool = True) -> RegistryVenue | None:
    key = str(item.get("key") or "").strip().casefold()
    abbr = str(item.get("abbr") or "").strip()
    full = str(item.get("full") or "").strip()
    if not key or not abbr:
        return None
    aliases = [abbr, full] if full else [abbr]
    for alias in item.get("aliases") or []:
        text = str(alias).strip()
        if text and text not in aliases:
            aliases.append(text)
    ccf = item.get("ccf") or {}
    dblp = item.get("dblp") or {}
    openalex = item.get("openalex") or {}
    crossref = item.get("crossref") or {}
    kind = str(item.get("kind") or "conference").strip() or "conference"
    return RegistryVenue(
        key=key,
        abbr=abbr,
        full=full or abbr,
        kind=kind,
        ccf_rank=(str(ccf.get("rank") or "").upper() or None) if isinstance(ccf, dict) else None,
        ccf_field=(str(ccf.get("field") or "").strip() or None) if isinstance(ccf, dict) else None,
        aliases=tuple(aliases),
        dblp_venue_keys=tuple(str(v) for v in dblp.get("venue_keys") or [] if v),
        dblp_volumes=tuple(str(v) for v in dblp.get("volumes") or [] if v),
        dblp_year_offset=int(dblp.get("year_offset") or 0) if isinstance(dblp, dict) else 0,
        openalex_source_id=(str(openalex.get("source_id") or "").strip() or None) if isinstance(openalex, dict) else None,
        openalex_confidence=(
            float(openalex.get("confidence")) if isinstance(openalex, dict) and openalex.get("confidence") is not None else None
        ),
        crossref_container_title_prefix=(
            str(crossref.get("container_title_prefix") or "").strip() or None
        ) if isinstance(crossref, dict) else None,
        excludes=tuple(norm(p) for p in item.get("excludes") or [] if p),
        in_registry=in_registry,
    )


def _read_payload(path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def load_registry(*, force: bool = False) -> Registry:
    """Committed registry overlaid by the user's ``venues.local.json``."""
    global _REGISTRY
    if _REGISTRY is not None and not force:
        return _REGISTRY
    merged: dict[str, RegistryVenue] = {}
    version, generated_at = 0, None
    for path in (VENUE_REGISTRY_PATH, VENUE_LOCAL_PATH):
        payload = _read_payload(path)
        if payload is None:
            continue
        try:
            version = max(version, int(payload.get("version") or 0))
        except (TypeError, ValueError):
            pass
        generated_at = payload.get("generated_at") or generated_at
        for item in payload.get("venues") or []:
            entry = _entry_from_dict(item) if isinstance(item, dict) else None
            if entry:
                merged[entry.key] = entry  # local entries override by key
    venues = tuple(merged.values())
    by_alias: dict[str, RegistryVenue] = {}
    for entry in venues:
        for alias in entry.aliases:
            for form in (norm(alias), compact(alias)):
                if form and form not in by_alias:
                    by_alias[form] = entry
    _REGISTRY = Registry(version, generated_at, venues, by_alias)
    return _REGISTRY


def clear_caches() -> None:
    global _REGISTRY
    _REGISTRY = None
    _RESOLVE_CACHE.clear()


def lookup_alias(name: str | None) -> RegistryVenue | None:
    return load_registry().lookup(name)


def _openalex_name_match(name: str, client: httpx.Client) -> RegistryVenue | None:
    wanted = {norm(name), compact(name)} - {""}
    if not wanted:
        return None
    payload = openalex_request(
        client,
        "/sources",
        {
            "search": name[:120],
            "per-page": 10,
            "select": "id,display_name,type,works_count",
        },
    )
    wants_journal = bool(_JOURNAL_RE.search(name))
    hits: list[tuple[int, int, str, str, str]] = []
    for item in payload.get("results") or []:
        display = str(item.get("display_name") or "").strip()
        source_id = str(item.get("id") or "").rsplit("/", 1)[-1]
        if not display or not source_id:
            continue
        forms = {norm(display), compact(display)}
        for inner in _PAREN_RE.findall(display):
            forms.update((norm(inner), compact(inner)))
        if not (wanted & forms):
            continue
        if not _COMPANION_RE.search(name) and _COMPANION_RE.search(display):
            continue
        source_type = str(item.get("type") or "")
        kind_ok = 0
        if wants_journal:
            kind_ok = int(source_type in {"journal", "book series"})
        else:
            kind_ok = int(source_type == "conference")
        try:
            works = int(item.get("works_count") or 0)
        except (TypeError, ValueError):
            works = 0
        hits.append((kind_ok, works, display, source_id, source_type))
    if not hits:
        return None
    hits.sort(key=lambda hit: (hit[0], hit[1]), reverse=True)
    _kind_ok, _works, display, source_id, source_type = hits[0]
    kind = "companion" if _COMPANION_RE.search(name) else (
        "journal" if source_type in {"journal", "book series"} else "conference"
    )
    return RegistryVenue(
        key=compact(name),
        abbr=_strip_noise(name).strip(),
        full=display,
        kind=kind,
        openalex_source_id=source_id,
        openalex_confidence=0.6,
        in_registry=False,
    )


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _load_cached_resolve(name_norm: str, raw_name: str) -> RegistryVenue | None:
    """Persisted level-2 hit (§6.6); ``None`` on miss, TTL expiry, or any
    database problem — the cache is best-effort."""
    try:
        with db_session() as db:
            row = db.execute(
                "SELECT venue_key, source_id, confidence, resolved_at"
                " FROM venue_resolve_cache WHERE name_norm = ?",
                (name_norm,),
            ).fetchone()
    except sqlite3.Error:
        return None
    if row is None or not row["source_id"]:
        return None
    try:
        resolved_at = datetime.fromisoformat(str(row["resolved_at"]))
    except ValueError:
        return None
    if resolved_at.tzinfo is None:
        resolved_at = resolved_at.replace(tzinfo=timezone.utc)
    if datetime.now(timezone.utc) - resolved_at > timedelta(days=VENUE_RESOLVE_TTL_DAYS):
        return None
    abbr = _strip_noise(raw_name).strip() or raw_name.strip()
    return RegistryVenue(
        key=str(row["venue_key"] or "") or compact(raw_name),
        abbr=abbr[:60],
        full=raw_name.strip() or abbr,
        openalex_source_id=str(row["source_id"]),
        openalex_confidence=(
            float(row["confidence"]) if row["confidence"] is not None else 0.6
        ),
        in_registry=False,
    )


def _save_cached_resolve(name_norm: str, venue: RegistryVenue) -> None:
    try:
        with db_session() as db:
            db.execute(
                "INSERT INTO venue_resolve_cache"
                "(name_norm, venue_key, source_id, confidence, resolved_at)"
                " VALUES(?,?,?,?,?)"
                " ON CONFLICT(name_norm) DO UPDATE SET venue_key=excluded.venue_key,"
                " source_id=excluded.source_id, confidence=excluded.confidence,"
                " resolved_at=excluded.resolved_at",
                (
                    name_norm,
                    venue.key,
                    venue.openalex_source_id,
                    venue.openalex_confidence,
                    _now_iso(),
                ),
            )
    except sqlite3.Error:
        pass  # cache is best-effort


def resolve(name: str | None, *, client: httpx.Client | None = None) -> RegistryVenue | None:
    """Resolve a venue name; ``None`` when neither level hits."""
    text = str(name or "").strip()
    cache_key = norm(_strip_noise(text))
    if not cache_key:
        return None
    hit = lookup_alias(text)
    if hit:
        return hit
    if cache_key in _RESOLVE_CACHE:
        return _RESOLVE_CACHE[cache_key]
    cached = _load_cached_resolve(cache_key, text)
    if cached is not None:
        _RESOLVE_CACHE[cache_key] = cached
        return cached
    if client is None:
        return None
    try:
        found = _openalex_name_match(text, client)
    except httpx.HTTPError:
        return None  # transient failure: do not cache
    if found is not None:
        _save_cached_resolve(cache_key, found)
    _RESOLVE_CACHE[cache_key] = found
    return found


def venue_tokens(venue: RegistryVenue) -> list[str]:
    tokens: list[str] = []
    for alias in (venue.abbr, venue.full, *venue.aliases):
        token = norm(alias)
        if len(token) >= 3 and token not in tokens:
            tokens.append(token)
    return tokens


def matches(venue: RegistryVenue, raw_venue: str | None) -> bool:
    """Does a raw venue string (OpenAlex/S2 ``venue``) belong to ``venue``?"""
    raw = norm(raw_venue)
    if not raw:
        return False
    if any(phrase in raw for phrase in venue.excludes):
        return False
    if is_sibling_volume(venue, raw):
        return False
    for token in venue_tokens(venue):
        match = re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", raw)
        if not match:
            continue
        # Alias is only a prefix of a longer, different name (ICSE vs SEKE).
        if _AND_TAIL_RE.match(raw[match.end():]):
            continue
        return True
    return False


def matches_rank_field(
    venue: RegistryVenue, rank: str | None = None, field: str | None = None
) -> bool:
    """B′ (§8.3): does the venue satisfy the requested CCF rank and/or field?

    ``None``/empty means "unconstrained" for that dimension; the catalog's
    unranked entries (``ccf_rank`` null) only pass an unconstrained rank.
    """
    wanted_rank = str(rank or "").strip().upper()
    if wanted_rank and (venue.ccf_rank or "").strip().upper() != wanted_rank:
        return False
    wanted_field = norm(field)
    if wanted_field and norm(venue.ccf_field) != wanted_field:
        return False
    return True


def fast_path_pattern() -> re.Pattern[str] | None:
    """Case-sensitive pattern over short single-token aliases (``ICSE``,
    ``NIPS``, ``NeurIPS``); lowercase words such as ``date`` never match."""
    tokens: list[str] = []
    for venue in load_registry().venues:
        for alias in venue.aliases:
            if _UPPER_SHORT_RE.match(alias) and alias not in tokens:
                tokens.append(alias)
    if not tokens:
        return None
    alternation = "|".join(re.escape(token) for token in sorted(tokens, key=len, reverse=True))
    return re.compile(rf"(?<![A-Za-z0-9])(?:{alternation})(?![A-Za-z0-9])")


def known_abbreviations() -> list[str]:
    return [venue.abbr for venue in load_registry().venues]
