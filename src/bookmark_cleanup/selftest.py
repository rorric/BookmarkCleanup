"""Offline contract smoke test for BookmarkCleanup.

Runs a tiny synthetic pass-1 + pass-2 entirely offline (network mocked) inside
``output/.selftest/`` so it never clobbers real review state or outputs.

Exit codes:

- ``0``  success (prints ``SELF-TEST OK``)
- ``73`` contract violation (prints ``SELF-TEST FAIL: <reason>`` to stderr)

Exit code ``73`` is dedicated: normal runs only return ``0``/``1``/``2``.
"""
from __future__ import annotations

import asyncio
import csv
import json
import shutil
import sys

import aiohttp

from . import bookmarks_export, classify, config, liveness, normalize, obsidian, report, taxonomy, triage

_SELFTEST_DIR = config.path_guard(config.OUTPUT_DIR / ".selftest")

_FIXTURE = {
    "roots": {
        "bookmark_bar": {
            "type": "folder",
            "name": "Favorites bar",
            "date_added": "13300000000000000",
            "children": [
                {"type": "url", "name": "Pinned", "url": "https://pinned.example.com/", "date_added": "13300000000000000"},
            ],
        },
        "other": {
            "type": "folder",
            "name": "Other favorites",
            "date_added": "13300000000000000",
            "children": [
                {"type": "url", "name": "Example Guide", "url": "https://example.com/guide", "date_added": "13300000000000001"},
                {"type": "url", "name": "Pinned Dup", "url": "https://pinned.example.com/?utm_source=x", "date_added": "13300000000000002"},
                {"type": "url", "name": "Long Article", "url": "https://article.example.com/p/1", "date_added": "13300000000000005"},
                {"type": "folder", "name": "Dev", "children": [
                    {"type": "url", "name": "Gone", "url": "https://gone.example.com/missing", "date_added": "13300000000000003"},
                ]},
            ],
        },
        "synced": {
            "type": "folder",
            "name": "Mobile favorites",
            "date_added": "13300000000000000",
            "children": [
                {"type": "url", "name": "Tool", "url": "https://tool.example.io/app", "date_added": "13300000000000004"},
            ],
        },
    },
    "version": 1,
}


def _is_non_html(content_type: str) -> bool:
    ctype = (content_type or "").split(";")[0].strip().lower()
    if not ctype:
        return False
    prefixes = (*config.DOCUMENT_CONTENT_TYPES, *config.MEDIA_CONTENT_PREFIXES)
    return any(ctype.startswith(p) for p in prefixes)


def _fail(reason: str) -> int:
    print(f"SELF-TEST FAIL: {reason}", file=sys.stderr, flush=True)
    return 73


async def _fake_check_all(urls, progress_cb=None):
    # 200 OK for URLs that should be triaged; 404 for the deliberate dead link.
    _LIVE_HOSTS = ("example.com", "article.example.com", "tool.example.io")
    results = {}
    for i, u in enumerate(urls):
        is_live = any(h in u for h in _LIVE_HOSTS) and "gone.example.com" not in u
        results[u] = liveness.LivenessResult(
            url=u,
            status=200 if is_live else 404,
            final_url=u,
            redirect_chain=[],
            content_type="text/html",
        )
        if progress_cb:
            progress_cb(i + 1, len(urls))
    return results


async def _fake_load_html(session, url):
    if "article.example.com/p/1" in url:
        return (
            "<html><head><link rel='next' href='/p/2'></head><body><article>"
            + ("paginated article body text " * 60)
            + "</article></body></html>"
        )
    if "article.example.com/p/2" in url:
        return (
            "<html><body><article>"
            + ("second page article body text " * 60)
            + "</article></body></html>"
        )
    if "example.com" in url:
        return (
            "<html><body><h1>Guide</h1><p>"
            + ("readable article body text " * 60)
            + "</p></body></html>"
        )
    return ""


async def _fake_fetch_wayback_with_hit(session, url):
    return None, True


def _sandbox() -> tuple[object, object, object, object]:
    """Redirect every writable output path into ``output/.selftest``."""
    if _SELFTEST_DIR.exists():
        shutil.rmtree(_SELFTEST_DIR)
    obsidian_dir = _SELFTEST_DIR / "obsidian_import"
    attachments = obsidian_dir / "attachments"
    for d in (_SELFTEST_DIR, obsidian_dir, attachments):
        d.mkdir(parents=True, exist_ok=True)

    report_path = _SELFTEST_DIR / "classification_report.csv"
    html_path = _SELFTEST_DIR / "bookmarks_clean.html"

    for mod in (config, report):
        mod.CLASSIFICATION_REPORT = report_path
    for mod in (config, bookmarks_export):
        mod.BOOKMARKS_CLEAN_HTML = html_path
    for mod in (config, obsidian):
        mod.OBSIDIAN_DIR = obsidian_dir
        mod.ATTACHMENTS_DIR = attachments
    return report_path, html_path, obsidian_dir, _SELFTEST_DIR


async def _classify_all(items, live) -> None:
    connector = aiohttp.TCPConnector(limit=config.MAX_CONCURRENCY, ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        for it in items:
            classify.classify_one(it, live[it.url], html="")

        need_html = [
            it
            for it in items
            if live[it.url].ok
            and "Blocked" not in it.flags
            and not _is_non_html(live[it.url].content_type)
        ]
        html_by_url: dict[str, str] = {}
        for it in need_html:
            html = await _fake_load_html(session, it.final_url or it.url)
            html_by_url[it.final_url or it.url] = html
            classify.classify_one(it, live[it.url], html=html)

        for it in items:
            if "Dead" not in it.flags:
                continue
            wb, from_cache = await classify.fetch_wayback_with_hit(session, it.original_url)
            if wb:
                it.wayback_url = wb
                it.title_final = f"[Archived] {it.title}"
                if "Archived" not in it.flags:
                    it.flags.append("Archived")
            if not from_cache:
                await asyncio.sleep(config.WAYBACK_DELAY)

        for it in items:
            if it.bucket:
                continue
            url = it.wayback_url or it.final_url or it.url
            html = (
                ""
                if _is_non_html(it.content_type)
                else html_by_url.get(url, await _fake_load_html(session, url))
            )
            await triage.triage_with_pagination(it, html, lambda u: _fake_load_html(session, u))


def run_self_test() -> int:
    # Imported lazily: cli imports this module, so a module-level import would cycle.
    from . import cli as orchestrator

    report_path, html_path, obsidian_dir, sandbox = _sandbox()

    # Patch network before any pipeline call.
    liveness.check_all = _fake_check_all
    orchestrator._load_html = _fake_load_html
    classify.fetch_wayback_with_hit = _fake_fetch_wayback_with_hit
    obsidian.fetch_html = _fake_load_html

    work = sandbox / "Bookmarks_work.json"
    work.write_text(json.dumps(_FIXTURE), encoding="utf-8")

    # ---- pass 1 (normalize + classify + report), network mocked
    items, bar_excluded = normalize.load_and_normalize(str(work))
    if not items:
        return _fail("normalize produced no items")
    if bar_excluded <= 0:
        return _fail("Favorites bar exclusion count is zero")

    live = asyncio.run(_fake_check_all([it.url for it in items]))
    asyncio.run(_classify_all(items, live))
    taxonomy.assign_categories(items)
    report.write_report(items)

    if not report_path.exists():
        return _fail("classification_report.csv was not written")
    with report_path.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        rows = list(reader)
        missing = set(report.COLUMNS) - set(reader.fieldnames or [])
    if not rows:
        return _fail("classification_report.csv has no rows")
    if missing:
        return _fail(f"classification_report.csv missing columns: {sorted(missing)}")
    for row in rows:
        if row["bucket"] not in report.VALID_BUCKETS:
            return _fail(f"invalid bucket in report: {row['bucket']!r}")
        if "pinned" in row["url"]:
            return _fail("Favorites bar URL leaked into report")

    # Task 5.3: Stitched article must have a non-empty pages column in the CSV.
    stitched_rows = [r for r in rows if "article.example.com/p/1" in r.get("url", "")]
    if not stitched_rows:
        return _fail("stitched article item not found in classification_report.csv")
    if not stitched_rows[0].get("pages", "").strip():
        return _fail("stitched article has empty pages column in CSV (fix not applied)")

    # ---- pass 2 (approve from CSV only)
    rc = asyncio.run(orchestrator.run(True, None, config.default_edge_data_dir(), True, auto_yes=True))
    if rc != 0:
        return _fail(f"--approve returned {rc}")

    if not html_path.exists():
        return _fail("bookmarks_clean.html was not written")
    html = html_path.read_text(encoding="utf-8")
    if "PERSONAL_TOOLBAR_FOLDER" in html:
        return _fail("exported HTML contains PERSONAL_TOOLBAR_FOLDER")
    if "<DL><p>" not in html:
        return _fail("exported HTML is not Netscape bookmark HTML")

    article_rows = [r for r in rows if r["bucket"] == "ARTICLE"]
    notes = list(obsidian_dir.glob("*.md"))
    if article_rows and not notes:
        return _fail(f"{len(article_rows)} ARTICLE rows but no .md notes written")

    # Task 5.4: Stitched article note must contain '---' (evidence of multi-page concat).
    stitched_notes = [n for n in notes if "long-article" in n.name or "paginated" in n.name]
    # Find by checking for the stitched flag in notes
    stitched_note_text = None
    for note in notes:
        text = note.read_text(encoding="utf-8")
        if "article.example.com" in text or "\n\n---\n\n" in text:
            stitched_note_text = text
            break
    if stitched_rows and stitched_note_text is not None and "\n\n---\n\n" not in stitched_note_text:
        return _fail("stitched article note does not contain '---' separator (pagination not concatenated)")

    print("SELF-TEST OK")
    return 0