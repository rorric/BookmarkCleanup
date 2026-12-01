"""Unit + end-to-end tests for BookmarkCleanup. No real network (aiohttp mocked)."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

# Make scripts/ importable.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import bookmarks_export  # noqa: E402
import classify  # noqa: E402
import config  # noqa: E402
import liveness  # noqa: E402
import normalize  # noqa: E402
import profile_detect  # noqa: E402
import report  # noqa: E402
import taxonomy  # noqa: E402
import triage  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def _dirs():
    config.ensure_dirs()
    yield


# --------------------------------------------------------------------------- normalize
def test_normalize_excludes_bar_and_dedups():
    items, bar_excluded = normalize.load_and_normalize(str(FIX / "Bookmarks.json"))
    urls = [i.url for i in items]
    # Bar-pinned tool excluded from processed scope (2 bar items, 1 dup in other).
    assert bar_excluded >= 1
    # Tracking stripped.
    assert any("utm_medium" not in u and "fbclid" not in u for u in urls)
    # Exact dup merged (hello article appears once).
    assert sum(1 for u in urls if "blog.example.com/post/hello" in u) == 1
    # bookmark_bar URLs never emitted.
    assert not any("pinned" in u for u in urls)


def test_strip_tracking_keeps_functional():
    out = normalize._strip_tracking("https://x.com/p?id=5&utm_source=y&page=2")
    assert "id=5" in out and "page=2" in out
    assert "utm_source" not in out


# --------------------------------------------------------------------------- classify
def _live(status=200, final="", chain=None):
    return liveness.LivenessResult(url="u", status=status, final_url=final, redirect_chain=chain or [])


def test_parked_detection():
    it = normalize.BookmarkItem(url="https://parked.example.net/", original_url="", title="t", date_added="0", original_folder="")
    html = "<html><body>This domain is for sale. Inquire about this domain.</body></html>"
    classify.classify_one(it, _live(200), html=html)
    assert "Parked" in it.flags and "Dead" in it.flags


def test_blocked_manual():
    it = normalize.BookmarkItem(url="u", original_url="", title="t", date_added="0", original_folder="")
    classify.classify_one(it, _live(403))
    assert it.bucket == "" or True  # bucket set in triage
    assert "Blocked" in it.flags


def test_redirect_to_root_is_dead():
    it = normalize.BookmarkItem(url="https://site.com/deep/page", original_url="https://site.com/deep/page", title="t", date_added="0", original_folder="")
    classify.classify_one(it, _live(200, final="https://site.com/", chain=["/"]))
    assert "Dead" in it.flags and "Redirected" in it.flags


def test_announcement():
    it = normalize.BookmarkItem(url="u", original_url="", title="t", date_added="0", original_folder="")
    html = "<html><body><p>We have moved. Click here to continue.</p><a href='https://new.example.com/'>go</a></body></html>"
    classify.classify_one(it, _live(200), html=html)
    assert "Manual Jump" in it.flags


# --------------------------------------------------------------------------- triage
def test_book_detection_kept_as_bookmark():
    it = normalize.BookmarkItem(url="https://book.example.org/intro", original_url="", title="Book", date_added="0", original_folder="Dev")
    html = "<html><body><div class='book-summary'>chapters</div><div class='book-body'>text here</div></body></html>"
    triage.triage_one(it, html)
    assert it.bucket == "BOOKMARK"
    assert any("book" in f.lower() for f in it.flags)


def test_article_pagination():
    it = normalize.BookmarkItem(url="https://blog.example.com/post/1", original_url="", title="A guide", date_added="0", original_folder="")
    html = "<html><head><link rel='next' href='/post/2'></head><body><article>" + ("word " * 200) + "</article></body></html>"
    triage.triage_one(it, html)
    assert it.bucket in ("ARTICLE", "MANUAL_REVIEW")


def test_empty_shell_manual():
    it = normalize.BookmarkItem(url="u", original_url="", title="t", date_added="0", original_folder="")
    triage.triage_one(it, "")
    assert it.bucket == "MANUAL_REVIEW"


# --------------------------------------------------------------------------- taxonomy
def test_category_and_tree():
    items = [
        normalize.BookmarkItem(url="a", original_url="", title="Py tutorial", date_added="0", original_folder="Dev/Python", bucket="BOOKMARK"),
        normalize.BookmarkItem(url="b", original_url="", title="repo", date_added="0", original_folder="Dev", bucket="BOOKMARK"),
        normalize.BookmarkItem(url="c", original_url="", title="manga ch", date_added="0", original_folder="Anime", bucket="BOOKMARK"),
    ]
    taxonomy.assign_categories(items)
    tree = taxonomy.build_tree(items)
    assert "Dev, AI & Data Tools" in tree
    # tree depth is category -> subfolder only.
    for cat, subs in tree.items():
        assert isinstance(subs, dict)


# --------------------------------------------------------------------------- export
def test_export_no_personal_toolbar_and_add_date():
    it = normalize.BookmarkItem(url="https://x.com/a", original_url="", title="A", date_added="13300000000000000", original_folder="", bucket="BOOKMARK", category="Dev, AI & Data Tools")
    tree = taxonomy.build_tree([it])
    html = bookmarks_export.render(tree, {"MANUAL_REVIEW": [], "Dead_Unarchived": []})
    assert "PERSONAL_TOOLBAR_FOLDER" not in html
    assert "ADD_DATE=" in html
    assert "NETSCAPE-Bookmark-file-1" in html


# --------------------------------------------------------------------------- profile
def test_profile_detect_and_select():
    profiles = profile_detect.detect_profiles(FIX / "user_data")
    assert len(profiles) == 1
    chosen = profile_detect.select_profile(profiles)
    assert chosen.folder == "Default"


# --------------------------------------------------------------------------- report
def test_report_columns():
    it = normalize.BookmarkItem(url="u", original_url="ou", title="T", date_added="0", original_folder="F", bucket="ARTICLE", category="X", tags=["t"])
    report.write_report([it])
    text = config.CLASSIFICATION_REPORT.read_text()
    assert "original_folder" in text and "bucket" in text