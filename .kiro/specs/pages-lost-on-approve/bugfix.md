# Bugfix: Paginated Article Pages Lost on --approve

## Introduction

During Pass 1, the pipeline follows `rel="next"` pagination links to stitch multi-page articles
into a single Obsidian note. Each stitched item accumulates a `pages` list of URLs (e.g.
`["https://example.com/post/1", "https://example.com/post/2", "https://example.com/post/3"]`).

However, the classification CSV (`output/classification_report.csv`) has no `pages` column.
When Pass 2 runs with `--approve`, `report.load_items_from_report` rebuilds `BookmarkItem`
objects solely from the CSV. Because `pages` is never written to the CSV, every rebuilt item
has an empty `pages` list. `obsidian.build_notes` then fetches only
`item.wayback_url or item.final_url or item.url` — the single first-page URL — and writes a
truncated note instead of the full stitched article.

This contradicts the MASTER_PROMPT requirement: *"concatenating multi-page articles in order
separated by `---`"* and *"Follow real `rel='next'` pagination links … so multi-page articles
are stitched into one complete Markdown note."*

---

## Bug Analysis

### Current Behavior (Defect)

What currently happens for a stitched, paginated ARTICLE item when `--approve` runs:

1.1 WHEN `triage_with_pagination` processes a multi-page article THEN the system stores
    the paginated URLs in `item.pages` and appends `"Stitched N pages"` to `item.flags`.

1.2 WHEN `report.write_report` serialises the item THEN the system writes the
    `"Stitched N pages"` flag to `flags` but does NOT write the `pages` list to any CSV column.

1.3 WHEN `--approve` runs and `report.load_items_from_report` reads the CSV THEN
    the system reconstructs a `BookmarkItem` with `pages = []`.

1.4 WHEN `obsidian.build_notes` processes the reconstructed item THEN the system
    fetches and renders only the single URL from `wayback_url or final_url or url`,
    producing a truncated single-page note instead of the full multi-page article.

### Expected Behavior (Correct)

2.1 WHEN `report.write_report` serialises a `BookmarkItem` with a non-empty `pages` list
    THEN the system SHALL write the page URLs as a semicolon-separated value in a new
    `pages` CSV column.

2.2 WHEN `report.load_items_from_report` reads a row with a non-empty `pages` column
    THEN the system SHALL reconstruct `item.pages` as the ordered list of URL strings.

2.3 WHEN `report.load_items_from_report` reads a row with an empty `pages` column
    THEN the system SHALL reconstruct `item.pages` as an empty list (no regression for
    non-paginated items).

2.4 WHEN `obsidian.build_notes` processes an ARTICLE item whose `pages` list has more
    than one entry THEN the system SHALL fetch each page URL in order and concatenate the
    extracted Markdown sections with `---` separators, reproducing Pass 1 stitching.

### Unchanged Behavior (Regression Prevention)

3.1 WHEN `report.write_report` processes a `BookmarkItem` with an empty `pages` list
    THEN the system SHALL CONTINUE TO write an empty string for the `pages` column.

3.2 WHEN `--approve` processes a non-paginated ARTICLE item (empty `pages`) THEN
    the system SHALL CONTINUE TO export a correct single-page Obsidian note.

3.3 WHEN `report.apply_report_overrides` applies manual edits to in-memory items
    THEN the system SHALL CONTINUE TO preserve `bucket`, `category`, `tags`, and
    `title` overrides and SHALL CONTINUE TO ignore attempts to override protected
    columns (`original_folder`, `final_or_wayback_url`, `http_status`, `flags`).

3.4 WHEN `--self-test` is run after the fix THEN the system SHALL CONTINUE TO exit `0`
    with the message `SELF-TEST OK`.

3.5 WHEN the review UI saves a report THEN the system SHALL CONTINUE TO validate that
    the submitted rows contain exactly the same set of URLs as the current CSV, and
    SHALL reject any submission with an unexpected column count.
