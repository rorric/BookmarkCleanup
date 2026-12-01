"""Phase 2.1 — triage content into BOOKMARK / ARTICLE / MANUAL_REVIEW with pagination.

Uses cached HTML (fetched from the final or wayback URL). Detects multi-chapter online
books (kept as live BOOKMARKs) and paginated articles (stitched into one note). Low
confidence between BOOKMARK and ARTICLE routes to MANUAL_REVIEW.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from config import BOOK_SIGNATURES, MAX_PAGES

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


def _word_count(soup: BeautifulSoup) -> int:
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer"]):
        tag.decompose()
    return len(soup.get_text(" ", strip=True).split())


def find_next_link(soup: BeautifulSoup, base_url: str) -> str | None:
    link = soup.find("link", rel=lambda v: v and "next" in (v if isinstance(v, list) else [v]))
    if link and link.get("href"):
        return urljoin(base_url, link["href"])
    return None


def find_sequential_pages(item_url: str, html: str) -> list[str]:
    """Return up to MAX_PAGES sequential page URLs sharing the same slug.

    Driven primarily by ``<link rel="next">``. The ``/N/`` heuristic only fires when a
    next link was found (confirming the page is part of a paginated series), so apps and
    single-page tools are not falsely flagged as stitched.
    """
    soup = _soup(html)
    if not soup:
        return []
    nxt = find_next_link(soup, item_url)
    if not nxt:
        return []
    pages: list[str] = [item_url, nxt]
    # Continue the same-slug pattern from the next link.
    parts = urlsplit(nxt)
    base = parts._replace(query="").geturl().rstrip("/")
    # Strip a trailing /<n> to get the series base.
    base = re.sub(r"/\d+$", "", base)
    for n in range(2, MAX_PAGES + 1):
        candidate = f"{base}/{n}/"
        if candidate not in pages:
            pages.append(candidate)
    return pages[:MAX_PAGES]


def triage_one(item, html: str) -> None:
    """Mutate *item* with a triage bucket, category hints, tags, pages, confidence."""
    # MANUAL_REVIEW from earlier phases wins.
    if any(f in ("Blocked", "Manual Jump") for f in item.flags):
        item.bucket = "MANUAL_REVIEW"
        item.confidence = 1.0
        return
    if "Dead" in item.flags and not item.wayback_url:
        item.bucket = "Dead_Unarchived"
        item.confidence = 1.0
        return

    soup = _soup(html)
    if soup is None:
        # Empty JS shell / no content -> manual.
        item.bucket = "MANUAL_REVIEW"
        item.flags.append("Empty")
        item.confidence = 0.9
        return

    book = detect_book(html)
    if book:
        item.bucket = "BOOKMARK"
        item.flags.append(f"Multi-chapter book ({book})")
        item.confidence = 0.95
        return

    words = _word_count(soup)
    low = html.lower()
    title_low = (item.title or "").lower()

    article_score = sum(1 for h in _ARTICLE_HINTS if h in low or h in title_low)
    app_score = sum(1 for h in _APP_HINTS if h in low or h in title_low)

    # Sequential pagination strongly implies an article to stitch.
    pages = find_sequential_pages(item.url, html)
    if len(pages) > 1:
        item.pages = pages
        item.flags.append(f"Stitched {len(pages)} pages")

    if article_score > app_score and words >= 150:
        item.bucket = "ARTICLE"
        item.confidence = min(0.9, 0.5 + 0.1 * (article_score - app_score))
    elif app_score > article_score:
        item.bucket = "BOOKMARK"
        item.confidence = min(0.9, 0.5 + 0.1 * (app_score - article_score))
    else:
        # Ambiguous -> manual review.
        item.bucket = "MANUAL_REVIEW"
        item.confidence = 0.4
        item.flags.append("Ambiguous triage")