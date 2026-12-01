# BookmarkCleanup

Clean, salvage, and reorganize **personal** Microsoft Edge bookmarks — while leaving the
**Favorites bar completely untouched**. Never modifies live Edge files; never writes outside
this project folder.

## Requirements

- Windows (for real runs; reads `%LocalAppData%\Microsoft\Edge\User Data\`)
- Python 3.11+

```bash
python -m venv .venv
.venv\Scripts\activate      # Windows
pip install -r requirements.txt
```

## Usage (two-pass)

**Pass 1 — ingest, check, classify, and stop for review:**

```bash
python scripts\main.py --edge-data-dir "C:\Users\<you>\AppData\Local\Microsoft\Edge\User Data"
```

This copies only the selected personal profile's `Bookmarks` to `input/`, writes
`output/classification_report.csv`, prints summary counts (including how many Favorites bar
items were safely excluded) and the proposed 2-level folder tree, then exits.

**Pass 2 — generate final outputs after you approve:**

```bash
python scripts\main.py --approve --profile "Default"
```

Produces:

- `output/obsidian_import/*.md` — clean Markdown notes (with `attachments/`) for ARTICLE items
- `output/bookmarks_clean.html` — Netscape bookmarks HTML (BOOKMARK + MANUAL_REVIEW +
  Dead_Unarchived) that imports cleanly under Edge's *Other favorites* (no
  `PERSONAL_TOOLBAR_FOLDER` attribute, so the Favorites bar is never touched)

## Options

| Flag | Meaning |
|------|---------|
| `--approve` | Run Phase 3 (final outputs) after review |
| `--profile NAME` | Profile folder name (`Default`, `Profile 1`, …) when auto-detect is ambiguous |
| `--edge-data-dir PATH` | Override the Edge `User Data` directory (also `EDGE_DATA_DIR` env var) |
| `--force` | Re-copy the backup even if `input/Bookmarks_backup.json` exists |

## Guarantees

- `roots.bookmark_bar` is **never emitted** — only read once (read-only) to build an exclusion
  set so bar-pinned URLs are skipped in the processed scope.
- All writes go through a project-root path guard; live Edge files are only read.
- A disk cache (`output/cache/`) and progress log (`output/state/`) make re-runs cheap and
  resumable.

## Testing

```bash
python -m pytest tests/ -q          # unit tests (no network)
python tests/e2e_fixture.py         # end-to-end pass-1 + pass-2 on fixtures (mocked network)
```

## Layout

```
input/        Bookmarks_backup.json (untouched), Bookmarks_work.json
scripts/      config, profile_detect, normalize, liveness, classify, triage,
              taxonomy, report, obsidian, bookmarks_export, main
output/       classification_report.csv, bookmarks_clean.html, obsidian_import/,
              cache/, state/
tests/        fixtures/ + test_pipeline.py + e2e_fixture.py
```