#!/usr/bin/env python3
"""Run pinned Lean with readonly frozen inputs and a separate scratch output directory."""
from contextlib import contextmanager
import os
from pathlib import Path
import pwd
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from maam.backends.lean import sandbox as _sandbox


def _default_sysroot():
    elan_home = os.environ.get("ELAN_HOME")
    base = Path(elan_home) if elan_home else Path(pwd.getpwuid(os.getuid()).pw_dir) / ".elan"
    return base / "toolchains" / "leanprover--lean4---v4.24.0"


SYSROOT = _default_sysroot()
CHECKER = ROOT / "maam" / "backends" / "lean" / "KernelAudit.lean"
BWRAP = _sandbox.BWRAP


def attempt_directory(cwd):
    return _sandbox._attempt(cwd)


@contextmanager
def _synced():
    old_sysroot, old_checker, old_bwrap = _sandbox.SYSROOT, _sandbox.CHECKER, _sandbox.BWRAP
    _sandbox.SYSROOT = SYSROOT
    _sandbox.CHECKER = CHECKER
    _sandbox.BWRAP = BWRAP
    try:
        yield
    finally:
        _sandbox.SYSROOT = old_sysroot
        _sandbox.CHECKER = old_checker
        _sandbox.BWRAP = old_bwrap


def build_command(arguments, cwd=None, *, scratch=None):
    with _synced():
        return _sandbox.build_command(arguments, cwd=cwd, scratch=scratch)


def main():
    with _synced():
        return _sandbox.main()


if __name__ == "__main__":
    raise SystemExit(main())
