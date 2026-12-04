"""Which files leave the developer's machine: `.helixignore` plus safe defaults (gitignore-style, simplified)."""
from __future__ import annotations

import fnmatch
import os
from pathlib import Path

IGNORE_FILE = ".helixignore"

#: Never uploaded. Dependencies are reinstalled on the server from lockfiles (packages
#: built on Windows don't run in Linux containers) and .env files hold secrets.
DEFAULT_IGNORES = [
    ".git/", "node_modules/", ".venv/", "venv/", "__pycache__/", "*.pyc", ".pytest_cache/",
    ".mypy_cache/", ".ruff_cache/", ".next/", ".helix/", ".DS_Store",
    ".env", ".env.*", "!.env.example",
]


def _patterns(root: Path) -> list[str]:
    extra = root / IGNORE_FILE
    lines = extra.read_text(encoding="utf-8").splitlines() if extra.is_file() else []
    return DEFAULT_IGNORES + [l.strip() for l in lines if l.strip() and not l.strip().startswith("#")]


def _matches(rel: str, is_dir: bool, pattern: str) -> bool:
    dir_only = pattern.endswith("/")
    pat = pattern.rstrip("/")
    if dir_only and not is_dir:
        return False
    if "/" in pat:  # anchored to the repo root
        return fnmatch.fnmatch(rel, pat.lstrip("/"))
    return fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pat)


def is_ignored(rel: str, is_dir: bool, patterns: list[str]) -> bool:
    ignored = False
    for p in patterns:  # last match wins, so '!keep-this' can re-include
        neg = p.startswith("!")
        if _matches(rel, is_dir, p[1:] if neg else p):
            ignored = not neg
    return ignored


def upload_files(root: Path):
    """Yield (relative posix path, size) for every file that would be uploaded."""
    patterns = _patterns(root)
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath).relative_to(root).as_posix()
        prefix = "" if base == "." else base + "/"
        dirnames[:] = [d for d in dirnames if not is_ignored(prefix + d, True, patterns)]
        for name in filenames:
            rel = prefix + name
            if not is_ignored(rel, False, patterns):
                yield rel, (Path(dirpath) / name).stat().st_size
