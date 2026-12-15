"""Cohort discovery, dependency closure, and verified blob loading for external Lake repositories."""
from __future__ import annotations

from collections import deque
from pathlib import Path

from .common import CORE_AXIOMS, canonical, digest, inside, nonempty_string, read_object
from .corpus import CorpusError
from .lake_project import (
    discover_lake_projects,
    git_head_commit,
    read_formalization_metadata,
    read_lake_config,
    read_toolchain,
    scan_lean_modules,
)

COHORT_SCHEMA_VERSION = 1
COHORT_PHASE = "external_cross_paper_reuse"


def matches_prefix(module: str, prefixes: list[str] | tuple[str, ...]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def infer_package_prefixes(package_root: Path, lake_cfg: dict) -> list[str]:
    libs = [lib["name"] for lib in lake_cfg.get("lean_libs", []) if isinstance(lib.get("name"), str) and lib["name"]]
    if libs:
        return list(dict.fromkeys(libs))
    scanned = scan_lean_modules(package_root)
    roots = sorted({mod.split(".")[0] for mod in scanned})
    if not roots:
        raise CorpusError(f"no Lean modules found under package root: {package_root}")
    return roots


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
        raise CorpusError(f"cyclic Lean module imports among {remaining[:8]}")
    return order


def _paper_id_for(project_root: Path, search_root: Path) -> str:
    if project_root == search_root:
        return project_root.name
    return project_root.relative_to(search_root).as_posix()


def _serialize_module_descriptor(mod_info: dict, *, relative_to: Path) -> dict:
    rel = Path(mod_info["path"]).resolve().relative_to(relative_to.resolve()).as_posix()
    return {
        "module": mod_info["module"],
        "path": rel,
        "sha256": mod_info["sha256"],
        "utf8_bytes": mod_info["utf8_bytes"],
        "imports": mod_info["imports"],
        "static_axioms": mod_info["static_axioms"],
    }


def discover_reuse_cohort(
    package_root: str | Path,
    paper_roots: list[str | Path] | tuple[str | Path, ...],
    *,
    study_id: str = "external-cross-paper-reuse",
    package_prefixes: list[str] | None = None,
    candidate_subset_prefixes: list[str] | None = None,
    declared_assumption_prefixes: list[str] | None = None,
    baseline_roots: dict[str, str | Path] | None = None,
    only_reusing_papers: bool = True,
) -> dict:
    """Discover and freeze a cross-paper reuse cohort from external Lake repositories.

    package_root points to the shared theory library repository (e.g., PaperLib).
    paper_roots points to one or more standalone paper projects or multi-paper
    period repositories (e.g., google-deepmind/formal-papers-2026).
    """
    nonempty_string(study_id, "study_id")
    pkg_root = Path(package_root).resolve()
    if not pkg_root.is_dir():
        raise CorpusError(f"package root does not exist: {pkg_root}")
    if not paper_roots:
        raise CorpusError("at least one paper root directory is required")

    pkg_lake = read_lake_config(pkg_root)
    pkg_toolchain = read_toolchain(pkg_root)
    prefixes = list(dict.fromkeys(package_prefixes)) if package_prefixes else infer_package_prefixes(pkg_root, pkg_lake)
    if any(not isinstance(p, str) or not p.strip() for p in prefixes):
        raise CorpusError("package_prefixes must contain nonempty module prefixes")

    all_pkg_modules = scan_lean_modules(pkg_root, prefixes=prefixes)
    if not all_pkg_modules:
        raise CorpusError(f"no Lean modules matched prefixes {prefixes} under {pkg_root}")

    if candidate_subset_prefixes:
        subset_seeds = sorted(m for m in all_pkg_modules if matches_prefix(m, candidate_subset_prefixes))
        if not subset_seeds:
            raise CorpusError(f"candidate_subset_prefixes {candidate_subset_prefixes} matched no package modules")
        declared_pkg_names = package_transitive_closure(subset_seeds, all_pkg_modules)
    else:
        declared_pkg_names = sorted(all_pkg_modules)

    assumption_prefixes = (
        list(dict.fromkeys(declared_assumption_prefixes))
        if declared_assumption_prefixes is not None
        else list(prefixes)
    )

    papers: list[dict] = []
    seen_paper_ids: set[str] = set()
    baseline_map = {k: Path(v).resolve() for k, v in (baseline_roots or {}).items()}

    for raw_root in paper_roots:
        search_root = Path(raw_root).resolve()
        discovered = discover_lake_projects(search_root)
        if not discovered:
            if scan_lean_modules(search_root):
                discovered = [search_root]
        for proj_root in discovered:
            if proj_root == pkg_root:
                continue
            paper_id = _paper_id_for(proj_root, search_root)
            if paper_id in seen_paper_ids:
                raise CorpusError(f"duplicate paper_id discovered: {paper_id}")
            modules = scan_lean_modules(proj_root)
            if not modules:
                continue
            direct_pkg = sorted({
                imp for info in modules.values() for imp in info["imports"]
                if imp in all_pkg_modules
            })
            if only_reusing_papers and not direct_pkg:
                continue
            pkg_closure = package_transitive_closure(direct_pkg, all_pkg_modules)
            external_imports = sorted({
                imp for info in modules.values() for imp in info["imports"]
                if imp not in modules and imp not in all_pkg_modules
            })
            seen_paper_ids.add(paper_id)
            lake_cfg = read_lake_config(proj_root)
            toolchain = read_toolchain(proj_root)
            formal_meta = read_formalization_metadata(proj_root)
            paper_entry = {
                "paper_id": paper_id,
                "root": str(proj_root),
                "git_commit": git_head_commit(proj_root),
                "toolchain": toolchain,
                "lake": {
                    "package_name": lake_cfg["package_name"],
                    "config_format": lake_cfg["config_format"],
                    "config_sha256": lake_cfg["config_sha256"],
                    "manifest_sha256": lake_cfg["manifest_sha256"],
                    "requires": lake_cfg["requires"],
                },
                "formalization_metadata": formal_meta,
                "modules": [
                    _serialize_module_descriptor(modules[name], relative_to=proj_root)
                    for name in sorted(modules)
                ],
                "direct_package_imports": direct_pkg,
                "package_import_closure": pkg_closure,
                "external_background_imports": external_imports,
            }
            if paper_id in baseline_map:
                b_root = baseline_map[paper_id]
                b_modules = scan_lean_modules(b_root)
                if not b_modules:
                    raise CorpusError(f"baseline directory for {paper_id} has no Lean modules: {b_root}")
                b_pkg_leak = sorted({
                    imp for info in b_modules.values() for imp in info["imports"]
                    if imp in all_pkg_modules or matches_prefix(imp, prefixes)
                })
                if b_pkg_leak:
                    raise CorpusError(
                        f"baseline for {paper_id} leaks candidate package imports: {b_pkg_leak}"
                    )
                paper_entry["baseline"] = {
                    "root": str(b_root),
                    "git_commit": git_head_commit(b_root),
                    "toolchain": read_toolchain(b_root),
                    "modules": [
                        _serialize_module_descriptor(b_modules[name], relative_to=b_root)
                        for name in sorted(b_modules)
                    ],
                }
            papers.append(paper_entry)

    if not papers:
        raise CorpusError("no matching papers discovered for the cross-paper reuse cohort")

    unused_baselines = sorted(set(baseline_map) - seen_paper_ids)
    if unused_baselines:
        raise CorpusError(f"baseline_roots specified for unknown papers: {unused_baselines}")

    return {
        "schema_version": COHORT_SCHEMA_VERSION,
        "phase": COHORT_PHASE,
        "study_id": study_id,
        "package": {
            "root": str(pkg_root),
            "git_commit": git_head_commit(pkg_root),
            "toolchain": pkg_toolchain,
            "lake": {
                "package_name": pkg_lake["package_name"],
                "config_format": pkg_lake["config_format"],
                "config_sha256": pkg_lake["config_sha256"],
                "manifest_sha256": pkg_lake["manifest_sha256"],
                "requires": pkg_lake["requires"],
            },
            "prefixes": prefixes,
            "candidate_subset_prefixes": candidate_subset_prefixes,
            "declared_modules": declared_pkg_names,
            "modules": [
                _serialize_module_descriptor(all_pkg_modules[name], relative_to=pkg_root)
                for name in sorted(all_pkg_modules)
            ],
        },
        "axiom_policy": {
            "core_axioms": list(CORE_AXIOMS),
            "declared_assumption_prefixes": assumption_prefixes,
            "declared_assumption_axioms": [],
        },
        "papers": papers,
    }


def _load_verified_blobs(root: Path, descriptors: list[dict], label: str) -> dict[str, bytes]:
    if not isinstance(descriptors, list) or not descriptors:
        raise CorpusError(f"{label} must contain a nonempty list of module descriptors")
    blobs: dict[str, bytes] = {}
    for row in descriptors:
        if not isinstance(row, dict) or not isinstance(row.get("module"), str) or not isinstance(row.get("path"), str):
            raise CorpusError(f"invalid module descriptor in {label}")
        mod = row["module"]
        if mod in blobs:
            raise CorpusError(f"duplicate module {mod} in {label}")
        fpath = inside(root, row["path"], f"{label}:{mod}")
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

    pkg = data.get("package")
    if not isinstance(pkg, dict) or not isinstance(pkg.get("root"), str):
        raise CorpusError("cohort package section must specify root and modules")
    pkg_root = Path(pkg["root"]).resolve()
    pkg_blobs = _load_verified_blobs(pkg_root, pkg.get("modules", []), "package")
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
        paper_blobs[pid] = _load_verified_blobs(p_root, paper.get("modules", []), f"paper:{pid}")
        if "baseline" in paper and paper["baseline"] is not None:
            base = paper["baseline"]
            if not isinstance(base, dict) or not isinstance(base.get("root"), str):
                raise CorpusError(f"invalid baseline section for paper {pid}")
            b_root = Path(base["root"]).resolve()
            baseline_blobs[pid] = _load_verified_blobs(b_root, base.get("modules", []), f"baseline:{pid}")

    if baseline_blobs and set(baseline_blobs) != seen_ids:
        raise CorpusError("controlled comparison requires baseline sources for every paper in the cohort")

    return {
        "manifest": data,
        "manifest_sha256": manifest_sha256,
        "package_blobs": pkg_blobs,
        "paper_blobs": paper_blobs,
        "baseline_blobs": baseline_blobs,
    }
