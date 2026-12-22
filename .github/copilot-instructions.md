# Agent Workflow & Reporting Standards

BrowserBookmarkCleaner audits personal Microsoft Edge bookmarks and prepares an Edge HTML import and Obsidian Markdown notes. These rules apply to every contributor across the repository. The human project manager assigns task scope and reviews handoffs. See the root `MASTER_PROMPT.md` for the project specification and `README.md` for usage.

## 0. Agent declaration

- Start each task with `Agent: <exact tool or model name>`. Use the same identifier throughout the task, including the handoff. For example, use `Codex` or `GitHub Copilot`.

## 1. Branching and commits

- Check `git status --short --branch` before editing. Start from the base assigned by the project manager. For follow-up work on another agent's changes, branch from the revision that contains those changes and record it in the handoff.
- Use a task-specific branch named `<lowercase-agent-name>/<short-task-description>` in the existing project checkout. Hyphenate multiword names, as in `github-copilot/fix-review-save`. Never commit directly to `main`, `dev`, or another agent's branch.
- Keep the diff within the assigned task. Preserve existing edits from other contributors. Stay inside the original project folder: do not create linked worktrees or additional checkouts. If another agent is using the checkout, coordinate before editing rather than creating a worktree. In VS Code/Copilot, use the original project folder directly and disable worktree/isolation.
- For a review-only assignment, report findings with file locations and the behavior affected. Make implementation changes when the assignment includes fixes.

## 2. Project-specific safeguards

- Treat live Edge profiles as read-only. Process the selected profile's `other` and `synced` roots. Read the Favorites bar only to exclude matching URLs. Keep application writes inside the project through `path_guard`.
- Preserve the two-pass workflow. The audit produces the editable CSV. The reviewer can change decisions before requesting final exports with `--approve`.
- Use synthetic fixtures for development and verification. Keep personal bookmark files, URLs, reports, caches, exports, and profile identifiers out of commits and PR summaries.

## 3. Verification before handoff

- Run the fast contract gate with `python scripts/main.py --self-test` after any pipeline change. Exit `0` means pass; exit `73` is dedicated to a broken contract (normal pipeline codes are `0`/`1`/`2`). Fix a `73` before handoff.
- Run the unit suite with `python -m pytest tests/ -q` and the integration fixture with `python tests/e2e_fixture.py`. Run both in a disposable copy containing the changes under review. Tests write to project paths, and the integration fixture clears `output/` and replaces the input copies.
- For offline integration verification, mock the article fetch used by `bookmark_cleanup.obsidian.fetch_html` as well. The current fixture patches the fetch in `liveness`, while the note exporter holds its own imported reference. Disclose any harness adjustment in the handoff.
- Run the repository-configured linter and type checker when available. This project currently configures neither. Leave the corresponding checkbox unchecked and state the reason when a check is unavailable or was skipped.
- Fix failures introduced by the change. Report pre-existing failures and any verification limits. Mark a check as passed only after observing success on the proposed change.

## 4. Mandatory handoff and PR summary

Use the repository's `.github/pull_request_template.md` for both the final task handoff and the PR description, including PRs opened by CLI or API. Fill in the agent and task chunk, list changed paths with their purpose, and retain the four headings and checklist items in order. Record commands, results, and reasons for skipped checks. In the handoff notes, identify the task branch, base revision, timestamp (YYYY/MM/DD HH:MM) of job handoff, and any follow-up the reviewer or next agent needs.

The branch prefix determines the PR label. For example, `github-copilot/fix-review-save` receives `agent:github-copilot`. Use the same prefix for each contribution by that agent.

When changing these instructions, update `.github/copilot-instructions.md` in the same commit and verify that it is byte-for-byte identical to the root `AGENTS.md`.
