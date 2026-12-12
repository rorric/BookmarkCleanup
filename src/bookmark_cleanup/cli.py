"""Two-pass orchestrator for the BookmarkCleanup pipeline.

Pass 1 (default): Phases 1-2 -> writes classification_report.csv + proposed tree, prints a
summary, exits 0 ("review needed").

Pass 2 (``--approve``): consumes ``output/classification_report.csv`` directly (no
network re-run), applies manual edits, and generates Phase 3 outputs (Obsidian
Markdown + clean Edge bookmarks HTML).

Never writes outside the project folder; never modifies live Edge files or the Favorites bar.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as _dt
import json
import sys
from pathlib import Path

import aiohttp

from . import (
    bookmarks_export,
    classify,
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
from .config import PROGRESS_FILE, default_edge_data_dir, ensure_dirs
from .selftest import run_self_test


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


async def _load_html(session: aiohttp.ClientSession, url: str) -> str:
    return await liveness.fetch_html(session, url)


def _is_non_html_content(content_type: str) -> bool:
    ctype = (content_type or "").split(";")[0].strip().lower()
    if not ctype:
        return False
    return any(ctype.startswith(p) for p in (*config.DOCUMENT_CONTENT_TYPES, *config.MEDIA_CONTENT_PREFIXES))


def _confirm_profile(chosen: profile_detect.Profile, auto_yes: bool) -> bool:
    if auto_yes or not sys.stdin.isatty():
        return True
    ans = input(
        f"Proceed with profile {chosen.folder!r} "
        f"({chosen.bookmark_count} bookmarks, name={chosen.name!r})? [Y/n]: "
    ).strip().lower()
    return ans in ("", "y", "yes")


async def _run_approve() -> int:
    """Phase 3 from the approved CSV only. No liveness/HTML/Wayback/triage."""
    ensure_dirs()
    if not config.CLASSIFICATION_REPORT.exists():
        _log(f"Missing {config.CLASSIFICATION_REPORT.name}; run pass 1 first.")
        return 2
    try:
        items = report.load_items_from_report(config.CLASSIFICATION_REPORT)
    except ValueError as exc:
        _log(f"Invalid review report: {exc}")
        return 2
    _log(f"Loaded {len(items)} approved items from {config.CLASSIFICATION_REPORT.name}")

    tree = taxonomy.build_tree(items)

    print(report.summarize(items, None))
    print(report.proposed_tree_text(tree))

    clipped = _dt.date.today().isoformat()
    articles = [it for it in items if it.bucket == "ARTICLE"]
    connector = aiohttp.TCPConnector(limit=config.MAX_CONCURRENCY, ssl=config.VERIFY_SSL)
    async with aiohttp.ClientSession(connector=connector) as session:
        notes = await obsidian.build_notes(session, articles, clipped)
    _log(f"Wrote {len(notes)} Obsidian notes")

    extra = {
        "MANUAL_REVIEW": [it for it in items if it.bucket == "MANUAL_REVIEW"],
        "Dead_Unarchived": [it for it in items if it.bucket == "Dead_Unarchived"],
    }
    bookmarks_export.render(tree, extra)
    _log(f"Wrote {config.BOOKMARKS_CLEAN_HTML}")
    print("\nDone. Outputs in output/.")
    return 0


async def run(
    approve: bool,
    profile: str | None,
    edge_data_dir: Path,
    force: bool,
    auto_yes: bool = False,
) -> int:
    if approve:
        return await _run_approve()

    ensure_dirs()
    try:
        config.get_categories()
    except ValueError as exc:
        _log(f"Invalid category settings: {exc}")
        return 2

    # ---- Phase 1.1: detect + select + confirm + copy profile
    profiles = profile_detect.detect_profiles(edge_data_dir)
    if not profiles:
        _log(f"No Edge profiles found under {edge_data_dir}")
        return 2
    _log(profile_detect.format_profiles_table(profiles))
    try:
        chosen = profile_detect.select_profile(profiles, explicit=profile)
    except RuntimeError as exc:
        _log(str(exc))
        return 2
    if not _confirm_profile(chosen, auto_yes=auto_yes):
        _log("Aborted by user.")
        return 1
    _log(f"Using profile {chosen.folder} ({chosen.bookmark_count} bookmarks)")
    work = profile_detect.copy_profile_file(edge_data_dir, chosen, force=force)

    # ---- Phase 1.2: normalize + exclude bar
    items, bar_excluded = normalize.load_and_normalize(str(work))
    _log(f"Normalized {len(items)} links (bar-excluded {bar_excluded})")

    # ---- Phase 1.3: liveness
    def prog(done: int, total: int) -> None:
        if done % 25 == 0 or done == total:
            _log(f"  liveness {done}/{total}")

    live = await liveness.check_all([it.url for it in items], progress_cb=prog)

    # ---- Phase 1.4/1.5 + 2.1: classify + triage (needs HTML)
    connector = aiohttp.TCPConnector(limit=config.MAX_CONCURRENCY, ssl=config.VERIFY_SSL)
    async with aiohttp.ClientSession(connector=connector) as session:
        # First pass: classify corner cases (no html needed for status-only).
        for it in items:
            classify.classify_one(it, live[it.url], html="")

        # Determine which need HTML (200 OK, not blocked, not non-HTML binary/PDF).
        need_html = [
            it
            for it in items
            if live[it.url].ok
            and "Blocked" not in it.flags
            and not _is_non_html_content(live[it.url].content_type)
        ]
        html_by_url: dict[str, str] = {}
        for it in need_html:
            html = await _load_html(session, it.final_url or it.url)
            html_by_url[it.final_url or it.url] = html
            classify.classify_one(it, live[it.url], html=html)

        # Wayback salvage for dead items.
        dead = [it for it in items if "Dead" in it.flags]
        for it in dead:
            wb, from_cache = await classify.fetch_wayback_with_hit(session, it.original_url)
            if wb:
                it.wayback_url = wb
                it.title_final = f"[Archived] {it.title}"
                if "Archived" not in it.flags:
                    it.flags.append("Archived")
            if not from_cache:
                await asyncio.sleep(config.WAYBACK_DELAY)

        # Triage with HTML (final or wayback) and follow pagination links.
        for it in items:
            if it.bucket:
                continue
            url = it.wayback_url or it.final_url or it.url
            html = "" if _is_non_html_content(it.content_type) else html_by_url.get(url, await _load_html(session, url))
            await triage.triage_with_pagination(it, html, lambda u: _load_html(session, u))

    # ---- Phase 2.2: taxonomy
    taxonomy.assign_categories(items)

    tree = taxonomy.build_tree(items)

    # ---- Phase 2.3: report + checkpoint
    report.write_report(items)
    print(report.summarize(items, bar_excluded))
    print(report.proposed_tree_text(tree))
    _write_progress(items)

    print("\nReview output/classification_report.csv and the tree above.")
    print("Re-run with --approve to generate final outputs.")
    return 0


def _write_progress(items) -> None:
    with config.path_guard(PROGRESS_FILE).open("w", encoding="utf-8") as fh:
        for it in items:
            fh.write(json.dumps(it.__dict__, ensure_ascii=False) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Clean personal Edge bookmarks (never the Favorites bar).")
    ap.add_argument("--approve", action="store_true", help="run Phase 3 from the approved CSV")
    ap.add_argument("--profile", help="profile folder name (e.g. Default, Profile 1)")
    ap.add_argument("--edge-data-dir", type=Path, help="override Edge User Data dir")
    ap.add_argument("--force", action="store_true", help="re-copy backup even if it exists")
    ap.add_argument("-y", "--yes", action="store_true", help="skip interactive profile confirmation")
    ap.add_argument("--review", action="store_true", help="open the local classification review interface")
    ap.add_argument("--self-test", action="store_true", help="run the offline contract smoke test")
    args = ap.parse_args(argv)

    if args.self_test:
        return run_self_test()

    if args.review and args.approve:
        _log("Use --review or --approve, not both.")
        return 2

    edge = args.edge_data_dir or default_edge_data_dir()
    if args.review:
        if not config.CLASSIFICATION_REPORT.exists():
            if not args.profile and not args.yes:
                review.start_profile_review_server(
                    edge,
                    lambda folder: asyncio.run(
                        run(False, folder, edge, args.force, auto_yes=True)
                    ),
                )
                return 0
            rc = asyncio.run(run(False, args.profile, edge, args.force, auto_yes=args.yes))
            if rc != 0:
                return rc
        review.start_review_server()
        return 0
    return asyncio.run(run(args.approve, args.profile, edge, args.force, auto_yes=args.yes))
