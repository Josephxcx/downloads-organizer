# downloads-organizer

Automated Downloads folder organizer for Linux. Watches `~/Downloads` with
`inotifywait` and moves new files into sensible category folders as they arrive.

## How it works

Every new file goes through two passes:

1. **Rule-based classification** (fast, filename-only):
   - Matches against your user-defined topic keywords (`topics.toml`)
   - Falls back to built-in format/purpose categories by file extension

2. **Content classification** (optional second stage):
   - Only activates for files with document extensions (`.pdf`, `.txt`, `.md`, etc.)
   - Extracts a small text sample (`pdftotext`, `strings`) and re-runs topic
     keyword matching against the content
   - Can only *promote* a file to a topic folder — never strands it

### Fallback hierarchy

| File type | Destination |
|---|---|
| Filename matches a topic keyword | Your topic folder |
| Document format, topic found in content (≥2 keyword hits) | Your topic folder |
| Document format, no topic match | `Documents/` |
| Media / archive / development format | Its format category |
| Unknown or missing extension | `Miscellaneous/` |

### Built-in format categories

`Images` · `Videos` · `Audio` · `Archives` · `Installers` · `Ebooks` ·
`Spreadsheets` · `Presentations` · `Development` · `Config-and-Data` ·
`Documents` · `Miscellaneous`

## Requirements

- Python 3.11+ (uses `tomllib` from stdlib)
- `inotify-tools` (`inotifywait`)
- `pdftotext` (optional — from `poppler-utils`; improves PDF classification)
- Linux with systemd user session

### Install dependencies

```bash
# Arch / Omarchy
sudo pacman -S inotify-tools poppler

# Debian / Ubuntu
sudo apt install inotify-tools poppler-utils
```

## Installation

```bash
git clone <repo-url> downloads-organizer
cd downloads-organizer
bash install.sh
```

`install.sh` does exactly four things:
1. Copies `src/organizer.py` to `~/.config/downloads-organizer/`
2. Places `topics.example.toml` as `~/.config/downloads-organizer/topics.toml`
   (skipped if one already exists)
3. Installs and enables the systemd user service
4. Symlinks the CLI to `~/.local/bin/downloads-organizer`

## Configuration

Edit `~/.config/downloads-organizer/topics.toml` to define your topic folders.
The organizer reloads this file on every file event — **no restart needed**.

```toml
[topics]

"Finance" = [
    "invoice",
    "receipt",
    "bank-statement",
    "tax-return",
]

"University" = [
    "assignment",
    "thesis",
    "lecture-notes",
    "semester",
]
```

See `topics.example.toml` for keyword matching rules and more examples.

> **This file is personal.** `topics.toml` is in `.gitignore` and is never
> committed to the repository. Back it up separately if needed.

## Usage

```bash
# Service management
systemctl --user status downloads-organizer.service
systemctl --user restart downloads-organizer.service
journalctl --user -u downloads-organizer.service -f

# CLI
downloads-organizer                 # watch mode (same as the service)
downloads-organizer --scan          # one-shot: organize existing files and exit
downloads-organizer --dry-run       # preview without moving anything
downloads-organizer --scan --dry-run
```

## Uninstall

```bash
bash uninstall.sh
```

Removes the service, CLI symlink, and `organizer.py`. Your `topics.toml` and
all sorted files in `~/Downloads` are left untouched.

## Running the tests

The test suite runs against the module directly using a temporary sandbox
directory — no live daemon or real `~/Downloads` mutations.

```bash
python3 tests/test_organizer.py
```

## Project layout

```
downloads-organizer/
├── src/
│   └── organizer.py          # The daemon and classifier
├── systemd/
│   └── downloads-organizer.service   # systemd user service template
├── tests/
│   └── test_organizer.py     # Integration test suite (67 tests)
├── topics.example.toml       # Annotated config template
├── install.sh                # One-command installer
├── uninstall.sh              # Clean removal
└── README.md
```

## Security properties

- **Symlink rejection**: uses `lstat()` to detect and skip symlinks before any
  file operation; both source and destination paths are resolved and verified to
  remain inside `~/Downloads` before any move.
- **topics.toml path validation**: category folder names from config are checked
  against a strict allowlist regex and resolved-path verification before use.
- **No shell execution**: file content is read with `pdftotext`/`strings` via
  `subprocess.run` with `timeout=5`; no user-supplied input is passed to a shell.
- **Settle guard**: waits for file size to stabilise before moving, protecting
  against partially-written downloads.
- **Fail-safe content pass**: extraction errors return an empty string; the
  rule-based result always stands as the floor.
