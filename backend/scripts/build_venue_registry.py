#!/usr/bin/env python3
"""Expand the venue registry from CCF 2026 + the DBLP index + OpenAlex.

Usage (from ``backend/``):
    .venv/bin/python scripts/build_venue_registry.py [--out seed/venues.json]
        [--limit N] [--refresh]

Pipeline per CCF entry (docs/DESIGN_DISCOVERY.md §6.1):
  1. DBLP venue keys: best-scoring title per venue key over ALL its distinct
     booktitle/journal strings (one string must not decide a venue's fate —
     old MICCAI workshops live under ``conf/miccai``), word-bounded abbr hit,
     full-name token containment, or the venue-key slug equal to the abbr
     (DBLP slugs are abbreviations: ``journals/tits``; journal texts are
     abbreviated so name matching alone fails there). ``-ws``-suffixed keys
     are dropped for non-workshop entries — DBLP workshop booktitles say
     ``BrainLes@MICCAI``, not "workshop", so the marker filter can't see them;
  2. volumes: observed ``volume_key`` shapes. Measured 2026-12-05: the dump's
     keys are flat (``conf/icse``), only 65 of 8.5M records carry a distinct
     volume key — so ``volumes`` is a no-op pin for nearly every venue and
     Companion filtering happens by booktitle markers, not volume keys;
  3. OpenAlex source id: DOI-majority vote over the venue's recent indexed
     papers (one batched /works call per venue, throttled, resumable) —
     majority share < 0.8 goes to the review list instead of the registry,
     and winning sources are validated against their display_name: LNCS venues
     vote unanimously for the LNCS series source (measured: MICCAI/WINE/ICIC
     all → S106296714 at confidence 1.0), which is useless as a filter —
     name-mismatched sources go to review.

The hand-verified bootstrap entries in ``seed/venues.json`` are preserved
verbatim and win key collisions. Nothing is written without ``--out``; the
review list always lands in ``data/cache/dblp/registry_review.json``.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from datetime import date, timezone, datetime
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import CACHE_DIR, CCF_CATALOG_PATH, VENUE_REGISTRY_PATH  # noqa: E402
from app.services import venue_index  # noqa: E402
from app.services.openalex import normalize_doi, openalex_request  # noqa: E402
from app.services.venues import norm  # noqa: E402

REVIEW_PATH = CACHE_DIR / "dblp" / "registry_review.json"
PROGRESS_PATH = CACHE_DIR / "dblp" / "registry_progress.json"
FULL_TOKEN_STOP = {
    "international",
    "conference",
    "proceedings",
    "symposium",
    "workshop",
    "annual",
    "joint",
    "european",
    "american",
    "asia",
    "pacific",
    "acm",
    "ieee",
    "springer",
    "the",
    "on",
    "of",
    "and",
    "for",
    "in",
}
FULL_TOKEN_MIN_LEN = 4
VOLUME_YEAR_RE = re.compile(r"/\d{4}(?=$|/)")
_MARKER_RE = re.compile(
    r"companion|workshop|poster|demo|tutorial|doctoral", re.IGNORECASE
)
# journals/corr 是 arXiv 镜像（CoRR，全库共享的预印本存档），不属于任何具体期刊：
# 个别镜像记录的 booktitle 带着正式发表期刊名（2009 年两条 CoRR 记录写着
# "Logical Methods in Computer Science"），曾把 journals/corr 错配给 lmcs，
# 运行时进而把每条 arXiv 预印本都标成 LMCS/CCF C（2026-12-08 排查修复）。
PREPRINT_VENUE_KEYS = {"journals/corr"}


def _word_hit(needle: str, haystack: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


def _full_tokens(name_norm: str) -> set[str]:
    return {
        token
        for token in name_norm.split()
        if len(token) >= FULL_TOKEN_MIN_LEN and token not in FULL_TOKEN_STOP
    }


def _load_ccf() -> list[dict]:
    payload = json.loads(CCF_CATALOG_PATH.read_text(encoding="utf-8"))
    entries = payload.get("entries") or []
    seen: set[str] = set()
    result = []
    for item in entries:
        key = str(item.get("abbr") or "").strip().casefold()
        if not key or key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _load_titles() -> list[tuple[str, str, str]]:
    """ALL distinct (venue_key, kind, normalized title string) pairs.

    A venue key carries many strings (MICCAI's decades of sub-workshop
    booktitles); any one of them may be the naming evidence, so a single
    representative per key (the first DISTINCT row) decides matches at
    random — measured: ``conf/miccai``'s first row was "MCBR-CDS" and the
    venue went unmatched.
    """
    try:
        db = venue_index._connect_ro()
    except Exception:
        db = None
    if db is None:
        raise SystemExit("DBLP index not found — run scripts/build_venue_index.py first")
    titles: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()
    try:
        for venue_key, text in db.execute(
            "SELECT DISTINCT venue_key, booktitle FROM pubs"
            " WHERE booktitle IS NOT NULL AND booktitle != ''"
        ):
            seen.add((venue_key, norm(text)))
        for venue_key, text in db.execute(
            "SELECT DISTINCT venue_key, journal FROM pubs"
            " WHERE journal IS NOT NULL AND journal != ''"
        ):
            seen.add((venue_key, norm(text)))
    finally:
        db.close()
    for venue_key, text_norm in seen:
        kind = "journal" if venue_key.startswith("journals/") else "conference"
        titles.append((venue_key, kind, text_norm))
    return titles


def _match_keys(entry: dict, titles: list[tuple[str, str, str]]) -> list[str]:
    """Venue keys whose booktitles/journals name this venue (kind-aware).

    Per venue key the best-scoring title string wins; three strict signals
    avoid the ICSE→SEKE class of false positives: a word-bounded abbr hit
    (abbreviations under 4 letters are too generic), the full name's content
    words appearing *complete* in the title (at least three of them —
    "software engineering" alone is everywhere), or the venue-key slug being
    exactly the abbr (journal texts are abbreviated forms like
    "IEEE Trans. Intell. Transp. Syst." that never contain "TITS"). A key
    whose marker-less title hits for a non-workshop entry is skipped per
    title, and ``-ws``-slugged keys are dropped outright: DBLP workshop
    booktitles say "BrainLes@MICCAI", which the marker filter cannot see.
    """
    abbr = norm(entry.get("abbr"))
    full_norm = norm(entry.get("full"))
    full_tokens = _full_tokens(full_norm)
    want_journal = str(entry.get("kind") or "conference") == "journal"
    has_marker = _MARKER_RE.search(full_norm) is not None
    best: dict[str, float] = {}
    kinds: dict[str, str] = {}
    for venue_key, kind, title_norm in titles:
        kinds.setdefault(venue_key, kind)
        score = 0.0
        if len(abbr) >= 4 and _word_hit(abbr, title_norm):
            score += 2.0
        if len(full_tokens) >= 3 and full_tokens <= _full_tokens(title_norm):
            score += 3.0
        if not score:
            continue
        if not want_journal and not has_marker and _MARKER_RE.search(title_norm):
            continue
        if score > best.get(venue_key, 0.0):
            best[venue_key] = score
    # The slug signal seeds candidates with no title evidence at all:
    # abbreviated journal texts never contain the full abbr ("TITS" is not in
    # "IEEE Trans. Intell. Transp. Syst."), yet DBLP slugs are abbreviations.
    if len(abbr) >= 3:
        for venue_key, kind in kinds.items():
            if venue_key.rsplit("/", 1)[-1].casefold() == abbr and (
                kind == "journal"
            ) == want_journal:
                best[venue_key] = best.get(venue_key, 0.0) + 2.0
    scored = []
    for venue_key, score in best.items():
        if (kinds[venue_key] == "journal") == want_journal:
            score += 1.0
        scored.append((venue_key, score))
    return [
        key
        for key, score in sorted(scored, key=lambda kv: -kv[1])
        if score >= 2.0
        and not key.rsplit("/", 1)[-1].casefold().endswith("-ws")
        and key not in PREPRINT_VENUE_KEYS
    ]


def _volume_patterns(venue_keys: list[str]) -> tuple[list[str], list[str]]:
    """Observed volume shapes: ``(patterns, keys)``. Year-bearing volumes
    collapse to ``conf/icse/{year}``; bare keys pass through unchanged."""
    try:
        db = venue_index._connect_ro()
    except Exception:
        db = None
    if db is None:
        return [], []
    patterns: dict[str, int] = Counter()
    keys = set(venue_keys)
    try:
        placeholders = ",".join("?" * len(venue_keys))
        for (volume_key,) in db.execute(
            f"SELECT DISTINCT volume_key FROM pubs WHERE venue_key IN ({placeholders})",
            venue_keys,
        ):
            keys.add(volume_key.rsplit("/", 1)[0] if volume_key.count("/") > 1 else volume_key)
            if volume_key.count("/") > 1 and VOLUME_YEAR_RE.search(volume_key):
                patterns[VOLUME_YEAR_RE.sub("/{year}", volume_key)] += 1
            else:
                patterns[volume_key] += 1
    finally:
        db.close()
    ranked = [pattern for pattern, _count in patterns.most_common()]
    return ranked, sorted(keys)


def _load_progress() -> dict:
    try:
        data = json.loads(PROGRESS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _openalex_majority(
    client: httpx.Client,
    entry_key: str,
    venue_keys: list[str],
    progress: dict,
    *,
    sample_size: int = 40,
) -> dict | None:
    """DOI-majority OpenAlex source for a venue; None when unresolvable."""
    cached = progress.get(entry_key)
    if isinstance(cached, dict) and not cached.get("stale"):
        return cached or None
    try:
        db = venue_index._connect_ro()
    except Exception:
        db = None
    if db is None:
        return None
    recent_year = date.today().year - 2
    placeholders = ",".join("?" * len(venue_keys))
    dois: list[str] = []
    try:
        for year_floor in (recent_year, 0):
            dois = [
                row[0]
                for row in db.execute(
                    "SELECT DISTINCT doi FROM pubs WHERE venue_key IN"
                    f" ({placeholders}) AND doi IS NOT NULL AND year >= ?"
                    " ORDER BY year DESC LIMIT ?",
                    [*venue_keys, year_floor, sample_size],
                )
            ]
            if len(dois) >= 5 or year_floor == 0:
                break
    finally:
        db.close()
    if not dois:
        return None
    votes: Counter[str] = Counter()
    with_source = 0
    payload = None
    for attempt in range(4):  # anonymous pool 429s: back off and retry
        try:
            payload = openalex_request(
                client,
                "/works",
                {
                    "filter": "doi:" + "|".join(normalize_doi(doi) for doi in dois),
                    "per-page": 50,
                    "select": "id,doi,primary_location",
                },
            )
            break
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code != 429 or attempt == 3:
                print(f"openalex error for {entry_key}: {exc}", flush=True)
                break
            time.sleep(10 * (attempt + 1))
        except httpx.HTTPError as exc:
            # Budget exhausted or transient failure: leave the vote uncached so
            # the next run retries this venue ({"stale": True} is never returned).
            print(f"openalex error for {entry_key}: {exc}", flush=True)
            break
    if payload is None:
        progress[entry_key] = {"stale": True}
        return None
    for item in payload.get("results") or []:
        location = item.get("primary_location") or {}
        source = location.get("source") or {}
        source_id = str(source.get("id") or "").rsplit("/", 1)[-1]
        if not source_id:
            continue
        with_source += 1
        votes[source_id] += 1
    if not votes:
        progress[entry_key] = {"stale": True}
        return None
    source_id, top = votes.most_common(1)[0]
    share = top / max(1, with_source)
    result = {"source_id": source_id, "confidence": round(share, 3), "sampled": len(dois)}
    progress[entry_key] = result
    return result


def _bootstrap_map(path: Path) -> dict[str, dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {
        str(item.get("key") or "").strip().casefold(): item
        for item in payload.get("venues") or []
        if isinstance(item, dict) and item.get("key")
    }


# Tokens so generic that a lone overlap proves nothing: "Lecture Notes in
# Computer Science" vs MICCAI share "computer" only, yet LNCS is exactly the
# wrong source those venues vote for (Springer publishes them in LNCS).
_GENERIC_SOURCE_TOKENS = {
    "lecture",
    "notes",
    "computer",
    "computing",
    "science",
    "sciences",
    "information",
    "journal",
    "transactions",
    "proceedings",
    "letters",
    "review",
    "international",
    "conference",
    "symposium",
    "workshop",
    "systems",
    "engineering",
}


def _validate_sources(
    client: httpx.Client,
    resolved: list[tuple[dict, dict]],
    review: list[dict],
) -> None:
    """Cross-check winning OpenAlex sources against their display_name.

    LNCS venues vote unanimously for the LNCS series source — confidence 1.0,
    systematically wrong (measured: MICCAI/WINE/ICIC → S106296714). A source
    whose name shares no non-generic content token with the venue's full name,
    and contains no word-bounded abbr, cannot filter for the venue: strip it
    and send the entry to review.
    """
    if not resolved:
        return
    ids = sorted({vote["source_id"] for _item, vote in resolved})
    names: dict[str, str] = {}
    for start in range(0, len(ids), 50):
        batch = ids[start : start + 50]
        payload = None
        for attempt in range(4):  # anonymous pool 429s: back off and retry
            try:
                payload = openalex_request(
                    client,
                    "/sources",
                    {
                        # 裸 id（S…）必须走 openalex: 过滤器；ids: 只认完整
                        # https://openalex.org/… URL，裸 id 一律 400（2026-12-06
                        # 实测：全批次 400 → 校验静默跳过 → LNCS 系列票全放行）。
                        "filter": "openalex:" + "|".join(batch),
                        "per-page": 50,
                        "select": "id,display_name",
                    },
                )
                break
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 429 or attempt == 3:
                    print(
                        f"source validation skipped for batch {start // 50}"
                        f" (openalex {exc.response.status_code})",
                        flush=True,
                    )
                    break
                time.sleep(15 * (attempt + 1))
            except httpx.HTTPError as exc:
                print(f"source validation skipped: {exc}", flush=True)
                break
        time.sleep(2)  # breathe between validation batches
        if payload is None:
            continue
        for source in payload.get("results") or []:
            sid = str(source.get("id") or "").rsplit("/", 1)[-1]
            names[sid] = str(source.get("display_name") or "")
    for item, vote in resolved:
        if vote["source_id"] not in names:
            continue  # batch fetch failed: keep the vote, no verdict
        name_norm = norm(names.get(vote["source_id"], ""))
        abbr = norm(item.get("abbr"))
        hit = bool(name_norm and _word_hit(abbr, name_norm)) if len(abbr) >= 4 else False
        if not hit:
            overlap = _full_tokens(name_norm) - _GENERIC_SOURCE_TOKENS
            if overlap and overlap <= _full_tokens(norm(item.get("full"))):
                hit = True
        if hit:
            continue
        vote["source_name"] = names.get(vote["source_id"], "")
        item.pop("openalex", None)
        review.append({"key": item["key"], "reason": "source_name_mismatch", **vote})
        print(
            f"{item['abbr']}: source_name_mismatch {vote['source_id']}"
            f" {vote['source_name']!r} — to review",
            flush=True,
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=None, help="write the expanded registry JSON here")
    parser.add_argument("--limit", type=int, default=None, help="process only the first N CCF entries")
    parser.add_argument("--refresh", action="store_true", help="redo OpenAlex votes cached in progress file")
    args = parser.parse_args()

    entries = _load_ccf()
    if args.limit:
        entries = entries[: args.limit]
    bootstrap = _bootstrap_map(VENUE_REGISTRY_PATH)
    print(f"CCF entries: {len(entries)}, bootstrap preserved: {len(bootstrap)}", flush=True)

    titles = _load_titles()
    print(f"distinct title strings in index: {len(titles)}", flush=True)

    progress = {} if args.refresh else _load_progress()
    review: list[dict] = []
    generated: list[dict] = []
    resolved: list[tuple[dict, dict]] = []
    with httpx.Client(timeout=30) as client:
        for index, entry in enumerate(entries):
            abbr = str(entry.get("abbr") or "").strip()
            key = abbr.casefold()
            label = f"[{index + 1}/{len(entries)}] {abbr}"
            if key in bootstrap:
                print(f"{label}: bootstrap wins", flush=True)
                continue
            venue_keys = _match_keys(entry, titles)
            item: dict = {
                "key": key,
                "abbr": abbr,
                "full": str(entry.get("full") or abbr).strip(),
                "kind": "journal" if str(entry.get("kind")) == "journal" else "conference",
                "ccf": {"rank": entry.get("rank"), "field": entry.get("field")},
                "aliases": [alias for alias in (abbr, entry.get("full")) if alias],
                "dblp": {},
            }
            if not venue_keys:
                review.append({"key": key, "reason": "no_dblp_keys"})
                print(f"{label}: no DBLP keys matched", flush=True)
                generated.append(item)
                continue
            patterns, volume_keys = _volume_patterns(venue_keys)
            item["dblp"] = {"venue_keys": venue_keys[:4], "volumes": patterns[:4]}
            had_cached = isinstance(progress.get(key), dict)
            vote = _openalex_majority(client, key, venue_keys, progress)
            if vote is None:
                review.append({"key": key, "reason": "no_openalex_doi_vote"})
                print(f"{label}: keys={venue_keys[:2]} no OpenAlex vote", flush=True)
            elif vote.get("confidence", 0) < 0.8:
                review.append({"key": key, "reason": "low_confidence", **vote})
                item["openalex"] = vote
                print(
                    f"{label}: keys={venue_keys[:2]} low confidence {vote}",
                    flush=True,
                )
            else:
                item["openalex"] = vote
                resolved.append((item, vote))
                print(
                    f"{label}: keys={venue_keys[:2]} volumes={patterns[:1]} ok {vote}",
                    flush=True,
                )
            generated.append(item)
            PROGRESS_PATH.parent.mkdir(parents=True, exist_ok=True)
            PROGRESS_PATH.write_text(json.dumps(progress, indent=1), encoding="utf-8")
            if not had_cached:
                time.sleep(1.1)  # polite pacing for the OpenAlex pool

        _validate_sources(client, resolved, review)

    REVIEW_PATH.parent.mkdir(parents=True, exist_ok=True)
    REVIEW_PATH.write_text(json.dumps(review, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    matched = sum(1 for item in generated if item.get("dblp"))
    confident = sum(
        1 for item in generated if item.get("openalex", {}).get("confidence", 0) >= 0.8
    )
    print(
        f"done: {len(generated)} entries, {matched} with DBLP keys, "
        f"{confident} confidently OpenAlex-resolved, {len(review)} for review",
        flush=True,
    )

    if args.out:
        review_keys = {row.get("key") for row in review}
        merged = {item["key"]: item for item in generated}
        for item in merged.values():
            if item["key"] in review_keys:
                item.pop("openalex", None)  # reviewed entries keep keys, not votes
        merged.update(bootstrap)  # hand-verified entries win
        registry = {
            "version": 2,
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source": "ccf2026+dblp-index+openalex-doi-majority",
            "venues": sorted(merged.values(), key=lambda item: item["key"]),
        }
        out_path = Path(args.out)
        out_path.write_text(
            json.dumps(registry, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        print(f"wrote {out_path} ({len(merged)} venues)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
