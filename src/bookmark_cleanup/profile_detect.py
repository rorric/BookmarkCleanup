"""Phase 1.1 — auto-detect the personal Edge profile and copy its Bookmarks file.

Reads the live Edge ``User Data`` tree (read-only), ranks profiles by bookmark count
and account info, selects the personal profile, and copies the ``Bookmarks`` JSON to
``input/Bookmarks_backup.json`` (untouched) and ``input/Bookmarks_work.json``.
"""
from __future__ import annotations

import json
import shutil
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .config import BOOKMARKS_BACKUP, BOOKMARKS_WORK, default_edge_data_dir, path_guard

# Corporate / school email substrings hint at a *work* profile (lower score).
WORK_EMAIL_HINTS = (
    "corp", "work", "company", "internal", "local", "site", "intranet",
)

# Common consumer email domains hint at a *personal* profile (higher score).
PERSONAL_EMAIL_DOMAINS = (
    "gmail.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "icloud.com",
    "proton.me",
    "protonmail.com",
    "yahoo.com",
)


@dataclass
class Profile:
    folder: str
    name: str
    account_email: str
    bookmark_count: int
    score: float = 0.0
    notes: list[str] = field(default_factory=list)

    @property
    def is_personal_candidate(self) -> bool:
        return 600 <= self.bookmark_count <= 800


def _read_json(path: Path) -> dict | None:
    try:
        with path.open("r", encoding="utf-8") as fh:
            return json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError, PermissionError, OSError):
        return None


def _iter_bookmarks(bookmarks: dict) -> Iterator[dict]:
    """Yield URL nodes from the roots processed by the import workflow."""
    roots = bookmarks.get("roots") or {}
    if not isinstance(roots, dict):
        return
    stack: list[dict] = [
        root for name in ("other", "synced")
        if isinstance((root := roots.get(name)), dict)
    ]
    while stack:
        node = stack.pop()
        if not isinstance(node, dict):
            continue
        if node.get("type") == "url" and node.get("url"):
            yield node
        for child in node.get("children", []) or []:
            stack.append(child)


def _count_bookmarks(bookmarks: dict) -> int:
    """Count URL nodes in ``other`` and ``synced``; never inspect the Favorites bar."""
    return sum(1 for _ in _iter_bookmarks(bookmarks))


def profile_preview(
    edge_data_dir: Path, profile: Profile, limit: int = 8
) -> dict[str, object]:
    """Return import-scope bookmark count and the most recently added bookmarks."""
    path = edge_data_dir / profile.folder / "Bookmarks"
    try:
        with path.open("r", encoding="utf-8") as fh:
            bookmarks = json.load(fh)
    except (FileNotFoundError, json.JSONDecodeError, PermissionError, OSError) as exc:
        raise ValueError(f"Could not read bookmarks for profile {profile.folder!r}: {exc}") from exc
    if not isinstance(bookmarks, dict):
        raise ValueError(f"Bookmarks file for profile {profile.folder!r} is not a JSON object")

    dated: list[tuple[int, dict]] = []
    count = 0
    for node in _iter_bookmarks(bookmarks):
        count += 1
        try:
            date_added = int(node.get("date_added", ""))
        except (TypeError, ValueError):
            continue
        dated.append((date_added, node))

    recent = []
    for date_added, node in sorted(dated, key=lambda row: row[0], reverse=True)[:limit]:
        try:
            added = (
                datetime(1601, 1, 1, tzinfo=timezone.utc)
                + timedelta(microseconds=date_added)
            ).isoformat(timespec="seconds")
        except (OverflowError, ValueError):
            added = ""
        recent.append({
            "title": str(node.get("name") or "(untitled bookmark)"),
            "url": str(node["url"]),
            "date_added": added,
        })
    return {"bookmark_count": count, "recent_bookmarks": recent}


def _account_email(prefs: dict) -> str:
    for acc in prefs.get("account_info", []) or []:
        email = acc.get("email") or acc.get("full_name") or ""
        if email:
            return email
    return ""


def _score(profile: Profile) -> None:
    s = 0.0
    if profile.is_personal_candidate:
        s += 5.0
    # Closer to the middle of 600-800 scores higher.
    s += max(0.0, 3.0 - abs(profile.bookmark_count - 700) / 100.0)
    email = profile.account_email.lower()
    if email:
        domain = email.split("@", 1)[1] if "@" in email else ""
        if domain in PERSONAL_EMAIL_DOMAINS:
            s += 3.0
            profile.notes.append("personal email domain")
        elif any(h in email for h in WORK_EMAIL_HINTS):
            s -= 3.0
            profile.notes.append("looks like a work account")
        else:
            s += 1.0
    profile.score = s


def detect_profiles(edge_data_dir: Path | None = None) -> list[Profile]:
    root = edge_data_dir or default_edge_data_dir()
    profiles: list[Profile] = []
    if not root.exists():
        return profiles
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        if child.name != "Default" and not child.name.startswith("Profile"):
            continue
        prefs = _read_json(child / "Preferences") or {}
        bookmarks = _read_json(child / "Bookmarks") or {}
        prof = Profile(
            folder=child.name,
            name=prefs.get("profile", {}).get("name", child.name),
            account_email=_account_email(prefs),
            bookmark_count=_count_bookmarks(bookmarks) if bookmarks else 0,
        )
        _score(prof)
        profiles.append(prof)
    profiles.sort(key=lambda p: p.score, reverse=True)
    return profiles


def format_profiles_table(profiles: list[Profile]) -> str:
    """Format detected profiles for display and confirmation."""
    lines = ["Detected Edge profiles:"]
    for p in profiles:
        note_str = f" [{', '.join(p.notes)}]" if p.notes else ""
        lines.append(
            f"  {p.folder}: {p.bookmark_count} bookmarks, "
            f"name={p.name!r}, email={p.account_email!r}, score={p.score:.1f}{note_str}"
        )
    return "\n".join(lines)


def select_profile(
    profiles: list[Profile], explicit: str | None = None
) -> Profile:
    """Pick the personal profile.

    ``explicit`` (folder name from ``--profile``) wins. Otherwise auto-select only if
    there is a single strong personal candidate (or a single profile overall); if
    ambiguous, raise ``RuntimeError`` so the caller can ask the user to pass ``--profile``.
    """
    if explicit:
        for p in profiles:
            if p.folder == explicit:
                return p
        raise RuntimeError(f"--profile {explicit!r} not found among {len(profiles)} profiles")
    candidates = [p for p in profiles if p.is_personal_candidate]
    if len(candidates) == 1:
        return candidates[0]
    if not candidates and len(profiles) == 1:
        return profiles[0]
    raise RuntimeError(
        "ambiguous profile selection; re-run with --profile <folder>. Candidates: "
        + ", ".join(f"{p.folder} ({p.bookmark_count} bookmarks, score {p.score:.1f})" for p in profiles)
    )


def copy_profile_file(edge_data_dir: Path, profile: Profile, force: bool = False) -> Path:
    """Copy the live ``Bookmarks`` file to backup (untouched) + work (mutable).

    The live file is only read (shared read + retry for Windows locks); never written.
    """
    src = edge_data_dir / profile.folder / "Bookmarks"
    if not src.exists():
        raise FileNotFoundError(f"Bookmarks file not found: {src}")

    backup = path_guard(BOOKMARKS_BACKUP)
    work = path_guard(BOOKMARKS_WORK)

    if force or not backup.exists():
        _locked_copy(src, backup)
    _locked_copy(src, work)
    return work


def _locked_copy(src: Path, dst: Path, retries: int = 5) -> None:
    """Copy *src* to *dst* tolerating transient Windows file locks."""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            shutil.copyfile(src, dst)
            return
        except PermissionError as exc:  # pragma: no cover - windows only
            last = exc
            time.sleep(0.3 * (attempt + 1))
    raise RuntimeError(f"could not copy {src} (locked by Edge?): {last}")
