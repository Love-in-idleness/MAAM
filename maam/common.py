"""Zero-business-logic foundational primitives shared across MAAM modules.

Separating serialization, hashing, safe path resolution, record sealing, and
data-fingerprint verification here eliminates reverse dependencies on legacy
experiment modules and avoids brittle script-byte self-hashing locks.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from .corpus import CorpusError

CORE_AXIOMS = ["propext", "Quot.sound", "Classical.choice"]
KERNEL_AUDITOR = Path(__file__).with_name("KernelAudit.lean")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def is_sha256_hex(value) -> bool:
    return isinstance(value, str) and bool(_SHA256_RE.fullmatch(value))


def canonical(value) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def read_object(path: str | Path) -> dict:
    p = Path(path)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CorpusError(f"cannot read JSON object {p}: {exc}") from exc
    if not isinstance(data, dict):
        raise CorpusError(f"expected a JSON object: {p}")
    return data


def save_new(path: str | Path, value) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("x", encoding="utf-8") as out:
        out.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def nonempty_string(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise CorpusError(f"{label} must be a nonempty string")
    return value


def names(value, label: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise CorpusError(f"{label} must be a nonempty list of distinct names")
    for name in value:
        if not isinstance(name, str) or not all(part.isidentifier() for part in name.split(".")):
            raise CorpusError(f"invalid name in {label}")
    if len(set(value)) != len(value):
        raise CorpusError(f"duplicate name in {label}")
    return value


def inside(root: str | Path, relative, label: str) -> Path:
    nonempty_string(relative, label)
    if Path(relative).is_absolute():
        raise CorpusError(f"{label} must be relative to the experiment directory")
    root_path = Path(root).resolve()
    target = (root_path / relative).resolve()
    if not target.is_relative_to(root_path):
        raise CorpusError(f"{label} leaves the experiment directory")
    return target


def seal(value: dict) -> dict:
    return {**value, "seal_sha256": digest(canonical(value))}


def unseal(path: str | Path) -> dict:
    value = read_object(path)
    expected = value.pop("seal_sha256", None)
    if expected != digest(canonical(value)):
        raise CorpusError(f"record fingerprint mismatch: {path}")
    return value


@contextmanager
def session_lock(root: str | Path):
    lock = Path(root) / "controller.lock"
    try:
        with lock.open("x", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    except FileExistsError as exc:
        raise CorpusError("session locked; inspect an interrupted controller before removing its lock") from exc
    try:
        yield
    finally:
        lock.unlink()


def data_fingerprints_match(
    recorded: dict,
    current: dict,
    data_keys: tuple[str, ...],
    *,
    code_keys: tuple[str, ...] = (),
) -> bool:
    """Strictly verify frozen data/input fingerprints while allowing code provenance evolution."""
    if not isinstance(recorded, dict) or not isinstance(current, dict):
        return False
    for key in data_keys:
        if key not in recorded or key not in current or recorded[key] != current[key]:
            return False
    for key in code_keys:
        if key in recorded and not is_sha256_hex(recorded[key]):
            return False
    return True


def git_commit(root: str | Path | None = None) -> str | None:
    """Best-effort informational git HEAD commit (never fails if unavailable)."""
    cwd = Path(root).resolve() if root is not None else Path(__file__).resolve().parents[1]
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, timeout=5, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    sha = proc.stdout.strip()
    return sha or None
