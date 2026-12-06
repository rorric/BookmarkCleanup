"""Phase 2.2 — classify by functional link nature and build a <=3-level tree.

Top level = one of the configured categories, scored from domain hints, original
folder path, title, and tags using word-boundary matching.
Levels 2 & 3 = cleaned original subfolder path segments (up to ``MAX_TREE_DEPTH - 1``
levels below the category). Small folders (< ``MIN_LINKS_PER_SUBFOLDER``) are merged
bottom-up into their parent folder.
"""
from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import urlsplit

from .config import (
    CATEGORY_KEYWORDS,
    DOMAIN_CATEGORY_HINTS,
    GENERIC_FOLDER_NAMES,
    MAX_TREE_DEPTH,
    MIN_LINKS_PER_SUBFOLDER,
    get_category_records,
)

_KEYWORD_RES: dict[str, list[re.Pattern[str]]] = {
    cat: [re.compile(rf"\b{re.escape(kw)}\b") for kw in kws]
    for cat, kws in CATEGORY_KEYWORDS.items()
}


def _score_category(item, category_records: tuple[tuple[str, str], ...]) -> tuple[str, float]:
    url = item.final_url or item.url or item.original_url
    host = (urlsplit(url).netloc or "").lower()
    folder_text = (item.original_folder or "").lower()
    title_text = f"{item.title or ''} {' '.join(item.tags)}".lower()

    best_cat = next(
        (name for category_id, name in category_records if category_id == "personal-life"),
        category_records[0][1],
    )
    best = 0.0

    for category_id, name in category_records:
        score = 0.0
        # Strongest signal: known domain hints.
        for dom in DOMAIN_CATEGORY_HINTS.get(category_id, ()):
            if dom in host:
                score += 4.0
                break
        # Folder path keywords (2x weight) + title/tag keywords (1x weight).
        for rx in _KEYWORD_RES.get(category_id, ()):
            if rx.search(folder_text):
                score += 2.0
            if rx.search(title_text):
                score += 1.0
        if score > best:
            best, best_cat = score, name

    return best_cat, best


def assign_categories(items) -> None:
    category_records = get_category_records()
    for item in items:
        if item.bucket not in ("BOOKMARK", "ARTICLE"):
            continue
        cat, score = _score_category(item, category_records)
        item.category = cat
        # Matching YAML tag for ARTICLE items.
        if item.bucket == "ARTICLE":
            tag = cat.lower().replace(" & ", "-").replace(" ", "-")
            if tag not in item.tags:
                item.tags.append(tag)
        if score == 0 and "reference" not in item.tags:
            item.tags.append("reference")


def _clean_folder_parts(original_folder: str) -> tuple[str, ...]:
    """Extract up to ``MAX_TREE_DEPTH - 1`` meaningful subfolder segments."""
    parts = [
        p.strip()
        for p in (original_folder or "").split("/")
        if p.strip() and p.strip().lower() not in GENERIC_FOLDER_NAMES
    ]
    max_sub_depth = max(0, MAX_TREE_DEPTH - 1)
    return tuple(parts[:max_sub_depth])


def build_tree(items) -> dict[str, dict[tuple[str, ...], list]]:
    """Return ``{category: {path_tuple: [items]}}`` with depth <= ``MAX_TREE_DEPTH``.

    ``path_tuple`` has length 0 (category root), 1 (level 2 subfolder), or 2 (level 3
    sub-subfolder). Folders with fewer than ``MIN_LINKS_PER_SUBFOLDER`` links are merged
    bottom-up: level 3 -> level 2, then level 2 -> category root ``()``.
    """
    category_records = get_category_records()
    categories = tuple(name for _, name in category_records)
    fallback = next(
        (name for category_id, name in category_records if category_id == "personal-life"),
        categories[0],
    )
    raw_tree: dict[str, dict[tuple[str, ...], list]] = {c: defaultdict(list) for c in categories}
    for item in items:
        if item.bucket != "BOOKMARK" or not item.category:
            continue
        cat = item.category if item.category in raw_tree else fallback
        sub_path = _clean_folder_parts(item.original_folder)
        raw_tree[cat][sub_path].append(item)

    tree: dict[str, dict[tuple[str, ...], list]] = {}
    for cat, buckets in raw_tree.items():
        # Step 1: merge small level-3 folders into their level-2 parent.
        level2_merged: dict[tuple[str, ...], list] = defaultdict(list)
        for path, its in buckets.items():
            if len(path) >= 2 and len(its) < MIN_LINKS_PER_SUBFOLDER:
                level2_merged[path[:-1]].extend(its)
            else:
                level2_merged[path].extend(its)

        # Step 2: merge small level-2 folders (that have no remaining level-3 children) into root.
        has_l3_children = {p[:1] for p in level2_merged if len(p) >= 2}
        final_buckets: dict[tuple[str, ...], list] = defaultdict(list)
        for path, its in level2_merged.items():
            if len(path) == 1 and len(its) < MIN_LINKS_PER_SUBFOLDER and path not in has_l3_children:
                final_buckets[()].extend(its)
            else:
                final_buckets[path].extend(its)

        tree[cat] = dict(final_buckets)

    return tree
