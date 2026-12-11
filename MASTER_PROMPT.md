# BookmarkCleanup — Master Prompt

> Portable specification for any coding agent or CLI workflow to implement, maintain, or extend **BookmarkCleanup**.

Set up a modular Python project (`src/bookmark_cleanup/`, `scripts/`, `input/`, `output/`, `tests/`) using `aiohttp`, `beautifulsoup4`, `trafilatura`, `PyYAML`, and `python-slugify` to clean, salvage, and reorganize only my **personal** Microsoft Edge bookmarks—while leaving my **Favorites bar** completely untouched. Never modify live Edge files or write outside this project folder (enforce a `path_guard` on all writes).

---

## Phase 1: Safe Ingestion & Liveness Audit

1. **Auto-Detect Personal Edge Profile Only:**
   * Scan profile folders under `%LocalAppData%\Microsoft\Edge\User Data\` (`Default`, `Profile *`).
   * Read each profile's `Preferences` file (`profile.name` and `account_info`) and count the bookmarks in its `Bookmarks` JSON file.
   * Score profiles using bookmark count (~600–800 expected for personal) and email domain signals (boost consumer domains like `gmail.com`, `outlook.com`, `icloud.com`, `proton.me`; penalize corporate hints).
   * Display a table of all detected profiles and counts, prompt for confirmation (supporting `--yes` / `--profile <folder>` for non-interactive runs), and copy *only* the selected personal `Bookmarks` file to `input/Bookmarks_backup.json` (untouched) and `input/Bookmarks_work.json`. Leave work profiles completely untouched and never commit `input/Bookmarks_*.json`.
   * When `--review` is used before a report exists without `--profile`, show a loopback UI with capsule buttons for detected profiles. Selecting a profile previews its `other`/`synced` bookmark count and eight most recently added items; do not include or count `bookmark_bar`. Confirming the selection starts the audit for that profile.

2. **Exclude Favorites Bar, Deduplicate & Normalize:**
   * Parse `input/Bookmarks_work.json` strictly from `roots.other` and `roots.synced`—**completely ignore `roots.bookmark_bar`** so the Favorites bar is never touched, clipped, or reorganized. (Read `roots.bookmark_bar` read-only solely to skip URLs in `other`/`synced` that already exist on the Favorites bar.)
   * Preserve original `date_added` timestamps and original folder paths as metadata, strip tracking parameters (`utm_*`, `fbclid`, `gclid`, `msclkid`, etc.) while keeping functional query parameters, and merge exact duplicate canonical URLs within the processed scope.

3. **Async Liveness Check & Caching:**
   * Check all processed URLs asynchronously with `aiohttp` (max 10 concurrent requests, 10s timeout, realistic browser `User-Agent`, `HEAD` with `GET` fallback).
   * Cache liveness results (`output/cache/liveness/`), HTML bodies (`output/cache/html/`, including `200 OK` HTML from `GET` fallbacks), and Wayback responses (`output/cache/wayback/`) so re-runs are fast and resumable.
   * Route `403` / `429` responses to `MANUAL_REVIEW`.
   * Detect corner cases on `200 OK` responses: parked/for-sale landers, meta-refresh / JS auto-jumps, deep URLs redirected to a site root, and "we have moved" announcement pages.

4. **Dead-Link Archive Salvage:**
   * For `404`, `410`, parked landers, root redirects, or DNS/connection failures, query the Wayback Machine Availability API (`https://archive.org/wayback/available?url=<ENCODED_URL>`) with a `0.5s` polite delay (skipped on disk-cache hits).
   * If a `200` snapshot exists, record both `original_url` and `wayback_url` and prefix the title with `[Archived]`. If not found, retry once with query parameters stripped.
   * Route links with zero snapshots to `Dead_Unarchived` so nothing is permanently lost.

---

## Phase 2: Triage, Pagination, Taxonomy & Editable Checkpoint

1. **Triage Content vs. Bookmarks (With Non-HTML, JS-Shell, Pagination & Online Book Handling):**
   * Route non-HTML `200 OK` documents (`application/pdf`, images, video, audio) directly to `BOOKMARK` without parsing binary bytes as HTML.
   * Inspect page HTML/structure (using `wayback_url` for salvaged links, with consistent browser `User-Agent` headers) and split items into:
     * **`BOOKMARK` (keep for Edge):** Interactive web apps, tools, academic databases/journals, anime/manga platforms, code repositories, homepages, ongoing portals, **PDFs/media**, **AND multi-chapter online books/tutorials/docs** (detect `bookdown`, `gitbook`, `quarto`, `sphinx`, `mkdocs`, or `docusaurus` navigation sidebars so full books stay intact as live Edge bookmarks).
     * **`ARTICLE` (route to Obsidian & remove from Edge):** Self-contained articles, blog posts, single-topic tutorials, essays, or readable guides (scored using word-boundary matching against cleaned body text + title + URL path, after stripping `<script>`, `<style>`, `<nav>`, `<header>`, and `<footer>`). Follow real `rel="next"` pagination links across fetched pages (up to 10 pages) sharing the same host/series so multi-page articles are stitched into one complete Markdown note.
     * **`MANUAL_REVIEW`:** `403`/`429` blocks, login walls, announcement pages, empty responses, empty SPA/JS shells (`#root`, `#app`, `__NEXT_DATA__`, `__NUXT__` with minimal visible text), or ambiguous triage.

2. **Classify by Functional Link Nature (≤3-Level Hierarchy):**
   * Group `BOOKMARK` items (and assign matching YAML tags to `ARTICLE` items) based on domain-level hints and word-boundary keyword scoring across the **nature of the site**:
     * *Learn & Research*
     * *Build & Create*
     * *Tools & Productivity*
     * *Read & Reference*
     * *Media & Entertainment*
     * *Communities & Communication*
     * *Personal Life*
   * Users can rename, add, and remove categories in the local review interface. Persist the list
     in `settings/categories.json`; block removing or renaming any category still assigned in the
     review report until those bookmarks are reassigned. For an in-use rename, add the new category,
     reassign the affected bookmarks, then remove the old category. Newly added categories are
     available for manual review; automatic AI categorization is a future design discussion.
   * Organize `BOOKMARK` items into a **maximum depth of 3 levels** (`Category / Subfolder / Sub-subfolder`) derived from cleaned `original_folder` segments (ignoring generic names like `New folder`, `Favorites`, `Imported`).
   * Merge subfolders with fewer than 4 links bottom-up into their parent folder (Level 3 → Level 2 → Category root).

3. **Mandatory Editable Review Checkpoint:**
   * Export `output/classification_report.csv` listing every processed link's `original_folder`, `url`, `final_or_wayback_url`, `http_status`, `flags` (e.g., `Multi-chapter book`, `Stitched 3 pages`, `Document (PDF)`, `JS Shell`, `Archived`), `bucket`, `category`, `tags`, and `title`.
   * **Stop here and display** summary counts (including how many Favorites bar items were safely excluded) and the proposed ≤3-level folder tree so the user can review or edit `output/classification_report.csv` before generating final outputs.
   * The default review mechanism may also run as `--review`, opening a lightweight loopback-only browser interface at `http://127.0.0.1:8765/`. It must provide bucket/category pill controls, title/tag editing, filtering, checked-row bulk classification, and keyboard shortcuts. It saves valid edits back into `output/classification_report.csv`; direct CSV editing remains supported as the file-based fallback.

### Review Interface Rationale and Design

Directly editing a large CSV is error-prone and impractical for many ambiguous links. The review interface keeps the CSV as the stable, auditable source of truth while separating the data file from the human decision workflow.

* **Lightweight:** Use Python's standard-library HTTP server and vanilla HTML/JavaScript. Do not add Electron, React, or other runtime dependencies.
* **Local-only:** Bind only to `127.0.0.1`. Do not expose the interface to the network or add authentication services.
* **Profile selection:** Before the first audit, provide capsule-style profile buttons and an `other`/`synced` bookmark preview (count plus eight recent additions); selecting a profile starts the existing audit workflow.
* **Existing format:** Read and save `output/classification_report.csv`; do not introduce a competing database or state format.
* **Safety:** Validate bucket and category values before writing. Preserve all non-edited columns. Continue to prohibit live Edge writes and project writes outside `path_guard`.
* **Category management:** Provide the seven defaults above, allow category names to be edited/added/removed in the local UI, persist them in `settings/categories.json`, and reject changes that leave saved report rows assigned to removed or renamed categories.
* **Conflict safety:** Hash the loaded CSV as a review revision. Require that revision on save, serialize concurrent save/revision checks, and return a new revision after success. On conflict, preserve browser edits and explain reload/reapply recovery.
* **Speed:** Surface manual-review items and filters first. Support bulk actions and keyboard shortcuts (`B`, `A`, `M`, `D`) for BOOKMARK, ARTICLE, MANUAL_REVIEW, and Dead_Unarchived. Keep a visible focusable active row and move focus to the next visible row after classification.
* **Fallback:** If the browser interface is unavailable, the user may edit the CSV directly and run `--approve`.

---

## Phase 3: Final Output Generation (Run After `--approve`)

1. **Honor Manual Review Edits:**
   * When `--approve` is run, read `output/classification_report.csv` and apply any manual edits to `bucket`, `category`, `tags`, and `title` before building the final ≤3-level tree and generating outputs.

2. **Generate Obsidian Markdown Archive (`output/obsidian_import/`):**
   * For approved `ARTICLE` items, extract clean main prose in Markdown using `trafilatura` (concatenating multi-page articles in order separated by `---`, and stripping navbars, ads, and Wayback toolbar banners).
   * Disambiguate duplicate note slugs (`-2`, `-3`, …) so notes never overwrite each other.
   * Create `output/obsidian_import/attachments/`. Download article images locally via `aiohttp` (skipping `data:` URIs, and normalizing Wayback URLs with `im_` without double-wrapping existing `/web/<ts>/` prefixes), save them as `<note-slug>-<index>.<ext>`, and rewrite Markdown image links to relative paths (`![alt](attachments/<filename>)`). Keep the remote URL if an image download fails.
   * Add YAML frontmatter to each `.md` file (`title`, `source`, `wayback_url`, `clipped_date`, `original_folder`, `tags`).

3. **Generate Clean Edge Bookmarks (`output/bookmarks_clean.html`):**
   * Export the cleaned ≤3-level `other`/`synced` `BOOKMARK` hierarchy, plus `MANUAL_REVIEW` and `Dead_Unarchived` folders, into valid Netscape Bookmark HTML (without `PERSONAL_TOOLBAR_FOLDER` attributes).
   * Use `wayback_url` for salvaged dead `BOOKMARK` links so exported `[Archived]` bookmarks open the working snapshot, and preserve `ADD_DATE` converted from Edge's 1601-epoch microseconds.
