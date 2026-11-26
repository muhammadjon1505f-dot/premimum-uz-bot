"""Sanitized source code exporter ('Kodni olish') — never leaks tokens, .env, DB, or sessions."""

import os
import re
import zipfile
from pathlib import Path
from typing import Iterable

# Files/directories strictly excluded from exported ZIP archives
EXCLUDED_DIRS = {"__pycache__", ".git", "venv", ".venv", "sessions", "logs"}
EXCLUDED_FILES = {".env", "cloner.db", "bot.db"}
EXCLUDED_SUFFIXES = (".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".session", ".pyc", ".log", ".pid")

# Secret redaction patterns applied to every text file before archiving
_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b\d{8,11}:[A-Za-z0-9_-]{35}\b"), "YOUR_BOT_TOKEN_HERE"),
    (re.compile(r"(?im)^(BOT_TOKEN\s*=\s*)(.+)$"), r"\1YOUR_BOT_TOKEN_HERE"),
    (re.compile(r"(?im)^(ADMIN_IDS\s*=\s*)(.+)$"), r"\1YOUR_ADMIN_ID"),
    (re.compile(r"(?im)^(API_HASH\s*=\s*)(.+)$"), r"\1YOUR_API_HASH"),
    (re.compile(r"(?im)^(UPSTREAM_API_KEY\s*=\s*)(.+)$"), r"\1"),
]

_TEXT_EXTS = {".py", ".txt", ".md", ".json", ".js", ".sh", ".html", ".css", ".yml", ".yaml", ".example"}
_TEXT_FILENAMES = {"Procfile", "Dockerfile", ".env.example"}


def redact_secrets(text: str) -> str:
    """Scrub any Telegram bot tokens or sensitive env values from text content."""
    cleaned = text
    for pattern, replacement in _SECRET_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _is_excluded(path: Path, excluded_names: Iterable[str]) -> bool:
    name = path.name
    if name in excluded_names:
        return True
    lower = name.lower()
    return any(lower.endswith(suf) for suf in EXCLUDED_SUFFIXES)


def build_sanitized_zip(project_dir: str | Path, output_zip: str | Path) -> Path:
    """Package project_dir into output_zip with zero secrets, tokens, DBs, or sessions."""
    src = Path(project_dir).resolve()
    out = Path(output_zip).resolve()
    out.parent.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, dirs, files in os.walk(src):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS)
            for fn in sorted(files):
                full = Path(root) / fn
                if _is_excluded(full, EXCLUDED_FILES):
                    continue
                arcname = str(Path(src.name) / full.relative_to(src))
                if full.suffix.lower() in _TEXT_EXTS or fn in _TEXT_FILENAMES or fn.startswith(".env"):
                    try:
                        raw = full.read_text(encoding="utf-8")
                        zf.writestr(arcname, redact_secrets(raw))
                        continue
                    except UnicodeDecodeError:
                        pass
                zf.write(full, arcname)
    return out
