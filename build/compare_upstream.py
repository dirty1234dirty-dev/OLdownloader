#!/usr/bin/env python3
"""Mechanically check that no source was copied from a reference project.

OLdownloader claims to reimplement the ideas it studied
rather than lifting code. This script is how that claim is checked: it collects
every *non-trivial* source line from two trees and reports the overlap.

A line is non-trivial when it is at least ``--min-length`` characters after
stripping and is not a comment. Identical short lines (imports, obvious
declarations, Qt enums) are unavoidable in any two programs of the same shape,
so only long lines are considered.

Usage::

    python build/compare_upstream.py --mine ol_downloader --ref <path>
    python build/compare_upstream.py --mine ol_downloader --ref <path> --show

Exit status is 0 when the shared-line count is at or below ``--budget``
(default 10), 1 otherwise — suitable for a CI gate.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

#: Extensions considered source. `.py` by default so the number matches the
#: py-only figure; widen with ``--ext``.
DEFAULT_SUFFIXES = {".py"}

#: Everything a reference project might ship, for cross-language comparisons.
ALL_SUFFIXES = DEFAULT_SUFFIXES | {".java", ".kt", ".js", ".ts", ".tsx", ".jsx"}


def collect(root: Path, *, min_length: int, suffixes: set[str]) -> set[str]:
    """Every non-trivial line in ``root``, de-duplicated across files."""
    found: set[str] = set()
    if not root.exists():
        raise SystemExit(f"no such directory: {root}")
    for path in root.rglob("*"):
        if path.suffix.lower() not in suffixes or not path.is_file():
            continue
        if "__pycache__" in path.parts or ".git" in path.parts:
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:  # pragma: no cover - unreadable file
            continue
        for line in text.splitlines():
            stripped = line.strip()
            if len(stripped) < min_length:
                continue
            if stripped.startswith("#") or stripped.startswith("//"):
                continue
            found.add(stripped)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--mine",
        default="ol_downloader",
        type=Path,
        help="our source tree (default: ol_downloader)",
    )
    parser.add_argument(
        "--ref",
        type=Path,
        required=True,
        help="reference checkout to compare against",
    )
    parser.add_argument(
        "--min-length",
        type=int,
        default=45,
        help="ignore lines shorter than this (default: 45)",
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=10,
        help="maximum acceptable shared lines (default: 10)",
    )
    parser.add_argument(
        "--ext",
        default="",
        help="comma-separated source extensions (default: .py; 'all' = "
        ".py,.java,.kt,.js,.ts,.tsx,.jsx)",
    )
    parser.add_argument(
        "--show", action="store_true", help="print every shared line"
    )
    args = parser.parse_args(argv)

    if not args.ext:
        suffixes = DEFAULT_SUFFIXES
    elif args.ext.lower() == "all":
        suffixes = ALL_SUFFIXES
    else:
        suffixes = {e if e.startswith(".") else "." + e for e in args.ext.split(",")}

    mine = collect(args.mine, min_length=args.min_length, suffixes=suffixes)
    ref = collect(args.ref, min_length=args.min_length, suffixes=suffixes)
    shared = sorted(mine & ref)

    exts = ",".join(sorted(suffixes))
    print(f"{args.mine}: {len(mine)} non-trivial lines ({exts})")
    print(f"{args.ref}: {len(ref)} non-trivial lines ({exts})")
    print(f"shared: {len(shared)} (budget {args.budget})")
    if args.show or len(shared) <= 20:
        for line in shared:
            print(f"  {line[:120]}")

    if len(shared) > args.budget:
        print("FAIL: more overlap than expected — investigate before shipping")
        return 1
    print("OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
