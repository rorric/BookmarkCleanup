# Implementation Plan: Fix Paginated Article Pages Lost on --approve

## Overview

Add a `pages` column to `classification_report.csv`, serialise it in `write_report`, deserialise
it in `load_items_from_report`, and extend the self-test fixture to verify the full stitched-article
round-trip. The fix touches `report.py`, `selftest.py`, and `tests/test_pipeline.py` only.
`obsidian.build_notes` and `review.py` require no changes.

Tasks run in the order: exploration test → preservation tests → serialisation fix → deserialisation
fix → selftest extension → full verification.

## Tasks

- [x] 1. Write exploration test that fails on unfixed code
  - [x] 1.1 In `tests/test_pipeline.py`, add `test_pages_lost_on_approve_exploration`: write a report for a `BookmarkItem` with `pages=["https://example.com/p/1", "https://example.com/p/2"]`, then call `load_items_from_report` and assert `items[0].pages == []` (passes on unfixed code, confirming the bug exists)
  - _Requirements: bugfix 1.2, 1.3_

- [x] 2. Write preservation (regression) tests that pass on unfixed code
  - [x] 2.1 In `tests/test_pipeline.py`, add `test_pages_round_trip_single_page`: write a report for a non-paginated ARTICLE item (`pages=[]`) and assert `load_items_from_report` returns `pages == []`
  - [x] 2.2 In `tests/test_pipeline.py`, add `test_pages_old_csv_migration`: construct a CSV string without a `pages` column, write it directly to the report path, call `load_items_from_report`, and assert `pages == []`
  - [x] 2.3 In `tests/test_pipeline.py`, add `test_save_report_preserves_pages`: write a report with a `pages` value, submit a `save_report` edit that changes only `bucket`, and assert the saved row still has the original `pages` value unchanged
  - _Requirements: bugfix 3.1, 3.3, 3.5_

- [x] 3. Add `"pages"` column to `report.COLUMNS` and implement serialisation
  - [x] 3.1 In `report.py`, append `"pages"` to the `COLUMNS` list (after `"title"`)
  - [x] 3.2 In `report.write_report`, add `"pages": "; ".join(item.pages)` to the `writer.writerow` dict
  - _Requirements: bugfix 2.1_

- [x] 4. Implement deserialisation in `load_items_from_report`
  - [x] 4.1 In `report.load_items_from_report`, read `row.get("pages") or ""`, split on `";"`, strip whitespace, filter empty strings, and pass the resulting list as `pages=` to `BookmarkItem(...)`
  - _Requirements: bugfix 2.2, 2.3_

  Checkpoint: run `python -m pytest tests/test_pipeline.py -q` — the exploration test from task 1.1 should now **fail** (confirming the fix is active), and all preservation tests from task 2 should still pass.

- [x] 5. Update the self-test fixture to cover a stitched article end-to-end
  - [x] 5.1 In `selftest.py`, add a second item under `other` with URL `https://article.example.com/p/1` and name `"Long Article"`
  - [x] 5.2 In `selftest._fake_load_html`, return HTML with `<link rel='next' href='/p/2'>` and ≥ 150 body words for `article.example.com/p/1`, and HTML with ≥ 150 body words (no `rel="next"`) for `article.example.com/p/2`
  - [x] 5.3 In `run_self_test`, after Pass 1, assert that the CSV row for `https://article.example.com/p/1` has a non-empty `pages` value
  - [x] 5.4 In `run_self_test`, after Pass 2, find the `.md` note for the stitched article and assert it contains `"---"` (evidence that both pages were concatenated)
  - _Requirements: bugfix 2.4_

- [x] 6. Run the full verification suite and confirm all checks pass
  - [x] 6.1 Convert the exploration test from task 1.1 to assert the **fixed** behaviour (`pages == ["https://example.com/p/1", "https://example.com/p/2"]`); run `python -m pytest tests/ -q` — all unit tests must pass
  - [x] 6.2 Run `python tests/e2e_fixture.py` — integration fixture must pass
  - [x] 6.3 Run `python scripts/main.py --self-test` — must exit `0` with `SELF-TEST OK`
  - _Requirements: bugfix 2.1–2.4, 3.1–3.5_

## Notes

- The `review.save_report` path needs no code change: it already preserves non-editable columns
  via `updated = dict(original)`. Task 2.3 verifies this behaviour is maintained.
- The `obsidian.build_notes` path needs no code change: it already iterates `it.pages or [source_url]`.
- Task 1.1 deliberately asserts the buggy behaviour first so the test is red on unfixed code.
  Task 6.1 flips the assertion to match fixed behaviour so the suite is green at the end.
- When adding the `pages` column, keep `read_report` and `review_order` unchanged — they operate
  on CSV row dicts generically and do not need to know about the new column.
