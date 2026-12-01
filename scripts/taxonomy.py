"""Phase 2.2 — classify by functional link nature and build a <=2-level tree.

Top level = one of the five :data:`CATEGORIES`, scored from content tokens and the
original folder path. Subfolder = the cleaned original subfolder name when it has at
least ``MIN_LINKS_PER_SUBFOLDER`` links; smaller subfolders are merged into the parent.
"""
from __future__ import annotations

from collections import defaultdict

from config import (
    CATEGORIES,
    CATEGORY_KEYWORDS,
    MAX_TREE_DEPTH,
    MIN_LINKS_PER_SUBFOLDER,
)


def _score_category(item) -> tuple[str, float]:
    hay = " ".join(
        [item.original_folder or "", item.title or "", " ".join(item.tags)]
    ).lower()
    best_cat = CATEGORIES[-1]  # default Lifestyle & Reference
    best = 0.0
    for cat, kws in CATEGORY_KEYWORDS.items():
        s = sum(1 for kw in kws if kw in hay)
        if s > best:
            best, best_cat = s, cat
    return best_cat, best


def assign_categories(items) -> None:
    for item in items:
        if item.bucket not in ("BOOKMARK", "ARTICLE"):
            continue
        cat, score = _score_category(item)
        item.category = cat
        # Matching YAML tag for ARTICLE items.
        if item.bucket == "ARTICLE":
            tag = cat.lower().replace(" & ", "-").replace(" ", "-")
            if tag not in item.tags:
                item.tags.append(tag)
        # Attach a couple of keyword tags for BOOKMARK grouping too.
        if score == 0:
            item.tags.append("reference")


def build_tree(items) -> dict:
    """Return nested dict: {category: {subfolder: [items]}} with a ''(root)' bucket.

    Subfolders with fewer than ``MIN_LINKS_PER_SUBFOLDER`` links are merged into ''.
    Depth is capped at ``MAX_TREE_DEPTH`` (category -> subfolder).
    """
    tree: dict[str, dict[str, list]] = {c: defaultdict(list) for c in CATEGORIES}
    for item in items:
        if item.bucket != "BOOKMARK" or not item.category:
            continue
        # Derive subfolder from the last path segment of the original folder.
        parts = [p for p in (item.original_folder or "").split("/") if p and p != "(root)"]
        sub = parts[-1] if parts else ""
        tree[item.category][sub].append(item)

    # Merge small subfolders into root.
    for cat, subs in tree.items():
        merged: dict[str, list] = defaultdict(list)
        for sub, its in subs.items():
            if sub and len(its) < MIN_LINKS_PER_SUBFOLDER:
                merged[""].extend(its)
            else:
                merged[sub].extend(its)
        tree[cat] = dict(merged)
    return tree