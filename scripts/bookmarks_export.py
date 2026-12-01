"""Phase 3.2 — export cleaned BOOKMARK hierarchy (+ MANUAL_REVIEW, Dead_Unarchived)
into valid Netscape Bookmark HTML, without any ``PERSONAL_TOOLBAR_FOLDER`` attribute.

``date_added`` (Edge microseconds since 1601-01-01) is converted to Unix seconds for the
Netscape ``ADD_DATE`` attribute.
"""
from __future__ import annotations

from html import escape

from config import BOOKMARKS_CLEAN_HTML, path_guard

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
    url = escape(item.final_url or item.url, quote=True)
    title = escape(item.title_final or item.title)
    return f'{pad}<DT><A HREF="{url}" ADD_DATE="{_add_date(item.date_added)}">{title}</A>\n'


def render(tree: dict, extra_buckets: dict[str, list]) -> str:
    """Render the full Netscape HTML document.

    ``tree`` is the BOOKMARK category tree; ``extra_buckets`` maps folder name -> items
    (e.g. MANUAL_REVIEW, Dead_Unarchived).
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

    for cat, subs in tree.items():
        if not subs:
            continue
        inner = ""
        for sub, items in sorted(subs.items(), key=lambda kv: kv[0]):
            if sub:
                inner += _folder(sub, "".join(_link(i, 3) for i in items), 2)
            else:
                inner += "".join(_link(i, 2) for i in items)
        parts.append(_folder(cat, inner, 1))

    for name, items in extra_buckets.items():
        if not items:
            continue
        inner = "".join(_link(i, 2) for i in items)
        parts.append(_folder(name, inner, 1))

    parts.append("</DL><p>\n")
    html = "".join(parts)
    path_guard(BOOKMARKS_CLEAN_HTML).write_text(html, encoding="utf-8")
    return html