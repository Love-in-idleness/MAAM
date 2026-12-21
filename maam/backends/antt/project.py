"""AnTT project configuration (`antt-project.json`) and `Lib.antt` module tree loader."""
from __future__ import annotations

from collections import deque
from pathlib import Path

from ...common import digest, git_commit, read_object
from ...corpus import CorpusError
from .tokenizer import (
    extract_antt_header_refs,
    scan_antt_static_holes_and_axioms,
    tokenize_antt_module,
)


def find_antt_project_file(path: str | Path) -> Path:
    """Locate `antt-project.json` given a project root, its `src` directory, or the file itself."""
    p = Path(path).resolve()
    if p.is_file() and p.name == "antt-project.json":
        return p
    if p.is_dir():
        if (p / "antt-project.json").is_file():
            return p / "antt-project.json"
        if (p.parent / "antt-project.json").is_file():
            return p.parent / "antt-project.json"
    raise CorpusError(f"cannot locate antt-project.json from {p}")


def read_antt_project(project_path: str | Path) -> dict:
    """Parse `antt-project.json` and resolve its source root and mounted dependency roots."""
    cfg_file = find_antt_project_file(project_path)
    root = cfg_file.parent
    raw = cfg_file.read_bytes()
    data = read_object(cfg_file)

    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise CorpusError(f"antt-project.json missing valid library 'name': {cfg_file}")
    src_rel = data.get("src", "src")
    if not isinstance(src_rel, str) or not src_rel.strip():
        raise CorpusError(f"antt-project.json 'src' must be a nonempty string: {cfg_file}")
    src_dir = (root / src_rel).resolve()
    if not src_dir.is_dir():
        raise CorpusError(f"AnTT source root does not exist: {src_dir}")

    mounts_raw = data.get("mounts") or {}
    if not isinstance(mounts_raw, dict):
        raise CorpusError(f"antt-project.json 'mounts' must be an object: {cfg_file}")
    mounts: dict[str, str] = {}
    for mount_name, rel in mounts_raw.items():
        if isinstance(mount_name, str) and isinstance(rel, str):
            mounts[mount_name] = str((root / rel).resolve())

    native_ext = data.get("native-extensions") or []
    if not isinstance(native_ext, list) or any(not isinstance(x, str) for x in native_ext):
        raise CorpusError(f"antt-project.json 'native-extensions' must be a list of strings: {cfg_file}")

    axioms = data.get("axioms") or []
    if not isinstance(axioms, list) or any(not isinstance(x, str) for x in axioms):
        raise CorpusError(f"antt-project.json 'axioms' must be a list of strings: {cfg_file}")

    return {
        "name": name.strip(),
        "root": str(root),
        "project_file": str(cfg_file),
        "project_sha256": digest(raw),
        "src_rel": src_rel,
        "src_dir": str(src_dir),
        "mounts": mounts,
        "native_extensions": list(native_ext),
        "axioms": list(axioms),
        "git_commit": git_commit(root),
    }


def _resolve_child_module_file(parent_file: Path, src_dir: Path, child_name: str) -> Path | None:
    """Resolve child module `B` declared by `mod B` in `parent_file`.

    Preserves the logical path under `src_dir` (AnTT libraries like `std` legally
    symlink individual `.antt` files to `../../third_party/...` while keeping child
    subdirectories alongside the symlink). Rejects path-traversal segments in `child_name`.
    """
    if not child_name or "/" in child_name or "\\" in child_name or child_name in {".", ".."}:
        return None
    if parent_file.name == "Lib.antt":
        base_dir = parent_file.parent
    else:
        base_dir = parent_file.with_suffix("")
    candidates = (
        base_dir / f"{child_name}.antt",
        base_dir / child_name / "Lib.antt",
    )
    for cand in candidates:
        if cand.is_file():
            try:
                cand.relative_to(src_dir)
            except ValueError:
                continue
            return cand
    return None


def scan_antt_library_modules(project_path: str | Path, *, include_source_bytes: bool = False) -> dict[str, dict]:
    """Walk the module tree starting at `<src>/Lib.antt` following `mod` / `pub mod` declarations.

    Returns a mapping `qualified_module_name -> descriptor`, where `Lib.antt` is `<lib_name>`
    and a child `B` of `M` is `M.B` (matching AnTT's kernel item prefix convention).
    """
    proj = read_antt_project(project_path)
    lib_name = proj["name"]
    src_dir = Path(proj["src_dir"])
    root_dir = Path(proj["root"])
    lib_file = src_dir / "Lib.antt"
    if not lib_file.is_file():
        raise CorpusError(f"AnTT library root file missing: {lib_file}")

    modules: dict[str, dict] = {}
    queue: deque[tuple[str, Path]] = deque([(lib_name, lib_file)])

    while queue:
        mod_name, fpath = queue.popleft()
        if mod_name in modules:
            continue
        raw = fpath.read_bytes()
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CorpusError(f"AnTT module must be UTF-8: {fpath}") from exc

        refs = extract_antt_header_refs(text)
        tok = tokenize_antt_module(text)
        static_scan = scan_antt_static_holes_and_axioms(text)
        entry: dict = {
            "module": mod_name,
            "path": str(fpath),
            "relative_path": fpath.relative_to(root_dir).as_posix(),
            "sha256": digest(raw),
            "utf8_bytes": len(raw),
            "module_syntax_tokens": tok.module_syntax_tokens,
            "header_tokens": tok.header_tokens,
            "total_source_tokens": tok.total_source_tokens,
            "child_mods": refs["child_mods"],
            "imports": refs["imports"],
            "static_scan": static_scan,
        }
        if include_source_bytes:
            entry["source_bytes"] = raw
        modules[mod_name] = entry

        for child in refs["child_mods"]:
            child_file = _resolve_child_module_file(fpath, src_dir, child)
            if child_file is not None:
                queue.append((f"{mod_name}.{child}", child_file))

    return dict(sorted(modules.items()))


_SKIP_DISCOVERY_DIRS = frozenset({
    ".git", ".lake", "_build", "target", "node_modules", "__pycache__", ".venv", "venv",
})


def discover_antt_projects(search_root: str | Path) -> list[Path]:
    """Discover AnTT project roots (`antt-project.json` + `<src>/Lib.antt`) under `search_root`."""
    root = Path(search_root).resolve()
    if not root.is_dir():
        raise CorpusError(f"AnTT search root does not exist: {root}")
    found: list[Path] = []
    queue: deque[Path] = deque([root])
    while queue:
        cur = queue.popleft()
        skip_src: Path | None = None
        cfg = cur / "antt-project.json"
        if cfg.is_file():
            try:
                proj = read_antt_project(cfg)
                src_dir = Path(proj["src_dir"])
                if (src_dir / "Lib.antt").is_file():
                    found.append(cur)
                    skip_src = src_dir
            except CorpusError:
                pass
        try:
            children = sorted(cur.iterdir(), key=lambda p: p.name)
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or child.is_symlink():
                continue
            if child.name.startswith(".") or child.name in _SKIP_DISCOVERY_DIRS:
                continue
            if skip_src is not None and child.resolve() == skip_src:
                continue
            queue.append(child)
    return sorted(dict.fromkeys(found))
