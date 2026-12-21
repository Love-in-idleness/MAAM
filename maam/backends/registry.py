"""Backend registry and automatic project-root backend detection."""
from __future__ import annotations

from pathlib import Path

from ..backend import SourceAnalysisBackend
from ..corpus import CorpusError

_BACKENDS: dict[str, SourceAnalysisBackend] = {}
_INITIALIZED = False


def register_backend(backend: SourceAnalysisBackend) -> None:
    _BACKENDS[backend.backend_id] = backend


def _ensure_builtin_backends() -> None:
    global _INITIALIZED
    if _INITIALIZED:
        return
    _INITIALIZED = True
    from .lean.backend import Lean4Backend
    from .antt.backend import AnTTBackend

    register_backend(Lean4Backend())
    register_backend(AnTTBackend())


def list_backends() -> list[str]:
    _ensure_builtin_backends()
    return sorted(_BACKENDS)


def get_backend(name: str) -> SourceAnalysisBackend:
    _ensure_builtin_backends()
    key = name.strip().lower()
    if key not in _BACKENDS:
        available = ", ".join(sorted(_BACKENDS))
        raise CorpusError(f"unknown backend {name!r}; expected one of: {available}")
    return _BACKENDS[key]


def detect_backend(path: str | Path) -> str:
    """Detect formal backend from a project directory or source file path."""
    target = Path(path).resolve()
    if target.is_file():
        if target.name == "antt-project.json" or target.suffix == ".antt":
            return "antt"
        if target.name in {"lakefile.lean", "lakefile.toml", "lean-toolchain"} or target.suffix == ".lean":
            return "lean4"
        raise CorpusError(f"cannot infer backend from file: {target}; pass --backend explicitly")
    if not target.is_dir():
        raise CorpusError(f"cannot detect backend; path does not exist: {target}")

    has_antt = (target / "antt-project.json").is_file() or (target.parent / "antt-project.json").is_file()
    has_lean = any(
        (target / marker).is_file() for marker in ("lakefile.lean", "lakefile.toml", "lean-toolchain")
    )
    if has_antt and not has_lean:
        return "antt"
    if has_lean and not has_antt:
        return "lean4"
    if has_antt and has_lean:
        raise CorpusError(f"ambiguous project directory containing both Lean and AnTT markers: {target}")

    antt_files = any(target.rglob("*.antt"))
    lean_files = any(target.rglob("*.lean"))
    if antt_files and not lean_files:
        return "antt"
    if lean_files and not antt_files:
        return "lean4"
    raise CorpusError(f"cannot infer backend for directory: {target}; pass --backend lean4 or --backend antt")
