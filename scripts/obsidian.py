"""Phase 3.1 — generate Obsidian Markdown for approved ARTICLE items.

Extracts clean main prose via trafilatura, concatenates multi-page articles with ``---``,
downloads images (using Wayback's ``im_`` raw-image modifier for archived snapshots) into
``attachments/`` and rewrites links to relative paths, and adds YAML frontmatter.
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import trafilatura
import yaml
from slugify import slugify

from config import ATTACHMENTS_DIR, OBSIDIAN_DIR, path_guard

_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")
_EXT_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/svg+xml": ".svg",
}


def _wayback_image_url(wayback_url: str, img: str) -> str:
    """Build an ``im_`` raw-image URL from a wayback snapshot URL."""
    m = re.search(r"/web/(\d+)/", wayback_url)
    if not m:
        return img
    ts = m.group(1)
    return f"https://web.archive.org/web/{ts}im_/{img}"


def _slug(title: str) -> str:
    s = slugify(title or "note")[:80] or "note"
    return s


async def _download_image(session, url: str, dest_no_ext: Path) -> str | None:
    """Download *url* to ``dest_no_ext.<ext>``; return the relative markdown path or None."""
    try:
        async with session.get(url, timeout=15) as r:
            if r.status != 200:
                return None
            ctype = r.headers.get("Content-Type", "").split(";")[0].strip()
            ext = _EXT_BY_TYPE.get(ctype, Path(urlsplit(url).path).suffix or ".img")
            dest = dest_no_ext.with_suffix(ext)
            path_guard(dest).write_bytes(await r.read())
            return f"attachments/{dest.name}"
    except Exception:
        return None


def _strip_wayback_toolbar(md: str) -> str:
    # Remove the wayback toolbar banner block if trafilatura captured it.
    md = re.sub(r"<!--\s*BEGIN WAYBACK TOOLBAR INSERT\s*.*?END WAYBACK TOOLBAR INSERT\s*-->", "", md, flags=re.S)
    md = re.sub(r"^#+\s*Wayback Machine.*$", "", md, flags=re.M)
    return md.strip()


async def build_notes(session, articles, clipped_date: str) -> list[Path]:
    """Write one ``.md`` per article; return the list of created paths."""
    path_guard(OBSIDIAN_DIR).mkdir(parents=True, exist_ok=True)
    path_guard(ATTACHMENTS_DIR).mkdir(parents=True, exist_ok=True)
    written: list[Path] = []

    for it in articles:
        source_url = it.wayback_url or it.final_url or it.url
        md_parts: list[str] = []
        for page_url in (it.pages or [source_url]):
            html = await _fetch(session, page_url)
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
        slug = _slug(it.title_final or it.title)
        body = await _rewrite_images(session, body, source_url, slug)

        title = it.title_final or it.title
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


async def _rewrite_images(session, md: str, source_url: str, slug: str) -> str:
    counter = {"i": 0}

    async def repl(m: re.Match) -> str:
        alt, src = m.group(1), m.group(2)
        absolute = urljoin(source_url, src)
        fetch_url = absolute
        if "web.archive.org" in source_url:
            fetch_url = _wayback_image_url(source_url, absolute)
        rel = await _download_image(session, fetch_url, ATTACHMENTS_DIR / f"{slug}-{counter['i']}")
        counter["i"] += 1
        if rel:
            return f"![{alt}]({rel})"
        return m.group(0)  # keep remote URL on failure

    # Process sequentially to keep index ordering deterministic.
    out = md
    for m in list(_IMG_RE.finditer(md)):
        replacement = await repl(m)
        out = out.replace(m.group(0), replacement, 1)
    return out


async def _fetch(session, url: str) -> str:
    from config import html_path

    cached = html_path(url)
    if cached.exists():
        return cached.read_text(encoding="utf-8", errors="ignore")
    try:
        async with session.get(url, timeout=20) as r:
            if r.status == 200:
                text = await r.text(errors="ignore")
                cached.write_text(text, encoding="utf-8")
                return text
    except Exception:
        pass
    return ""