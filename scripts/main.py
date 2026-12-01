"""Two-pass orchestrator for the BookmarkCleanup pipeline.

Pass 1 (default): Phases 1-2 -> writes classification_report.csv + proposed tree, prints a
summary, exits 0 ("review needed").

Pass 2 (``--approve``): re-runs the (cached) pipeline and generates Phase 3 outputs
(Obsidian Markdown + clean Edge bookmarks HTML).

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

import bookmarks_export
import config
import classify
import liveness
import normalize
import obsidian
import profile_detect
import report
import taxonomy
import triage
from config import PROGRESS_FILE, default_edge_data_dir, ensure_dirs


def _log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


async def _load_html(session, url: str) -> str:
    cached = config.html_path(url)
    if cached.exists():
        return cached.read_text(encoding="utf-8", errors="ignore")
    try:
        async with session.get(url, timeout=20) as r:
            if r.status == 200:
                text = await r.text(errors="ignore")
                cached.write_text(text, encoding="utf-8")
                return text
    except Exception:
        pass
    return ""


async def run(approve: bool, profile: str | None, edge_data_dir: Path, force: bool) -> int:
    ensure_dirs()

    # ---- Phase 1.1: detect + select + copy profile
    profiles = profile_detect.detect_profiles(edge_data_dir)
    if not profiles:
        _log(f"No Edge profiles found under {edge_data_dir}")
        return 2
    try:
        chosen = profile_detect.select_profile(profiles, explicit=profile)
    except RuntimeError as exc:
        _log(str(exc))
        _log("Detected profiles:")
        for p in profiles:
            _log(f"  {p.folder}: {p.bookmark_count} bookmarks, name={p.name!r}, email={p.account_email!r}")
        return 2
    _log(f"Using profile {chosen.folder} ({chosen.bookmark_count} bookmarks)")
    work = profile_detect.copy_profile_file(edge_data_dir, chosen, force=force)

    # ---- Phase 1.2: normalize + exclude bar
    items, bar_excluded = normalize.load_and_normalize(str(work))
    _log(f"Normalized {len(items)} links (bar-excluded {bar_excluded})")

    # ---- Phase 1.3: liveness
    def prog(done, total):
        if done % 25 == 0 or done == total:
            _log(f"  liveness {done}/{total}")

    live = await liveness.check_all([it.url for it in items], progress_cb=prog)

    # ---- Phase 1.4/1.5 + 2.1: classify + triage (needs HTML)
    connector = aiohttp.TCPConnector(limit=config.MAX_CONCURRENCY, ssl=False)
    async with aiohttp.ClientSession(connector=connector) as session:
        # First pass: classify corner cases (no html needed for status-only).
        for it in items:
            classify.classify_one(it, live[it.url], html="")

        # Determine which need HTML (200 OK, not blocked).
        need_html = [it for it in items if live[it.url].ok and "Blocked" not in it.flags]
        for it in need_html:
            html = await _load_html(session, it.final_url or it.url)
            classify.classify_one(it, live[it.url], html=html)

        # Wayback salvage for dead items.
        dead = [it for it in items if "Dead" in it.flags]
        for it in dead:
            wb = await classify.fetch_wayback(session, it.original_url)
            if wb:
                it.wayback_url = wb
                it.title_final = f"[Archived] {it.title}"
                it.flags.append("Archived")
            await asyncio.sleep(config.WAYBACK_DELAY)

        # Triage with HTML (final or wayback).
        for it in items:
            if it.bucket:
                continue
            url = it.wayback_url or it.final_url or it.url
            html = await _load_html(session, url)
            triage.triage_one(it, html)

    # ---- Phase 2.2: taxonomy
    taxonomy.assign_categories(items)
    tree = taxonomy.build_tree(items)

    # ---- Phase 2.3: report + checkpoint
    report.write_report(items)
    print(report.summarize(items, bar_excluded))
    print(report.proposed_tree_text(tree))
    _write_progress(items)

    if not approve:
        print("\nReview output/classification_report.csv and the tree above.")
        print("Re-run with --approve to generate final outputs.")
        return 0

    # ---- Phase 3: final outputs
    clipped = _dt.date.today().isoformat()
    articles = [it for it in items if it.bucket == "ARTICLE"]
    connector = aiohttp.TCPConnector(limit=config.MAX_CONCURRENCY, ssl=False)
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


def _write_progress(items) -> None:
    with config.path_guard(PROGRESS_FILE).open("w", encoding="utf-8") as fh:
        for it in items:
            fh.write(json.dumps(it.__dict__, ensure_ascii=False) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Clean personal Edge bookmarks (never the Favorites bar).")
    ap.add_argument("--approve", action="store_true", help="run Phase 3 after review")
    ap.add_argument("--profile", help="profile folder name (e.g. Default, Profile 1)")
    ap.add_argument("--edge-data-dir", type=Path, help="override Edge User Data dir")
    ap.add_argument("--force", action="store_true", help="re-copy backup even if it exists")
    args = ap.parse_args(argv)

    edge = args.edge_data_dir or default_edge_data_dir()
    return asyncio.run(run(args.approve, args.profile, edge, args.force))


if __name__ == "__main__":
    raise SystemExit(main())