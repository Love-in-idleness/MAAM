"""Cross-paper theory-package reuse and whole-package compression evaluation.

Generalizes MAAM beyond Mathlib and Lean 4.24.0 to multi-repository Lean 4 /
Lake ecosystems (such as google-deepmind/formal-papers + PaperLib,
formal-quantum-computation, and formal-conjectures).

Strictly preserves MAAM accounting boundaries:
- Whole candidate packages and transitive closures are charged once, explicitly.
- Observational reuse ledgers are never presented as causal no-package gains.
- Core axioms, declared assumption/megatheorem axioms, and sorry/untracked
  axioms are tracked in separate ledgers.
- Kernel verification certifies formal derivations only, not informal-to-formal
  faithfulness of AI-translated paper statements.
"""
from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .compression import measure_sources
from .corpus import CorpusError
from .lake_project import (
    discover_lake_projects,
    git_head_commit,
    parse_toolchain_spec,
    read_formalization_metadata,
    read_lake_config,
    read_toolchain,
    resolve_lean_search_paths,
    scan_lean_modules,
    toolchain_sysroot,
)
from .migration import canonical
from .theory import CORE_AXIOMS, digest, inside, nonempty_string, read_object

EXTERNAL_AUDITOR = Path(__file__).with_name("ExternalAudit.lean")
COHORT_SCHEMA_VERSION = 1
COHORT_PHASE = "external_cross_paper_reuse"


def _matches_prefix(module: str, prefixes: list[str] | tuple[str, ...]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def _infer_package_prefixes(package_root: Path, lake_cfg: dict) -> list[str]:
    libs = [lib["name"] for lib in lake_cfg.get("lean_libs", []) if isinstance(lib.get("name"), str) and lib["name"]]
    if libs:
        return list(dict.fromkeys(libs))
    scanned = scan_lean_modules(package_root)
    roots = sorted({mod.split(".")[0] for mod in scanned})
    if not roots:
        raise CorpusError(f"no Lean modules found under package root: {package_root}")
    return roots


def _package_transitive_closure(seeds: list[str], package_modules: dict[str, dict]) -> list[str]:
    """Compute the full transitive closure inside package_modules starting from seeds."""
    visited: set[str] = set()
    queue = deque(m for m in seeds if m in package_modules)
    while queue:
        mod = queue.popleft()
        if mod in visited:
            continue
        visited.add(mod)
        for dep in package_modules[mod]["imports"]:
            if dep in package_modules and dep not in visited:
                queue.append(dep)
    return sorted(visited)


def _topological_order(modules: list[str], deps_map: dict[str, list[str]]) -> list[str]:
    """Order modules so dependencies compile before dependents."""
    mod_set = set(modules)
    indegree = {m: 0 for m in modules}
    dependents: dict[str, list[str]] = {m: [] for m in modules}
    for m in modules:
        for dep in deps_map.get(m, ()):
            if dep in mod_set and dep != m:
                indegree[m] += 1
                dependents[dep].append(m)
    ready = sorted(m for m, deg in indegree.items() if deg == 0)
    queue = deque(ready)
    ordered = []
    while queue:
        node = queue.popleft()
        ordered.append(node)
        for user in sorted(dependents[node]):
            indegree[user] -= 1
            if indegree[user] == 0:
                queue.append(user)
    if len(ordered) != len(modules):
        raise CorpusError("cyclic module imports detected; cannot topologically compile")
    return ordered


def _paper_id_for(paper_root: Path, search_root: Path) -> str:
    if paper_root == search_root:
        return paper_root.name
    return paper_root.relative_to(search_root).as_posix()


def _serialize_module_descriptor(mod_info: dict, *, relative_to: Path) -> dict:
    path = Path(mod_info["path"]).resolve()
    rel = path.relative_to(relative_to.resolve()).as_posix()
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
    prefixes = list(dict.fromkeys(package_prefixes)) if package_prefixes else _infer_package_prefixes(pkg_root, pkg_lake)
    if any(not isinstance(p, str) or not p.strip() for p in prefixes):
        raise CorpusError("package_prefixes must contain nonempty module prefixes")

    all_pkg_modules = scan_lean_modules(pkg_root, prefixes=prefixes)
    if not all_pkg_modules:
        raise CorpusError(f"no Lean modules matched prefixes {prefixes} under {pkg_root}")

    if candidate_subset_prefixes:
        subset_seeds = sorted(m for m in all_pkg_modules if _matches_prefix(m, candidate_subset_prefixes))
        if not subset_seeds:
            raise CorpusError(f"candidate_subset_prefixes {candidate_subset_prefixes} matched no package modules")
        declared_pkg_names = _package_transitive_closure(subset_seeds, all_pkg_modules)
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
            # Allow a plain directory of .lean files without lakefile as a single paper unit.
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
            pkg_closure = _package_transitive_closure(direct_pkg, all_pkg_modules)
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
                    if imp in all_pkg_modules or _matches_prefix(imp, prefixes)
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

    manifest = {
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
    return manifest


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
    manifest_sha256 = None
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


def _resolve_lean_binary(toolchain: dict | None, explicit_lean: str | None) -> str:
    if explicit_lean:
        found = shutil.which(explicit_lean)
        if found:
            return found
        candidate = Path(explicit_lean)
        if candidate.is_file():
            return str(candidate)
        raise CorpusError(f"requested Lean executable not found: {explicit_lean}")
    if toolchain and isinstance(toolchain.get("raw"), str):
        sysroot_lean = toolchain_sysroot(toolchain["raw"]) / "bin" / "lean"
        if sysroot_lean.is_file():
            return str(sysroot_lean)
    found = shutil.which("lean")
    if found:
        return found
    raise CorpusError("no Lean executable found; install the pinned toolchain or pass --lean")


def _check_lean_version(executable: str, expected_toolchain: dict | None, env: dict[str, str]) -> str:
    try:
        proc = subprocess.run([executable, "--version"], env=env, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CorpusError(f"Lean version check failed: {exc}") from exc
    if proc.returncode != 0:
        raise CorpusError(f"Lean version check failed: {proc.stderr or proc.stdout}")
    version_text = proc.stdout.strip()
    if expected_toolchain and isinstance(expected_toolchain.get("version"), str):
        expected_v = expected_toolchain["version"]
        if not re.search(r"version " + re.escape(expected_v) + r"(?:[^0-9A-Za-z.-]|$)", version_text):
            raise CorpusError(f"Lean version mismatch: expected {expected_v}, got {version_text}")
    return version_text


def audit_paper_lean(
    loaded: dict,
    paper: dict,
    *,
    lean: str | None = None,
    compile_in_temp: bool = True,
    timeout: int = 180,
) -> dict:
    """Run ExternalAudit.lean against one paper (optionally compiling in an isolated temp dir)."""
    manifest = loaded["manifest"]
    pkg = manifest["package"]
    pid = paper["paper_id"]
    pkg_root = Path(pkg["root"]).resolve()
    paper_root = Path(paper["root"]).resolve()
    expected_tc = paper.get("toolchain") or pkg.get("toolchain")
    executable = _resolve_lean_binary(expected_tc, lean)
    lean_bin_dir = str(Path(executable).resolve().parent)

    env = os.environ.copy()
    env["PATH"] = lean_bin_dir + (os.pathsep + env["PATH"] if env.get("PATH") else "")
    if expected_tc and isinstance(expected_tc.get("raw"), str):
        env["ELAN_TOOLCHAIN"] = expected_tc["raw"]
    version_str = _check_lean_version(executable, expected_tc, env)

    search_paths = resolve_lean_search_paths(paper_root, extra_roots=(pkg_root,))
    pkg_mods = {m["module"]: m for m in pkg["modules"]}
    paper_mods = {m["module"]: m for m in paper["modules"]}
    paper_prefixes = sorted({m.split(".")[0] for m in paper_mods})
    policy = manifest.get("axiom_policy") or {}

    with tempfile.TemporaryDirectory(prefix="maam-ext-audit-") as tmp:
        work = Path(tmp)
        env["LEAN_PATH"] = os.pathsep.join([str(work), *(str(p) for p in search_paths)])

        if compile_in_temp:
            # Compile only the needed package closure + paper modules inside temp workdir
            # without mutating the external repository.
            needed_pkg = paper.get("package_import_closure", [])
            needed_paper = sorted(paper_mods)
            deps_map = {
                **{m: pkg_mods[m]["imports"] for m in needed_pkg},
                **{m: paper_mods[m]["imports"] for m in needed_paper},
            }
            compile_order = _topological_order(needed_pkg + needed_paper, deps_map)
            for mod in compile_order:
                blob = loaded["package_blobs"][mod] if mod in pkg_mods else loaded["paper_blobs"][pid][mod]
                rel = Path(*mod.split("."))
                src_file = work / rel.with_suffix(".lean")
                src_file.parent.mkdir(parents=True, exist_ok=True)
                src_file.write_bytes(blob)
            for mod in compile_order:
                rel = Path(*mod.split("."))
                try:
                    proc = subprocess.run(
                        [executable, "-o", str(rel.with_suffix(".olean")), str(rel.with_suffix(".lean"))],
                        cwd=work,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise CorpusError(f"Lean compilation timed out for {pid}:{mod} after {timeout}s") from exc
                if proc.returncode != 0:
                    raise CorpusError(
                        f"Lean compilation failed for {pid}:{mod}:\n{(proc.stdout + proc.stderr)[-4000:]}"
                    )

        audit_in = work / "external-audit-input.json"
        audit_out = work / "external-audit-output.json"
        cfg = {
            "moduleNames": sorted(paper_mods),
            "packagePrefixes": pkg["prefixes"],
            "paperPrefixes": paper_prefixes,
            "allowedCoreAxioms": policy.get("core_axioms", list(CORE_AXIOMS)),
            "declaredAssumptionAxioms": policy.get("declared_assumption_axioms", []),
            "declaredAssumptionPrefixes": policy.get("declared_assumption_prefixes", []),
        }
        audit_in.write_text(json.dumps(cfg), encoding="utf-8")
        try:
            proc = subprocess.run(
                [executable, "--run", str(EXTERNAL_AUDITOR.resolve()), str(audit_in), str(audit_out)],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CorpusError(f"ExternalAudit.lean timed out for {pid} after {timeout}s") from exc
        if proc.returncode != 0 or not audit_out.is_file():
            raise CorpusError(
                f"ExternalAudit.lean failed for {pid}:\n{(proc.stdout + proc.stderr)[-4000:]}"
            )
        audit = read_object(audit_out)
        audit["toolchain_banner"] = version_str
        return audit


def _static_axiom_summary(paper: dict, pkg_mod_map: dict[str, dict]) -> dict:
    paper_axioms = []
    paper_mega = 0
    paper_mega_cor = 0
    paper_sorry = 0
    for mod in paper["modules"]:
        sa = mod.get("static_axioms") or {}
        paper_axioms.extend(f"{mod['module']}.{a}" for a in sa.get("axiom_declarations", []))
        paper_mega += int(sa.get("megatheorem_tags", 0))
        paper_mega_cor += int(sa.get("megatheorem_corollary_tags", 0))
        paper_sorry += int(sa.get("sorry_or_admit_tokens", 0))

    pkg_axioms = []
    pkg_mega = 0
    pkg_mega_cor = 0
    pkg_sorry = 0
    for mod_name in paper.get("package_import_closure", []):
        sa = (pkg_mod_map.get(mod_name) or {}).get("static_axioms") or {}
        pkg_axioms.extend(f"{mod_name}.{a}" for a in sa.get("axiom_declarations", []))
        pkg_mega += int(sa.get("megatheorem_tags", 0))
        pkg_mega_cor += int(sa.get("megatheorem_corollary_tags", 0))
        pkg_sorry += int(sa.get("sorry_or_admit_tokens", 0))

    return {
        "mode": "static_source_scan",
        "paper_axiom_declarations": sorted(set(paper_axioms)),
        "package_closure_axiom_declarations": sorted(set(pkg_axioms)),
        "megatheorem_tags_in_paper": paper_mega,
        "megatheorem_corollary_tags_in_paper": paper_mega_cor,
        "megatheorem_tags_in_package_closure": pkg_mega,
        "megatheorem_corollary_tags_in_package_closure": pkg_mega_cor,
        "sorry_or_admit_tokens_in_paper": paper_sorry,
        "sorry_or_admit_tokens_in_package_closure": pkg_sorry,
    }


def _pack_label_pkg(mod: str) -> str:
    return "package/" + mod


def _pack_label_paper(paper_id: str, mod: str) -> str:
    return f"papers/{paper_id}/{mod}"


def _pack_label_baseline(paper_id: str, mod: str) -> str:
    return f"baseline/{paper_id}/{mod}"


def evaluate_cohort(
    manifest_or_path: str | Path | dict,
    *,
    verify_lean: bool = False,
    lean: str | None = None,
    compile_in_temp: bool = True,
    timeout: int = 180,
) -> dict:
    """Evaluate cross-paper package reuse, stratified axioms, and whole-package compression."""
    loaded = load_cohort(manifest_or_path)
    manifest = loaded["manifest"]
    pkg = manifest["package"]
    pkg_blobs = loaded["package_blobs"]
    paper_blobs = loaded["paper_blobs"]
    baseline_blobs = loaded["baseline_blobs"]
    pkg_mod_map = {m["module"]: m for m in pkg["modules"]}
    declared_pkg_names = sorted(pkg["declared_modules"])

    # Compute per-paper static/kernel audits and reuse structures.
    per_paper_reports = []
    direct_fanout: dict[str, set[str]] = {m: set() for m in pkg_blobs}
    transitive_fanout: dict[str, set[str]] = {m: set() for m in pkg_blobs}
    kernel_audits: dict[str, dict] = {}
    toolchains_observed: set[str] = set()
    if pkg.get("toolchain") and pkg["toolchain"].get("raw"):
        toolchains_observed.add(pkg["toolchain"]["raw"])

    all_used_pkg_closure: set[str] = set()
    all_kernel_pkg_closure: set[str] = set()
    standalone_zlib_sum = 0
    standalone_bzip2_sum = 0
    standalone_utf8_sum = 0
    papers_only_sources: dict[str, bytes] = {}
    prefix_curve = []
    cumulative_paper_sources: dict[str, bytes] = {}
    cumulative_pkg_closure: set[str] = set()
    cumulative_standalone_zlib = 0
    cumulative_standalone_bzip2 = 0

    for paper in manifest["papers"]:
        pid = paper["paper_id"]
        if paper.get("toolchain") and paper["toolchain"].get("raw"):
            toolchains_observed.add(paper["toolchain"]["raw"])

        direct_pkg = sorted(m for m in paper.get("direct_package_imports", []) if m in pkg_blobs)
        import_closure = _package_transitive_closure(direct_pkg, {
            m: {"imports": pkg_mod_map[m]["imports"]} for m in pkg_mod_map
        })
        for m in direct_pkg:
            direct_fanout[m].add(pid)
        for m in import_closure:
            transitive_fanout[m].add(pid)
        all_used_pkg_closure.update(import_closure)

        kernel_audit = None
        if verify_lean:
            kernel_audit = audit_paper_lean(
                loaded, paper, lean=lean, compile_in_temp=compile_in_temp, timeout=timeout
            )
            kernel_audits[pid] = kernel_audit
            all_kernel_pkg_closure.update(
                m for m in kernel_audit.get("transitive_package_modules", []) if m in pkg_blobs
            )

        own_sources = {_pack_label_paper(pid, mod): blob for mod, blob in paper_blobs[pid].items()}
        papers_only_sources.update(own_sources)
        standalone_sources = {
            **{_pack_label_pkg(mod): pkg_blobs[mod] for mod in import_closure},
            **own_sources,
        }
        own_measure = measure_sources(own_sources)
        standalone_measure = measure_sources(standalone_sources)

        standalone_zlib_sum += standalone_measure["compressed"]["zlib-9"]["bytes"]
        standalone_bzip2_sum += standalone_measure["compressed"]["bzip2-9"]["bytes"]
        standalone_utf8_sum += standalone_measure["source_utf8_bytes"]

        cumulative_paper_sources.update(own_sources)
        cumulative_pkg_closure.update(import_closure)
        cumulative_standalone_zlib += standalone_measure["compressed"]["zlib-9"]["bytes"]
        cumulative_standalone_bzip2 += standalone_measure["compressed"]["bzip2-9"]["bytes"]

        cum_shared = measure_sources({
            **{_pack_label_pkg(mod): pkg_blobs[mod] for mod in sorted(cumulative_pkg_closure)},
            **cumulative_paper_sources,
        })
        cum_whole = measure_sources({
            **{_pack_label_pkg(mod): pkg_blobs[mod] for mod in declared_pkg_names},
            **cumulative_paper_sources,
        })
        k = len(prefix_curve) + 1
        cum_pkg_utf8 = sum(len(pkg_blobs[m]) for m in cumulative_pkg_closure)
        prefix_curve.append({
            "papers_count": k,
            "added_paper_id": pid,
            "cumulative_used_package_modules": len(cumulative_pkg_closure),
            "amortized_package_utf8_bytes_per_paper": cum_pkg_utf8 / k,
            "joint_shared_once_zlib_bytes": cum_shared["compressed"]["zlib-9"]["bytes"],
            "joint_shared_once_bzip2_bytes": cum_shared["compressed"]["bzip2-9"]["bytes"],
            "joint_whole_package_once_zlib_bytes": cum_whole["compressed"]["zlib-9"]["bytes"],
            "joint_whole_package_once_bzip2_bytes": cum_whole["compressed"]["bzip2-9"]["bytes"],
            "sum_standalone_zlib_bytes": cumulative_standalone_zlib,
            "sum_standalone_bzip2_bytes": cumulative_standalone_bzip2,
            "shared_distribution_zlib_saving": cumulative_standalone_zlib - cum_shared["compressed"]["zlib-9"]["bytes"],
            "shared_distribution_bzip2_saving": cumulative_standalone_bzip2 - cum_shared["compressed"]["bzip2-9"]["bytes"],
        })

        per_paper_reports.append({
            "paper_id": pid,
            "git_commit": paper.get("git_commit"),
            "toolchain": paper.get("toolchain"),
            "formalization_metadata": paper.get("formalization_metadata"),
            "module_count": len(paper_blobs[pid]),
            "direct_package_imports": direct_pkg,
            "package_import_closure": import_closure,
            "external_background_imports": paper.get("external_background_imports", []),
            "paper_only_cost": own_measure,
            "standalone_with_package_closure_cost": standalone_measure,
            "static_axioms": _static_axiom_summary(paper, pkg_mod_map),
            "kernel_audit": kernel_audit,
        })

    declared_pkg_sources = {_pack_label_pkg(m): pkg_blobs[m] for m in declared_pkg_names}
    used_pkg_names = sorted(all_used_pkg_closure)
    used_pkg_sources = {_pack_label_pkg(m): pkg_blobs[m] for m in used_pkg_names}

    whole_declared_pkg_cost = measure_sources(declared_pkg_sources)
    used_pkg_closure_cost = measure_sources(used_pkg_sources) if used_pkg_sources else None
    joint_papers_only_cost = measure_sources(papers_only_sources)
    joint_shared_once_cost = measure_sources({**used_pkg_sources, **papers_only_sources})
    joint_whole_package_once_cost = measure_sources({**declared_pkg_sources, **papers_only_sources})

    kernel_closure_cost = None
    if verify_lean and all_kernel_pkg_closure:
        kernel_pkg_sources = {_pack_label_pkg(m): pkg_blobs[m] for m in sorted(all_kernel_pkg_closure)}
        kernel_closure_cost = {
            "modules": sorted(all_kernel_pkg_closure),
            "package_only": measure_sources(kernel_pkg_sources),
            "joint_with_papers": measure_sources({**kernel_pkg_sources, **papers_only_sources}),
        }

    # Optional strict controlled comparison when baseline (no-package) papers are supplied.
    controlled_comparison = None
    if baseline_blobs:
        baseline_all_sources = {
            _pack_label_baseline(paper["paper_id"], mod): blob
            for paper in manifest["papers"]
            for mod, blob in baseline_blobs[paper["paper_id"]].items()
        }
        baseline_joint = measure_sources(baseline_all_sources)

        def _delta_block(treatment_cost: dict) -> dict:
            dz = baseline_joint["compressed"]["zlib-9"]["bytes"] - treatment_cost["compressed"]["zlib-9"]["bytes"]
            db = baseline_joint["compressed"]["bzip2-9"]["bytes"] - treatment_cost["compressed"]["bzip2-9"]["bytes"]
            du = baseline_joint["source_utf8_bytes"] - treatment_cost["source_utf8_bytes"]
            sensitive = (dz > 0 and db < 0) or (dz < 0 and db > 0)
            return {
                "baseline_cost": baseline_joint,
                "treatment_cost": treatment_cost,
                "net_utf8_bytes_saved": du,
                "net_zlib_bytes_saved": dz,
                "net_bzip2_bytes_saved": db,
                "compressor_sensitive": sensitive,
                "outcome_zlib": "improved" if dz > 0 else "tied" if dz == 0 else "higher_cost",
                "outcome_bzip2": "improved" if db > 0 else "tied" if db == 0 else "higher_cost",
            }

        ctrl_prefix = []
        cum_base_sources: dict[str, bytes] = {}
        cum_treat_sources: dict[str, bytes] = {}
        cum_treat_pkg: set[str] = set()
        for paper in manifest["papers"]:
            pid = paper["paper_id"]
            for mod, blob in baseline_blobs[pid].items():
                cum_base_sources[_pack_label_baseline(pid, mod)] = blob
            for mod, blob in paper_blobs[pid].items():
                cum_treat_sources[_pack_label_paper(pid, mod)] = blob
            direct_pkg = [m for m in paper.get("direct_package_imports", []) if m in pkg_blobs]
            cum_treat_pkg.update(_package_transitive_closure(direct_pkg, {
                m: {"imports": pkg_mod_map[m]["imports"]} for m in pkg_mod_map
            }))
            base_m = measure_sources(cum_base_sources)
            treat_whole_m = measure_sources({**declared_pkg_sources, **cum_treat_sources})
            treat_used_m = measure_sources({
                **{_pack_label_pkg(m): pkg_blobs[m] for m in sorted(cum_treat_pkg)},
                **cum_treat_sources,
            })
            ctrl_prefix.append({
                "papers_count": len(ctrl_prefix) + 1,
                "added_paper_id": pid,
                "baseline_zlib_bytes": base_m["compressed"]["zlib-9"]["bytes"],
                "treatment_whole_package_zlib_bytes": treat_whole_m["compressed"]["zlib-9"]["bytes"],
                "treatment_used_closure_zlib_bytes": treat_used_m["compressed"]["zlib-9"]["bytes"],
                "net_zlib_saved_whole_package": base_m["compressed"]["zlib-9"]["bytes"] - treat_whole_m["compressed"]["zlib-9"]["bytes"],
                "net_zlib_saved_used_closure": base_m["compressed"]["zlib-9"]["bytes"] - treat_used_m["compressed"]["zlib-9"]["bytes"],
                "net_bzip2_saved_whole_package": base_m["compressed"]["bzip2-9"]["bytes"] - treat_whole_m["compressed"]["bzip2-9"]["bytes"],
                "net_bzip2_saved_used_closure": base_m["compressed"]["bzip2-9"]["bytes"] - treat_used_m["compressed"]["bzip2-9"]["bytes"],
            })

        controlled_comparison = {
            "whole_declared_package_charged": _delta_block(joint_whole_package_once_cost),
            "used_closure_charged": _delta_block(joint_shared_once_cost),
            "cumulative_prefix_curve": ctrl_prefix,
        }

    # Aggregate stratified axiom ledger across the cohort.
    if verify_lean:
        core_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["core_axioms"]})
        declared_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["declared_assumption_axioms"]})
        untracked_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["untracked_or_sorry_axioms"]})
        unsafe_set = sorted({u for ka in kernel_audits.values() for u in ka["axioms"]["unsafe_dependencies"]})
        axiom_ledger = {
            "verification_mode": "lean_kernel_audited",
            "core_axioms": core_set,
            "declared_assumption_axioms": declared_set,
            "untracked_or_sorry_axioms": untracked_set,
            "unsafe_dependencies": unsafe_set,
            "clean_kernel_axioms": not untracked_set and not unsafe_set,
            "unconditional_core_only": not untracked_set and not unsafe_set and not declared_set,
            "papers_with_declared_assumptions": sorted(
                pid for pid, ka in kernel_audits.items() if ka["axioms"]["declared_assumption_axioms"]
            ),
            "papers_with_untracked_or_sorry": sorted(
                pid for pid, ka in kernel_audits.items() if ka["axioms"]["untracked_or_sorry_axioms"]
            ),
        }
    else:
        axiom_ledger = {
            "verification_mode": "static_source_only",
            "papers_with_static_sorry_or_admit": sorted(
                r["paper_id"] for r in per_paper_reports
                if r["static_axioms"]["sorry_or_admit_tokens_in_paper"] > 0
                or r["static_axioms"]["sorry_or_admit_tokens_in_package_closure"] > 0
            ),
            "papers_with_megatheorem_tags": sorted(
                r["paper_id"] for r in per_paper_reports
                if r["static_axioms"]["megatheorem_tags_in_paper"] > 0
                or r["static_axioms"]["megatheorem_tags_in_package_closure"] > 0
            ),
            "static_axiom_declarations_in_used_package": sorted({
                ax for r in per_paper_reports for ax in r["static_axioms"]["package_closure_axiom_declarations"]
            }),
            "static_axiom_declarations_in_papers": sorted({
                ax for r in per_paper_reports for ax in r["static_axioms"]["paper_axiom_declarations"]
            }),
            "clean_kernel_axioms": None,
            "unconditional_core_only": None,
        }

    fanout_rows = [
        {
            "module": mod,
            "in_declared_package": mod in declared_pkg_names,
            "utf8_bytes": len(pkg_blobs[mod]),
            "direct_paper_count": len(direct_fanout[mod]),
            "transitive_paper_count": len(transitive_fanout[mod]),
            "direct_papers": sorted(direct_fanout[mod]),
            "transitive_papers": sorted(transitive_fanout[mod]),
        }
        for mod in sorted(pkg_blobs)
        if direct_fanout[mod] or transitive_fanout[mod]
    ]
    fanout_rows.sort(key=lambda r: (-r["transitive_paper_count"], -r["direct_paper_count"], r["module"]))

    shared_zlib_saving = standalone_zlib_sum - joint_shared_once_cost["compressed"]["zlib-9"]["bytes"]
    shared_bzip2_saving = standalone_bzip2_sum - joint_shared_once_cost["compressed"]["bzip2-9"]["bytes"]

    return {
        "schema_version": COHORT_SCHEMA_VERSION,
        "phase": COHORT_PHASE,
        "status": "lean_verified_cross_paper_reuse" if verify_lean else "static_measured_cross_paper_reuse",
        "study_id": manifest["study_id"],
        "comparison_kind": "controlled_baseline_vs_shared_package" if controlled_comparison else "observational_reuse_ledger",
        "fingerprints": {
            "cohort_manifest_sha256": loaded["manifest_sha256"],
            "evaluator_sha256": digest(Path(__file__).read_bytes()),
            "lake_adapter_sha256": digest(Path(__file__).with_name("lake_project.py").read_bytes()),
            "compression_sha256": digest(Path(__file__).with_name("compression.py").read_bytes()),
            "external_auditor_sha256": digest(EXTERNAL_AUDITOR.read_bytes()),
        },
        "toolchains": {
            "observed": sorted(toolchains_observed),
            "uniform_toolchain": len(toolchains_observed) <= 1,
        },
        "package_summary": {
            "root": pkg["root"],
            "git_commit": pkg.get("git_commit"),
            "prefixes": pkg["prefixes"],
            "candidate_subset_prefixes": pkg.get("candidate_subset_prefixes"),
            "declared_module_count": len(declared_pkg_names),
            "used_closure_module_count": len(used_pkg_names),
            "package_utilization_ratio": len(set(used_pkg_names) & set(declared_pkg_names)) / len(declared_pkg_names),
            "shared_by_multiple_papers_modules": [
                r["module"] for r in fanout_rows if r["transitive_paper_count"] >= 2
            ],
            "module_fanout": fanout_rows,
        },
        "compression": {
            "primary_metric": "zlib-9 (wbits=15) absolute bytes of canonical joint UTF-8 JSON",
            "diagnostic_metric": "bzip2-9 absolute bytes of the same canonical payload",
            "whole_declared_package": whole_declared_pkg_cost,
            "used_package_closure": used_pkg_closure_cost,
            "joint_papers_only": joint_papers_only_cost,
            "joint_shared_once": joint_shared_once_cost,
            "joint_whole_package_once": joint_whole_package_once_cost,
            "sum_standalone_papers": {
                "paper_count": len(per_paper_reports),
                "source_utf8_bytes": standalone_utf8_sum,
                "zlib_9_bytes": standalone_zlib_sum,
                "bzip2_9_bytes": standalone_bzip2_sum,
            },
            "shared_distribution_savings": {
                "zlib_9_bytes": shared_zlib_saving,
                "bzip2_9_bytes": shared_bzip2_saving,
                "compressor_sensitive": (shared_zlib_saving > 0 and shared_bzip2_saving < 0)
                                        or (shared_zlib_saving < 0 and shared_bzip2_saving > 0),
                "interpretation": "Deduplication difference between packaging P once across all papers vs. bundling P's closure independently inside each paper; not a causal no-package baseline comparison.",
            },
            "kernel_used_package_closure": kernel_closure_cost,
            "cumulative_prefix_curve": prefix_curve,
            "controlled_comparison": controlled_comparison,
        },
        "axiom_ledger": axiom_ledger,
        "papers": per_paper_reports,
        "scope": {
            "mathlib_only": False,
            "lean_kernel_verified": verify_lean,
            "baseline_without_package_available": controlled_comparison is not None,
            "causal_effect_established": False,
            "informal_statement_faithfulness_verified": False,
            "global_minimum_established": False,
            "training_eligible": False,
            "notes": [
                "External background libraries (Init, Mathlib, TauCeti, cslib, etc.) are tracked by Lake manifest/imports and excluded from local package source bytes.",
                "Declared assumption / megatheorem axioms are accounted separately from core Lean axioms and sorryAx.",
                "For AI-generated repositories such as google-deepmind/formal-papers, Lean kernel checks certify derivation from stated definitions/axioms only, not faithfulness to the original informal paper.",
            ],
        },
    }
