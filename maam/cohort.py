"""Language-neutral cross-paper reuse cohort loading, prefix matching, and closure helpers."""
from __future__ import annotations

from collections import deque
from pathlib import Path
import subprocess

from .common import canonical, digest, inside, nonempty_string, read_object
from .corpus import CorpusError

COHORT_SCHEMA_VERSION = 1
COHORT_PHASE = "external_cross_paper_reuse"


def _git_toplevel(root: Path) -> Path | None:
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    return Path(proc.stdout.strip()).resolve()


def _resolve_cohort_source_path(
    root: Path,
    relative: str,
    label: str,
    *,
    allow_repo_symlinks: bool = False,
) -> Path:
    """Resolve a frozen relative module path under `root`, optionally allowing in-repo symlinks."""
    nonempty_string(relative, label)
    rel_path = Path(relative)
    if rel_path.is_absolute() or ".." in rel_path.parts:
        raise CorpusError(f"{label} must be a non-traversing relative path under {root}")
    if not allow_repo_symlinks:
        return inside(root, relative, label)
    root_resolved = root.resolve()
    logical = root_resolved / rel_path
    resolved = logical.resolve()
    if resolved.is_relative_to(root_resolved):
        return resolved
    if logical.is_symlink():
        git_top = _git_toplevel(root_resolved)
        if git_top is not None and resolved.is_relative_to(git_top):
            return logical
    raise CorpusError(f"{label} leaves the repository directory")


def matches_prefix(module: str, prefixes: list[str] | tuple[str, ...]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def package_transitive_closure(seeds: list[str], package_modules: dict[str, dict]) -> list[str]:
    seen: set[str] = set()
    queue = deque(m for m in seeds if m in package_modules)
    while queue:
        mod = queue.popleft()
        if mod in seen:
            continue
        seen.add(mod)
        for imp in package_modules[mod]["imports"]:
            if imp in package_modules and imp not in seen:
                queue.append(imp)
    return sorted(seen)


def topological_order(modules: list[str], deps_map: dict[str, list[str]]) -> list[str]:
    mod_set = set(modules)
    indegree = {m: 0 for m in modules}
    users: dict[str, list[str]] = {m: [] for m in modules}
    for mod in modules:
        for dep in deps_map.get(mod, ()):
            if dep in mod_set and dep != mod:
                indegree[mod] += 1
                users[dep].append(mod)
    queue = deque(sorted(m for m, deg in indegree.items() if deg == 0))
    order: list[str] = []
    while queue:
        node = queue.popleft()
        order.append(node)
        for dependent in sorted(users[node]):
            indegree[dependent] -= 1
            if indegree[dependent] == 0:
                queue.append(dependent)
    if len(order) != len(modules):
        remaining = sorted(mod_set - set(order))
        raise CorpusError(f"cyclic module imports among {remaining[:8]}")
    return order


def _load_verified_blobs(
    root: Path,
    descriptors: list[dict],
    label: str,
    *,
    allow_repo_symlinks: bool = False,
) -> dict[str, bytes]:
    if not isinstance(descriptors, list) or not descriptors:
        raise CorpusError(f"{label} must contain a nonempty list of module descriptors")
    blobs: dict[str, bytes] = {}
    for row in descriptors:
        if not isinstance(row, dict) or not isinstance(row.get("module"), str) or not isinstance(row.get("path"), str):
            raise CorpusError(f"invalid module descriptor in {label}")
        mod = row["module"]
        if mod in blobs:
            raise CorpusError(f"duplicate module {mod} in {label}")
        fpath = _resolve_cohort_source_path(
            root, row["path"], f"{label}:{mod}", allow_repo_symlinks=allow_repo_symlinks
        )
        try:
            raw = fpath.read_bytes()
        except OSError as exc:
            raise CorpusError(f"cannot read module source {fpath}: {exc}") from exc
        if digest(raw) != row.get("sha256"):
            raise CorpusError(f"source fingerprint mismatch for {label}:{mod}")
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CorpusError(f"module source must be UTF-8: {label}:{mod}") from exc
        blobs[mod] = raw
    return blobs


def load_cohort(manifest_or_path: str | Path | dict) -> dict:
    """Validate a cross-paper reuse cohort manifest and load verified UTF-8 source blobs."""
    if isinstance(manifest_or_path, (str, Path)):
        path = Path(manifest_or_path).resolve()
        manifest_sha256 = digest(path.read_bytes())
        data = read_object(path)
    elif isinstance(manifest_or_path, dict):
        data = manifest_or_path
        manifest_sha256 = digest(canonical(data))
    else:
        raise CorpusError("expected a cohort manifest path or dictionary")

    if type(data.get("schema_version")) is not int or data["schema_version"] != COHORT_SCHEMA_VERSION:
        raise CorpusError("expected cross-paper reuse cohort schema_version 1")
    if data.get("phase") != COHORT_PHASE:
        raise CorpusError(f"expected phase {COHORT_PHASE}")
    nonempty_string(data.get("study_id"), "study_id")
    allow_repo_symlinks = data.get("backend") == "antt"

    pkg = data.get("package")
    if not isinstance(pkg, dict) or not isinstance(pkg.get("root"), str):
        raise CorpusError("cohort package section must specify root and modules")
    pkg_root = Path(pkg["root"]).resolve()
    pkg_blobs = _load_verified_blobs(
        pkg_root, pkg.get("modules", []), "package", allow_repo_symlinks=allow_repo_symlinks
    )
    declared_pkg = pkg.get("declared_modules")
    if not isinstance(declared_pkg, list) or not declared_pkg or not set(declared_pkg) <= set(pkg_blobs):
        raise CorpusError("package.declared_modules must be a nonempty subset of package.modules")

    papers = data.get("papers")
    if not isinstance(papers, list) or not papers:
        raise CorpusError("cohort must contain at least one paper")

    paper_blobs: dict[str, dict[str, bytes]] = {}
    baseline_blobs: dict[str, dict[str, bytes]] = {}
    seen_ids: set[str] = set()
    for paper in papers:
        if not isinstance(paper, dict) or not isinstance(paper.get("paper_id"), str) or not isinstance(paper.get("root"), str):
            raise CorpusError("each paper entry requires paper_id and root")
        pid = nonempty_string(paper["paper_id"], "paper_id")
        if pid in seen_ids:
            raise CorpusError(f"duplicate paper_id in cohort: {pid}")
        seen_ids.add(pid)
        p_root = Path(paper["root"]).resolve()
        paper_blobs[pid] = _load_verified_blobs(
            p_root, paper.get("modules", []), f"paper:{pid}", allow_repo_symlinks=allow_repo_symlinks
        )
        if "baseline" in paper and paper["baseline"] is not None:
            base = paper["baseline"]
            if not isinstance(base, dict) or not isinstance(base.get("root"), str):
                raise CorpusError(f"invalid baseline section for paper {pid}")
            b_root = Path(base["root"]).resolve()
            baseline_blobs[pid] = _load_verified_blobs(
                b_root, base.get("modules", []), f"baseline:{pid}", allow_repo_symlinks=allow_repo_symlinks
            )

    if baseline_blobs and set(baseline_blobs) != seen_ids:
        raise CorpusError("controlled comparison requires baseline sources for every paper in the cohort")

    return {
        "manifest": data,
        "manifest_sha256": manifest_sha256,
        "package_blobs": pkg_blobs,
        "paper_blobs": paper_blobs,
        "baseline_blobs": baseline_blobs,
    }
