# Design: Fix Paginated Article Pages Lost on --approve

## Overview

The fix adds a `pages` column to `classification_report.csv` and threads it through every
layer that reads or writes that file. The scope is intentionally narrow: three modules touch
the column (`report.py`, `review.py`, `obsidian.py`), one list constant (`report.COLUMNS`),
and the self-test fixture in `selftest.py`.

No new dependencies are needed. The column is a semicolon-delimited list of URLs, consistent
with the existing `tags` and `flags` column format.

---

## Glossary

| Term | Definition |
|---|---|
| `pages` | An ordered list of URLs on a `BookmarkItem` populated by `triage_with_pagination` when it follows `rel="next"` links across multiple pages of one article |
| Stitched article | An `ARTICLE` item whose `pages` list has more than one entry; `obsidian.build_notes` concatenates the extracted Markdown from each page with `---` separators |
| CSV round-trip | The cycle of serialising a `BookmarkItem` to a CSV row in Pass 1 and deserialising it back to a `BookmarkItem` in Pass 2 (`--approve`) |
| Non-editable column | A CSV column whose value is set by the pipeline and must not be changed by the reviewer (e.g. `original_folder`, `flags`, `pages`) |

---

## Bug Details

`BookmarkItem.pages` is populated by `triage_with_pagination` in Pass 1 and stored in memory,
but `report.write_report` has no entry for `"pages"` in `COLUMNS` and therefore never
serialises it. When `--approve` runs, `report.load_items_from_report` rebuilds each item from
the CSV; because the column is absent, every item gets `pages = []`. `obsidian.build_notes`
then falls back to `item.pages or [source_url]` and processes only the single first-page URL,
producing a truncated note.

Affected code path:

1. `triage.triage_with_pagination` → sets `item.pages = [url1, url2, …]`
2. `report.write_report` → writes no `pages` column → data lost
3. `report.load_items_from_report` → `item.pages = []`
4. `obsidian.build_notes` → fetches only `item.wayback_url or item.final_url or item.url`

---

## Expected Behavior

Pass 2 (`--approve`) must reproduce the same stitching that Pass 1 computed:

- `report.write_report` writes the `pages` list as a semicolon-delimited string in a new
  `pages` column appended after `title`.
- `report.load_items_from_report` reads the `pages` column and restores `item.pages`.
- `obsidian.build_notes` receives a correctly populated `pages` list and concatenates every
  page's Markdown with `---` separators.
- Old CSVs (no `pages` column) deserialise safely with `item.pages = []`.

---

## Hypothesized Root Cause

`report.COLUMNS` is the authoritative list of CSV columns. `pages` was never added to it
because pagination was implemented after the initial report schema was established, and the
column was simply overlooked. No other root cause: there is no logic error in
`obsidian.build_notes` or `triage.triage_with_pagination`.

---

## Fix Implementation

### Architecture

The column flows through three phases:

```mermaid
flowchart LR
    A[triage_with_pagination\nsets item.pages] -->|Pass 1| B[report.write_report\nserialises pages column]
    B --> C[classification_report.csv\npages column]
    C -->|Pass 2 --approve| D[report.load_items_from_report\nrebuilds item.pages]
    D --> E[obsidian.build_notes\nuses item.pages unchanged]
```

### Key Decisions

| Decision | Choice | Reason |
|---|---|---|
| Column format | Semicolon-delimited URL list | Consistent with `tags`/`flags`; survives CSV round-trip without escaping |
| Column position | Appended after `title` (last) | Avoids changing the index of existing columns; existing consumers skip unknown trailing columns |
| Review UI editability | Read-only (not editable by reviewer) | Pages are determined by the crawl, not by user judgment |
| `apply_report_overrides` | Preserve `pages` as-is | Overrides apply only to reviewer-editable fields |
| Selftest coverage | Add a multi-page fixture item with two pages | Verifies both the write and the reconstruct paths end-to-end |

### `report.COLUMNS` (report.py)

Add `"pages"` as the last element:

```python
COLUMNS = [
    "original_folder", "url", "final_or_wayback_url",
    "http_status", "flags", "bucket", "category", "tags", "title",
    "pages",   # NEW: semicolon-delimited pagination URLs
]
```

### `report.write_report` serialisation

```python
"pages": "; ".join(item.pages),
```

### `report.load_items_from_report` deserialisation

```python
pages = [p.strip() for p in (row.get("pages") or "").split(";") if p.strip()]
# assign to BookmarkItem(pages=pages, ...)
```

### `review.save_report` (review.py)

No change needed. `save_report` preserves non-editable columns via `updated = dict(original)`,
so the new `pages` column is automatically preserved. The browser UI JavaScript only renders
the columns it explicitly names and does not need a change.

### `obsidian.build_notes` (obsidian.py)

No change needed. The function already uses `it.pages or [source_url]`.

### `selftest.py`

Add a second synthetic fixture item:

```python
{"type": "url", "name": "Long Article",
 "url": "https://article.example.com/p/1", "date_added": "13300000000000005"}
```

In `_fake_load_html`, return paginated HTML for `article.example.com` pages:
- `/p/1` returns a page with `<link rel='next' href='/p/2'>` and ≥ 150 words
- `/p/2` returns a page with ≥ 150 words and no `rel="next"`

Verification additions:
1. After Pass 1: assert that the written CSV row for the stitched article has a non-empty
   `pages` value.
2. After Pass 2: assert that the `.md` note for the stitched article contains `---`.

---

## Error Handling

- **Malformed URL in `pages` column:** `load_items_from_report` strips whitespace but does not
  validate URLs. `fetch_html` handles network errors gracefully (returns `""`), so a bad URL
  produces an empty section rather than a crash.
- **Empty `pages` for a row flagged "Stitched N pages":** Falls back to the single source URL.
  Acceptable; this state cannot arise from normal pipeline output.
- **Old CSV without a `pages` column:** `row.get("pages") or ""` returns `""` for missing keys,
  so `item.pages = []`. Old CSVs remain valid.

---

## Testing Strategy

| Test | Type | File |
|---|---|---|
| Exploration test: reconstruct from CSV without fix → `pages == []` | Bugfix exploration | `tests/test_pipeline.py` |
| Round-trip: `write_report` → `load_items_from_report` preserves `pages` | Unit | `tests/test_pipeline.py` |
| Old CSV (no `pages` column) → `pages == []` | Unit / migration | `tests/test_pipeline.py` |
| Non-paginated item: `pages` column is empty string | Preservation | `tests/test_pipeline.py` |
| `save_report` preserves `pages` column unchanged | Preservation | `tests/test_pipeline.py` |
| Self-test passes; stitched note contains `---` | Integration | `selftest.py` |
