# BookmarkCleanup

Clean, salvage, and reorganize **personal** Microsoft Edge bookmarks — while leaving the
**Favorites bar completely untouched**. Never modifies live Edge files; never writes outside
this project folder.

See [MASTER_PROMPT.md](MASTER_PROMPT.md) for the full portable specification.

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
python scripts/main.py --edge-data-dir "C:\Users\<you>\AppData\Local\Microsoft\Edge\User Data"
```

This copies only the selected personal profile's `Bookmarks` to `input/`, writes
`output/classification_report.csv`, prints summary counts (including how many Favorites bar
items were safely excluded) and the proposed ≤3-level folder tree, then exits.

You can edit `bucket`, `category`, `tags`, or `title` directly in
`output/classification_report.csv` before running Pass 2.

For guided review, launch the loopback-only browser interface:

```bash
python scripts/main.py --review
```

When no classification report exists and `--profile` is omitted, `--review` opens a profile
picker first. Select a capsule button to preview the number of `other`/`synced` bookmarks and the
eight most recently added items; Favorites-bar bookmarks are excluded from this preview. Choose
**Use selected profile and start audit** to run pass 1 for that profile and continue to review.
Pass `--profile "Default"` to skip the picker and run against a known profile directly.

Manual-review items appear first. Use the bucket and category menus, search/filter, check
rows for bulk classification, and save edits to the CSV. Only `bucket`, `category`, `tags`,
and `title` are editable; source URL, status, flags, and folder metadata are preserved.

The review page's **Manage categories** section lets you rename, add, or remove categories.
The seven defaults are Learn & Research, Build & Create, Tools & Productivity, Read & Reference,
Media & Entertainment, Communities & Communication, and Personal Life. Settings persist in
`settings/categories.json` (ignored by Git). Reassign saved bookmarks before removing or renaming
a category they use; to rename an in-use category, add the new name first, reassign the bookmarks,
then remove the old name. New categories can be assigned manually; automated classification still
uses the built-in deterministic hints. AI-assisted classification is not included yet.

**Pass 2 — generate final outputs after you approve:**

```bash
python scripts/main.py --approve --profile "Default"
```

Pass 2 consumes `output/classification_report.csv` directly (no network re-run) and
generates:

- `output/obsidian_import/*.md` — clean Markdown notes (with `attachments/`) for `ARTICLE` items
- `output/bookmarks_clean.html` — Netscape bookmarks HTML (`BOOKMARK` + `MANUAL_REVIEW` +
  `Dead_Unarchived`, up to 3 folder levels) that imports cleanly under Edge's *Other favorites*
  (no `PERSONAL_TOOLBAR_FOLDER` attribute, so the Favorites bar is never touched)

## Options

| Flag | Meaning |
|------|---------|
| `--approve` | Run Phase 3 from `classification_report.csv` (no network re-run) |
| `--profile NAME` | Profile folder name (`Default`, `Profile 1`, …) |
| `--edge-data-dir PATH` | Override Edge User Data dir (also `EDGE_DATA_DIR`) |
| `--force` | Re-copy backup even if `input/Bookmarks_backup.json` exists |
| `-y`, `--yes` | Skip interactive profile confirmation |
| `--review` | Open the local classification review interface |
| `--self-test` | Offline contract smoke test; exit `0` = pass, `73` = broken contract |

## Guarantees

- `roots.bookmark_bar` is **never emitted** — only read once (read-only) to build an exclusion
  set so bar-pinned URLs are skipped in the processed scope.
- All writes go through a project-root `path_guard`; live Edge files are only read.
- A disk cache (`output/cache/`) and progress log (`output/state/`) make re-runs cheap and
  resumable.

## Testing

```bash
python -m pytest tests/ -q          # unit tests (no network)
python tests/e2e_fixture.py         # end-to-end pass-1 + pass-2 on fixtures (mocked network)
python scripts/main.py --self-test  # fast offline contract gate (exit 73 on break)
```

Before handing off, run `--self-test`. Exit code `73` means a breaking change was
introduced; normal pipeline codes are `0`/`1`/`2` only.

## Layout

```text
MASTER_PROMPT.md      Portable master prompt specification
pyproject.toml        Package metadata, console script, and pytest configuration
input/                Bookmarks_backup.json (untouched), Bookmarks_work.json (gitignored)
scripts/main.py       CLI entrypoint
src/bookmark_cleanup/ Core package (config, profile_detect, normalize, liveness,
                      classify, triage, taxonomy, report, review, obsidian,
                      bookmarks_export, cli)
output/               classification_report.csv, bookmarks_clean.html, obsidian_import/,
                      cache/, state/ (gitignored)
tests/                fixtures/ + test_pipeline.py + e2e_fixture.py
```
