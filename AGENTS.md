# Agent Workflow & Reporting Standards

BrowserBookmarkCleaner audits personal Microsoft Edge bookmarks and prepares an Edge HTML import and Obsidian Markdown notes. These rules apply to every contributor across the repository. The human project manager assigns task scope and reviews handoffs. See [MASTER_PROMPT.md](MASTER_PROMPT.md) for the project specification and [README.md](README.md) for usage.

## 0. Agent declaration

- Start each task with `Agent: <exact tool or model name>`. Use the same identifier throughout the task, including the handoff. For example, use `Codex` or `GitHub Copilot`.

## 1. Branching and commits

- Check `git status --short --branch` before editing. Start from the base assigned by the project manager. For follow-up work on another agent's changes, branch from the revision that contains those changes and record it in the handoff.
- Use a task-specific branch named `<lowercase-agent-name>/<short-task-description>`. Hyphenate multiword names, as in `github-copilot/fix-review-save`. Never commit directly to `main`, `dev`, or another agent's branch.
- Keep the diff within the assigned task. Preserve existing edits from other contributors. Use a separate worktree or checkout when another agent is using the same working directory.
- For a review-only assignment, report findings with file locations and the behavior affected. Make implementation changes when the assignment includes fixes.

## 2. Project-specific safeguards

- Treat live Edge profiles as read-only. Process the selected profile's `other` and `synced` roots. Read the Favorites bar only to exclude matching URLs. Keep application writes inside the project through `path_guard`.
- Preserve the two-pass workflow. The audit produces the editable CSV. The reviewer can change decisions before requesting final exports with `--approve`.
- Use synthetic fixtures for development and verification. Keep personal bookmark files, URLs, reports, caches, exports, and profile identifiers out of commits and PR summaries.

## 3. Verification before handoff

- Run the unit suite with `python -m pytest tests/ -q` and the integration fixture with `python tests/e2e_fixture.py`. Run both in a disposable copy containing the changes under review. Tests write to project paths, and the integration fixture clears `output/` and replaces the input copies.
- For offline integration verification, mock the article fetch used by `bookmark_cleanup.obsidian.fetch_html` as well. The current fixture patches the fetch in `liveness`, while the note exporter holds its own imported reference. Disclose any harness adjustment in the handoff.
- Run the repository-configured linter and type checker when available. This project currently configures neither. Leave the corresponding checkbox unchecked and state the reason when a check is unavailable or was skipped.
- Fix failures introduced by the change. Report pre-existing failures and any verification limits. Mark a check as passed only after observing success on the proposed change.

## 4. Mandatory handoff and PR summary

Use the following Markdown block for every completed task. Replace placeholders, retain the headings and field order, and mark successful checks with `[x]`. Use `Needs Follow-up` when a blocker or outstanding change requires another contributor's attention.

```markdown
### Agent Handoff Summary
- **Agent:** <exact tool or model name>
- **Task:** <one-sentence goal>
- **Status:** <Ready for Review | Needs Follow-up>

#### What Changed
- `<path/to/file>`: <brief explanation of the change>

#### Verification
- [ ] Unit/Integration tests passed (`<command run>`)
- [ ] Linter/Typecheck passed (`<command run>`)
- **Manual check needed:** <specific reviewer action, or None>

#### Handoff Notes for Next Agent
- <Task branch and base revision, assumptions, environment changes, or remaining work as applicable>
```
