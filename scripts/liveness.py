"""Phase 1.3 — async liveness check with aiohttp and a disk cache.

HEAD first, GET fallback on 405/501 (or any non-2xx/3xx). Results (status, final URL,
redirect chain, content-type) are cached under ``output/cache/liveness`` keyed by URL so
re-runs are cheap and resumable. ``403``/``429`` route to ``MANUAL_REVIEW`` downstream.
"""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp

from config import (
    LIVENESS_CACHE,
    MAX_CONCURRENCY,
    REQUEST_TIMEOUT,
    USER_AGENT,
    liveness_path,
)


@dataclass
class LivenessResult:
    url: str
    status: int = 0  # 0 = network/transport failure
    final_url: str = ""
    redirect_chain: list[str] = field(default_factory=list)
    content_type: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


def _cache_read(url: str) -> LivenessResult | None:
    p = liveness_path(url)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return LivenessResult(**data)
    except (json.JSONDecodeError, TypeError, OSError):
        return None


def _cache_write(url: str, res: LivenessResult) -> None:
    p = liveness_path(url)
    p.write_text(json.dumps(res.__dict__), encoding="utf-8")


async def _fetch(session: aiohttp.ClientSession, url: str) -> LivenessResult:
    res = LivenessResult(url=url)
    headers = {"User-Agent": USER_AGENT, "Accept": "*/*"}
    timeout = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)
    try:
        async with session.request("HEAD", url, headers=headers, timeout=timeout, allow_redirects=True) as r:
            res.status = r.status
            res.content_type = r.headers.get("Content-Type", "")
            res.redirect_chain = [h.headers.get("Location", "") for h in r.history]
            res.final_url = str(r.url)
            if r.status in (405, 501) or not (200 <= r.status < 400):
                # HEAD not supported / not useful -> GET fallback
                async with session.request("GET", url, headers=headers, timeout=timeout, allow_redirects=True) as g:
                    res.status = g.status
                    res.content_type = g.headers.get("Content-Type", "")
                    res.redirect_chain = [h.headers.get("Location", "") for h in g.history]
                    res.final_url = str(g.url)
    except asyncio.TimeoutError:
        res.error = "timeout"
    except aiohttp.ClientError as exc:
        res.error = f"{type(exc).__name__}: {exc}"
    return res


async def check_all(urls: list[str], progress_cb=None) -> dict[str, LivenessResult]:
    """Check *urls* concurrently; return a mapping url -> LivenessResult."""
    results: dict[str, LivenessResult] = {}
    # Seed from cache.
    pending: list[str] = []
    for u in urls:
        cached = _cache_read(u)
        if cached is not None:
            results[u] = cached
        else:
            pending.append(u)

    if not pending:
        return results

    sem = asyncio.Semaphore(MAX_CONCURRENCY)
    connector = aiohttp.TCPConnector(limit=MAX_CONCURRENCY, ssl=False)
    done = 0
    total = len(pending)

    async with aiohttp.ClientSession(connector=connector) as session:
        async def worker(u: str) -> None:
            nonlocal done
            async with sem:
                r = await _fetch(session, u)
            _cache_write(u, r)
            results[u] = r
            done += 1
            if progress_cb:
                progress_cb(done, total)

        await asyncio.gather(*(worker(u) for u in pending))

    return results