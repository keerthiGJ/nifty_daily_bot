"""Create a source-only ZIP of the project (no runtime data, no .git, no secrets).

Usage:
    python scripts/export_source_zip.py [--out path.zip]
"""
import argparse
import os
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

EXCLUDE_DIRS = {".git", "__pycache__", ".venv", "logs", "results", ".pytest_cache"}
EXCLUDE_FILES = {".env"}
EXCLUDE_SUFFIXES = (".log", ".pyc", ".lock", ".flag", ".json")
EXCLUDE_NAMES = {"bot_state.json", "trades_journal.csv", "paper_sessions.csv"}
EXCLUDE_PREFIXES = ("instrument",)

SECRET_PATTERNS = [
    re.compile(r"^DHAN_ACCESS_TOKEN\s*=\s*\S+", re.I | re.M),
    re.compile(r"^DHAN_CLIENT_CODE\s*=\s*\S+", re.I | re.M),
    re.compile(r"^DASHBOARD_TOKEN\s*=\s*\S+", re.I | re.M),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
]


def is_excluded(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    if any(part in EXCLUDE_DIRS for part in rel.parts):
        return True
    if path.name in EXCLUDE_FILES:
        return True
    if path.name in EXCLUDE_NAMES:
        return True
    if path.name.startswith(EXCLUDE_PREFIXES):
        return True
    if path.suffix in EXCLUDE_SUFFIXES and path.name.startswith(("bot_state", "trades_journal", "paper_sessions")):
        return True
    if path.suffix == ".csv" and "instrument" in path.name.lower():
        return True
    if path.suffix in (".log",):
        return True
    return False


def secret_scan(path: Path) -> list[str]:
    hits = []
    if path.name == ".env.example":
        return hits
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return hits
    for line in text.splitlines():
        if "getenv" in line or "os.environ" in line:
            continue
        for pat in SECRET_PATTERNS:
            if pat.search(line):
                hits.append(pat.pattern)
    return hits


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / "source_export.zip"))
    args = parser.parse_args()
    out = Path(args.out)
    files = []
    for p in ROOT.rglob("*"):
        if p.is_dir():
            continue
        if is_excluded(p):
            continue
        files.append(p)

    # secret scan
    findings = []
    for p in files:
        hits = secret_scan(p)
        if hits:
            findings.append((p, hits))
    if findings:
        print("Export aborted: potential secrets detected in:")
        for p, _ in findings:
            print(" -", p.relative_to(ROOT))
        print("No secret values printed.")
        return 1

    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in files:
            zf.write(p, p.relative_to(ROOT))
    print(f"Created {out} with {len(files)} files.")
    return 0


if __name__ == "__main__":
    sys.exit(main())