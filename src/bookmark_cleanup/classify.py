"""Phase 1.4 + 1.5 — parked-domain / auto-jump / announcement detection and Wayback salvage.

Consumes :class:`LivenessResult` and (optionally) fetched HTML to flag corner cases and
update working URLs. Dead links are salvaged via the Wayback Availability API with a polite
delay; a ``200`` snapshot is required (not merely ``available: true``).
"""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import quote, urlsplit

import aiohttp
from bs4 import BeautifulSoup

from .config import (
    ANNOUNCE_PHRASES,
    ANNOUNCE_WORDS,
    LOW_PARKED_WORDS,
    PARKED_HOSTS,
    PARKED_PHRASES,
    USER_AGENT,
    WAYBACK_DELAY,
    wayback_path,
)
from .liveness import LivenessResult

_META_REFRESH = re.compile(
    r"""http-equiv\s*=\s*["']?refresh["']?[^>]*content\s*=\s*["']?[^;'>]*;\s*url\s*=\s*([^"' >]+)""",
    re.IGNORECASE,
)
_JS_LOCATION = re.compile(
    r"""(?:window\.)?location(?:\.href)?\s*=\s*["']([^"']+)["']""",
    re.IGNORECASE,
)


def _host(url: str) -> str:
    return (urlsplit(url).netloc or "").lower()


def _word_count(html: str) -> int:
    try:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript"]):
            tag.decompose()
        text = soup.get_text(" ", strip=True)
        return len(text.split())
    except Exception:
        return 0


def _is_parked(url: str, html: str) -> bool:
    host = _host(url)
    if any(host == h or host.endswith("." + h) for h in PARKED_HOSTS):
        return True
    low = html.lower()
    if any(p in low for p in PARKED_PHRASES):
        # Require a low word count to avoid clobbering real pages that quote the phrase.
        return _word_count(html) < LOW_PARKED_WORDS
    return False


def _extract_jump(html: str) -> str | None:
    m = _META_REFRESH.search(html)
    if m:
        return m.group(1)
    m = _JS_LOCATION.search(html)
    if m:
        return m.group(1)
    return None


def _is_announcement(html: str) -> tuple[bool, str]:
    """Return (is_announcement, suggested_target_url)."""
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:
        return False, ""
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    low = text.lower()
    if len(text.split()) >= ANNOUNCE_WORDS:
        return False, ""
    if not any(p in low for p in ANNOUNCE_PHRASES):
        return False, ""
    links = [a.get("href") for a in soup.find_all("a", href=True)]
    if not (1 <= len(links) <= 2):
        return False, ""
    return True, links[0] if links else ""


def classify_one(
    item,
    live: LivenessResult,
    html: str = "",
    wayback_lookup=None,
) -> None:
    """Mutate *item* in place with corner-case flags / URL updates / salvage."""
    status = live.status
    item.http_status = status
    item.content_type = live.content_type
    item.final_url = live.final_url or item.url

    # ---- dead on transport / 404 / 410 -> salvage handled by caller
    if status == 0 or status in (404, 410):
        if "Dead" not in item.flags:
            item.flags.append("Dead")
        return

    # ---- 403 / 429 -> manual review (no salvage)
    if status in (403, 429):
        if "Blocked" not in item.flags:
            item.flags.append("Blocked")
        return

    # ---- parked lander (200 OK) -> dead + salvage
    if live.ok and html and _is_parked(item.url, html):
        for flag in ("Parked", "Dead"):
            if flag not in item.flags:
                item.flags.append(flag)
        return

    # ---- auto-jump: meta refresh / JS location on a 200 page
    if live.ok and html:
        target = _extract_jump(html)
        if target:
            item.flags.append("Redirected")
            item.flags.append(f"Redirected from {item.url}")
            item.flags.append("Manual Jump")
            item.final_url = target
            item.bucket = "MANUAL_REVIEW"
            return

    # ---- deep URL redirected to a generic root -> treat original as dead
    if live.redirect_chain and _redirected_to_root(item.original_url, live.final_url):
        item.flags.append("Redirected")
        item.flags.append(f"Redirected from {item.original_url}")
        item.flags.append("Dead")
        return

    # ---- announcement / manual jump page
    if live.ok and html:
        is_ann, suggested = _is_announcement(html)
        if is_ann:
            item.flags.append("Manual Jump")
            if suggested:
                item.flags.append(f"Suggested: {suggested}")
            return


def _redirected_to_root(original: str, final: str) -> bool:
    o = urlsplit(original)
    f = urlsplit(final)
    if _host(original) != _host(final):
        return False
    o_path = o.path or "/"
    f_path = f.path or "/"
    if len(o_path) <= 1:
        return False
    return f_path in ("/", "")


# --------------------------------------------------------------------------- wayback
async def fetch_wayback_with_hit(session: aiohttp.ClientSession, url: str) -> tuple[str | None, bool]:
    """Query the Availability API; return ``(snapshot_url_or_None, from_cache)``."""
    cached = wayback_path(url)
    if cached.exists():
        try:
            return json.loads(cached.read_text(encoding="utf-8")).get("url"), True
        except (json.JSONDecodeError, OSError):
            pass

    headers = {"User-Agent": USER_AGENT}

    async def _query(u: str) -> str | None:
        api = f"https://archive.org/wayback/available?url={quote(u, safe='')}"
        try:
            async with session.get(api, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status != 200:
                    return None
                data = await r.json()
        except Exception:
            return None
        snap = ((data.get("archived_snapshots") or {}).get("closest") or {})
        if snap.get("available") and snap.get("status") == "200":
            return snap.get("url")
        return None

    result = await _query(url)
    if result is None:
        base = urlsplit(url)
        stripped = base._replace(query="").geturl()
        if stripped != url:
            await asyncio.sleep(WAYBACK_DELAY)
            result = await _query(stripped)

    cached.write_text(json.dumps({"url": result}), encoding="utf-8")
    return result, False


async def fetch_wayback(session: aiohttp.ClientSession, url: str) -> str | None:
    """Query the Availability API; return a ``200`` snapshot URL or ``None``."""
    result, _ = await fetch_wayback_with_hit(session, url)
    return result
