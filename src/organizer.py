#!/usr/bin/env python3
"""
Downloads Organizer Daemon
Monitors ~/Downloads and categorizes new files into sensible folders.

Classification pipeline (in order):
  1. Temporary/ignored file guard  — skip in-progress downloads, hidden files
  2. Safety guards                 — reject symlinks, path-traversal, bad categories
  3. Rule-based classifier         — topic keywords (topics.toml) then format/extension tiers
  4. Content classifier            — only for files that fell through to "Documents";
                                     reads a small text sample and re-runs topic matching;
                                     leaves file in place if confidence is too low

Edit ~/.config/downloads-organizer/topics.toml to add or retire topic folders.
No restart needed — topics are reloaded on every file event.
"""

import re
import os
import time
import shutil
import logging
import argparse
import subprocess
import tomllib
from pathlib import Path

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
WATCH_DIR   = Path.home() / "Downloads"
CONFIG_DIR  = Path.home() / ".config" / "downloads-organizer"
TOPICS_FILE = CONFIG_DIR / "topics.toml"

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Temporary / ignored file patterns  (never move these)
# ---------------------------------------------------------------------------
_IGNORE_EXTS: frozenset[str] = frozenset({
    ".crdownload", ".part", ".tmp", ".download", ".downloading",
    ".opdownload", ".!ut", ".swp", ".swo", ".temp",
})

_IGNORE_RE: list[re.Pattern] = [
    re.compile(r"^\..+"),        # hidden files (.DS_Store, .gitignore, etc.)
    re.compile(r"^\.~lock\."),   # LibreOffice lock files
    re.compile(r"^~\$"),         # Microsoft Office temp files
]

# ---------------------------------------------------------------------------
# Format / purpose tiers  (fallback when no topic keyword matches)
# Checked in order; first match wins.
# ---------------------------------------------------------------------------
_FORMAT_RULES: list[tuple[str, frozenset[str]]] = [
    ("Development", frozenset({
        ".py", ".rs", ".go", ".ts", ".js", ".jsx", ".tsx",
        ".c", ".cpp", ".h", ".hpp", ".java", ".kt", ".swift",
        ".sh", ".bash", ".zsh", ".fish", ".lua", ".rb", ".php",
        ".patch", ".diff", ".sql",
    })),
    ("Archives", frozenset({
        ".zip", ".7z", ".rar", ".tar", ".tgz", ".tbz2",
        ".gz", ".xz", ".bz2", ".zst",   # single-stream compressed
        ".iso", ".img",
    })),
    ("Installers", frozenset({
        ".deb", ".rpm",
        ".appimage", ".flatpakref", ".snap",
        ".exe", ".msi", ".dmg", ".apk",
    })),
    ("Ebooks", frozenset({
        ".epub", ".mobi", ".azw", ".azw3", ".fb2", ".djvu",
    })),
    ("Spreadsheets", frozenset({
        ".xlsx", ".xls", ".ods", ".csv", ".tsv",
    })),
    ("Presentations", frozenset({
        ".pptx", ".ppt", ".odp", ".key",
    })),
    ("Images", frozenset({
        ".png", ".jpg", ".jpeg", ".webp", ".svg", ".gif",
        ".bmp", ".tiff", ".ico", ".psd", ".raw", ".heic", ".avif",
    })),
    ("Videos", frozenset({
        ".mp4", ".mkv", ".avi", ".mov", ".webm",
        ".flv", ".wmv", ".m4v", ".ogv",
    })),
    ("Audio", frozenset({
        ".mp3", ".wav", ".flac", ".m4a", ".aac",
        ".ogg", ".opus", ".wma",
    })),
    ("Documents", frozenset({
        ".pdf", ".docx", ".doc", ".odt", ".rtf",
        ".txt", ".md", ".rst", ".tex",
    })),
    ("Config-and-Data", frozenset({
        ".json", ".yaml", ".yml", ".toml", ".xml",
        ".ini", ".conf", ".env",
    })),
]

# Compound suffixes matched against the full filename (longest-first)
_COMPOUND_RULES: list[tuple[str, str]] = sorted(
    [
        (".tar.gz",      "Archives"),
        (".tar.xz",      "Archives"),
        (".tar.bz2",     "Archives"),
        (".tar.zst",     "Archives"),
        (".pkg.tar.zst", "Installers"),
    ],
    key=lambda x: -len(x[0]),
)

# Flat O(1) ext → category map (single-extension entries only)
_EXT_MAP: dict[str, str] = {
    ext: cat
    for cat, exts in _FORMAT_RULES
    for ext in exts
}



# ---------------------------------------------------------------------------
# Safety: validate a category folder name
# ---------------------------------------------------------------------------
_SAFE_FOLDER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.+-]*$")

def _safe_category(name: str) -> str:
    """
    Validate that a category name from topics.toml is a safe single path
    component. Raises ValueError for anything that could escape WATCH_DIR
    (path separators, dot-only components, empty strings, etc.).
    """
    if not name or not _SAFE_FOLDER_RE.match(name):
        raise ValueError(f"Unsafe category name rejected: {name!r}")
    # Double-check: the resolved destination must stay inside WATCH_DIR
    candidate = (WATCH_DIR / name).resolve()
    if not candidate.is_relative_to(WATCH_DIR.resolve()):
        raise ValueError(f"Category {name!r} resolves outside Downloads: {candidate}")
    return name


# ---------------------------------------------------------------------------
# Topics config
# ---------------------------------------------------------------------------
Topics = list[tuple[str, list[str]]]   # [(folder, [keyword, ...]), ...]

def load_topics() -> Topics:
    """
    Load user-defined topic rules from topics.toml.
    Returns an empty list (not an error) if the file does not exist.
    Invalid category names are logged and skipped rather than crashing.
    """
    if not TOPICS_FILE.exists():
        return []
    try:
        with open(TOPICS_FILE, "rb") as fh:
            data = tomllib.load(fh)
    except Exception as exc:
        log.warning(f"Could not parse {TOPICS_FILE}: {exc}")
        return []

    topics: Topics = []
    for folder, keywords in data.get("topics", {}).items():
        if not isinstance(keywords, list):
            continue
        try:
            safe = _safe_category(folder)
        except ValueError as exc:
            log.warning(str(exc))
            continue
        topics.append((safe, [str(k).lower() for k in keywords]))
    return topics


# ---------------------------------------------------------------------------
# Keyword matching
# ---------------------------------------------------------------------------
def _keyword_matches(text: str, keyword: str) -> bool:
    """
    Match a keyword against arbitrary lowercased text (stem or extracted content).
    Hyphens, underscores, and spaces are treated as equivalent separators.
    Pure-alphabetic keywords require a word boundary to prevent short-word
    false positives (e.g. "crop" must not match "screenshot").
    """
    norm_text = re.sub(r"[-_ ]+", "-", text)
    norm_kw   = re.sub(r"[-_ ]+", "-", keyword)
    if re.fullmatch(r"[a-z]+", norm_kw):
        return bool(re.search(r"\b" + re.escape(norm_kw) + r"\b", norm_text))
    return norm_kw in norm_text


def _topic_match(text: str, topics: Topics) -> str | None:
    """Return the first topic folder whose any keyword matches text, or None."""
    for folder, keywords in topics:
        if any(_keyword_matches(text, kw) for kw in keywords):
            return folder
    return None


# ---------------------------------------------------------------------------
# Rule-based classifier  (fast, filename-only)
# ---------------------------------------------------------------------------
def _classify_by_rules(path: Path, topics: Topics) -> str:
    """
    Pass 1: topic keywords against lowercased filename stem.
    Pass 2: compound suffixes, then single extension.
    Fallback: Miscellaneous/ for unknown file types.
    """
    stem_lower = path.stem.lower()
    name_lower = path.name.lower()

    # Topic pass
    match = _topic_match(stem_lower, topics)
    if match:
        return match

    # Compound suffixes (.tar.gz etc.)
    for suffix, cat in _COMPOUND_RULES:
        if name_lower.endswith(suffix):
            return cat

    # Single extension
    ext = path.suffix.lower()
    return _EXT_MAP.get(ext, "Miscellaneous")


# ---------------------------------------------------------------------------
# Content classifier  (slow, second-stage, only for ambiguous files)
# ---------------------------------------------------------------------------

# Minimum distinct keyword hits in content to accept a topic classification.
# This prevents a single incidental word match from misfiling a document.
_CONTENT_MIN_HITS = 2

def _extract_text_sample(path: Path, max_chars: int = 1000) -> str:
    """
    Extract a small text sample from a file using only local system tools.
    Returns an empty string on any failure — never raises.
    """
    ext = path.suffix.lower()
    try:
        if ext == ".pdf":
            r = subprocess.run(
                ["pdftotext", "-l", "2", "--", str(path), "-"],
                capture_output=True, text=True, timeout=5,
            )
            return r.stdout[:max_chars]

        if ext in {".txt", ".md", ".rst", ".tex", ".csv",
                   ".html", ".htm", ".xml", ".json", ".yaml", ".yml"}:
            return path.read_text(errors="replace")[:max_chars]

        # For other binary types: extract printable strings (safe, no execution)
        r = subprocess.run(
            ["strings", "-n", "6", "--", str(path)],
            capture_output=True, text=True, timeout=5,
        )
        return r.stdout[:max_chars]

    except Exception as exc:
        log.debug(f"Text extraction failed for {path.name}: {exc}")
        return ""


def _classify_by_content(path: Path, topics: Topics) -> str | None:
    """
    Attempt to classify a file by reading a small text sample from its content
    and matching topic keywords against it.

    Returns a topic folder name if confident, None otherwise.
    Confidence requires at least _CONTENT_MIN_HITS distinct keyword hits,
    or at least 1 hit for a topic that has only 1 keyword defined.

    Always fails safe: any exception returns None.
    """
    if not topics:
        return None

    sample = _extract_text_sample(path)
    if not sample.strip():
        return None

    sample_lower = sample.lower()

    for folder, keywords in topics:
        hits = sum(1 for kw in keywords if _keyword_matches(sample_lower, kw))
        threshold = 1 if len(keywords) == 1 else _CONTENT_MIN_HITS
        if hits >= threshold:
            log.info(
                f"Content classifier: {path.name} → {folder} "
                f"({hits}/{len(keywords)} keyword hits)"
            )
            return folder

    return None


# ---------------------------------------------------------------------------
# Settle: wait for a file to finish writing
# ---------------------------------------------------------------------------
def _wait_for_settle(path: Path, timeout: float = 15.0, interval: float = 0.5) -> bool:
    """
    Poll until the file's size is stable across two consecutive reads.
    Zero-byte files are allowed (stability, not size, is the criterion).
    Returns False only if the file disappears before settling.
    """
    if not path.exists():
        return False
    deadline   = time.monotonic() + timeout
    last_size  = -1
    stable_for = 0.0

    while time.monotonic() < deadline:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return False
        except OSError:
            time.sleep(interval)
            continue
        if size == last_size:
            stable_for += interval
            if stable_for >= interval * 2:
                return True
        else:
            stable_for = 0.0
            last_size  = size
        time.sleep(interval)

    return path.exists()   # timed out but still present — proceed cautiously


# ---------------------------------------------------------------------------
# Collision-safe destination path
# ---------------------------------------------------------------------------
def _unique_dest(dest_dir: Path, filename: str) -> Path:
    target = dest_dir / filename
    if not target.exists():
        return target
    stem = Path(filename).stem
    ext  = Path(filename).suffix
    for n in range(1, 10_000):
        candidate = dest_dir / f"{stem} ({n}){ext}"
        if not candidate.exists():
            return candidate
    raise RuntimeError(f"Cannot find a unique name for {filename!r} in {dest_dir}")


# ---------------------------------------------------------------------------
# Core: process one file through the full pipeline
# ---------------------------------------------------------------------------
def process_file(path: Path, topics: Topics, dry_run: bool = False) -> bool:
    """
    Run the full classification and move pipeline for a single file.
    Returns True if the file was moved (or would be moved in dry-run).
    Returns False if the file was skipped, left in place, or an error occurred.
    """

    # ── Guard 1: must be a real regular file (not a directory, not a symlink) ──
    # Use lstat so symlinks are not followed.
    try:
        st = path.lstat()
    except OSError:
        return False

    import stat as stat_module
    if not stat_module.S_ISREG(st.st_mode):
        # Directories, symlinks, FIFOs, device files — ignore all.
        log.debug(f"Skipping non-regular file: {path.name}")
        return False

    # ── Guard 2: must be directly inside WATCH_DIR (not in a subdirectory) ──
    if path.parent.resolve() != WATCH_DIR.resolve():
        return False

    # ── Guard 3: skip temporary/in-progress downloads ──
    if path.suffix.lower() in _IGNORE_EXTS:
        log.debug(f"Skipping in-progress download: {path.name}")
        return False
    for pat in _IGNORE_RE:
        if pat.match(path.name):
            log.debug(f"Skipping hidden/temp file: {path.name}")
            return False

    # ── Guard 4: wait for the file to finish writing ──
    if not dry_run:
        if not _wait_for_settle(path):
            log.warning(f"File vanished or never settled: {path.name}")
            return False

    # ── Pass 1: fast rule-based classification ──
    category = _classify_by_rules(path, topics)

    # ── Pass 2: content classification (only for document-format files) ──
    # Runs when the file has a recognised document extension (so it would land
    # in Documents/) and the user has defined topics to match against.
    # Content pass can only PROMOTE a file to a topic folder.
    # If it finds nothing, the rule-based result (Documents/) stands — the
    # file is never stranded.
    if category == "Documents" and topics and not dry_run:
        content_category = _classify_by_content(path, topics)
        if content_category:
            log.info(f"Content classifier matched: {path.name} → {content_category}")
            category = content_category

    # ── Move ──
    dest_dir = WATCH_DIR / category

    # ── Guard 5: confirm destination stays inside WATCH_DIR ──
    dest_dir_resolved = dest_dir.resolve()
    if not dest_dir_resolved.is_relative_to(WATCH_DIR.resolve()):
        log.error(
            f"Destination {dest_dir} escapes Downloads — refusing to move {path.name}"
        )
        return False

    if dry_run:
        log.info(f"[DRY RUN] {path.name}  →  {category}/")
        return True

    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = _unique_dest(dest_dir, path.name)

    # ── Guard 6: final destination path check (guards against symlinked category dirs) ──
    dest_resolved = dest.resolve()
    if not dest_resolved.is_relative_to(WATCH_DIR.resolve()):
        log.error(
            f"Resolved destination {dest_resolved} escapes Downloads — "
            f"refusing to move {path.name} (is {dest_dir} a symlink?)"
        )
        return False

    try:
        shutil.move(str(path), str(dest))
        log.info(f"Moved: {path.name}  →  {category}/{dest.name}")
        return True
    except FileNotFoundError:
        log.warning(f"File disappeared before move: {path.name}")
        return False
    except Exception as exc:
        log.error(f"Failed to move {path.name}: {exc}")
        return False


# ---------------------------------------------------------------------------
# Scan: one-shot pass over existing top-level files
# ---------------------------------------------------------------------------
def scan(dry_run: bool = False) -> None:
    topics = load_topics()
    log.info(f"Scanning {WATCH_DIR}  ({len(topics)} user topic(s) loaded)")
    for item in sorted(WATCH_DIR.iterdir()):
        if item.is_file() and not item.is_symlink():
            process_file(item, topics, dry_run=dry_run)


# ---------------------------------------------------------------------------
# Watch: continuous inotifywait loop with automatic restart
# ---------------------------------------------------------------------------
def watch(dry_run: bool = False) -> None:
    log.info(f"Starting watcher on {WATCH_DIR}")
    scan(dry_run=dry_run)

    cmd = [
        "inotifywait", "-m",
        "-e", "close_write",
        "-e", "moved_to",
        "--format", "%w%f",
        str(WATCH_DIR),
    ]

    while True:
        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            log.info("inotifywait started")

            # Reload topics on every event so topics.toml edits take effect
            # immediately without restarting the daemon.
            for line in proc.stdout:
                raw = line.strip()
                if not raw:
                    continue
                filepath = Path(raw)
                topics   = load_topics()
                time.sleep(0.3)   # brief pause to let the file settle slightly
                process_file(filepath, topics, dry_run=dry_run)

            ret = proc.wait()
            log.warning(f"inotifywait exited (code {ret}) — restarting in 3 s")

        except KeyboardInterrupt:
            log.info("Stopping watcher")
            break
        except Exception as exc:
            log.error(f"Watcher error: {exc} — restarting in 3 s")
        finally:
            if proc is not None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()

        time.sleep(3)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main() -> None:
    parser = argparse.ArgumentParser(
        description="Automated Downloads folder organizer",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  downloads-organizer               # watch mode (default, runs as a daemon)
  downloads-organizer --scan        # one-shot scan then exit
  downloads-organizer --dry-run     # preview without moving (watch mode)
  downloads-organizer --scan --dry-run
        """,
    )
    parser.add_argument("--scan",    action="store_true", help="One-shot scan then exit")
    parser.add_argument("--dry-run", action="store_true", help="Preview without moving files")
    args = parser.parse_args()

    if args.scan:
        scan(dry_run=args.dry_run)
    else:
        watch(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
