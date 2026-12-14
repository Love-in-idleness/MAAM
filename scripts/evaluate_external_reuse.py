#!/usr/bin/env python3
"""Evaluate cross-paper theory-package reuse across external Lean 4 / Lake repositories."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from maam.cli import main as cli_main


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    return cli_main(["external-reuse", *args])


if __name__ == "__main__":
    raise SystemExit(main())
