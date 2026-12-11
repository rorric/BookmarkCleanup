"""Unit + end-to-end tests for BookmarkCleanup. No real network (aiohttp mocked)."""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

import pytest

from bookmark_cleanup import (
    bookmarks_export,
    classify,
    cli,
    config,
    liveness,
    normalize,
    obsidian,
    profile_detect,
    review,
    report,
    taxonomy,
    triage,
)

FIX = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(autouse=True)
def _dirs():
    config.ensure_dirs()
    yield


# --------------------------------------------------------------------------- normalize
def test_normalize_excludes_bar_and_dedups():
    items, bar_excluded = normalize.load_and_normalize(str(FIX / "Bookmarks.json"))
    urls = [i.url for i in items]
    assert bar_excluded >= 1
    assert any("utm_medium" not in u and "fbclid" not in u for u in urls)
    assert sum(1 for u in urls if "blog.example.com/post/hello" in u) == 1
    assert not any("pinned" in u for u in urls)


def test_strip_tracking_keeps_functional():
    out = normalize._strip_tracking("https://x.com/p?id=5&utm_source=y&page=2")
    assert "id=5" in out and "page=2" in out
    assert "utm_source" not in out


# --------------------------------------------------------------------------- classify
def _live(status=200, final="", chain=None, content_type="text/html"):
    return liveness.LivenessResult(
        url="u", status=status, final_url=final, redirect_chain=chain or [], content_type=content_type
    )


def test_parked_detection():
    it = normalize.BookmarkItem(url="https://parked.example.net/", original_url="", title="t", date_added="0", original_folder="")
    html = "<html><body>This domain is for sale. Inquire about this domain.</body></html>"
    classify.classify_one(it, _live(200), html=html)
    assert "Parked" in it.flags and "Dead" in it.flags


def test_blocked_manual():
    it = normalize.BookmarkItem(url="u", original_url="", title="t", date_added="0", original_folder="")
    classify.classify_one(it, _live(403))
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


def test_meta_jump_requires_manual_review():
    it = normalize.BookmarkItem(
        url="https://site.example.com/old",
        original_url="https://site.example.com/old",
        title="Old page",
        date_added="0",
        original_folder="",
    )
    classify.classify_one(
        it,
        _live(200),
        html='<html><head><meta http-equiv="refresh" content="0;url=https://new.example.com/"></head></html>',
    )
    assert it.bucket == "MANUAL_REVIEW"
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
    assert it.bucket == "ARTICLE"
    assert len(it.pages) == 2


def test_empty_and_js_shell_manual():
    it = normalize.BookmarkItem(url="u", original_url="", title="t", date_added="0", original_folder="")
    triage.triage_one(it, "")
    assert it.bucket == "MANUAL_REVIEW"

    spa = normalize.BookmarkItem(url="https://app.example.com/", original_url="", title="SPA", date_added="0", original_folder="")
    triage.triage_one(spa, "<html><body><div id='root'></div><script src='a.js'></script></body></html>")
    assert spa.bucket == "MANUAL_REVIEW"
    assert "JS Shell" in spa.flags


def test_login_form_is_manual_review_even_with_substantial_text():
    it = normalize.BookmarkItem(
        url="https://accounts.example.com/signin",
        original_url="https://accounts.example.com/signin",
        title="Account",
        date_added="0",
        original_folder="Accounts",
    )
    html = (
        "<html><body><form><input type='password'></form>"
        "<p>" + ("This page describes account services and support options. " * 12) + "</p>"
        "</body></html>"
    )
    triage.triage_one(it, html)
    assert it.bucket == "MANUAL_REVIEW"
    assert "Login Wall" in it.flags


def test_pdf_routed_to_bookmark():
    it = normalize.BookmarkItem(
        url="https://arxiv.org/pdf/2401.00001.pdf",
        original_url="",
        title="Paper PDF",
        date_added="0",
        original_folder="Research",
        content_type="application/pdf",
    )
    triage.triage_one(it, "%PDF-1.4 binary")
    assert it.bucket == "BOOKMARK"
    assert "Document (PDF)" in it.flags


# --------------------------------------------------------------------------- taxonomy (<= 3 levels)
def test_category_and_3_level_tree_merging():
    # 5 items in Python/Async -> kept as 3-level (Build & Create -> Python -> Async)
    items = [
        normalize.BookmarkItem(
            url=f"https://github.com/u/async-{i}",
            original_url="",
            title=f"Async {i}",
            date_added="0",
            original_folder="Python/Async",
            bucket="BOOKMARK",
        )
        for i in range(5)
    ]
    # 2 items in Python/Small -> merged up into Python (level 2)
    items += [
        normalize.BookmarkItem(
            url=f"https://github.com/u/small-{i}",
            original_url="",
            title=f"Small {i}",
            date_added="0",
            original_folder="Python/Small",
            bucket="BOOKMARK",
        )
        for i in range(2)
    ]
    # 1 item in Anime/Tiny -> merged up into Media & Entertainment root ()
    items.append(
        normalize.BookmarkItem(
            url="https://mangadex.org/title/1",
            original_url="",
            title="Manga",
            date_added="0",
            original_folder="Anime/Tiny",
            bucket="BOOKMARK",
        )
    )

    taxonomy.assign_categories(items)
    tree = taxonomy.build_tree(items)

    dev_tree = tree["Build & Create"]
    assert ("Python", "Async") in dev_tree and len(dev_tree[("Python", "Async")]) == 5
    assert ("Python",) in dev_tree and len(dev_tree[("Python",)]) == 2
    assert ("Python", "Small") not in dev_tree

    anime_tree = tree["Media & Entertainment"]
    assert () in anime_tree and len(anime_tree[()]) == 1
    assert ("Anime", "Tiny") not in anime_tree


def test_word_boundary_no_false_ai_match():
    it = normalize.BookmarkItem(
        url="https://example.com/email-tips",
        original_url="",
        title="Email maintenance guide",
        date_added="0",
        original_folder="Life",
        bucket="BOOKMARK",
    )
    taxonomy.assign_categories([it])
    assert it.category == "Personal Life"


def test_custom_categories_persist_and_validate(monkeypatch):
    settings_path = config.path_guard(config.OUTPUT_DIR / "test-categories.json")
    settings_path.unlink(missing_ok=True)
    monkeypatch.setattr(config, "CATEGORY_SETTINGS", settings_path)
    try:
        assert config.get_categories() == (
            "Learn & Research",
            "Build & Create",
            "Tools & Productivity",
            "Read & Reference",
            "Media & Entertainment",
            "Communities & Communication",
            "Personal Life",
        )
        custom = list(config.DEFAULT_CATEGORY_RECORDS) + [
            ("custom-home-projects", "Home Projects")
        ]
        saved = config.save_category_records(
            [{"id": category_id, "name": name} for category_id, name in custom]
        )
        assert config.get_category_records() == saved
        assert config.get_categories()[-1] == "Home Projects"
        with pytest.raises(ValueError, match="duplicate category"):
            config.save_category_records(
                [{"id": category_id, "name": name} for category_id, name in custom]
                + [{"id": "another-id", "name": "home projects"}]
            )
        renamed = [
            {"id": category_id, "name": "Shows & Fiction" if category_id == "media-entertainment" else name}
            for category_id, name in saved
        ]
        config.save_category_records(renamed)
        item = normalize.BookmarkItem(
            url="https://mangadex.org/title/1",
            original_url="",
            title="Manga",
            date_added="0",
            original_folder="",
            bucket="BOOKMARK",
        )
        taxonomy.assign_categories([item])
        assert item.category == "Shows & Fiction"
    finally:
        settings_path.unlink(missing_ok=True)


# --------------------------------------------------------------------------- export & obsidian
def test_export_uses_wayback_and_3_levels():
    it = normalize.BookmarkItem(
        url="https://dead.example.com/doc",
        original_url="https://dead.example.com/doc",
        title="Doc",
        title_final="[Archived] Doc",
        wayback_url="https://web.archive.org/web/20230101000000/https://dead.example.com/doc",
        date_added="13300000000000000",
        original_folder="Dev/Python/Async",
        bucket="BOOKMARK",
        category="Build & Create",
    )
    tree = {"Build & Create": {("Python", "Async"): [it]}}
    html = bookmarks_export.render(tree, {"MANUAL_REVIEW": [], "Dead_Unarchived": []})
    assert "PERSONAL_TOOLBAR_FOLDER" not in html
    assert "https://web.archive.org/web/20230101000000/https://dead.example.com/doc" in html
    assert "<H3>Python</H3>" in html and "<H3>Async</H3>" in html


def test_wayback_image_url_no_double_wrap():
    wb = "https://web.archive.org/web/20230501120000/https://blog.example.com/p"
    already = "https://web.archive.org/web/20230501120000im_/https://blog.example.com/a.png"
    assert obsidian._wayback_image_url(wb, already) == already


def test_unique_slug_disambiguation():
    used: set[str] = set()
    assert obsidian._unique_slug("Same Title", used) == "same-title"
    assert obsidian._unique_slug("Same Title", used) == "same-title-2"
    assert obsidian._unique_slug("Same Title", used) == "same-title-3"


# --------------------------------------------------------------------------- profile & report
def test_profile_detect_and_select():
    profiles = profile_detect.detect_profiles(FIX / "user_data")
    assert len(profiles) == 1
    chosen = profile_detect.select_profile(profiles)
    assert chosen.folder == "Default"


def test_profile_preview_uses_importable_roots_and_recent_additions(tmp_path):
    profile_dir = tmp_path / "User Data" / "Profile 1"
    profile_dir.mkdir(parents=True)
    (profile_dir / "Preferences").write_text(
        json.dumps({"profile": {"name": "Preview profile"}}), encoding="utf-8"
    )
    base_date = 13253760000000000
    bookmarks = {
        "roots": {
            "bookmark_bar": {
                "type": "folder",
                "children": [{
                    "type": "url", "name": "Favorites bar only",
                    "url": "https://example.com/bar", "date_added": str(base_date + 100),
                }],
            },
            "other": {
                "type": "folder",
                "children": [
                    {
                        "type": "url", "name": f"Bookmark {i}",
                        "url": f"https://example.com/{i}", "date_added": str(base_date + i),
                    }
                    for i in range(12)
                ],
            },
            "synced": {
                "type": "folder",
                "children": [{
                    "type": "url", "name": "Synced bookmark",
                    "url": "https://example.com/synced", "date_added": str(base_date + 12),
                }],
            },
        }
    }
    (profile_dir / "Bookmarks").write_text(json.dumps(bookmarks), encoding="utf-8")

    profile = profile_detect.detect_profiles(profile_dir.parent)[0]
    preview = profile_detect.profile_preview(profile_dir.parent, profile)

    assert profile.bookmark_count == preview["bookmark_count"] == 13
    assert len(preview["recent_bookmarks"]) == 8
    assert preview["recent_bookmarks"][0]["title"] == "Synced bookmark"
    assert preview["recent_bookmarks"][-1]["title"] == "Bookmark 5"
    assert all("bar" not in item["url"] for item in preview["recent_bookmarks"])


def test_profile_picker_api_returns_profiles_and_preview(tmp_path, monkeypatch):
    profile_dir = tmp_path / "User Data" / "Default"
    profile_dir.mkdir(parents=True)
    (profile_dir / "Preferences").write_text("{}", encoding="utf-8")
    (profile_dir / "Bookmarks").write_text(json.dumps({
        "roots": {
            "other": {
                "type": "folder",
                "children": [{
                    "type": "url", "name": "Recent",
                    "url": "https://example.com/recent", "date_added": "13253760000000000",
                }],
            },
            "synced": {"type": "folder", "children": []},
            "bookmark_bar": {
                "type": "folder",
                "children": [{
                    "type": "url", "name": "Do not preview",
                    "url": "https://example.com/bar", "date_added": "13253760000000001",
                }],
            },
        }
    }), encoding="utf-8")
    report_path = config.path_guard(config.OUTPUT_DIR / "test-profile-picker-run-report.csv")
    report_path.unlink(missing_ok=True)
    monkeypatch.setattr(config, "CLASSIFICATION_REPORT", report_path)
    selected_profiles = []
    audit_started = threading.Event()

    def run_selected_profile(folder):
        selected_profiles.append(folder)
        audit_started.set()
        return 0

    handler = review._profile_review_handler(profile_dir.parent, run_selected_profile)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    try:
        with urlopen(base_url) as response:
            page = response.read().decode("utf-8")
        with urlopen(f"{base_url}/api/profiles") as response:
            profiles = json.load(response)["profiles"]
        with urlopen(f"{base_url}/api/profile-preview?folder=Default") as response:
            preview = json.load(response)
        request = Request(
            f"{base_url}/api/profile-run",
            data=json.dumps({"profile": "Default"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            started = json.load(response)
        assert started["started"]
        assert audit_started.wait(timeout=5)

        assert "Select an Edge profile" in page
        assert "aria-pressed" in page
        assert profiles[0]["folder"] == "Default"
        assert preview["bookmark_count"] == 1
        assert preview["recent_bookmarks"][0]["title"] == "Recent"
        assert selected_profiles == ["Default"]
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        report_path.unlink(missing_ok=True)


def test_review_without_report_opens_profile_picker(monkeypatch, tmp_path):
    report_path = config.path_guard(config.OUTPUT_DIR / "test-profile-picker-report.csv")
    report_path.unlink(missing_ok=True)
    monkeypatch.setattr(config, "CLASSIFICATION_REPORT", report_path)
    started = {}
    monkeypatch.setattr(
        review,
        "start_profile_review_server",
        lambda edge, run_profile: started.update(edge=edge, run_profile=run_profile),
    )

    result = cli.main(["--review", "--edge-data-dir", str(tmp_path)])

    assert result == 0
    assert started["edge"] == tmp_path
    assert callable(started["run_profile"])


def test_report_columns_and_overrides():
    it = normalize.BookmarkItem(
        url="https://u.example.com",
        original_url="https://u.example.com",
        title="T",
        date_added="0",
        original_folder="F",
        bucket="MANUAL_REVIEW",
        category="Personal Life",
        tags=["t"],
    )
    report.write_report([it])
    text = config.CLASSIFICATION_REPORT.read_text(encoding="utf-8")
    assert "original_folder" in text and "bucket" in text

    # Simulate user editing bucket & category in CSV (properly quoted for comma).
    edited = text.replace("MANUAL_REVIEW", "BOOKMARK").replace("Personal Life", '"Build & Create"')
    config.CLASSIFICATION_REPORT.write_text(edited, encoding="utf-8")
    count = report.apply_report_overrides([it])
    assert count == 1
    assert it.bucket == "BOOKMARK"
    assert it.category == "Build & Create"


def test_report_rejects_invalid_review_values():
    it = normalize.BookmarkItem(
        url="https://review.example.com",
        original_url="https://review.example.com",
        title="Review",
        date_added="0",
        original_folder="Review",
        bucket="MANUAL_REVIEW",
    )
    report_path = config.path_guard(config.OUTPUT_DIR / "invalid-review-test.csv")
    report.write_report([it])
    report_path.write_text(config.CLASSIFICATION_REPORT.read_text(encoding="utf-8"), encoding="utf-8")
    invalid = report_path.read_text(encoding="utf-8").replace("MANUAL_REVIEW", "UNKNOWN")
    report_path.write_text(invalid, encoding="utf-8")
    with pytest.raises(ValueError, match="invalid bucket"):
        report.apply_report_overrides([it], report_path=report_path)
    report_path.unlink()


def test_review_prioritizes_manual_review_stably():
    rows = [
        {"url": "bookmark", "bucket": "BOOKMARK"},
        {"url": "manual-1", "bucket": "MANUAL_REVIEW"},
        {"url": "article", "bucket": "ARTICLE"},
        {"url": "manual-2", "bucket": "MANUAL_REVIEW"},
    ]
    assert [row["url"] for row in review.review_order(rows)] == [
        "manual-1", "manual-2", "bookmark", "article"
    ]


def test_review_uses_pill_controls_instead_of_dropdowns():
    assert 'id="filter" class="pill-group compact"' in review._PAGE
    assert 'id="bulk" class="pill-group compact"' in review._PAGE
    assert 'pills("bucket",BUCKETS,r.bucket,"compact")' in review._PAGE
    assert 'pills("category",["",...categories],r.category,"category-pills")' in review._PAGE
    assert 'data-field="${esc(field)}"' in review._PAGE
    assert '<select data-field="category">' not in review._PAGE
    assert '<select data-field="bucket">' not in review._PAGE


def test_review_preserves_noneditable_csv_columns():
    item = normalize.BookmarkItem(
        url="https://review.example.com/item",
        original_url="https://review.example.com/item",
        title="Original title",
        date_added="0",
        original_folder="Original folder",
        final_url="https://review.example.com/final",
        http_status=403,
        flags=["Blocked"],
        bucket="MANUAL_REVIEW",
        tags=["original-tag"],
    )
    report.write_report([item])
    submitted = {
        "original_folder": "Tampered folder",
        "url": item.original_url,
        "final_or_wayback_url": "https://attacker.example/",
        "http_status": "200",
        "flags": "Tampered",
        "bucket": "BOOKMARK",
        "category": "Tools & Productivity",
        "tags": "new-tag",
        "title": "New title",
    }

    saved, errors = review.save_report([submitted])
    assert saved == 1
    assert not errors
    result = review.read_report()[0]
    assert result["original_folder"] == "Original folder"
    assert result["final_or_wayback_url"] == "https://review.example.com/final"
    assert result["http_status"] == "403"
    assert result["flags"] == "Blocked"
    assert result["bucket"] == "BOOKMARK"
    assert result["category"] == "Tools & Productivity"
    assert result["tags"] == "new-tag"
    assert result["title"] == "New title"


def test_review_rejects_missing_rows_and_missing_category():
    items = [
        normalize.BookmarkItem(
            url=f"https://review.example.com/{name}",
            original_url=f"https://review.example.com/{name}",
            title=name,
            date_added="0",
            original_folder="Review",
            bucket="MANUAL_REVIEW",
        )
        for name in ("one", "two")
    ]
    report.write_report(items)
    saved, errors = review.save_report([
        {
            "url": items[0].original_url,
            "bucket": "BOOKMARK",
            "category": "",
            "title": "one",
        }
    ])
    assert saved == 0
    assert errors == ["Review submission must contain every report row exactly once."]

    rows = review.read_report()
    rows[0]["bucket"] = "BOOKMARK"
    rows[0]["category"] = ""
    saved, errors = review.save_report(rows)
    assert saved == 0
    assert any("choose a category" in error for error in errors)


def test_review_rejects_non_string_url():
    item = normalize.BookmarkItem(
        url="https://review.example.com/item",
        original_url="https://review.example.com/item",
        title="Review",
        date_added="0",
        original_folder="Review",
        bucket="MANUAL_REVIEW",
    )
    report.write_report([item])
    saved, errors = review.save_report([{"url": 1}])
    assert saved == 0
    assert errors == ["Every review row must contain a string URL."]


def test_category_removal_requires_reassignment(monkeypatch):
    settings_path = config.path_guard(config.OUTPUT_DIR / "test-category-settings.json")
    report_path = config.path_guard(config.OUTPUT_DIR / "test-category-report.csv")
    settings_path.unlink(missing_ok=True)
    report_path.unlink(missing_ok=True)
    monkeypatch.setattr(config, "CATEGORY_SETTINGS", settings_path)
    monkeypatch.setattr(report, "CLASSIFICATION_REPORT", report_path)
    try:
        config.save_category_records([
            {"id": category_id, "name": name}
            for category_id, name in config.DEFAULT_CATEGORY_RECORDS
        ])
        item = normalize.BookmarkItem(
            url="https://review.example.com/category",
            original_url="https://review.example.com/category",
            title="Category test",
            date_added="0",
            original_folder="Review",
            bucket="BOOKMARK",
            category="Learn & Research",
        )
        report.write_report([item])
        revision = config.categories_revision()
        proposed = [
            {"id": category_id, "name": name}
            for category_id, name in config.DEFAULT_CATEGORY_RECORDS
            if name != "Learn & Research"
        ]
        saved, errors = review.save_categories(proposed, revision, report_path)
        assert not saved
        assert "Learn & Research" in errors[0]
        assert "Reassign" in errors[0]

        item.category = "Build & Create"
        report.write_report([item])
        saved, errors = review.save_categories(proposed, revision, report_path)
        assert not errors
        assert all(name != "Learn & Research" for _, name in saved)
    finally:
        settings_path.unlink(missing_ok=True)
        report_path.unlink(missing_ok=True)


def test_category_api_persists_user_additions(monkeypatch):
    settings_path = config.path_guard(config.OUTPUT_DIR / "test-category-api.json")
    settings_path.unlink(missing_ok=True)
    monkeypatch.setattr(config, "CATEGORY_SETTINGS", settings_path)
    server = ThreadingHTTPServer(("127.0.0.1", 0), review._ReviewHandler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/categories"
    try:
        with urlopen(url) as response:
            initial = json.load(response)
        assert [row["name"] for row in initial["categories"]] == list(config.DEFAULT_CATEGORIES)

        updated = initial["categories"] + [{"id": "custom-home-projects", "name": "Home Projects"}]
        request = Request(
            url,
            data=json.dumps({"revision": initial["revision"], "categories": updated}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(request) as response:
            saved = json.load(response)
        assert saved["saved"]
        assert saved["categories"][-1]["name"] == "Home Projects"
        assert config.get_categories()[-1] == "Home Projects"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
        settings_path.unlink(missing_ok=True)


def test_relative_wayback_image_resolution():
    snapshot = "https://web.archive.org/web/20230501120000/https://blog.example.com/post/page"
    assert obsidian._resolve_article_image_url(snapshot, "../images/a.png") == (
        "https://blog.example.com/images/a.png"
    )


def test_review_revision_conflict_preserves_current_save():
    item = normalize.BookmarkItem(
        url="https://review.example.com/revision",
        original_url="https://review.example.com/revision",
        title="Original",
        date_added="0",
        original_folder="Review",
        bucket="MANUAL_REVIEW",
        category="",
    )
    report.write_report([item])
    revision = review.report_revision()
    submitted = {
        "url": item.original_url,
        "bucket": "BOOKMARK",
        "category": "Tools & Productivity",
        "tags": "",
        "title": "Saved title",
    }
    saved, errors = review.save_report([submitted], revision=revision)
    assert saved == 1
    assert not errors

    stale_title = dict(submitted, title="Stale tab title")
    saved, errors = review.save_report([stale_title], revision=revision)
    assert saved == 0
    assert "changed since this tab loaded" in errors[0]
    assert review.read_report()[0]["title"] == "Saved title"


def test_review_consecutive_saves_require_new_revision():
    item = normalize.BookmarkItem(
        url="https://review.example.com/successive",
        original_url="https://review.example.com/successive",
        title="Original",
        date_added="0",
        original_folder="Review",
        bucket="MANUAL_REVIEW",
    )
    report.write_report([item])
    revision = review.report_revision()
    first = {
        "url": item.original_url,
        "bucket": "BOOKMARK",
        "category": "Tools & Productivity",
        "tags": "",
        "title": "First title",
    }
    assert review.save_report([first], revision=revision) == (1, [])

    new_revision = review.report_revision()
    second = dict(first, title="Second title")
    assert review.save_report([second], revision=new_revision) == (1, [])
    assert review.read_report()[0]["title"] == "Second title"


def test_review_concurrent_saves_allow_only_one():
    item = normalize.BookmarkItem(
        url="https://review.example.com/concurrent",
        original_url="https://review.example.com/concurrent",
        title="Original",
        date_added="0",
        original_folder="Review",
        bucket="MANUAL_REVIEW",
    )
    report.write_report([item])
    revision = review.report_revision()
    results = []

    def save(title):
        row = {
            "url": item.original_url,
            "bucket": "BOOKMARK",
            "category": "Tools & Productivity",
            "tags": "",
            "title": title,
        }
        results.append(review.save_report([row], revision=revision))

    threads = [threading.Thread(target=save, args=(title,)) for title in ("A", "B")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(saved == 1 for saved, _ in results) == 1
    assert sum(bool(errors) for _, errors in results) == 1


def test_review_direct_csv_edit_detected():
    item = normalize.BookmarkItem(
        url="https://review.example.com/direct",
        original_url="https://review.example.com/direct",
        title="Original",
        date_added="0",
        original_folder="Review",
        bucket="MANUAL_REVIEW",
    )
    report.write_report([item])
    revision = review.report_revision()
    path = config.CLASSIFICATION_REPORT
    path.write_text(path.read_text(encoding="utf-8").replace("MANUAL_REVIEW", "ARTICLE"), encoding="utf-8")
    row = {
        "url": item.original_url,
        "bucket": "BOOKMARK",
        "category": "Tools & Productivity",
        "tags": "",
        "title": "Browser edit",
    }
    saved, errors = review.save_report([row], revision=revision)
    assert saved == 0
    assert "changed since this tab loaded" in errors[0]


@pytest.mark.parametrize(
    ("source_url", "src", "expected"),
    [
        (
            "https://web.archive.org/web/20200101000000/https://example.org/article",
            "/web/20200101000000im_/https://example.org/img/pic.jpg",
            "https://web.archive.org/web/20200101000000im_/https://example.org/img/pic.jpg",
        ),
        (
            "https://web.archive.org/web/20200101000000/https://example.org/article",
            "https://web.archive.org/web/20200101000000im_/https://example.org/img/pic.jpg",
            "https://web.archive.org/web/20200101000000im_/https://example.org/img/pic.jpg",
        ),
        (
            "https://web.archive.org/web/20200101000000/https://example.org/post/page",
            "../images/pic.jpg",
            "https://web.archive.org/web/20200101000000im_/https://example.org/images/pic.jpg",
        ),
        (
            "https://example.org/article",
            "../images/pic.jpg",
            "https://example.org/images/pic.jpg",
        ),
    ],
)
def test_archived_and_live_image_downloader_urls(monkeypatch, source_url, src, expected):
    captured = []

    async def fake_download(_session, url, _dest):
        captured.append(url)
        return None

    monkeypatch.setattr(obsidian, "_download_image", fake_download)
    asyncio.run(obsidian._rewrite_images(object(), f"![Picture]({src})", source_url, "note"))
    assert captured == [expected]


# --------------------------------------------------------------------------- pages column (bugfix: pages lost on --approve)

def test_pages_lost_on_approve_exploration():
    """Round-trip test: pages list must survive write_report -> load_items_from_report.

    A BookmarkItem with pages set should come back with the same pages after
    a CSV round-trip through classification_report.csv.
    """
    item = normalize.BookmarkItem(
        url="https://paginated.example.com/p/1",
        original_url="https://paginated.example.com/p/1",
        title="Long Article",
        date_added="0",
        original_folder="Blog",
        bucket="ARTICLE",
        category="Learn & Research",
        pages=["https://paginated.example.com/p/1", "https://paginated.example.com/p/2"],
        flags=["Stitched 2 pages"],
    )
    report.write_report([item])
    items = report.load_items_from_report()
    assert items[0].pages == [
        "https://paginated.example.com/p/1",
        "https://paginated.example.com/p/2",
    ]


def test_pages_round_trip_single_page():
    """Non-paginated ARTICLE item: pages stays empty on round-trip (preservation)."""
    item = normalize.BookmarkItem(
        url="https://single.example.com/article",
        original_url="https://single.example.com/article",
        title="Single Page Article",
        date_added="0",
        original_folder="Blog",
        bucket="ARTICLE",
        category="Learn & Research",
        pages=[],
    )
    report.write_report([item])
    items = report.load_items_from_report()
    assert items[0].pages == []


def test_pages_old_csv_migration():
    """CSV written without a pages column deserialises safely with pages == []."""
    # Build a CSV manually from the OLD COLUMNS (no pages field).
    old_columns = [c for c in report.COLUMNS if c != "pages"]
    import csv, io
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=old_columns)
    writer.writeheader()
    writer.writerow({
        "original_folder": "Blog",
        "url": "https://old.example.com/article",
        "final_or_wayback_url": "https://old.example.com/article",
        "http_status": "200",
        "flags": "",
        "bucket": "ARTICLE",
        "category": "Learn & Research",
        "tags": "",
        "title": "Old Article",
    })
    config.path_guard(config.CLASSIFICATION_REPORT).write_text(buf.getvalue(), encoding="utf-8")
    items = report.load_items_from_report()
    assert items[0].pages == []


def test_save_report_preserves_pages():
    """save_report must not clobber the pages column (non-editable)."""
    item = normalize.BookmarkItem(
        url="https://paginated2.example.com/p/1",
        original_url="https://paginated2.example.com/p/1",
        title="Paginated Article",
        date_added="0",
        original_folder="Blog",
        bucket="MANUAL_REVIEW",
        category="",
        pages=["https://paginated2.example.com/p/1", "https://paginated2.example.com/p/2"],
        flags=["Stitched 2 pages"],
    )
    report.write_report([item])
    # Reviewer changes bucket only; pages must survive unchanged.
    rows = review.read_report()
    rows[0]["bucket"] = "ARTICLE"
    rows[0]["category"] = "Learn & Research"
    saved, errors = review.save_report(rows)
    assert saved == 1
    assert not errors
    result = review.read_report()[0]
    # pages column must be preserved exactly as written
    assert result.get("pages") == "https://paginated2.example.com/p/1; https://paginated2.example.com/p/2"
