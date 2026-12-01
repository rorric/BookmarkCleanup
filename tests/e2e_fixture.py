"""End-to-end pass-1 run against fixtures with a fully mocked network.

Verifies the two-pass control flow: pass 1 writes the report + tree and returns 0
without generating Phase 3 outputs; pass 2 (--approve) generates them.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import aiohttp  # noqa: E402
import config  # noqa: E402
import liveness  # noqa: E402
import main as orchestrator  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures"

# Mock page bodies keyed by URL substring.
BODIES = {
    "blog.example.com/post/hello": "<html><head><link rel='next' href='/post/hello/2'></head><body><article>"
    + ("word " * 300)
    + "</article></body></html>",
    "github.com": "<html><body><div class='md-content'>repo</div>" + ("code " * 200) + "</body></html>",
    "book.example.org": "<html><body><div class='book-summary'>c</div><div class='book-body'>"
    + ("text " * 200)
    + "</div></body></html>",
    "gone.example.com": "<html><body>gone</body></html>",
    "parked.example.net": "<html><body>This domain is for sale. Inquire about this domain.</body></html>",
    "tool.example.io": "<html><body><div class='app'>tool</div>" + ("x " * 200) + "</body></html>",
}

STATUSES = {
    "gone.example.com": 404,
    "parked.example.net": 200,
}


async def fake_check_all(urls, progress_cb=None):
    results = {}
    for u in urls:
        host = u.split("/")[2] if "://" in u else ""
        status = STATUSES.get(host, 200)
        results[u] = liveness.LivenessResult(url=u, status=status, final_url=u, redirect_chain=[])
        if progress_cb:
            progress_cb(len(results), len(urls))
    return results


async def fake_load_html(session, url):
    for key, body in BODIES.items():
        if key in url:
            return body
    return ""


async def fake_fetch_wayback(session, url):
    return None


def run_pass(approve: bool) -> int:
    # Patch network-touching functions.
    liveness.check_all = fake_check_all
    orchestrator._load_html = fake_load_html
    import classify

    classify.fetch_wayback = fake_fetch_wayback
    return asyncio.run(orchestrator.run(approve, None, FIX / "user_data", force=True))


def main():
    # Clean any artifacts from prior unit-test runs.
    import shutil

    for p in (config.OUTPUT_DIR,):
        if p.exists():
            shutil.rmtree(p)
    config.ensure_dirs()

    rc1 = run_pass(approve=False)
    print(f"\n[pass1 rc={rc1}]")
    assert rc1 == 0
    assert config.CLASSIFICATION_REPORT.exists(), "report missing"
    assert not config.BOOKMARKS_CLEAN_HTML.exists(), "phase3 ran in pass1!"

    rc2 = run_pass(approve=True)
    print(f"\n[pass2 rc={rc2}]")
    assert rc2 == 0
    assert config.BOOKMARKS_CLEAN_HTML.exists(), "bookmarks html missing"
    notes = list(config.OBSIDIAN_DIR.glob("*.md"))
    assert notes, "no obsidian notes"
    print(f"\nE2E OK: {len(notes)} notes, report={config.CLASSIFICATION_REPORT}")


if __name__ == "__main__":
    main()