"""Phase 2.3 — write classification_report.csv, read review overrides, and format tree.

This is the mandatory review checkpoint artifact. The orchestrator prints the summary and
exits 0 (pass 1); Phase 3 runs only after ``--approve`` (honoring any manual edits made
to ``classification_report.csv``).
"""
from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from pathlib import Path

from .config import CLASSIFICATION_REPORT, atomic_write_text, get_categories, path_guard
from .normalize import BookmarkItem

VALID_BUCKETS = {"BOOKMARK", "ARTICLE", "MANUAL_REVIEW", "Dead_Unarchived"}

COLUMNS = [
    "original_folder",
    "url",
    "final_or_wayback_url",
    "http_status",
    "flags",
    "bucket",
    "category",
    "tags",
    "title",
    "pages",
]


def _fmt_flags(flags: list[str]) -> str:
    return "; ".join(flags)


def write_report(items) -> None:
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=COLUMNS)
    writer.writeheader()
    for it in items:
        final = it.wayback_url or it.final_url or it.url
        writer.writerow(
            {
                "original_folder": it.original_folder,
                "url": it.original_url,
                "final_or_wayback_url": final,
                "http_status": it.http_status,
                "flags": _fmt_flags(it.flags),
                "bucket": it.bucket or "UNTRIAGED",
                "category": it.category,
                "tags": "; ".join(it.tags),
                "title": it.title_final or it.title,
                "pages": "; ".join(it.pages),
            }
        )
    atomic_write_text(path_guard(CLASSIFICATION_REPORT), buf.getvalue())


def apply_report_overrides(items, report_path: Path | None = None) -> int:
    """Apply manual edits from ``classification_report.csv`` back onto *items*.

    Matches rows by ``url`` (``original_url``) and updates ``bucket``, ``category``,
    ``tags``, and ``title_final`` when modified. Returns the number of overridden items.
    """
    report_path = report_path or CLASSIFICATION_REPORT
    categories = get_categories()
    if not report_path.exists():
        return 0
    by_url = {it.original_url: it for it in items}
    overridden = 0
    with report_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            it = by_url.get(row.get("url", ""))
            if not it:
                continue
            changed = False
            new_bucket = (row.get("bucket") or "").strip()
            if new_bucket not in VALID_BUCKETS:
                raise ValueError(f"invalid bucket for {it.original_url}: {new_bucket!r}")
            if new_bucket in ("BOOKMARK", "ARTICLE") and not (row.get("category") or "").strip():
                raise ValueError(f"category is required for {new_bucket} item {it.original_url}")
            if new_bucket != it.bucket:
                it.bucket = new_bucket
                changed = True
            new_cat = (row.get("category") or "").strip()
            if new_cat and new_cat not in categories:
                raise ValueError(f"invalid category for {it.original_url}: {new_cat!r}")
            if new_cat and new_cat != it.category:
                it.category = new_cat
                changed = True
            raw_tags = (row.get("tags") or "").strip()
            new_tags = [t.strip() for t in raw_tags.split(";") if t.strip()]
            if new_tags != it.tags:
                it.tags = new_tags
                changed = True
            new_title = (row.get("title") or "").strip()
            cur_title = it.title_final or it.title
            if new_title and new_title != cur_title:
                it.title_final = new_title
                changed = True
            if changed:
                overridden += 1
    return overridden


def load_items_from_report(report_path: Path | None = None) -> list[BookmarkItem]:
    """Rebuild ``BookmarkItem`` objects from the approved review CSV.

    Used by ``--approve`` to consume the review checkpoint directly without
    re-running liveness, HTML fetch, Wayback, or triage. Each row is validated
    with the same rules as :func:`apply_report_overrides`.
    """
    report_path = report_path or CLASSIFICATION_REPORT
    categories = get_categories()
    items: list[BookmarkItem] = []
    with path_guard(report_path).open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            url = (row.get("url") or "").strip()
            if not url:
                raise ValueError("review row is missing a URL")
            bucket = (row.get("bucket") or "").strip()
            if bucket not in VALID_BUCKETS:
                raise ValueError(f"invalid bucket for {url}: {bucket!r}")
            category = (row.get("category") or "").strip()
            if category and category not in categories:
                raise ValueError(f"invalid category for {url}: {category!r}")
            if bucket in ("BOOKMARK", "ARTICLE") and not category:
                raise ValueError(f"category is required for {bucket} item {url}")
            final = (row.get("final_or_wayback_url") or "").strip()
            wayback_url = final if "web.archive.org" in final else ""
            final_url = "" if wayback_url else final
            try:
                status = int((row.get("http_status") or "0").strip() or 0)
            except ValueError:
                status = 0
            flags = [f.strip() for f in (row.get("flags") or "").split(";") if f.strip()]
            tags = [t.strip() for t in (row.get("tags") or "").split(";") if t.strip()]
            title = (row.get("title") or "").strip()
            items.append(
                BookmarkItem(
                    url=final_url or wayback_url or url,
                    original_url=url,
                    title=title,
                    date_added="0",
                    original_folder=(row.get("original_folder") or "").strip(),
                    final_url=final_url,
                    http_status=status,
                    flags=flags,
                    bucket=bucket,
                    category=category,
                    tags=tags,
                    wayback_url=wayback_url,
                    title_final=title,
                    pages=[p.strip() for p in (row.get("pages") or "").split(";") if p.strip()],
                )
            )
    return items


def summarize(items, bar_excluded: int | None) -> str:
    buckets = Counter(it.bucket or "UNTRIAGED" for it in items)
    lines = [
        "=== BookmarkCleanup summary ===",
        f"Processed links: {len(items)}",
    ]
    if bar_excluded is not None:
        lines.append(f"Favorites bar items safely excluded: {bar_excluded}")
    for b in ("BOOKMARK", "ARTICLE", "MANUAL_REVIEW", "Dead_Unarchived", "UNTRIAGED"):
        if buckets.get(b):
            lines.append(f"  {b}: {buckets[b]}")
    return "\n".join(lines)


def proposed_tree_text(tree: dict) -> str:
    lines = ["=== Proposed <=3-level folder tree ==="]
    for cat, buckets in tree.items():
        total = sum(len(v) for v in buckets.values())
        if total == 0:
            continue
        lines.append(f"{cat}/  ({total})")
        # Group level-3 children under their level-2 parent for clean display.
        l2_direct: dict[str, list] = defaultdict(list)
        l3_children: dict[str, dict[str, list]] = defaultdict(dict)
        root_items = buckets.get((), [])
        if root_items:
            lines.append(f"    (root)/  ({len(root_items)})")
        for path, its in buckets.items():
            if len(path) == 1:
                l2_direct[path[0]] = its
            elif len(path) >= 2:
                l3_children[path[0]][path[1]] = its
        all_l2 = sorted(set(l2_direct) | set(l3_children))
        for l2 in all_l2:
            direct = l2_direct.get(l2, [])
            kids = l3_children.get(l2, {})
            l2_total = len(direct) + sum(len(v) for v in kids.values())
            lines.append(f"    {l2}/  ({l2_total})")
            if direct and kids:
                lines.append(f"        (root)/  ({len(direct)})")
            for l3, its in sorted(kids.items()):
                lines.append(f"        {l3}/  ({len(its)})")
    return "\n".join(lines)
