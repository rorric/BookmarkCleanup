# BookmarkCleanup — Prompt Audit & Build Plan

## Context

Repo `BookmarkCleanup` is fresh (only `README.md`, `LICENSE`). The pasted prompt is a spec for a
modular Python tool that ingests **personal** Edge bookmarks (never the Favorites bar), cleans /
salvages / reorganizes them, and emits an Obsidian Markdown archive + a clean Edge-importable
bookmarks HTML. This document (1) audits the prompt for anything that would stop it producing a
working script, and (2) gives an implementation-ready build plan with the open decisions resolved.

Target run OS: **Windows** (`%LocalAppData%\Microsoft\Edge\User Data\`). Must be **testable on
Linux** via an override + fixtures.

---

## Part 1 — Audit findings

Severity: **BLOCKER** = would prevent a working script / cause data loss if unresolved.
**MAJOR** = wrong or fragile output. **MINOR** = polish.

### Resolved during planning (see Part 2)
- **BLOCKER — Checkpoint control flow undefined.** "Stop here and show me" (Phase 1.1 & 2.3) had no
  mechanism. → Two-pass CLI (`--approve`).
- **BLOCKER — OS/environment.** `%LocalAppData%` is Windows-only; sandbox is Linux. → Windows target,
  `--edge-data-dir`/env override + fixtures for testing.
- **BLOCKER — Missing dependencies.** YAML frontmatter + slugs need libs not listed. → add
  `PyYAML`, `python-slugify`.
- **MAJOR — Triage aggressiveness undefined.** → heuristic + low-confidence → `MANUAL_REVIEW`.

### Remaining prompt defects the build must correct
1. **MAJOR — Dedup vs. tracking-strip contradiction.** "Merge *exact* duplicate URLs" conflicts with
   "strip tracking params": after stripping, near-dupes appear but aren't string-identical. Build must
   define canonicalization + a tie-break (keep earliest `date_added`, then first-seen folder).
2. **MAJOR — Optional bar inspection vs. required count.** Phase 2.3 must report "how many Favorites
   bar items were safely excluded", but Phase 1.2 makes `bookmark_bar` inspection *optional*. → Make
   the read-only `bookmark_bar` scan **required** (used only to build an exclusion set; never written).
3. **MAJOR — Undefined/overlapping thresholds.** "low-word-count" (parked) vs "<120 words"
   (announcement) are fuzzy. → concrete: parked lander `< 50` words; announcement `< 120` words AND
   `1–2` body links.
4. **MAJOR — "deep URL → generic root" false positives.** Trailing-slash / `www` normalization also
   lands on `/`. → only flag dead when original path length `> 1` AND final path in `{"/", ""}` AND
   same host.
5. **MAJOR — Fragile redirect parsing.** `<meta refresh>` + JS `window.location` are regex-heuristic;
   best-effort, mark low-confidence, never hard-fail.
6. **MAJOR — Wayback result check.** Availability API returns the *closest* snapshot; must verify
   `snapshot.status == 200` (not just `available: true`), and add backoff on `429`.
7. **MAJOR — `date_added` units.** Edge/Chrome store microseconds since 1601-01-01; Netscape
   `ADD_DATE` is Unix seconds. Must convert: `unix = edge/1e6 − 11644473600`.
8. **MAJOR — No resume / no cache.** 600–800 URLs × (liveness + content + pagination + images) is
   thousands of requests; a crash loses everything. → disk cache + incremental JSONL progress.
9. **MINOR — "Never write outside project" vs. reading `%LocalAppData%`.** Reads outside are allowed;
   *writes* must be guarded to the project root (path-guard on every output path).
10. **MINOR — Edge file locks on Windows.** `Bookmarks`/`Preferences` may be held open by a running
    Edge. Copy with shared-read + short retry; never write back.
11. **MINOR — Import target assumption.** Edge HTML import lands in *Other favorites* (not the bar) on
    current versions but is version-dependent — note in README.
12. **MINOR — PII / ToS.** `account_info` email is displayed (local only); scraping is personal,
    low-volume — note both.

### Risks (with mitigation)
- Triage misclassification → confidence→`MANUAL_REVIEW` + mandatory checkpoint.
- Network volume/time (10 concurrent, 10s) → minutes; cache makes re-runs cheap.
- Archive.org / site rate limits → polite delay + backoff + `403/429 → MANUAL_REVIEW`.
- Fragile parked/announcement/JS detection → conservative thresholds, flag low confidence.

---

## Part 2 — Resolved decisions

- **Control flow:** two-pass CLI. Pass 1 = Phases 1–2, writes `output/classification_report.csv` +
  proposed tree, prints summary, **exits 0** ("review needed"). Pass 2 = `--approve` (+ optional
  `--profile NAME`) runs Phase 3. Non-interactive, resumable, scriptable.
- **OS:** Windows target; `--edge-data-dir` / `EDGE_DATA_DIR` override; fixtures for Linux CI.
- **Triage:** heuristic scoring; ambiguous BOOKMARK-vs-ARTICLE → `MANUAL_REVIEW`.
- **Deps:** `aiohttp`, `beautifulsoup4`, `trafilatura`, `PyYAML`, `python-slugify` (pinned).

### Defaults set by this plan (adjustable at the checkpoint)
- **Category tree:** top level = the 5 functional categories (scored from content + original-folder
  keywords); subfolder = cleaned original subfolder name when it has `≥ 4` links, else merged into
  parent; hard max depth 2.
- **Dedup tie-break:** earliest `date_added`, then first-seen folder.
- **Tracking denylist:** `utm_*`, `fbclid`, `gclid`, `msclkid`, `mc_cid`, `mc_eid`, `_ga`, `ref_src`,
  `yclid`, `si` + protect functional params (`id`, `page`, `q`, `v`, `list`, `p`, …) via allowlist.
- **Cache/state:** `output/cache/{liveness,html,wayback}/` keyed by `sha256(url)`;
  `output/state/progress.jsonl` for resume.
- **Profile pick:** rank by bookmark count (600–800 hint) + personal-email heuristic; auto-select a
  single strong candidate, else exit 2 listing profiles to choose via `--profile`.

---

## Part 3 — Build plan (ordered)

All code under `scripts/`; all writes confined to project root via a `path_guard()` in `config.py`.

1. **`config.py`** — paths, constants, denylists, thresholds, `path_guard()`, cache/state dirs.
2. **`profile_detect.py`** — scan `User Data\*`, read `Preferences` (`profile.name`, `account_info`),
   count `Bookmarks` JSON; select profile; copy to `input/Bookmarks_backup.json` (untouched) +
   `input/Bookmarks_work.json`. Read-only on live files; shared-read + retry.
3. **`normalize.py`** — parse `roots.other` + `roots.synced` only; build `bookmark_bar` exclusion set
   (required, read-only); strip tracking params; canonicalize + dedup; preserve `date_added` + original
   folder as metadata.
4. **`liveness.py`** — async `aiohttp` (10 concurrent, 10s, browser UA, HEAD→GET fallback on
   405/501/non-2xx); map status; `403/429 → MANUAL_REVIEW`; cache results.
5. **`classify.py`** — parked-domain + auto-jump (redirect chain / meta / JS) + announcement detection;
   Wayback salvage (availability API, `status==200` check, 0.5s delay, strip-params retry,
   `Dead_Unarchived` fallback).
6. **`triage.py`** — fetch content (use `wayback_url` for salvaged); book detection
   (bookdown/gitbook/quarto/sphinx/mkdocs/docusaurus selectors); article pagination
   (`<link rel=next>` + `?page=`/`/2/` same-slug, ≤10 pages); score → BOOKMARK / ARTICLE /
   MANUAL_REVIEW (low confidence → MANUAL).
7. **`taxonomy.py`** — score 5 categories; build ≤2-level tree; merge `<4`-link subfolders.
8. **`report.py`** — write `output/classification_report.csv` (all required columns) + summary counts
   (incl. bar items excluded) + proposed tree; print; exit 0 for approval.
9. **`obsidian.py`** *(pass 2)* — `trafilatura` Markdown; stitch multi-page with `---`; strip nav/ads/
   Wayback toolbar; download images via `im_` raw modifier → `attachments/<slug>-<i>.<ext>`, rewrite
   links, keep remote on failure; YAML frontmatter.
10. **`bookmarks_export.py`** *(pass 2)* — Netscape HTML from other/synced BOOKMARK tree + `MANUAL_REVIEW`
    + `Dead_Unarchived`; convert `date_added`; **no** `PERSONAL_TOOLBAR_FOLDER` attribute.
11. **`main.py`** — orchestrator; two-pass (`--approve`, `--profile`, `--edge-data-dir`); resume from
    `progress.jsonl`.

### Data flow
`live Bookmarks → backup/work (copy) → normalize(other+synced, bar-excluded) → liveness(cache) →
classify(parked/jump/announcement + wayback) → triage(book/article/manual + pagination) → taxonomy →
report.csv + tree → [checkpoint] → obsidian + bookmarks_clean.html`.

### Failure modes & handling
- Crash mid-run → resume via `progress.jsonl` + cache (no refetch).
- Locked live file → shared-read + retry, never write back.
- Site/archive `429` → backoff; persistent → `MANUAL_REVIEW`.
- Ambiguous triage → `MANUAL_REVIEW` (nothing silently dropped).
- Image download fail → keep remote URL.

### Validation
- **Fixtures** under `tests/fixtures/`: sample `Bookmarks` (other/synced/bookmark_bar), parked lander,
  redirect chain, paginated article, bookdown page, 404 page.
- **Unit tests** per module; **mock `aiohttp`** so CI needs no network.
- **Dry run** on fixtures end-to-end (pass 1 → assert report/tree; pass 2 → assert outputs).
- **Manual run** on Windows with `--profile` against real data; verify bar untouched (count reported).

### Out of scope
Editing live Edge files; any Favorites-bar modification; non-personal profiles; automating the actual
Edge HTML import; real-network tests in CI.

### Open questions (non-blocking; defaults above stand unless you say otherwise)
- Whether `MANUAL_REVIEW` / `Dead_Unarchived` should appear as top-level folders in the exported HTML
  (default: yes, so nothing is lost) or be omitted until you triage them.