"""Phase 2.3 — write classification_report.csv, summary counts, and proposed tree.

This is the mandatory review checkpoint artifact. The orchestrator prints the summary and
exits 0 (pass 1); Phase 3 runs only after ``--approve``.
"""
from __future__ import annotations

import csv
from collections import Counter

from config import CLASSIFICATION_REPORT, path_guard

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
]


def _fmt_flags(flags: list[str]) -> str:
    return "; ".join(flags)


def write_report(items) -> None:
    path = path_guard(CLASSIFICATION_REPORT)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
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
                }
            )


def summarize(items, bar_excluded: int) -> str:
    buckets = Counter(it.bucket or "UNTRIAGED" for it in items)
    lines = []
    lines.append("=== BookmarkCleanup summary ===")
    lines.append(f"Processed links: {len(items)}")
    lines.append(f"Favorites bar items safely excluded: {bar_excluded}")
    for b in ("BOOKMARK", "ARTICLE", "MANUAL_REVIEW", "Dead_Unarchived", "UNTRIAGED"):
        if buckets.get(b):
            lines.append(f"  {b}: {buckets[b]}")
    return "\n".join(lines)


def proposed_tree_text(tree: dict) -> str:
    lines = ["=== Proposed 2-level folder tree ==="]
    for cat, subs in tree.items():
        total = sum(len(v) for v in subs.values())
        if total == 0:
            continue
        lines.append(f"{cat}/  ({total})")
        for sub, its in sorted(subs.items(), key=lambda kv: kv[0]):
            label = sub or "(root)"
            lines.append(f"    {label}/  ({len(its)})")
    return "\n".join(lines)