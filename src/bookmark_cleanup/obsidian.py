"""Phase 3.1 — generate Obsidian Markdown for approved ARTICLE items.

Extracts clean main prose via trafilatura, concatenates multi-page articles with ``---``,
downloads images (using Wayback's ``im_`` raw-image modifier for archived snapshots) into
``attachments/`` and rewrites links to relative paths, and adds YAML frontmatter.
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import aiohttp
import trafilatura
import yaml
from slugify import slugify

from .config import ATTACHMENTS_DIR, OBSIDIAN_DIR, USER_AGENT, path_guard
from .liveness import fetch_html

_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_WAYBACK_PREFIX_RE = re.compile(r"^(?:https?://web\.archive\.org)?/web/\d+[a-z_]*/")
_EXT_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}


def _wayback_image_url(wayback_url: str, img: str) -> str:
    """Build an ``im_`` raw-image URL from a wayback snapshot URL without double-wrapping."""
    if re.match(r"^https?://web\.archive\.org/web/\d+[a-z_]*/", img):
        return img
    if re.match(r"^/web/\d+[a-z_]*/", img):
        return f"https://web.archive.org{img}"
    m = re.search(r"/web/(\d+)/", wayback_url)
    if not m:
        return img
    ts = m.group(1)
    clean_img = _WAYBACK_PREFIX_RE.sub("", img)
    return f"https://web.archive.org/web/{ts}im_/{clean_img}"


def _resolve_article_image_url(source_url: str, src: str) -> str:
    """Resolve relative images against the original URL embedded in a Wayback URL."""
    if re.match(r"^https?://web\.archive\.org/web/\d+[a-z_]*/", src):
        return src
    if re.match(r"^/web/\d+[a-z_]*/", src):
        return f"https://web.archive.org{src}"
    if not src.startswith(("http://", "https://")):
        match = re.search(r"/web/\d+[a-z_]*/(https?://.+)$", source_url)
        if match:
            return urljoin(match.group(1), src)
        return urljoin(source_url, src)
    return src


def _unique_slug(title: str, used: set[str]) -> str:
    base = slugify(title or "note")[:80] or "note"
    candidate = base
    idx = 2
    while candidate in used:
        candidate = f"{base}-{idx}"
        idx += 1
    used.add(candidate)
    return candidate


async def _download_image(session: aiohttp.ClientSession, url: str, dest_no_ext: Path) -> str | None:
    """Download *url* to ``dest_no_ext.<ext>``; return the relative markdown path or None."""
    headers = {"User-Agent": USER_AGENT}
    try:
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status != 200:
                return None
            ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
            ext = _EXT_BY_TYPE.get(ctype, Path(urlsplit(url).path).suffix or ".img")
            dest = dest_no_ext.with_suffix(ext)
            path_guard(dest).write_bytes(await r.read())
            return f"attachments/{dest.name}"
    except Exception:
        return None


def _strip_wayback_toolbar(md: str) -> str:
    md = re.sub(r"<!--\s*BEGIN WAYBACK TOOLBAR INSERT\s*.*?END WAYBACK TOOLBAR INSERT\s*-->", "", md, flags=re.S)
    md = re.sub(r"^#+\s*Wayback Machine.*$", "", md, flags=re.M)
    return md.strip()


async def build_notes(session: aiohttp.ClientSession, articles, clipped_date: str) -> list[Path]:
    """Write one ``.md`` per article; return the list of created paths."""
    path_guard(OBSIDIAN_DIR).mkdir(parents=True, exist_ok=True)
    path_guard(ATTACHMENTS_DIR).mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    used_slugs: set[str] = set()

    for it in articles:
        source_url = it.wayback_url or it.final_url or it.url
        md_parts: list[str] = []
        for page_url in (it.pages or [source_url]):
            html = await fetch_html(session, page_url)
            if not html:
                continue
            md = trafilatura.extract(
                html,
                output_format="markdown",
                include_links=True,
                include_images=True,
                favor_recall=True,
            ) or ""
            md_parts.append(_strip_wayback_toolbar(md))

        body = "\n\n---\n\n".join(p for p in md_parts if p)
        title = it.title_final or it.title
        slug = _unique_slug(title, used_slugs)
        body = await _rewrite_images(session, body, source_url, slug)

        frontmatter = yaml.safe_dump(
            {
                "title": title,
                "source": it.original_url,
                "wayback_url": it.wayback_url,
                "clipped_date": clipped_date,
                "original_folder": it.original_folder,
                "tags": it.tags,
            },
            allow_unicode=True,
            sort_keys=False,
        )
        note = f"---\n{frontmatter}---\n\n# {title}\n\n{body}\n"
        out = path_guard(OBSIDIAN_DIR / f"{slug}.md")
        out.write_text(note, encoding="utf-8")
        written.append(out)

    return written


async def _rewrite_images(session: aiohttp.ClientSession, md: str, source_url: str, slug: str) -> str:
    parts: list[str] = []
    last_end = 0
    idx = 0

    for m in _IMG_RE.finditer(md):
        parts.append(md[last_end:m.start()])
        alt, src = m.group(1), m.group(2).strip()
        if src.startswith("data:"):
            parts.append(m.group(0))
        else:
            absolute = _resolve_article_image_url(source_url, src)
            fetch_url = _wayback_image_url(source_url, absolute) if "web.archive.org" in source_url else absolute
            rel = await _download_image(session, fetch_url, ATTACHMENTS_DIR / f"{slug}-{idx}")
            idx += 1
            parts.append(f"![{alt}]({rel})" if rel else m.group(0))
        last_end = m.end()

    parts.append(md[last_end:])
    return "".join(parts)
