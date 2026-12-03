"""Phase 1.2 — parse other/synced only, exclude the Favorites bar, dedup, normalize.

``roots.bookmark_bar`` is *never* emitted. It is read once (read-only) to build an
exclusion set of pinned URLs so duplicates already on the bar are skipped in the
processed scope. Tracking params are stripped; exact duplicates (after canonicalization)
are merged with a deterministic tie-break (earliest ``date_added``, then first folder).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .config import (
    BOOKMARKS_WORK,
    PROTECTED_PARAMS,
    TRACKING_PARAMS,
    TRACKING_PREFIXES,
)


@dataclass
class BookmarkItem:
    url: str  # cleaned, canonical URL
    original_url: str  # as stored (pre-strip)
    title: str
    date_added: str  # original Edge value (microseconds since 1601), preserved
    original_folder: str  # full folder path within other/synced, e.g. "Dev/Python"
    # populated by later phases
    final_url: str = ""
    http_status: int = 0
    content_type: str = ""
    flags: list[str] = field(default_factory=list)
    bucket: str = ""  # BOOKMARK / ARTICLE / MANUAL_REVIEW / Dead_Unarchived
    category: str = ""
    tags: list[str] = field(default_factory=list)
    wayback_url: str = ""
    title_final: str = ""
    pages: list[str] = field(default_factory=list)  # stitched pagination URLs
    confidence: float = 1.0


def _strip_tracking(url: str) -> str:
    parts = urlsplit(url)
    kept: list[tuple[str, str]] = []
    for key, val in parse_qsl(parts.query, keep_blank_values=True):
        low = key.lower()
        if low in TRACKING_PARAMS:
            continue
        if any(low.startswith(p) for p in TRACKING_PREFIXES):
            continue
        if low in PROTECTED_PARAMS:
            kept.append((key, val))
            continue
        # Unknown params are kept (functional by default).
        kept.append((key, val))
    query = urlencode(kept, doseq=True)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _canonical(url: str) -> str:
    """Lowercase scheme/host, drop default ports and trailing slash (except root)."""
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if netloc.endswith(":80") and scheme == "http":
        netloc = netloc[:-3]
    elif netloc.endswith(":443") and scheme == "https":
        netloc = netloc[:-4]
    path = parts.path or "/"
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def _walk(node: dict, folder: str, out: list[tuple[str, str, str, str]]) -> None:
    """Collect (url, title, date_added, folder_path) from a roots entry."""
    for child in node.get("children", []) or []:
        ctype = child.get("type")
        if ctype == "url":
            out.append(
                (
                    child.get("url", ""),
                    child.get("name", ""),
                    child.get("date_added", "0"),
                    folder,
                )
            )
        elif ctype == "folder":
            name = child.get("name", "")
            sub = f"{folder}/{name}" if folder else name
            _walk(child, sub, out)


def _bar_urls(bookmarks: dict) -> set[str]:
    """Read-only scan of the Favorites bar to build an exclusion set (never emitted)."""
    urls: set[str] = set()
    bar = (bookmarks.get("roots") or {}).get("bookmark_bar") or {}
    collected: list[tuple[str, str, str, str]] = []
    _walk(bar, "", collected)
    for raw, _t, _d, _f in collected:
        urls.add(_canonical(_strip_tracking(raw)))
    return urls


def load_and_normalize(work_file: str = str(BOOKMARKS_WORK)) -> tuple[list[BookmarkItem], int]:
    """Return (items, bar_excluded_count).

    ``bar_excluded_count`` is how many processed-scope URLs were skipped because they
    are already pinned on the Favorites bar.
    """
    with open(work_file, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    roots = data.get("roots") or {}

    bar_urls = _bar_urls(data)

    raw: list[tuple[str, str, str, str]] = []
    for root_name in ("other", "synced"):
        node = roots.get(root_name) or {}
        _walk(node, "", raw)

    items: list[BookmarkItem] = []
    seen: dict[str, BookmarkItem] = {}
    bar_excluded = 0

    for url, title, date_added, folder in raw:
        if not url:
            continue
        cleaned = _strip_tracking(url)
        canon = _canonical(cleaned)
        if canon in bar_urls:
            bar_excluded += 1
            continue
        if canon in seen:
            existing = seen[canon]
            # Tie-break: earliest date_added, then first-seen folder stays.
            try:
                if int(date_added) < int(existing.date_added):
                    existing.date_added = date_added
                    existing.original_folder = folder or "(root)"
            except ValueError:
                pass
            continue
        item = BookmarkItem(
            url=cleaned,
            original_url=url,
            title=title or cleaned,
            date_added=date_added,
            original_folder=folder or "(root)",
        )
        seen[canon] = item
        items.append(item)

    return items, bar_excluded
