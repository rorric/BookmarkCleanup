"""Central configuration: paths, constants, denylists, thresholds, path guard.

All *writes* are confined to the project root via ``path_guard``. Reads outside the
project (the live Edge profile) are allowed but never written back.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

# --------------------------------------------------------------------------- paths
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

INPUT_DIR = PROJECT_ROOT / "input"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"
OUTPUT_DIR = PROJECT_ROOT / "output"

CACHE_DIR = OUTPUT_DIR / "cache"
LIVENESS_CACHE = CACHE_DIR / "liveness"
HTML_CACHE = CACHE_DIR / "html"
WAYBACK_CACHE = CACHE_DIR / "wayback"
STATE_DIR = OUTPUT_DIR / "state"
PROGRESS_FILE = STATE_DIR / "progress.jsonl"

OBSIDIAN_DIR = OUTPUT_DIR / "obsidian_import"
ATTACHMENTS_DIR = OBSIDIAN_DIR / "attachments"

BOOKMARKS_BACKUP = INPUT_DIR / "Bookmarks_backup.json"
BOOKMARKS_WORK = INPUT_DIR / "Bookmarks_work.json"

CLASSIFICATION_REPORT = OUTPUT_DIR / "classification_report.csv"
BOOKMARKS_CLEAN_HTML = OUTPUT_DIR / "bookmarks_clean.html"
CATEGORY_SETTINGS = PROJECT_ROOT / "settings" / "categories.json"


def path_guard(path: Path | str) -> Path:
    """Resolve *path* and assert it lives inside the project root.

    Raises ``ValueError`` if the resolved path escapes :data:`PROJECT_ROOT`.
    """
    p = Path(path).resolve()
    root = PROJECT_ROOT.resolve()
    if p != root and root not in p.parents:
        raise ValueError(f"path escapes project root: {p}")
    return p


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Write *text* to *path* atomically via a temp file + ``os.replace``.

    The temp file is created in the destination directory so the replace stays on
    the same filesystem. The destination must already pass :func:`path_guard`.
    """
    path = path_guard(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


DEFAULT_CATEGORY_RECORDS = (
    ("learn-research", "Learn & Research"),
    ("build-create", "Build & Create"),
    ("tools-productivity", "Tools & Productivity"),
    ("read-reference", "Read & Reference"),
    ("media-entertainment", "Media & Entertainment"),
    ("communities-communication", "Communities & Communication"),
    ("personal-life", "Personal Life"),
)
DEFAULT_CATEGORIES = tuple(name for _, name in DEFAULT_CATEGORY_RECORDS)


def validate_category_records(records: object) -> tuple[tuple[str, str], ...]:
    if not isinstance(records, list) or not records:
        raise ValueError("categories must be a non-empty list")
    cleaned: list[tuple[str, str]] = []
    seen_ids: set[str] = set()
    seen_names: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            raise ValueError("each category must include an id and name")
        category_id = record.get("id")
        name = record.get("name")
        if not isinstance(category_id, str) or not re.fullmatch(r"[a-z0-9-]{1,80}", category_id):
            raise ValueError("category ids must contain only lowercase letters, numbers, and hyphens")
        if not isinstance(name, str):
            raise ValueError("category names must be strings")
        name = name.strip()
        if not name or len(name) > 100 or any(ord(char) < 32 for char in name):
            raise ValueError("category names must be 1-100 printable characters")
        name_key = name.casefold()
        if category_id in seen_ids:
            raise ValueError(f"duplicate category id: {category_id!r}")
        if name_key in seen_names:
            raise ValueError(f"duplicate category name: {name!r}")
        seen_ids.add(category_id)
        seen_names.add(name_key)
        cleaned.append((category_id, name))
    return tuple(cleaned)


def get_category_records() -> tuple[tuple[str, str], ...]:
    path = path_guard(CATEGORY_SETTINGS)
    if not path.exists():
        return DEFAULT_CATEGORY_RECORDS
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"cannot read category settings {path}: {exc}") from exc
    return validate_category_records(data)


def get_categories() -> tuple[str, ...]:
    return tuple(name for _, name in get_category_records())


def categories_revision() -> str:
    path = path_guard(CATEGORY_SETTINGS)
    if path.exists():
        content = path.read_bytes()
    else:
        content = json.dumps(
            [{"id": category_id, "name": name} for category_id, name in DEFAULT_CATEGORY_RECORDS],
            ensure_ascii=False,
        ).encode("utf-8")
    return hashlib.sha256(content).hexdigest()


def save_category_records(records: object) -> tuple[tuple[str, str], ...]:
    validated = validate_category_records(records)
    payload = json.dumps(
        [{"id": category_id, "name": name} for category_id, name in validated],
        ensure_ascii=False,
        indent=2,
    ) + "\n"
    atomic_write_text(CATEGORY_SETTINGS, payload)
    return validated


def ensure_dirs() -> None:
    """Create every output directory we may write into (guarded)."""
    for d in (
        INPUT_DIR,
        OUTPUT_DIR,
        CACHE_DIR,
        LIVENESS_CACHE,
        HTML_CACHE,
        WAYBACK_CACHE,
        STATE_DIR,
        OBSIDIAN_DIR,
        ATTACHMENTS_DIR,
    ):
        path_guard(d).mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------- edge
def default_edge_data_dir() -> Path:
    """Windows default for ``%LocalAppData%\\Microsoft\\Edge\\User Data``.

    Overridable via ``--edge-data-dir`` or ``EDGE_DATA_DIR`` for non-Windows testing.
    """
    override = os.environ.get("EDGE_DATA_DIR")
    if override:
        return Path(override)
    local = os.environ.get("LOCALAPPDATA")
    if local:
        return Path(local) / "Microsoft" / "Edge" / "User Data"
    # Non-Windows fallback (for fixtures / CI); real runs pass --edge-data-dir.
    return Path.home() / ".config" / "microsoft-edge" / "User Data"


# --------------------------------------------------------------------------- http
MAX_CONCURRENCY = 10
REQUEST_TIMEOUT = 10.0  # seconds
HTML_CACHE_MAX_BYTES = 5 * 1024 * 1024  # 5 MB ceiling for caching GET bodies
VERIFY_SSL = False  # personal-use default; flip to True to verify certs
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36 Edg/124.0.0.0"
)
WAYBACK_DELAY = 0.5  # polite delay between availability requests
MAX_PAGES = 10  # pagination stitch limit
LOW_PARKED_WORDS = 50  # parked lander word-count ceiling
ANNOUNCE_WORDS = 120  # announcement-page word-count ceiling
JS_SHELL_WORDS = 35  # empty SPA / JS shell word-count ceiling

# --------------------------------------------------------------------------- urls
# Hosts that indicate a parked / for-sale lander.
PARKED_HOSTS = {
    "sedoparking.com",
    "dan.com",
    "afternic.com",
    "hugedomains.com",
    "bodis.com",
    "parkingcrew.net",
}
PARKED_PHRASES = (
    "domain is for sale",
    "buy this domain",
    "inquire about this domain",
)
ANNOUNCE_PHRASES = (
    "we have moved",
    "this page has moved",
    "click here to continue",
    "new home",
)

# Tracking params to strip (prefix match for utm_*).
TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "msclkid",
    "mc_cid",
    "mc_eid",
    "_ga",
    "ref_src",
    "yclid",
    "si",
    "igshid",
}
TRACKING_PREFIXES = ("utm_",)

# Functional params that must never be stripped (allowlist).
PROTECTED_PARAMS = {
    "id",
    "page",
    "p",
    "q",
    "v",
    "list",
    "query",
    "search",
    "qid",
    "tid",
    "slug",
    "book",
    "chapter",
    "section",
    "lang",
    "locale",
}

# Non-HTML content-type prefixes routed directly to BOOKMARK.
DOCUMENT_CONTENT_TYPES = (
    "application/pdf",
)
MEDIA_CONTENT_PREFIXES = (
    "image/",
    "video/",
    "audio/",
)

# --------------------------------------------------------------------------- triage
# DOM/class signatures that identify multi-chapter online books (kept as BOOKMARK).
BOOK_SIGNATURES = {
    "bookdown": ("bookdown", "book-body", "book-page"),
    "gitbook": ("gitbook", "book-summary", "page-inner"),
    "quarto": ("quarto-sidebar", "quarto-title", "sidebar nav"),
    "sphinx": ("sphinxsidebar", "wy-menu", "rst-content"),
    "mkdocs": ("md-sidebar", "md-content", "md-source"),
    "docusaurus": ("theme-doc-sidebar", "menu__list", "docMainContainer"),
}

# Domain-level hints mapping host suffixes/substrings to a default category.
DOMAIN_CATEGORY_HINTS: dict[str, tuple[str, ...]] = {
    "learn-research": (
        "arxiv.org", "scholar.google.", "doi.org", "sciencedirect.com",
        "springer.com", "ieee.org", "acm.org", "jstor.org", "pubmed.ncbi.nlm.nih.gov",
        "researchgate.net", "semanticscholar.org", "coursera.org", "edx.org",
        "mit.edu", "stanford.edu", "readthedocs.io", "bookdown.org",
    ),
    "build-create": (
        "github.com", "gitlab.com", "bitbucket.org", "huggingface.co",
        "pypi.org", "npmjs.com", "kaggle.com",
        "openai.com", "anthropic.com", "colab.research.google.com",
        "jupyter.org", "docker.com", "kubernetes.io", "mozilla.org",
        "figma.com",
    ),
    "tools-productivity": (
        "virustotal.com", "regex101.com", "canva.com",
        "notion.so", "excalidraw.com", "draw.io", "diagrams.net", "ilovepdf.com",
        "smallpdf.com", "remove.bg", "tinypng.com",
    ),
    "read-reference": (
        "wikipedia.org", "wikihow.com", "britannica.com", "dictionary.com",
        "merriam-webster.com", "archive.org",
    ),
    "media-entertainment": (
        "myanimelist.net", "anilist.co", "mangadex.org", "novelupdates.com",
        "syosetu.com", "kakuyomu.jp", "webtoons.com", "crunchyroll.com",
        "anilist.", "kitsu.io", "anime-planet.com", "youtube.com", "imdb.com",
        "goodreads.com",
    ),
    "communities-communication": (
        "reddit.com", "discord.com", "discord.gg", "stackoverflow.com",
        "stackexchange.com", "lemmy.world",
    ),
    "personal-life": (
        "amazon.", "booking.com", "tripadvisor.com", "healthline.com",
    ),
}

# Keyword hints mapping original-folder / title / tag tokens to a category (word-boundary matched).
CATEGORY_KEYWORDS = {
    "learn-research": (
        "research", "paper", "journal", "thesis", "study", "course", "lecture",
        "manual", "docs", "documentation", "education", "science", "academic",
        "university", "textbook", "tutorial", "learning",
    ),
    "build-create": (
        "dev", "code", "coding", "github", "gitlab", "ai", "ml", "llm", "data",
        "api", "python", "javascript", "typescript", "rust", "notebook", "model",
        "dataset", "programming", "software", "cli", "docker", "design",
        "creative", "illustration", "project",
    ),
    "tools-productivity": (
        "utility", "utilities", "converter", "generator", "service", "dashboard",
        "calc", "calculator", "editor", "compress", "pdf", "formatter", "viewer",
        "productivity", "task", "calendar", "workflow", "automation",
    ),
    "read-reference": (
        "article", "blog", "news", "reference", "wiki", "dictionary",
        "encyclopedia", "lookup", "reading", "essay", "magazine", "guide",
    ),
    "media-entertainment": (
        "anime", "manga", "novel", "light novel", "webtoon", "manhwa", "manhua",
        "doujin", "chapter", "episode", "otaku", "vtuber", "movie", "film",
        "streaming", "video", "music", "gaming", "game",
    ),
    "communities-communication": (
        "community", "forum", "discussion", "social", "reddit", "discord",
        "chat", "q&a", "group", "message board",
    ),
    "personal-life": (
        "life", "lifestyle", "recipe", "travel", "health", "fitness", "home",
        "finance", "shop", "shopping", "booking", "family", "personal",
    ),
}

# Generic folder names to skip when building subfolders below the top-level category.
GENERIC_FOLDER_NAMES = {
    "",
    "(root)",
    "new folder",
    "favorites",
    "other favorites",
    "bookmarks",
    "imported",
    "misc",
}

# Subfolder merge threshold & max tree depth (Category -> Subfolder -> Sub-subfolder).
MIN_LINKS_PER_SUBFOLDER = 4
MAX_TREE_DEPTH = 3


# --------------------------------------------------------------------------- cache
def cache_key(*parts: str) -> str:
    return hashlib.sha256(" ".join(parts).encode("utf-8")).hexdigest()


def liveness_path(url: str) -> Path:
    return path_guard(LIVENESS_CACHE / f"{cache_key(url)}.json")


def html_path(url: str) -> Path:
    return path_guard(HTML_CACHE / f"{cache_key(url)}.html")


def wayback_path(url: str) -> Path:
    return path_guard(WAYBACK_CACHE / f"{cache_key(url)}.json")
