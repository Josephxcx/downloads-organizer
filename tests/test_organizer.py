"""
Integration tests for the Downloads Organizer.

Tests run against the real filesystem using temporary sandbox directories.
The live daemon must be stopped (or tests run standalone); process_file() is
called directly for deterministic, timing-independent results.

Usage:
    python3 tests/test_organizer.py
"""

import importlib.util
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

# ── Load the module from its installed location ───────────────────────────────
_ORGANIZER = Path.home() / ".config" / "downloads-organizer" / "organizer.py"
spec = importlib.util.spec_from_file_location("organizer", _ORGANIZER)
mod  = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# ── Test harness ─────────────────────────────────────────────────────────────
results: list[tuple[bool, str]] = []

def record(name: str, cond: bool, detail: str = "") -> None:
    results.append((cond, name))
    print(f"  {'✓' if cond else '✗'}  {name}")
    if not cond and detail:
        print(f"     {detail}")


class Sandbox:
    """Temporary Downloads root with its own isolated WATCH_DIR."""

    def __init__(self):
        self._td = tempfile.mkdtemp(prefix="dl_test_")
        self.root = Path(self._td) / "Downloads"
        self.root.mkdir()
        mod.WATCH_DIR = self.root

    def file(self, name: str, content: bytes | str = b"data") -> Path:
        p = self.root / name
        p.write_bytes(content if isinstance(content, bytes) else content.encode())
        return p

    def process(self, name: str, topics=None, dry_run: bool = False) -> bool:
        if topics is None:
            topics = _DEFAULT_TOPICS
        return mod.process_file(self.root / name, topics, dry_run=dry_run)

    def exists(self, *parts: str) -> bool:
        return (self.root / Path(*parts)).exists()

    def cleanup(self) -> None:
        mod.WATCH_DIR = Path.home() / "Downloads"
        shutil.rmtree(self._td, ignore_errors=True)


# Generic topics used as test fixtures — domain-agnostic.
_DEFAULT_TOPICS = [
    ("Finance",     ["invoice", "receipt", "budget"]),
    ("Recruitment", ["vacancy", "recruitment", "resume"]),
    ("Tech-Notes",  ["changelog", "crash-report"]),
]


# ─────────────────────────────────────────────────────────────────────────────
# [0] Fallback semantics — rule layer in isolation
# ─────────────────────────────────────────────────────────────────────────────
print("\n[0] Fallback semantics — rule layer only")
_t = [("Finance", ["invoice", "budget"])]
for name, t, expected in [
    ("invoice-q3.pdf", _t,  "Finance"),        # topic keyword in filename
    ("report.pdf",     _t,  "Documents"),       # doc format, no topic match
    ("notes.txt",      _t,  "Documents"),       # doc format, no topic match
    ("photo.png",      _t,  "Images"),          # media format
    ("archive.tar.gz", _t,  "Archives"),        # archive
    ("script.py",      _t,  "Development"),     # dev format
    ("file.xyz",       _t,  "Miscellaneous"),   # unknown extension
    ("nodot",          _t,  "Miscellaneous"),   # no extension
]:
    got = mod._classify_by_rules(Path(f"/fake/{name}"), t)
    record(f"_classify_by_rules: {name} → {expected}", got == expected,
           f"got={got!r}")


# ─────────────────────────────────────────────────────────────────────────────
# [1] Normal downloads
# ─────────────────────────────────────────────────────────────────────────────
print("\n[1] Normal downloads")
s = Sandbox()
for name, cat in [
    ("photo.png",          "Images"),
    ("video.mp4",          "Videos"),
    ("song.flac",          "Audio"),
    ("archive.zip",        "Archives"),
    ("app.deb",            "Installers"),
    ("book.epub",          "Ebooks"),
    ("data.csv",           "Spreadsheets"),
    ("slides.pptx",        "Presentations"),
    ("script.py",          "Development"),
    ("config.yaml",        "Config-and-Data"),
    ("package.tar.gz",     "Archives"),
    ("pkg.pkg.tar.zst",    "Installers"),
    ("invoice-q3.pdf",     "Finance"),         # topic keyword match
    ("vacancy-notice.pdf", "Recruitment"),     # topic keyword match
    ("changelog-1.0.md",   "Tech-Notes"),      # topic keyword match
]:
    s.file(name)
    res = s.process(name)
    record(f"{name} → {cat}", res and s.exists(cat, name))

# .txt is a document format; content="data" has no topic keyword hit.
# NEW semantics: content pass finds nothing → Documents/ (not stranded).
s.file("notes.txt")
res = s.process("notes.txt")
record("notes.txt + active topics, no content hit → Documents/",
       res and s.exists("Documents", "notes.txt"))
s.cleanup()


# ─────────────────────────────────────────────────────────────────────────────
# [2] Duplicate filenames — collision avoidance
# ─────────────────────────────────────────────────────────────────────────────
print("\n[2] Duplicate filenames")
s = Sandbox()
(s.root / "Images").mkdir()
(s.root / "Images" / "photo.png").write_bytes(b"original")

s.file("photo.png", b"dup1"); s.process("photo.png")
record("1st dup → photo (1).png", s.exists("Images", "photo (1).png"))

s.file("photo.png", b"dup2"); s.process("photo.png")
record("2nd dup → photo (2).png", s.exists("Images", "photo (2).png"))

record("Original untouched",
       (s.root / "Images" / "photo.png").read_bytes() == b"original")
s.cleanup()


# ─────────────────────────────────────────────────────────────────────────────
# [3] Large file — settle timing
# ─────────────────────────────────────────────────────────────────────────────
print("\n[3] Large file — settle timing")
s = Sandbox()
large = s.root / "bigfile.iso"

def _grow():
    with open(large, "wb") as fh:
        for _ in range(6):
            fh.write(os.urandom(512 * 1024))
            fh.flush()
            time.sleep(0.25)

t = threading.Thread(target=_grow, daemon=True)
t.start()
time.sleep(0.1)   # let writer get a head start

t0 = time.monotonic()
settled = mod._wait_for_settle(large, timeout=10.0)
elapsed = time.monotonic() - t0
t.join()

record("Large file settle: not premature", settled and elapsed >= 1.0,
       f"settled={settled}, elapsed={elapsed:.2f}s")
res = mod.process_file(large, [])
record("Large file moved after settling", res and s.exists("Archives", "bigfile.iso"))
s.cleanup()


# ─────────────────────────────────────────────────────────────────────────────
# [4] Misleading filenames — content classifier
# ─────────────────────────────────────────────────────────────────────────────
print("\n[4] Misleading filenames — content classifier")
s = Sandbox()
topics = [("Finance", ["invoice", "budget", "receipt"])]

# 4a: content has ≥2 topic keyword hits → promoted to topic folder
finance_text = "INVOICE #1234\nBudget allocation and receipt confirmation\n" * 5
with patch.object(mod, "_extract_text_sample", return_value=finance_text):
    s.file("document.pdf")
    res = mod.process_file(s.root / "document.pdf", topics)
record("Finance content ≥2 hits → Finance/",
       res and s.exists("Finance", "document.pdf"))

# 4b: filename match always wins (content pass not reached)
s.file("invoice-annual.pdf")
s.process("invoice-annual.pdf", topics=topics)
record("Filename match wins before content pass",
       s.exists("Finance", "invoice-annual.pdf"))

# 4c: only 1 keyword hit in content (below threshold) → Documents/ (not stranded)
with patch.object(mod, "_extract_text_sample", return_value="Invoice for services."):
    s.file("document2.pdf")
    res = mod.process_file(s.root / "document2.pdf", topics)
record("1 hit below threshold → Documents/ (not stranded)",
       res and s.exists("Documents", "document2.pdf"))

# 4d: extraction returns empty string → Documents/ (not stranded)
with patch.object(mod, "_extract_text_sample", return_value=""):
    s.file("unreadable.pdf")
    res = mod.process_file(s.root / "unreadable.pdf", topics)
record("Unreadable PDF → Documents/, no crash",
       res and s.exists("Documents", "unreadable.pdf"))
s.cleanup()


# ─────────────────────────────────────────────────────────────────────────────
# [5] Symlinks
# ─────────────────────────────────────────────────────────────────────────────
print("\n[5] Symlinks")
s = Sandbox()
tdp = Path(s._td)

# 5a: symlink pointing outside Downloads
outside = tdp / "sensitive.txt"
outside.write_text("secret")
(s.root / "innocent.txt").symlink_to(outside)
record("Symlink to outside → skipped",
       not s.process("innocent.txt") and outside.exists())

# 5b: symlink pointing to a file inside Downloads (still a symlink → skipped)
real = s.file("real.png")
(s.root / "alias.png").symlink_to(real)
record("Symlink to inside → skipped",
       not s.process("alias.png") and (s.root / "alias.png").is_symlink())

# 5c: category folder is itself a symlink to outside Downloads
(s.root / "Images").symlink_to(tdp)
s.file("photo.png")
record("Symlinked category dir → move refused",
       not s.process("photo.png") and s.exists("photo.png"))

# 5d: circular symlink
circ = s.root / "circular.pdf"
circ.symlink_to(circ)
record("Circular symlink → skipped", not s.process("circular.pdf"))
s.cleanup()


# ─────────────────────────────────────────────────────────────────────────────
# [6] Interrupted / in-progress downloads
# ─────────────────────────────────────────────────────────────────────────────
print("\n[6] Interrupted / in-progress downloads")
s = Sandbox()
for name in [
    "video.mp4.crdownload", "archive.zip.part", "file.tmp", "file.download",
    ".DS_Store", ".~lock.document.pdf", "~$report.docx", "file.downloading",
]:
    s.file(name)
    record(f"{name!r} → skipped", not s.process(name))

# File that vanishes between detection and processing
van = s.root / "vanishing.pdf"
van.write_bytes(b"data")
van.unlink()
record("Vanished file → no crash, returns False",
       not mod.process_file(van, []))
s.cleanup()


# ─────────────────────────────────────────────────────────────────────────────
# [7] Nested directory events
# ─────────────────────────────────────────────────────────────────────────────
print("\n[7] Nested directory events")
s = Sandbox()

(s.root / "Images").mkdir()
nested = s.root / "Images" / "sorted.png"
nested.write_bytes(b"img")
record("File inside subdir → skipped (parent guard)",
       not mod.process_file(nested, []) and nested.exists())

subdir = s.root / "SomeFolder"
subdir.mkdir()
record("Directory node → skipped (lstat guard)", not mod.process_file(subdir, []))

deep = s.root / "a" / "b" / "c"
deep.mkdir(parents=True)
df = deep / "file.txt"
df.write_text("deep")
record("Deeply nested file → skipped", not mod.process_file(df, []) and df.exists())
s.cleanup()


# ─────────────────────────────────────────────────────────────────────────────
# [8] Malformed topics.toml
# ─────────────────────────────────────────────────────────────────────────────
print("\n[8] Malformed topics.toml")
_orig_tf = mod.TOPICS_FILE
with tempfile.TemporaryDirectory() as cfg_tmp:
    cfg = Path(cfg_tmp)
    mod.TOPICS_FILE = cfg / "topics.toml"

    record("Missing file → []", mod.load_topics() == [])

    (cfg / "topics.toml").write_text("[topics]\nBAD = {unclosed")
    record("Invalid TOML → []", mod.load_topics() == [])

    (cfg / "topics.toml").write_text('[topics]\n"../../etc" = ["evil"]')
    record("Path traversal folder name → filtered", mod.load_topics() == [])

    (cfg / "topics.toml").write_text('[topics]\n"/etc/passwd" = ["evil"]')
    record("Absolute path folder name → filtered", mod.load_topics() == [])

    (cfg / "topics.toml").write_text('[topics]\n"Finance" = "invoice"')
    record("Non-list keywords → entry skipped", mod.load_topics() == [])

    (cfg / "topics.toml").write_text('[topics]\n"" = ["keyword"]')
    record("Empty folder name → filtered", mod.load_topics() == [])

    (cfg / "topics.toml").write_text(
        '[topics]\n"../../evil" = ["x"]\n"Finance" = ["invoice", "receipt"]'
    )
    r = mod.load_topics()
    record("Mixed valid+invalid → only valid entries loaded",
           len(r) == 1 and r[0][0] == "Finance")

    (cfg / "topics.toml").write_text('[other]\nkey = "value"')
    record("No [topics] section → []", mod.load_topics() == [])

    (cfg / "topics.toml").write_text('[topics]\n"Finance" = [42, "invoice", true]')
    r = mod.load_topics()
    record("Non-string keywords coerced to str",
           len(r) == 1 and "42" in r[0][1])

mod.TOPICS_FILE = _orig_tf


# ─────────────────────────────────────────────────────────────────────────────
# [9] Additional edge cases
# ─────────────────────────────────────────────────────────────────────────────
print("\n[9] Additional edge cases")
s = Sandbox()

# No extension, no topics → Miscellaneous (unknown type)
s.file("README")
s.process("README", topics=[])
record("No extension, no topics → Miscellaneous/",
       s.exists("Miscellaneous", "README"))

# No extension, with topics → Miscellaneous (extension unknown, content pass skipped)
s.file("README2")
s.process("README2")
record("No extension, with topics → Miscellaneous/",
       s.exists("Miscellaneous", "README2"))

# File whose name is "..."
s.file("...", b"data")
record("File named '...' → skipped (hidden pattern)",
       not mod.process_file(s.root / "...", [], dry_run=True))

# Unicode filename, .docx extension → Documents/ (content="data", no topic hit)
s.file("Résumé 2025.docx")
res = s.process("Résumé 2025.docx")
record("Unicode .docx, no content hit → Documents/",
       res and s.exists("Documents", "Résumé 2025.docx"))

# Unicode filename, no topics → Documents/ (confident, no content pass)
s.file("Résumé 2026.docx")
res = s.process("Résumé 2026.docx", topics=[])
record("Unicode .docx, no topics → Documents/",
       s.exists("Documents", "Résumé 2026.docx"))

# Zero-byte PDF → Documents/ (extraction returns ""; rule result stands)
s.file("empty.pdf", b"")
res = s.process("empty.pdf")
record("Zero-byte PDF → Documents/ (not stranded)",
       res and s.exists("Documents", "empty.pdf"))

# dry-run: returns True but nothing is moved
s.file("drytest.png")
res = s.process("drytest.png", dry_run=True)
record("dry-run → True, file not moved",
       res and s.exists("drytest.png") and not s.exists("Images", "drytest.png"))

# Script disguised as .pdf with no topic keyword hits → Documents/
shell = b"#!/bin/sh\nrm -rf /"
s.file("totally-normal.pdf", shell)
with patch.object(mod, "_extract_text_sample",
                  return_value=shell.decode(errors="replace")):
    res = mod.process_file(
        s.root / "totally-normal.pdf",
        [("Finance", ["invoice", "budget"])],
    )
record("Script as .pdf, no topic hits → Documents/",
       res and s.exists("Documents", "totally-normal.pdf"))

# Category dir already exists before move
(s.root / "Videos").mkdir()
s.file("clip.mp4")
res = s.process("clip.mp4")
record("Pre-existing category dir → no error, file moved",
       res and s.exists("Videos", "clip.mp4"))
s.cleanup()


# ── Summary ───────────────────────────────────────────────────────────────────
total  = len(results)
passed = sum(1 for ok, _ in results if ok)
failed = [name for ok, name in results if not ok]

print(f"\n{'='*60}")
print(f"Results: {passed}/{total} passed")

if failed:
    print(f"\nFAILED ({len(failed)}):")
    for name in failed:
        print(f"  ✗  {name}")
    sys.exit(1)
else:
    print("All tests passed.")
