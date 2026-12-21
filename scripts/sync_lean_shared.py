#!/usr/bin/env python3
"""Synchronize the shared `MAAMSyntax` block from `maam/backends/lean/MAAMSyntax.lean` into
standalone Lean entrypoints (`maam/backends/lean/Export.lean`, `maam/backends/lean/KernelAudit.lean`).

Keeping the shared block embedded verbatim ensures `lean --run Export.lean` and
`lean --run KernelAudit.lean` remain zero-dependency single-file scripts across
arbitrary Lean 4 versions (4.24..4.36+) and bubblewrap sandboxes, while unit
tests enforce byte-exact synchronization with `--check`.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "maam" / "backends" / "lean" / "MAAMSyntax.lean"
TARGETS = (
    ROOT / "maam" / "backends" / "lean" / "Export.lean",
    ROOT / "maam" / "backends" / "lean" / "KernelAudit.lean",
)
BEGIN_MARKER = "-- BEGIN MAAM_SHARED_SYNTAX"
END_MARKER = "-- END MAAM_SHARED_SYNTAX"


def extract_block(text: str, path: Path) -> str:
    start = text.find(BEGIN_MARKER)
    end = text.find(END_MARKER)
    if start == -1 or end == -1 or end < start:
        raise ValueError(f"missing {BEGIN_MARKER} .. {END_MARKER} markers in {path}")
    return text[start : end + len(END_MARKER)]


def replace_block(text: str, block: str, path: Path) -> str:
    start = text.find(BEGIN_MARKER)
    end = text.find(END_MARKER)
    if start == -1 or end == -1 or end < start:
        raise ValueError(f"missing {BEGIN_MARKER} .. {END_MARKER} markers in {path}")
    return text[:start] + block + text[end + len(END_MARKER) :]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync shared MAAMSyntax block into Lean entrypoints")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="write synchronized blocks into targets")
    group.add_argument("--check", action="store_true", help="verify targets match maam/backends/lean/MAAMSyntax.lean verbatim")
    args = parser.parse_args(argv)

    shared_block = extract_block(SOURCE.read_text(encoding="utf-8"), SOURCE)
    mismatched: list[Path] = []
    for target in TARGETS:
        original = target.read_text(encoding="utf-8")
        updated = replace_block(original, shared_block, target)
        if original != updated:
            mismatched.append(target)
            if args.write:
                target.write_text(updated, encoding="utf-8")
    if args.check:
        if mismatched:
            for p in mismatched:
                print(f"OUT OF SYNC: {p.relative_to(ROOT)}", file=sys.stderr)
            print("Run: python3 scripts/sync_lean_shared.py --write", file=sys.stderr)
            return 1
        print("OK: Export.lean and KernelAudit.lean match maam/backends/lean/MAAMSyntax.lean verbatim")
        return 0
    if mismatched:
        for p in mismatched:
            print(f"UPDATED: {p.relative_to(ROOT)}")
    else:
        print("ALREADY UP TO DATE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
