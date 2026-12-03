"""Phase 2.1 — triage content into BOOKMARK / ARTICLE / MANUAL_REVIEW with pagination.

Uses cached HTML (fetched from the final or wayback URL). Detects non-HTML documents
(PDFs/media), multi-chapter online books (kept as live BOOKMARKs), empty JS shells
(routed to MANUAL_REVIEW), and paginated articles (stitched into one note).
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from .config import (
    BOOK_SIGNATURES,
    DOCUMENT_CONTENT_TYPES,
    JS_SHELL_WORDS,
    MAX_PAGES,
    MEDIA_CONTENT_PREFIXES,
)

# Tokens that suggest a self-contained article rather than an app/tool.
_ARTICLE_HINTS = (
    "article", "blog", "post", "essay", "guide", "tutorial", "how to",
    "opinion", "review", "news", "story",
)
# Tokens that suggest a live app / tool / portal (BOOKMARK).
_APP_HINTS = (
    "app", "tool", "dashboard", "portal", "editor", "player", "stream",
    "download", "convert", "generator", "calculator", "viewer",
)
_LOGIN_PHRASES = (
    "authentication required",
    "login required",
    "please log in",
    "please login",
    "please sign in",
    "sign in to continue",
    "sign in to access",
    "log in to continue",
    "log in to access",
    "you must be logged in",
)

_ARTICLE_RES = [re.compile(rf"\b{re.escape(h)}\b") for h in _ARTICLE_HINTS]
_APP_RES = [re.compile(rf"\b{re.escape(h)}\b") for h in _APP_HINTS]
_LOGIN_RES = [re.compile(rf"\b{re.escape(h)}\b") for h in _LOGIN_PHRASES]


def _soup(html: str) -> BeautifulSoup | None:
    if not html:
        return None
    try:
        return BeautifulSoup(html, "html.parser")
    except Exception:
        return None


def detect_book(html: str) -> str | None:
    """Return the name of a detected book framework, or ``None``."""
    low = html.lower()
    for name, sigs in BOOK_SIGNATURES.items():
        for sig in sigs:
            if sig in low:
                return name
    return None


def _clean_text(soup: BeautifulSoup) -> str:
    """Return visible body text with scripts, styles, and chrome stripped."""
    clone = BeautifulSoup(str(soup), "html.parser")
    for tag in clone(["script", "style", "noscript", "nav", "header", "footer"]):
        tag.decompose()
    return clone.get_text(" ", strip=True)


def _is_js_shell(soup: BeautifulSoup, raw_html: str, words: int) -> bool:
    if words >= JS_SHELL_WORDS:
        return False
    low = raw_html.lower()
    if any(marker in low for marker in ('id="root"', "id='root'", 'id="app"', "id='app'", "__next_data__", "__nuxt__")):
        return True
    if words < 20 and len(soup.find_all("script")) >= 2:
        return True
    return False


def _is_login_wall(soup: BeautifulSoup, body_text: str) -> bool:
    """Detect password forms and explicit login prompts without matching site chrome."""
    if soup.find("input", attrs={"type": re.compile(r"^password$", re.I)}):
        return True
    text = body_text.lower()
    if any(rx.search(text) for rx in _LOGIN_RES):
        return True
    return len(text.split()) < JS_SHELL_WORDS and bool(
        re.search(r"\b(?:sign in|log in|login)\b", text)
    )


def find_next_link(soup: BeautifulSoup, base_url: str) -> str | None:
    """Find a ``rel="next"`` link in ``<link>`` or ``<a>`` elements."""
    for tag_name in ("link", "a"):
        el = soup.find(tag_name, rel=lambda v: v and "next" in (v if isinstance(v, list) else [v]))
        if el and el.get("href"):
            return urljoin(base_url, el["href"])
    return None


def _same_series(url_a: str, url_b: str) -> bool:
    a, b = urlsplit(url_a), urlsplit(url_b)
    if a.netloc.lower() != b.netloc.lower():
        return False
    # Strip trailing /<n> or compare directory prefix.
    pa = re.sub(r"/\d+/?$", "", a.path.rstrip("/"))
    pb = re.sub(r"/\d+/?$", "", b.path.rstrip("/"))
    return pa == pb or pb.startswith(pa) or pa.startswith(pb)


async def collect_paginated_urls(start_url: str, start_html: str, fetch_fn) -> list[str]:
    """Follow ``rel="next"`` links up to ``MAX_PAGES`` using *fetch_fn(url) -> html*."""
    pages = [start_url]
    seen = {start_url}
    current_url = start_url
    current_html = start_html

    while len(pages) < MAX_PAGES:
        soup = _soup(current_html)
        if not soup:
            break
        nxt = find_next_link(soup, current_url)
        if not nxt or nxt in seen or not _same_series(start_url, nxt):
            break
        seen.add(nxt)
        nxt_html = await fetch_fn(nxt)
        if not nxt_html:
            break
        pages.append(nxt)
        current_url = nxt
        current_html = nxt_html

    return pages


def _check_non_html(item) -> bool:
    ctype = (getattr(item, "content_type", "") or "").split(";")[0].strip().lower()
    if not ctype:
        return False
    if any(ctype.startswith(p) for p in DOCUMENT_CONTENT_TYPES):
        item.bucket = "BOOKMARK"
        item.flags.append("Document (PDF)")
        item.confidence = 0.95
        return True
    if any(ctype.startswith(p) for p in MEDIA_CONTENT_PREFIXES):
        item.bucket = "BOOKMARK"
        item.flags.append("Media")
        item.confidence = 0.9
        return True
    return False


def _triage_core(item, html: str) -> bool:
    """Run synchronous triage; returns True if pagination crawling should follow."""
    if any(f in ("Blocked", "Manual Jump") for f in item.flags):
        item.bucket = "MANUAL_REVIEW"
        item.confidence = 1.0
        return False
    if "Dead" in item.flags and not item.wayback_url:
        item.bucket = "Dead_Unarchived"
        item.confidence = 1.0
        return False
    if _check_non_html(item):
        return False

    soup = _soup(html)
    if soup is None:
        item.bucket = "MANUAL_REVIEW"
        item.flags.append("Empty")
        item.confidence = 0.9
        return False

    book = detect_book(html)
    if book:
        item.bucket = "BOOKMARK"
        item.flags.append(f"Multi-chapter book ({book})")
        item.confidence = 0.95
        return False

    body_text = _clean_text(soup)
    words = len(body_text.split())

    if _is_login_wall(soup, body_text):
        item.bucket = "MANUAL_REVIEW"
        if "Login Wall" not in item.flags:
            item.flags.append("Login Wall")
        item.confidence = 0.95
        return False

    if _is_js_shell(soup, html, words):
        item.bucket = "MANUAL_REVIEW"
        item.flags.append("JS Shell")
        item.confidence = 0.9
        return False

    base_url = item.wayback_url or item.final_url or item.url
    url_path = urlsplit(base_url).path.lower()
    title_low = (item.title or "").lower()
    hay = f"{title_low} {url_path} {body_text.lower()}"

    article_score = sum(1 for rx in _ARTICLE_RES if rx.search(hay))
    app_score = sum(1 for rx in _APP_RES if rx.search(hay))

    if article_score > app_score and words >= 150:
        item.bucket = "ARTICLE"
        item.confidence = min(0.9, 0.5 + 0.1 * (article_score - app_score))
        return True
    if app_score > article_score:
        item.bucket = "BOOKMARK"
        item.confidence = min(0.9, 0.5 + 0.1 * (app_score - article_score))
        return False

    # If rel="next" is present on a long page, treat as a paginated article.
    if words >= 150 and find_next_link(soup, base_url):
        item.bucket = "ARTICLE"
        item.confidence = 0.75
        return True

    item.bucket = "MANUAL_REVIEW"
    item.confidence = 0.4
    item.flags.append("Ambiguous triage")
    return False


def triage_one(item, html: str) -> None:
    """Synchronous triage (used by unit tests and single-page checks)."""
    should_paginate = _triage_core(item, html)
    if should_paginate:
        soup = _soup(html)
        base_url = item.wayback_url or item.final_url or item.url
        nxt = find_next_link(soup, base_url) if soup else None
        if nxt and _same_series(base_url, nxt):
            item.pages = [base_url, nxt]
            item.flags.append("Stitched 2 pages")


async def triage_with_pagination(item, html: str, fetch_fn) -> None:
    """Async triage that follows ``rel="next"`` pagination links for articles."""
    should_paginate = _triage_core(item, html)
    if should_paginate:
        base_url = item.wayback_url or item.final_url or item.url
        pages = await collect_paginated_urls(base_url, html, fetch_fn)
        if len(pages) > 1:
            item.pages = pages
            item.flags.append(f"Stitched {len(pages)} pages")
