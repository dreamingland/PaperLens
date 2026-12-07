"""Official DBLP dump fetch — shared by the CLI script and the runtime refresher.

The dump (``https://dblp.org/xml/dblp.xml.gz``, CC0, ~1.1 GB) is the only
DBLP route that is not behind Anubis. The server throttles each connection to
roughly 15 KB/s (measured 2026-12-05) and cuts TLS handshakes under connect
bursts, so the fetch is a plain segmented download: a few parallel ``Range``
GETs of the same public file, staggered, resumed per segment under an
exponential backoff — nothing evasive. dblp.org and dblp.dagstuhl.de serve the
*same* file (same ETag) and are tried in that order. An existing dump whose
sidecar ETag matches the current HEAD is reused untouched.
"""

from __future__ import annotations

import gzip
import json
import os
import random
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from app.config import CACHE_DIR, DBLP_DUMP_PATH, DBLP_DUMP_URL

USER_AGENT = "PaperLens/1.0 (local literature research tool)"
TIMEOUT = httpx.Timeout(connect=30, read=90, write=90, pool=30)
RETRY_LIMIT = 30
BASE_SLEEP_S = 5.0
MAX_SLEEP_S = 120.0
DEFAULT_SEGMENTS = 12
DUMP_HOSTS = (
    DBLP_DUMP_URL,
    "https://dblp.dagstuhl.de/xml/dblp.xml.gz",
)

ProgressCallback = Callable[[float, str], None]  # (fraction 0..1, message)


try:  # POSIX advisory lock; Windows (not a supported deployment) skips it
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None


@contextmanager
def fetch_lock() -> Iterator[None]:
    """Exclusive across processes for download+build: two concurrent writers
    would corrupt each other's segments and temp databases. The lock dies with
    the process, so a crashed run never wedges the next one."""
    if fcntl is None:
        yield
        return
    path = CACHE_DIR / "dblp" / "refresh.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("另一处 DBLP 下载/构建已在运行，跳过本次刷新") from None
        yield
    finally:
        os.close(fd)  # releases the flock


def _retry(action, *, what: str):
    last: Exception | None = None
    for attempt in range(RETRY_LIMIT):
        try:
            return action()
        except (httpx.HTTPError, OSError, RuntimeError) as exc:
            last = exc
            sleep = min(MAX_SLEEP_S, BASE_SLEEP_S * (2 ** min(attempt, 6)))
            sleep += random.uniform(0, 2)
            print(
                f"{what}: {type(exc).__name__}: {exc} — retry {attempt + 1}/{RETRY_LIMIT} in {sleep:.0f}s",
                flush=True,
            )
            time.sleep(sleep)
    raise RuntimeError(f"{what}: giving up after {RETRY_LIMIT} attempts") from last


def sidecar_path(dump_path: Path) -> Path:
    return Path(f"{dump_path}.json")


def _read_sidecar(dump_path: Path) -> dict:
    try:
        data = json.loads(sidecar_path(dump_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _head_dump(client: httpx.Client, url: str) -> dict[str, str]:
    def _once() -> dict[str, str]:
        response = client.head(url)
        response.raise_for_status()
        etag = (response.headers.get("etag") or "").strip()
        last_modified = (response.headers.get("last-modified") or "").strip()
        size = int(response.headers.get("content-length") or 0)
        if response.status_code != 200 or not etag or size <= 0:
            raise RuntimeError(f"unexpected HEAD response for {url}: {response.status_code}")
        return {"etag": etag, "size": size, "last_modified": last_modified, "url": url}

    return _retry(_once, what=f"HEAD {url}")


def _part_name(dest: Path, etag: str, index: int) -> Path:
    """ETag-scoped part names: an interrupted run resumes only if the dump
    itself is unchanged."""
    safe = etag.strip('"') or "noetag"
    return dest.with_name(f"{dest.name}.{safe}.part{index:04d}")


def _download_segment(
    client: httpx.Client, url: str, part: Path, start: int, end: int, stagger: int
) -> int:
    """Fetch ``[start, end]`` into ``part``, resuming from its current size."""
    if stagger:
        time.sleep(stagger)  # avoid a connect burst that trips the server
    return _retry(
        lambda: _download_segment_once(client, url, part, start, end),
        what=f"segment {part.name}",
    )


def _download_segment_once(
    client: httpx.Client, url: str, part: Path, start: int, end: int
) -> None:
    have = part.stat().st_size if part.exists() else 0
    if start + have > end:
        return
    with client.stream(
        "GET", url, headers={"Range": f"bytes={start + have}-{end}"}
    ) as response:
        if response.status_code == 200 and have:
            # Server ignored the Range header: appending a full body onto a
            # partial part would corrupt it, so restart this segment.
            response.close()
            part.unlink(missing_ok=True)
            return _download_segment_once(client, url, part, start, end)
        if response.status_code not in (200, 206):
            response.close()
            raise RuntimeError(f"HTTP {response.status_code} for {part.name}")
        with part.open("ab") as handle:
            for chunk in response.iter_bytes(1 << 20):
                handle.write(chunk)
    if part.stat().st_size < end - start + 1:
        raise RuntimeError(f"{part.name}: incomplete after stream end")


def _download_dump(
    client: httpx.Client,
    url: str,
    dest: Path,
    *,
    segments: int,
    on_progress: ProgressCallback | None = None,
) -> dict[str, str]:
    head = _head_dump(client, url)
    total = head["size"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    segment_size = (total + segments - 1) // segments
    jobs = []
    for index in range(segments):
        start = index * segment_size
        end = min(total - 1, start + segment_size - 1)
        if start > end:
            break
        jobs.append((index, start, end, _part_name(dest, head["etag"], index)))
    done_bytes = 0
    lock = threading.Lock()

    def _finished(job: tuple) -> None:
        nonlocal done_bytes
        index, start, end, part = job
        with lock:
            done_bytes += end - start + 1
            message = f"已下载 {done_bytes >> 20} / {total >> 20} MiB（分段 {index + 1}/{len(jobs)} 完成）"
            print(message, flush=True)
            if on_progress:
                on_progress(done_bytes / total, message)

    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {}
        for job in jobs:
            index, start, end, part = job
            futures[
                pool.submit(
                    _download_segment, client, url, part, start, end, index * 3
                )
            ] = job
        for future in as_completed(futures):
            _finished(futures[future])
            future.result()

    dest.unlink(missing_ok=True)
    with dest.open("wb") as handle:
        for _index, _start, _end, part in jobs:
            with part.open("rb") as piece:
                while chunk := piece.read(1 << 23):
                    handle.write(chunk)
    final_size = dest.stat().st_size
    if final_size != total:
        raise RuntimeError(f"download size mismatch: {final_size} != {total}")
    with gzip.open(dest, "rb") as handle:  # decompress check: catches truncation
        while handle.read(1 << 23):
            pass
    sidecar_path(dest).write_text(
        json.dumps({**head, "url": url}, indent=2) + "\n", encoding="utf-8"
    )
    for _index, _start, _end, part in jobs:
        part.unlink(missing_ok=True)
    print(
        f"downloaded {total >> 20} MiB in {time.monotonic() - started:.0f}s",
        flush=True,
    )
    return head


def head_dump() -> dict[str, str]:
    """HEAD the dump across hosts; returns ``etag``/``size``/``last_modified``.

    Public helper so refresh workers can short-circuit on an unchanged ETag
    before touching the dump file at all."""
    with httpx.Client(
        headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, follow_redirects=True
    ) as client:
        for url in DUMP_HOSTS:
            try:
                return _head_dump(client, url)
            except RuntimeError as exc:
                print(f"host {url} unavailable: {exc}", flush=True)
    raise RuntimeError("no DBLP dump host reachable")


def ensure_dump(
    *,
    force: bool = False,
    segments: int = DEFAULT_SEGMENTS,
    on_progress: ProgressCallback | None = None,
    head: dict[str, str] | None = None,
) -> dict[str, str]:
    """Make sure the dump at ``DBLP_DUMP_PATH`` matches the current remote
    ETag; returns its HEAD info (``etag`` / ``size`` / ``last_modified``).
    ``head`` (from :func:`head_dump`) skips the repeated HEAD round-trip."""
    dest = DBLP_DUMP_PATH
    with httpx.Client(
        headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, follow_redirects=True
    ) as client:
        if head is None:
            for url in DUMP_HOSTS:
                try:
                    head = _head_dump(client, url)
                    break
                except RuntimeError as exc:
                    print(f"host {url} unavailable: {exc}", flush=True)
            if head is None:
                raise RuntimeError("no DBLP dump host reachable")
        sidecar = _read_sidecar(dest)
        if not force and dest.exists() and sidecar.get("etag") == head["etag"]:
            print(f"reusing existing dump {dest} (etag {head['etag']})", flush=True)
            if on_progress:
                on_progress(1.0, "复用已有 dump（ETag 未变化）")
            return head
        if dest.exists():
            dest.unlink()  # partial file from an interrupted run
            sidecar_path(dest).unlink(missing_ok=True)
        safe_etag = head["etag"].strip('"')
        for stale in dest.parent.glob(f"{dest.name}*part*"):
            if safe_etag not in stale.name:
                stale.unlink()  # parts from an older dump generation
        print(
            f"downloading {head['size'] / (1 << 20):.0f} MiB from {head['url']} "
            f"(etag {head['etag']}) with {segments} segments",
            flush=True,
        )
        return _download_dump(
            client, head["url"], dest, segments=max(1, segments), on_progress=on_progress
        )
