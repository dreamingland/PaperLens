"""Open-access PDF fetching on explicit user request.

Sources are limited to legal open-access APIs (arXiv, OpenAlex, Semantic
Scholar, Unpaywall). The service never bypasses paywalls and never drives a
browser. Every download is size-capped, magic-checked, title-verified against
the library record, and stored with provenance metadata.
"""

from __future__ import annotations

import ipaddress
import json
import re
import secrets
import socket
import sqlite3
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote, quote_plus, urlparse

import httpx

from app.config import (
    CONTACT_EMAIL,
    MAX_PDF_BYTES,
    PDF_TITLE_MATCH_THRESHOLD,
    TMP_DIR,
    ensure_dirs,
)
from app.db import db_session
from app.seed.common import clean_markdown, normalize_title, now_iso
from app.services.jobs import update_job
from app.services.pdf import (
    InvalidPdfError,
    PdfTooLargeError,
    attach_pdf,
    extract_pdf_info,
    title_similarity,
)

USER_AGENT = "PaperLens/0.1 (local literature assistant)"
RESOLVER_TITLE_THRESHOLD = 0.7
HTTP_TIMEOUT = 25.0
MAX_REDIRECTS = 5
MAX_CANDIDATES_PER_RESOLVER = 4
MAX_DOWNLOAD_ATTEMPTS = 6

ARXIV_ID_RE = re.compile(r"(?<![\d.])(\d{4}\.\d{4,5})(v\d+)?(?![\d.])")
DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)


@dataclass(frozen=True)
class Candidate:
    resolver: str
    source_label: str
    pdf_url: str
    version: str = "open_access"  # preprint | accepted | published | open_access
    license: str | None = None
    landing_url: str | None = None
    resolved_title: str = ""


class FetchSecurityError(Exception):
    """Raised when a candidate URL should not be requested."""


def _user_agent() -> str:
    if CONTACT_EMAIL:
        return f"{USER_AGENT}; contact {CONTACT_EMAIL}"
    return USER_AGENT


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=httpx.Timeout(HTTP_TIMEOUT, connect=10.0),
        follow_redirects=False,
        headers={"User-Agent": _user_agent()},
    )


def _normalize_doi(value: str | None) -> str | None:
    if not value:
        return None
    text = DOI_PREFIX_RE.sub("", value.strip())
    text = text.rstrip(".,;")
    return text.lower() or None


def _safe_filename(title: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", title or "")
    name = re.sub(r"\s+", " ", name).strip()[:120] or "paper"
    return f"{name}.pdf"


def _manual_links(paper: dict[str, Any]) -> list[dict[str, str]]:
    title = paper.get("title") or ""
    links: list[dict[str, str]] = []
    doi = paper.get("doi")
    if doi:
        links.append(
            {"label": "DOI 页面", "url": f"https://doi.org/{doi}", "kind": "doi"}
        )
    links.append(
        {
            "label": "arXiv 搜索",
            "url": "https://arxiv.org/search/?searchtype=title&query="
            + quote(title),
            "kind": "search",
        }
    )
    links.append(
        {
            "label": "Google Scholar",
            "url": "https://scholar.google.com/scholar?q=" + quote_plus(title),
            "kind": "search",
        }
    )
    links.append(
        {
            "label": "Semantic Scholar",
            "url": "https://www.semanticscholar.org/search?q=" + quote_plus(title),
            "kind": "search",
        }
    )
    return links


def _assert_public_url(url: str) -> None:
    """Reject non-HTTP and non-public targets (SSRF hygiene)."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise FetchSecurityError("仅允许 http/https 链接")
    host = parsed.hostname
    if not host:
        raise FetchSecurityError("链接缺少主机名")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FetchSecurityError(f"无法解析域名 {host}") from exc
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if not address.is_global:
            raise FetchSecurityError(f"{host} 指向非公网地址，已拒绝下载")


def _download_pdf(client: httpx.Client, url: str, dest: Path) -> None:
    """Stream a PDF to ``dest`` with redirect, size and magic-byte checks."""
    current = url
    for _ in range(MAX_REDIRECTS + 1):
        _assert_public_url(current)
        with client.stream("GET", current) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                location = response.headers.get("location")
                if not location:
                    raise InvalidPdfError("重定向缺少 Location")
                current = str(response.url.join(location))
                continue
            response.raise_for_status()
            length = response.headers.get("content-length")
            if length and length.isdigit() and int(length) > MAX_PDF_BYTES:
                raise PdfTooLargeError("PDF 超过 100MB 限制")
            total = 0
            with dest.open("wb") as out:
                for chunk in response.iter_bytes(256 * 1024):
                    total += len(chunk)
                    if total > MAX_PDF_BYTES:
                        raise PdfTooLargeError("PDF 超过 100MB 限制")
                    out.write(chunk)
            if total == 0:
                raise InvalidPdfError("下载内容为空")
            with dest.open("rb") as handle:
                if handle.read(5) != b"%PDF-":
                    raise InvalidPdfError("下载内容不是有效的 PDF")
            return
    raise InvalidPdfError("重定向次数过多")


def _get_json(
    client: httpx.Client, url: str, params: dict[str, Any] | None = None
) -> Any:
    response = client.get(url, params=params)
    response.raise_for_status()
    return response.json()


# ---------------------------------------------------------------------------
# arXiv
# ---------------------------------------------------------------------------


def _paper_arxiv_id(paper: dict[str, Any]) -> str | None:
    raw_arxiv = str(paper.get("arxiv_id") or "")
    match = ARXIV_ID_RE.search(raw_arxiv)
    if match:
        return match.group(1) + (match.group(2) or "")

    values: list[str] = []
    if paper.get("external_url"):
        values.append(str(paper["external_url"]))
    try:
        for link in json.loads(paper.get("links_json") or "[]"):
            if isinstance(link, dict) and link.get("url"):
                values.append(str(link["url"]))
    except (TypeError, ValueError):
        pass
    for value in values:
        if "arxiv.org" not in value.lower():
            continue
        match = ARXIV_ID_RE.search(value)
        if match:
            return match.group(1) + (match.group(2) or "")
    return None


def _candidates_from_arxiv_feed(
    xml_text: str, paper_title: str
) -> list[Candidate]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    results: list[Candidate] = []
    for entry in root.findall("atom:entry", ns):
        resolved_title = clean_markdown(
            " ".join((entry.findtext("atom:title", "", ns) or "").split())
        )
        similarity = title_similarity(resolved_title, paper_title)
        if similarity < RESOLVER_TITLE_THRESHOLD:
            continue
        landing = entry.findtext("atom:id", "", ns)
        pdf_url = ""
        for link in entry.findall("atom:link", ns):
            if link.get("title") == "pdf" or link.get("type") == "application/pdf":
                pdf_url = link.get("href") or ""
                break
        if not pdf_url and "/abs/" in landing:
            pdf_url = landing.replace("/abs/", "/pdf/")
        if not pdf_url:
            continue
        results.append(
            Candidate(
                resolver="arxiv",
                source_label="arXiv 预印本",
                version="preprint",
                pdf_url=pdf_url,
                landing_url=landing or None,
                resolved_title=resolved_title,
            )
        )
    results.sort(
        key=lambda item: title_similarity(item.resolved_title, paper_title),
        reverse=True,
    )
    return results[:MAX_CANDIDATES_PER_RESOLVER]


def _arxiv_candidates(client: httpx.Client, paper: dict[str, Any]) -> list[Candidate]:
    arxiv_id = _paper_arxiv_id(paper)
    if arxiv_id:
        return [
            Candidate(
                resolver="arxiv",
                source_label="arXiv 预印本",
                version="preprint",
                pdf_url=f"https://arxiv.org/pdf/{arxiv_id}",
                landing_url=f"https://arxiv.org/abs/{arxiv_id}",
                resolved_title=paper.get("title") or "",
            )
        ]
    query = 'ti:"%s"' % re.sub(r'["\\]', " ", paper.get("title") or "")
    response = client.get(
        "https://export.arxiv.org/api/query",
        params={"search_query": query, "max_results": 10},
    )
    response.raise_for_status()
    return _candidates_from_arxiv_feed(response.text, paper.get("title") or "")


# ---------------------------------------------------------------------------
# OpenAlex
# ---------------------------------------------------------------------------


def _host_rank(url: str | None) -> int:
    host = (urlparse(url or "").hostname or "").lower()
    if host.endswith("arxiv.org") or host.endswith("aclanthology.org"):
        return 0
    if host.endswith("openreview.net") or host.endswith("proceedings.mlr.press"):
        return 1
    if host.endswith("acm.org") or host.endswith("ieee.org"):
        return 3
    return 2


def _version_label(version: str | None) -> str:
    return {
        "publishedVersion": "published",
        "acceptedVersion": "accepted",
        "submittedVersion": "preprint",
    }.get(version or "", "open_access")


def _candidates_from_openalex(
    payload: dict[str, Any], paper: dict[str, Any]
) -> list[Candidate]:
    paper_title = paper.get("title") or ""
    paper_doi = _normalize_doi(paper.get("doi"))
    results: list[Candidate] = []
    seen: set[str] = set()
    for work in payload.get("results") or []:
        work_doi = _normalize_doi(work.get("doi"))
        title_ok = (
            title_similarity(work.get("title") or "", paper_title)
            >= RESOLVER_TITLE_THRESHOLD
        )
        if not title_ok and not (paper_doi and work_doi == paper_doi):
            continue
        locations: list[dict[str, Any]] = []
        best = work.get("best_oa_location")
        if isinstance(best, dict):
            locations.append(best)
        locations.extend(
            loc for loc in (work.get("locations") or []) if isinstance(loc, dict)
        )
        for location in locations:
            pdf_url = location.get("pdf_url")
            if not pdf_url or pdf_url in seen:
                continue
            seen.add(pdf_url)
            host = (urlparse(pdf_url).hostname or "").lower()
            if host.endswith("aclanthology.org"):
                label = "ACL Anthology"
            elif host.endswith("arxiv.org"):
                label = "arXiv 预印本"
            elif host.endswith("acm.org"):
                label = "ACM DL"
            else:
                label = "开放获取版本"
            results.append(
                Candidate(
                    resolver="openalex",
                    source_label=label,
                    version=_version_label(location.get("version")),
                    license=location.get("license"),
                    pdf_url=pdf_url,
                    landing_url=location.get("landing_page_url"),
                    resolved_title=work.get("title") or "",
                )
            )
    results.sort(key=lambda item: _host_rank(item.pdf_url))
    return results[:MAX_CANDIDATES_PER_RESOLVER]


def _openalex_candidates(
    client: httpx.Client, paper: dict[str, Any]
) -> list[Candidate]:
    params: dict[str, Any] = {
        "search": (paper.get("title") or "").replace('"', " "),
        "per-page": 10,
        "select": "id,title,doi,best_oa_location,locations",
    }
    if CONTACT_EMAIL:
        params["mailto"] = CONTACT_EMAIL
    payload = _get_json(client, "https://api.openalex.org/works", params)
    return _candidates_from_openalex(payload or {}, paper)


# ---------------------------------------------------------------------------
# Semantic Scholar
# ---------------------------------------------------------------------------


def _candidates_from_s2(payload: Any, paper: dict[str, Any]) -> list[Candidate]:
    paper_title = paper.get("title") or ""
    paper_doi = _normalize_doi(paper.get("doi"))
    items: list[dict[str, Any]]
    if isinstance(payload, dict) and "data" in payload:
        items = [item for item in payload.get("data") or [] if isinstance(item, dict)]
    elif isinstance(payload, dict):
        items = [payload]
    else:
        items = []
    results: list[Candidate] = []
    seen: set[str] = set()
    for item in items:
        item_doi = _normalize_doi((item.get("externalIds") or {}).get("DOI"))
        title_ok = (
            title_similarity(item.get("title") or "", paper_title)
            >= RESOLVER_TITLE_THRESHOLD
        )
        if not title_ok and not (paper_doi and item_doi == paper_doi):
            continue
        oa = item.get("openAccessPdf") or {}
        pdf_url = oa.get("url") if isinstance(oa, dict) else None
        if not pdf_url or pdf_url in seen:
            continue
        seen.add(pdf_url)
        host = (urlparse(pdf_url).hostname or "").lower()
        label = "arXiv 预印本" if host.endswith("arxiv.org") else "开放获取版本"
        results.append(
            Candidate(
                resolver="semantic_scholar",
                source_label=label,
                version="preprint" if host.endswith("arxiv.org") else "open_access",
                license=None,
                pdf_url=pdf_url,
                landing_url=oa.get("landingPageUrl") if isinstance(oa, dict) else None,
                resolved_title=item.get("title") or "",
            )
        )
    return results[:MAX_CANDIDATES_PER_RESOLVER]


def _semantic_scholar_candidates(
    client: httpx.Client, paper: dict[str, Any]
) -> list[Candidate]:
    fields = "title,externalIds,openAccessPdf"
    doi = _normalize_doi(paper.get("doi"))
    if doi:
        try:
            payload = _get_json(
                client,
                f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(doi, safe='')}",
                {"fields": fields},
            )
            return _candidates_from_s2(payload, paper)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (404, 429):
                raise
    payload = _get_json(
        client,
        "https://api.semanticscholar.org/graph/v1/paper/search",
        {"query": paper.get("title") or "", "limit": 10, "fields": fields},
    )
    return _candidates_from_s2(payload, paper)


# ---------------------------------------------------------------------------
# Unpaywall (requires contact_email in config/api_keys.json)
# ---------------------------------------------------------------------------


def _candidates_from_unpaywall(
    payload: dict[str, Any], paper: dict[str, Any]
) -> list[Candidate]:
    if not payload.get("is_oa"):
        return []
    locations: list[dict[str, Any]] = []
    best = payload.get("best_oa_location")
    if isinstance(best, dict):
        locations.append(best)
    locations.extend(
        loc for loc in (payload.get("oa_locations") or []) if isinstance(loc, dict)
    )
    results: list[Candidate] = []
    seen: set[str] = set()
    for location in locations:
        pdf_url = location.get("url_for_pdf")
        if not pdf_url or pdf_url in seen:
            continue
        seen.add(pdf_url)
        host_type = location.get("host_type")
        label = "开放获取版本" if host_type == "repository" else "出版商开放版本"
        results.append(
            Candidate(
                resolver="unpaywall",
                source_label=label,
                version=_version_label(location.get("version")),
                license=location.get("license"),
                pdf_url=pdf_url,
                landing_url=location.get("url_for_landing_page"),
                resolved_title=payload.get("title") or "",
            )
        )
    results.sort(key=lambda item: _host_rank(item.pdf_url))
    return results[:MAX_CANDIDATES_PER_RESOLVER]


def _unpaywall_candidates(
    client: httpx.Client, paper: dict[str, Any]
) -> list[Candidate]:
    doi = _normalize_doi(paper.get("doi"))
    if not doi or not CONTACT_EMAIL:
        return []
    payload = _get_json(
        client, f"https://api.unpaywall.org/v2/{quote(doi, safe='')}", {"email": CONTACT_EMAIL}
    )
    return _candidates_from_unpaywall(payload or {}, paper)


Resolver = tuple[str, Callable[[httpx.Client, dict[str, Any]], list[Candidate]]]

RESOLVERS: list[Resolver] = [
    ("arXiv", _arxiv_candidates),
    ("OpenAlex", _openalex_candidates),
    ("Semantic Scholar", _semantic_scholar_candidates),
    ("Unpaywall", _unpaywall_candidates),
]


# ---------------------------------------------------------------------------
# Job pipeline
# ---------------------------------------------------------------------------


def _update(job_id: str, **kwargs: Any) -> None:
    with db_session() as conn:
        update_job(conn, job_id, **kwargs)


def _load_paper(paper_id: str) -> dict[str, Any] | None:
    with db_session() as conn:
        row = conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
    return dict(row) if row else None


def _provenance(candidate: Candidate, similarity: float) -> dict[str, Any]:
    return {
        "resolver": candidate.resolver,
        "source_label": candidate.source_label,
        "version": candidate.version,
        "license": candidate.license,
        "pdf_url": candidate.pdf_url,
        "landing_url": candidate.landing_url,
        "resolver_title": candidate.resolved_title,
        "fetched_at": now_iso(),
        "similarity": similarity,
    }


def _title_in_first_page(info: dict[str, Any], paper_title: str) -> bool:
    title_norm = normalize_title(paper_title)
    if len(title_norm) < 15:
        return False
    page_norm = normalize_title(
        f"{info.get('title') or ''} {info.get('first_page_snippet') or ''}"
    )
    return title_norm in page_norm


def _effective_similarity(info: dict[str, Any], paper: dict[str, Any]) -> float:
    paper_title = paper.get("title") or ""
    similarity = title_similarity(info.get("title") or "", paper_title)
    if similarity < 0.8 and _title_in_first_page(info, paper_title):
        # Layout-heavy PDFs (e.g. arXiv stamps / conference headers) can defeat
        # title extraction; an exact normalized title on page 1 is stronger proof.
        similarity = max(similarity, 0.9)
    paper_doi = _normalize_doi(paper.get("doi"))
    pdf_doi = _normalize_doi(info.get("doi"))
    if paper_doi and pdf_doi:
        if paper_doi == pdf_doi:
            return 1.0
        # Preprints often carry a different DOI than the published version.
        # Only treat a DOI conflict as suspicious when the title is not strong.
        if similarity < 0.85:
            return min(similarity, 0.2)
    return similarity


def _finish_not_found(
    job_id: str,
    paper: dict[str, Any],
    attempts: list[dict[str, Any]],
) -> None:
    _update(
        job_id,
        status="succeeded",
        stage="done",
        progress=100,
        message="没有找到可用的开放获取版本",
        result={
            "status": "not_found",
            "attempts": attempts,
            "manual_links": _manual_links(paper),
        },
        finished=True,
    )


def run_fetch_job(paper_id: str, job_id: str) -> None:
    """Background worker: resolve, download, verify and mount an OA PDF."""
    ensure_dirs()
    paper = _load_paper(paper_id)
    if paper is None:
        _update(
            job_id,
            status="failed",
            stage="done",
            progress=100,
            message="文献不存在",
            error="文献不存在",
            finished=True,
        )
        return
    if paper.get("pdf_status") == "local":
        _update(
            job_id,
            status="failed",
            stage="done",
            progress=100,
            message="该文献已有本地 PDF",
            error="该文献已有本地 PDF，请先移除或使用替换功能。",
            finished=True,
        )
        return

    _update(
        job_id,
        status="running",
        stage="searching",
        progress=8,
        message="正在查询开放获取来源…",
        started=True,
    )

    attempts: list[dict[str, Any]] = []
    downloads = 0
    with _client() as client:
        for index, (label, resolver) in enumerate(RESOLVERS):
            _update(
                job_id,
                stage="searching",
                progress=10 + index * 12,
                message=f"正在查询 {label}…",
            )
            try:
                candidates = resolver(client, paper)
            except Exception as exc:  # resolver failures should not abort the job
                attempts.append(
                    {
                        "resolver": label,
                        "status": "error",
                        "detail": f"{type(exc).__name__}: {exc}",
                    }
                )
                continue
            if not candidates:
                attempts.append(
                    {"resolver": label, "status": "no_match", "detail": None}
                )
                continue

            last_error = "没有可下载的链接"
            for candidate in candidates:
                if downloads >= MAX_DOWNLOAD_ATTEMPTS:
                    break
                downloads += 1
                token = secrets.token_hex(16)
                tmp_path = TMP_DIR / f"{token}.pdf"
                _update(
                    job_id,
                    stage="downloading",
                    progress=min(85, 55 + downloads * 6),
                    message=f"正在从 {candidate.source_label} 下载…",
                )
                try:
                    _download_pdf(client, candidate.pdf_url, tmp_path)
                    _update(
                        job_id,
                        stage="verifying",
                        progress=88,
                        message="正在校验 PDF 与文献标题…",
                    )
                    info = extract_pdf_info(tmp_path)
                except Exception as exc:
                    tmp_path.unlink(missing_ok=True)
                    if isinstance(exc, httpx.HTTPStatusError):
                        last_error = f"HTTP {exc.response.status_code}"
                    elif isinstance(exc, (FetchSecurityError, InvalidPdfError, PdfTooLargeError)):
                        last_error = str(exc)
                    else:
                        last_error = f"{type(exc).__name__}: {exc}"
                    continue

                similarity = _effective_similarity(info, paper)
                provenance = _provenance(candidate, similarity)
                filename = _safe_filename(paper.get("title") or candidate.resolved_title)

                if similarity >= PDF_TITLE_MATCH_THRESHOLD:
                    _update(
                        job_id,
                        stage="attaching",
                        progress=94,
                        message="正在挂载 PDF…",
                    )
                    try:
                        with db_session() as conn:
                            attached = attach_pdf(
                                conn,
                                paper_id,
                                tmp_path,
                                filename,
                                force=True,
                                provenance=provenance,
                            )
                    except Exception as exc:
                        tmp_path.unlink(missing_ok=True)
                        _update(
                            job_id,
                            status="failed",
                            stage="done",
                            progress=100,
                            message="挂载 PDF 失败",
                            error=f"{type(exc).__name__}: {exc}",
                            finished=True,
                        )
                        return
                    _update(
                        job_id,
                        status="succeeded",
                        stage="done",
                        progress=100,
                        message=f"已挂载 {candidate.source_label}",
                        result={
                            "status": "attached",
                            "resolver": candidate.resolver,
                            "source_label": candidate.source_label,
                            "version": candidate.version,
                            "license": candidate.license,
                            "pdf_url": candidate.pdf_url,
                            "landing_url": candidate.landing_url,
                            "extracted_title": attached["extracted_title"],
                            "similarity": similarity,
                            "page_count": attached["page_count"],
                            "filename": filename,
                            "provenance": provenance,
                        },
                        finished=True,
                    )
                    return

                # Resolver metadata matched but the PDF title did not: keep the
                # file for an explicit user confirmation instead of mounting it.
                meta = {
                    "paper_id": paper_id,
                    "filename": filename,
                    "extracted_title": info.get("title") or "",
                    "similarity": similarity,
                    "page_count": info.get("page_count"),
                    "provenance": provenance,
                }
                (TMP_DIR / f"{token}.json").write_text(
                    json.dumps(meta, ensure_ascii=False), encoding="utf-8"
                )
                _update(
                    job_id,
                    status="succeeded",
                    stage="done",
                    progress=100,
                    message="找到疑似 PDF，等待确认",
                    result={
                        "status": "needs_confirm",
                        "resolver": candidate.resolver,
                        "source_label": candidate.source_label,
                        "version": candidate.version,
                        "license": candidate.license,
                        "pdf_url": candidate.pdf_url,
                        "landing_url": candidate.landing_url,
                        "extracted_title": info.get("title") or "",
                        "similarity": similarity,
                        "page_count": info.get("page_count"),
                        "token": token,
                        "filename": filename,
                        "provenance": provenance,
                    },
                    finished=True,
                )
                return

            attempts.append(
                {
                    "resolver": label,
                    "status": "download_failed",
                    "detail": last_error,
                }
            )

    _finish_not_found(job_id, paper, attempts)
