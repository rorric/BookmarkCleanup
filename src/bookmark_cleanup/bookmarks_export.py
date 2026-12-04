"""Phase 3.2 — export cleaned BOOKMARK hierarchy (+ MANUAL_REVIEW, Dead_Unarchived)
into valid Netscape Bookmark HTML, without any ``PERSONAL_TOOLBAR_FOLDER`` attribute.

Supports up to 3 folder levels (Category -> Subfolder -> Sub-subfolder), uses
``wayback_url`` for salvaged dead links, and converts ``date_added`` (Edge microseconds
since 1601-01-01) to Unix seconds for ``ADD_DATE``.
"""
from __future__ import annotations

from collections import defaultdict
from html import escape

from .config import BOOKMARKS_CLEAN_HTML, atomic_write_text, path_guard

# Edge/Chrome epoch offset: 1601-01-01 -> 1970-01-01, in seconds.
_EDGE_EPOCH_OFFSET = 11644473600


def _add_date(edge_value: str) -> str:
    try:
        unix = int(int(edge_value) / 1_000_000 - _EDGE_EPOCH_OFFSET)
        return str(max(0, unix))
    except (ValueError, TypeError):
        return "0"


def _folder(name: str, children_html: str, indent: int) -> str:
    pad = "    " * indent
    return (
        f"{pad}<DT><H3>{escape(name)}</H3>\n"
        f"{pad}<DL><p>\n"
        f"{children_html}"
        f"{pad}</DL><p>\n"
    )


def _link(item, indent: int) -> str:
    pad = "    " * indent
    url = escape(item.wayback_url or item.final_url or item.url, quote=True)
    title = escape(item.title_final or item.title)
    return f'{pad}<DT><A HREF="{url}" ADD_DATE="{_add_date(item.date_added)}">{title}</A>\n'


def render(tree: dict, extra_buckets: dict[str, list]) -> str:
    """Render the full Netscape HTML document.

    ``tree`` is the <=3-level BOOKMARK category tree; ``extra_buckets`` maps folder
    name -> items (e.g. MANUAL_REVIEW, Dead_Unarchived).
    """
    parts = [
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>\n",
        "<!-- This is an automatically generated file.\n"
        "     It will be read and overwritten.\n"
        "     DO NOT EDIT! -->\n",
        "<META HTTP-EQUIV=\"Content-Type\" CONTENT=\"text/html; charset=UTF-8\">\n",
        "<TITLE>Bookmarks</TITLE>\n",
        "<H1>Bookmarks</H1>\n",
        "<DL><p>\n",
    ]

    for cat, buckets in tree.items():
        if not buckets or sum(len(v) for v in buckets.values()) == 0:
            continue
        inner_parts: list[str] = []
        # Level-1 category root items
        for it in buckets.get((), []):
            inner_parts.append(_link(it, 2))

        l2_direct: dict[str, list] = defaultdict(list)
        l3_children: dict[str, dict[str, list]] = defaultdict(dict)
        for path, its in buckets.items():
            if len(path) == 1:
                l2_direct[path[0]] = its
            elif len(path) >= 2:
                l3_children[path[0]][path[1]] = its

        for l2 in sorted(set(l2_direct) | set(l3_children)):
            l2_inner: list[str] = [
                _link(it, 3) for it in l2_direct.get(l2, [])
            ]
            for l3, its in sorted(l3_children.get(l2, {}).items()):
                l3_html = "".join(_link(it, 4) for it in its)
                l2_inner.append(_folder(l3, l3_html, 3))
            inner_parts.append(_folder(l2, "".join(l2_inner), 2))

        parts.append(_folder(cat, "".join(inner_parts), 1))

    for name, items in extra_buckets.items():
        if not items:
            continue
        inner = "".join(_link(i, 2) for i in items)
        parts.append(_folder(name, inner, 1))

    parts.append("</DL><p>\n")
    html = "".join(parts)
    atomic_write_text(path_guard(BOOKMARKS_CLEAN_HTML), html)
    return html
