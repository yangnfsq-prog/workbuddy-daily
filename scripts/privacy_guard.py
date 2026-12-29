#!/usr/bin/env python3
"""Fail the build when secrets or personal identifiers would be published.

Runs before committing in the GitHub Actions workflow and can be executed
locally:  python scripts/privacy_guard.py
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Generic patterns only. Never put a real secret, account id or nickname here.
PATTERNS = [
    ("WorkBuddy account id", re.compile(r"acct_[A-Za-z0-9]{16,}")),
    ("JWT token", re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}")),
    ("bearer token", re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}")),
    ("WorkBuddy local proxy token", re.compile(r"wbbm_[A-Za-z0-9_-]{10,}")),
    ("GitHub token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    (
        "credential fields",
        re.compile(r'"(?:accessToken|refreshToken|access_token|refresh_token|id_token)"\s*:'),
    ),
    (
        "Windows user profile path",
        re.compile(r"[A-Za-z]:\\Users\\(?!<)[A-Za-z0-9_.-]+\\"),
    ),
]

TEXT_SUFFIXES = {
    ".py", ".md", ".html", ".htm", ".json", ".yml", ".yaml", ".txt", ".toml", ".cfg", ".ini",
}
ALLOWED_FILENAMES = {".gitignore", ".nojekyll", ".editorconfig"}
# `panel` is the runner's untracked staging area (restored auth files, the
# downloaded binary, runtime logs). None of it is committed; only docs/ and
# scripts/ are published from this repository.
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules", "panel"}

# docs/status.json must never contain these keys (recursively).
FORBIDDEN_STATUS_KEYS = {
    "credits", "remaining", "account_id", "accountId", "uid", "nickname", "email",
    "token", "accessToken", "refreshToken", "auth",
}


def iter_files():
    for path in ROOT.rglob("*"):
        if not path.is_file() or any(part in SKIP_DIRS for part in path.parts):
            continue
        if path.name in ALLOWED_FILENAMES or path.suffix.lower() in TEXT_SUFFIXES:
            if path.stat().st_size <= 300_000:
                yield path


def scan_text(path: Path) -> list[str]:
    problems: list[str] = []
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return problems
    rel = path.relative_to(ROOT).as_posix()
    for label, rx in PATTERNS:
        for match in rx.finditer(text):
            line = text.count("\n", 0, match.start()) + 1
            problems.append(f"{rel}:{line}: {label}")
    return problems


def walk_keys(value, trail=""):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in FORBIDDEN_STATUS_KEYS:
                yield f"{trail}/{key}"
            yield from walk_keys(child, f"{trail}/{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from walk_keys(child, f"{trail}/{index}")


def main() -> int:
    problems: list[str] = []
    for path in iter_files():
        problems.extend(scan_text(path))

    status = ROOT / "docs" / "status.json"
    if status.exists():
        try:
            data = json.loads(status.read_text(encoding="utf-8"))
            for key_path in walk_keys(data):
                problems.append(f"docs/status.json: forbidden key {key_path}")
        except ValueError as exc:
            problems.append(f"docs/status.json: invalid JSON ({exc})")

    if problems:
        print("PRIVACY GUARD FAILED:")
        for item in problems:
            print("  -", item)
        return 1
    print("privacy guard: OK (no secrets, account ids or balances found)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
