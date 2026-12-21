"""Cross-library cohort discovery, mounted dependency auditing, and axiom aggregation for AnTT."""
from __future__ import annotations

from collections import deque
from pathlib import Path

from ...cohort import (
    COHORT_PHASE,
    COHORT_SCHEMA_VERSION,
    matches_prefix,
    package_transitive_closure,
)
from ...common import nonempty_string
from ...corpus import CorpusError
from .audit import (
    _normalize_kernel_build,
    audit_project_antt,
    project_export_session,
    run_antt_report,
    run_fresh_antt_export,
)
from .project import discover_antt_projects, read_antt_project, scan_antt_library_modules
from .tokenizer import (
    COMPUTE_MEASUREMENT_BASIS,
    DAG_MEASUREMENT_BASIS,
    FOUNDATION_AXIOMS,
    SYNTAX_MEASUREMENT_BASIS,
)


def _longest_matching_module(path: str, module_set: set[str]) -> str | None:
    parts = path.split(".")
    for k in range(len(parts), 0, -1):
        cand = ".".join(parts[:k])
        if cand in module_set:
            return cand
    return None


def _rewrite_mount_alias(imp: str, alias_map: dict[str, str]) -> str:
    head, sep, tail = imp.partition(".")
    if head in alias_map:
        target = alias_map[head]
        return f"{target}.{tail}" if sep else target
    return imp


def _resolve_internal_module_deps(
    mod_name: str,
    info: dict,
    all_modules: set[str],
    lib_name: str,
) -> list[str]:
    """Resolve explicit imports and declared child submodules within one AnTT library."""
    deps: set[str] = set()
    for child in info.get("child_mods", []):
        child_mod = f"{mod_name}.{child}"
        if child_mod in all_modules:
            deps.add(child_mod)
    parent = mod_name.rsplit(".", 1)[0] if "." in mod_name else ""
    for raw_imp in info.get("imports", []):
        hit = _longest_matching_module(raw_imp, all_modules)
        if hit is None:
            for candidate_prefix in (mod_name, parent, lib_name):
                if not candidate_prefix:
                    continue
                hit = _longest_matching_module(f"{candidate_prefix}.{raw_imp}", all_modules)
                if hit is not None:
                    break
        if hit is not None and hit != mod_name:
            deps.add(hit)
    return sorted(deps)


def _transitive_mount_roots(project_root: Path) -> set[Path]:
    """Return all resolved project roots reachable through `antt-project.json` mounts."""
    visited: set[Path] = set()
    queue: deque[Path] = deque([project_root.resolve()])
    reached: set[Path] = set()
    while queue:
        cur = queue.popleft()
        if cur in visited:
            continue
        visited.add(cur)
        try:
            proj = read_antt_project(cur)
        except CorpusError:
            continue
        for target_dir in proj["mounts"].values():
            target = Path(target_dir).resolve()
            reached.add(target)
            if target not in visited:
                queue.append(target)
    return reached


def _paper_id_for(project_root: Path, search_root: Path, lib_name: str) -> str:
    if project_root == search_root:
        return lib_name
    rel = project_root.relative_to(search_root).as_posix()
    return rel


def _serialize_antt_module_descriptor(mod_info: dict, resolved_imports: list[str]) -> dict:
    return {
        "module": mod_info["module"],
        "path": mod_info["relative_path"],
        "sha256": mod_info["sha256"],
        "utf8_bytes": mod_info["utf8_bytes"],
        "imports": resolved_imports,
        "raw_imports": mod_info["imports"],
        "child_mods": mod_info["child_mods"],
        "static_scan": mod_info["static_scan"],
    }


def discover_antt_reuse_cohort(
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
    """Discover and freeze an AnTT multi-library reuse cohort via `antt-project.json` mounts."""
    nonempty_string(study_id, "study_id")
    pkg_proj = read_antt_project(package_root)
    pkg_root = Path(pkg_proj["root"]).resolve()
    pkg_name = pkg_proj["name"]
    if not paper_roots:
        raise CorpusError("at least one paper root directory is required")

    raw_pkg_modules = scan_antt_library_modules(pkg_root)
    if not raw_pkg_modules:
        raise CorpusError(f"no AnTT modules found under package root: {pkg_root}")

    prefixes = list(dict.fromkeys(package_prefixes)) if package_prefixes else [pkg_name]
    if any(not isinstance(p, str) or not p.strip() for p in prefixes):
        raise CorpusError("package_prefixes must contain nonempty module prefixes")

    all_pkg_modules = {
        m: info for m, info in raw_pkg_modules.items() if matches_prefix(m, prefixes)
    }
    if not all_pkg_modules:
        raise CorpusError(f"no AnTT modules matched prefixes {prefixes} under {pkg_root}")

    pkg_mod_set = set(all_pkg_modules)
    pkg_resolved_imports: dict[str, list[str]] = {
        m: _resolve_internal_module_deps(m, info, pkg_mod_set, pkg_name)
        for m, info in all_pkg_modules.items()
    }
    pkg_graph = {m: {"imports": pkg_resolved_imports[m]} for m in all_pkg_modules}

    if candidate_subset_prefixes:
        subset_seeds = sorted(m for m in all_pkg_modules if matches_prefix(m, candidate_subset_prefixes))
        if not subset_seeds:
            raise CorpusError(f"candidate_subset_prefixes {candidate_subset_prefixes} matched no package modules")
        declared_pkg_names = package_transitive_closure(subset_seeds, pkg_graph)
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
        discovered = discover_antt_projects(search_root)
        for proj_root in discovered:
            if proj_root == pkg_root:
                continue
            proj = read_antt_project(proj_root)
            paper_id = _paper_id_for(proj_root, search_root, proj["name"])
            if paper_id in seen_paper_ids:
                raise CorpusError(f"duplicate paper_id discovered: {paper_id}")

            # Resolve mounts pointing to `pkg_root` (handles mount aliases cleanly).
            alias_to_pkg: dict[str, str] = {}
            mounts_pkg_root = False
            for mount_alias, target_dir in proj["mounts"].items():
                if Path(target_dir).resolve() == pkg_root:
                    mounts_pkg_root = True
                    alias_to_pkg[mount_alias] = pkg_name

            modules = scan_antt_library_modules(proj_root)
            if not modules:
                continue
            own_mod_set = set(modules)

            direct_pkg_set: set[str] = set()
            external_imports_set: set[str] = set()
            paper_mod_descriptors: list[dict] = []
            for mod_name in sorted(modules):
                info = modules[mod_name]
                own_deps = _resolve_internal_module_deps(mod_name, info, own_mod_set, proj["name"])
                mod_pkg_hits: set[str] = set()
                for raw_imp in info["imports"]:
                    rewritten = _rewrite_mount_alias(raw_imp, alias_to_pkg)
                    pkg_hit = _longest_matching_module(rewritten, pkg_mod_set) if mounts_pkg_root else None
                    if pkg_hit is not None:
                        direct_pkg_set.add(pkg_hit)
                        mod_pkg_hits.add(pkg_hit)
                    else:
                        own_hit = _longest_matching_module(raw_imp, own_mod_set)
                        if own_hit is None:
                            parent = mod_name.rsplit(".", 1)[0] if "." in mod_name else ""
                            for pref in (mod_name, parent, proj["name"]):
                                if pref and _longest_matching_module(f"{pref}.{raw_imp}", own_mod_set) is not None:
                                    own_hit = raw_imp
                                    break
                        if own_hit is None:
                            external_imports_set.add(raw_imp)
                paper_mod_descriptors.append(
                    _serialize_antt_module_descriptor(info, sorted(set(own_deps) | mod_pkg_hits))
                )

            direct_pkg = sorted(direct_pkg_set)
            if only_reusing_papers and not direct_pkg:
                continue
            pkg_closure = package_transitive_closure(direct_pkg, pkg_graph)
            seen_paper_ids.add(paper_id)

            paper_entry: dict = {
                "paper_id": paper_id,
                "root": str(proj_root),
                "git_commit": proj["git_commit"],
                "toolchain": None,
                "antt_project": {
                    "name": proj["name"],
                    "project_sha256": proj["project_sha256"],
                    "src_rel": proj["src_rel"],
                    "mounts": proj["mounts"],
                    "native_extensions": proj["native_extensions"],
                    "axioms": proj["axioms"],
                },
                "formalization_metadata": None,
                "modules": paper_mod_descriptors,
                "direct_package_imports": direct_pkg,
                "package_import_closure": pkg_closure,
                "external_background_imports": sorted(external_imports_set),
            }

            if paper_id in baseline_map:
                b_root = baseline_map[paper_id]
                b_proj = read_antt_project(b_root)
                # Strict anti-leak check: baseline must NOT mount package_root (directly or transitively)
                # or import package prefixes.
                for mount_alias, target_dir in b_proj["mounts"].items():
                    if Path(target_dir).resolve() == pkg_root:
                        raise CorpusError(
                            f"baseline for {paper_id} mounts candidate package root via {mount_alias!r}"
                        )
                if pkg_root in _transitive_mount_roots(b_root):
                    raise CorpusError(
                        f"baseline for {paper_id} transitively mounts candidate package root: {pkg_root}"
                    )
                b_modules = scan_antt_library_modules(b_root)
                if not b_modules:
                    raise CorpusError(f"baseline directory for {paper_id} has no AnTT modules: {b_root}")
                b_pkg_leak = sorted({
                    imp for info in b_modules.values() for imp in info["imports"]
                    if imp in pkg_mod_set or matches_prefix(imp, prefixes)
                })
                if b_pkg_leak:
                    raise CorpusError(
                        f"baseline for {paper_id} leaks candidate package imports: {b_pkg_leak}"
                    )
                b_own_set = set(b_modules)
                paper_entry["baseline"] = {
                    "root": str(b_root),
                    "git_commit": b_proj["git_commit"],
                    "toolchain": None,
                    "antt_project": {
                        "name": b_proj["name"],
                        "project_sha256": b_proj["project_sha256"],
                        "native_extensions": b_proj["native_extensions"],
                        "axioms": b_proj["axioms"],
                    },
                    "modules": [
                        _serialize_antt_module_descriptor(
                            b_modules[name],
                            _resolve_internal_module_deps(name, b_modules[name], b_own_set, b_proj["name"]),
                        )
                        for name in sorted(b_modules)
                    ],
                }
            papers.append(paper_entry)

    if not papers:
        raise CorpusError("no matching AnTT libraries discovered for the cross-paper reuse cohort")

    unused_baselines = sorted(set(baseline_map) - seen_paper_ids)
    if unused_baselines:
        raise CorpusError(f"baseline_roots specified for unknown papers: {unused_baselines}")

    return {
        "schema_version": COHORT_SCHEMA_VERSION,
        "phase": COHORT_PHASE,
        "backend": "antt",
        "measurement_basis": SYNTAX_MEASUREMENT_BASIS,
        "study_id": study_id,
        "package": {
            "root": str(pkg_root),
            "git_commit": pkg_proj["git_commit"],
            "toolchain": None,
            "antt_project": {
                "name": pkg_name,
                "project_sha256": pkg_proj["project_sha256"],
                "src_rel": pkg_proj["src_rel"],
                "mounts": pkg_proj["mounts"],
                "native_extensions": pkg_proj["native_extensions"],
                "axioms": pkg_proj["axioms"],
            },
            "prefixes": prefixes,
            "candidate_subset_prefixes": candidate_subset_prefixes,
            "declared_modules": declared_pkg_names,
            "modules": [
                _serialize_antt_module_descriptor(all_pkg_modules[name], pkg_resolved_imports[name])
                for name in sorted(all_pkg_modules)
            ],
        },
        "axiom_policy": {
            "foundation_axioms": list(FOUNDATION_AXIOMS),
            "declared_assumption_prefixes": assumption_prefixes,
            "declared_assumption_axioms": [],
        },
        "papers": papers,
    }


def _trace_kernel_package_usage(
    nodes: list[dict],
    paper_mod_names: set[str],
    pkg_mod_names: set[str],
) -> tuple[list[str], dict]:
    """Trace transitive shared-package modules reached from paper declarations + cross-boundary sealing health."""
    node_map = {n["name"]: n for n in nodes}
    paper_decls = [n["name"] for n in nodes if n.get("domain") in paper_mod_names and n["kind"] != "primitive"]
    pkg_sealed_targets = {
        n["name"]
        for n in nodes
        if n.get("domain") in pkg_mod_names
        and isinstance(n.get("backend_telemetry"), dict)
        and n["backend_telemetry"].get("is_sealed") is True
    }

    # BFS through kernel dependency edges from paper declarations to find reached package modules.
    seen: set[str] = set(paper_decls)
    queue: deque[str] = deque(paper_decls)
    reached_pkg_mods: set[str] = set()
    while queue:
        cur = queue.popleft()
        node = node_map.get(cur)
        if node is None:
            continue
        dom = node.get("domain")
        if dom in pkg_mod_names:
            reached_pkg_mods.add(dom)
        for dep in set(node.get("signature") or {}) | set(node.get("body") or {}):
            if dep not in seen and dep in node_map:
                seen.add(dep)
                queue.append(dep)

    # Measure direct cross-library encapsulation health: paper declarations referencing package sealed targets.
    total_edges = 0
    opaque_edges = 0
    unfolded_edges = 0
    for pname in paper_decls:
        pnode = node_map[pname]
        direct_refs = set(pnode.get("signature") or {}) | set(pnode.get("body") or {})
        unfolded_refs = set(pnode.get("unfolded_dependencies") or ())
        pkg_sealed_refs = (direct_refs | unfolded_refs) & pkg_sealed_targets
        unfolded_here = pkg_sealed_refs & unfolded_refs
        opaque_here = pkg_sealed_refs - unfolded_here
        total_edges += len(pkg_sealed_refs)
        opaque_edges += len(opaque_here)
        unfolded_edges += len(unfolded_here)

    encap = {
        "edge_counting_basis": "unique_cross_library_sealed_edges",
        "total_cross_library_sealed_edges": total_edges,
        "opaque_cross_library_sealed_edges": opaque_edges,
        "unfolded_cross_library_sealed_edges": unfolded_edges,
        "sealed_encapsulation_retention_ratio": (
            round(opaque_edges / total_edges, 6) if total_edges > 0 else None
        ),
    }
    return sorted(reached_pkg_mods), encap


def audit_cohort_paper_antt(
    loaded: dict,
    paper: dict,
    *,
    antt_bin: str | None = None,
    antt_export_bin: str | None = None,
    step_limit: int | None = None,
    timeout: int = 300,
    **kwargs,
) -> dict:
    """Audit one mounted AnTT paper/library inside a cohort with fresh `antt report --no-cache` + `antt-export`."""
    del kwargs  # Ignore Lean-specific kwargs (`lean`, `compile_in_temp`) cleanly.
    paper_root = Path(paper["root"]).resolve()
    proj = read_antt_project(paper_root)
    pkg_mod_names = set(loaded["package_blobs"])
    paper_mod_names = set(loaded["paper_blobs"][paper["paper_id"]])
    tracked_mods = paper_mod_names | pkg_mod_names

    report_json, report_sec, antt_exe = run_antt_report(
        paper_root,
        antt_bin=antt_bin,
        step_limit=step_limit,
        timeout=timeout,
    )

    verdict_raw = str(report_json.get("verdict") or "")
    sums_info = report_json.get("sums") if isinstance(report_json.get("sums"), dict) else {}
    mod_reports = report_json.get("modules") if isinstance(report_json.get("modules"), list) else []

    holes_count = 0
    if isinstance(report_json.get("holes"), dict):
        holes_count += int(report_json["holes"].get("declarations", 0))
    for mr in mod_reports:
        if isinstance(mr, dict):
            h = mr.get("holes")
            if isinstance(h, dict):
                holes_count += int(h.get("declarations", 0))
            elif isinstance(mr.get("counts"), dict):
                holes_count += int(mr["counts"].get("with_holes", 0))

    trust_info = report_json.get("trust") if isinstance(report_json.get("trust"), dict) else {}
    trust_assumed = list(trust_info.get("assumed") or [])
    on_trust_items = list(trust_info.get("on_trust") or trust_info.get("on_trust_by_module") or [])
    native_exts = (
        sorted(set(trust_info.get("native_extensions") or []))
        if trust_info.get("native_extensions") is not None
        else sorted(set(proj["native_extensions"]))
    )

    axioms_not_accepted = list(report_json.get("axioms_not_accepted") or [])
    modules_over_unaccepted = int(sums_info.get("modules_over_axioms_not_accepted", 0))
    if modules_over_unaccepted > 0 and not axioms_not_accepted:
        accepted_cfg = set(proj["axioms"]) | set(FOUNDATION_AXIOMS)
        axioms_not_accepted = [a for a in trust_assumed if str(a) not in accepted_cfg]
        if not axioms_not_accepted:
            axioms_not_accepted = [f"unaccepted_axioms_in_{modules_over_unaccepted}_modules"]

    admitted_full = (
        verdict_raw in {"accepted", "accepted:with-axioms"}
        and holes_count == 0
        and modules_over_unaccepted == 0
        and not axioms_not_accepted
        and not on_trust_items
    )

    export_sec: float | None = None
    projected: dict | None = None
    export_error: str | None = None
    kernel_build = _normalize_kernel_build(
        (report_json.get("antt") or {}).get("kernel_build")
        if isinstance(report_json.get("antt"), dict)
        else None
    )
    transitive_pkg_mods: list[str] = []
    cross_lib_encap: dict | None = None

    if admitted_full:
        try:
            session, export_sec, _ = run_fresh_antt_export(
                proj,
                antt_export_bin=antt_export_bin,
                step_limit=step_limit,
                timeout=max(timeout, 300),
            )
            kernel_build = _normalize_kernel_build(session.kernel_build)
            projected = project_export_session(session, tracked_mods)
            transitive_pkg_mods, cross_lib_encap = _trace_kernel_package_usage(
                projected["nodes"], paper_mod_names, pkg_mod_names
            )
            if not native_exts and session.native_extensions:
                native_exts = sorted(set(session.native_extensions))
        except CorpusError as exc:
            export_error = str(exc)

    # Extract deterministic per-module kernel & elaboration steps for paper and mounted package modules.
    report_by_mod = {
        mr["name"]: mr
        for mr in mod_reports
        if isinstance(mr, dict) and isinstance(mr.get("name"), str)
    }
    mod_kernel_steps: dict[str, int] = {}
    mod_elab_steps: dict[str, int] = {}
    steps_valid = bool(admitted_full and paper_mod_names)
    if steps_valid:
        # All own paper modules must be present and freshly elaborated with zero cached declarations.
        for mod_name in sorted(paper_mod_names):
            mr = report_by_mod.get(mod_name)
            if (
                mr is None
                or mr.get("reused_declarations") != 0
                or mr.get("elaborated_this_run") is not True
                or not isinstance(mr.get("steps"), dict)
            ):
                steps_valid = False
                break
            ks = mr["steps"].get("kernel")
            es = mr["steps"].get("elaboration")
            if type(ks) is not int or type(es) is not int or ks < 0 or es < 0:
                steps_valid = False
                break
            mod_kernel_steps[mod_name] = ks
            mod_elab_steps[mod_name] = es

    def _axiom_name(entry) -> str:
        if isinstance(entry, str):
            return entry
        if isinstance(entry, dict):
            return str(entry.get("name") or entry.get("whole_name") or entry)
        return str(entry)

    unaccepted_names = {_axiom_name(a) for a in axioms_not_accepted}
    all_axioms = sorted({
        _axiom_name(a)
        for a in [
            *(report_json.get("axioms") or []),
            *(report_json.get("axioms_reached") or []),
            *trust_assumed,
        ]
    })
    foundation_set = sorted(a for a in all_axioms if a in FOUNDATION_AXIOMS and a not in unaccepted_names)
    declared_set = sorted(a for a in all_axioms if a not in FOUNDATION_AXIOMS and a not in unaccepted_names)
    untracked = sorted(unaccepted_names)
    if holes_count > 0:
        untracked.append(f"holes:{holes_count}")
    if on_trust_items:
        untracked.extend(f"on_trust:{_axiom_name(x)}" for x in on_trust_items)

    # Only attribute `paper_mod_names` from a paper's export: `antt-export` prunes unreached
    # mounted package items, so authoritative shared-package DAG/steps come from `audit_cohort_package_antt`.
    mod_alpha_dag = (
        {
            mod: info["alpha_kernel_dag_nodes"]
            for mod, info in projected["by_module_dag"].items()
            if mod in paper_mod_names
        }
        if projected is not None
        else {}
    )
    complete = admitted_full and export_error is None
    if not admitted_full:
        verdict = "incomplete" if holes_count > 0 or verdict_raw == "accepted:with-holes" else "rejected"
    elif export_error is not None:
        verdict = "rejected"
    elif declared_set:
        verdict = "verified_with_assumptions"
    elif foundation_set or native_exts:
        verdict = "verified_with_foundation_axioms"
    else:
        verdict = "verified_clean"

    return {
        "backend": "antt",
        "paper_id": paper["paper_id"],
        "verdict": verdict,
        "antt_verdict": verdict_raw,
        "complete": complete,
        "kernel_build": kernel_build,
        "measurement_basis": SYNTAX_MEASUREMENT_BASIS,
        "dag_measurement_basis": DAG_MEASUREMENT_BASIS if projected is not None else None,
        "compute_measurement_basis": COMPUTE_MEASUREMENT_BASIS if steps_valid else None,
        "compute_deterministic": steps_valid,
        "native_extensions": native_exts,
        "transitive_package_modules": transitive_pkg_mods,
        "module_alpha_dag_nodes": mod_alpha_dag,
        "module_kernel_steps": mod_kernel_steps if steps_valid else {},
        "module_elaboration_steps": mod_elab_steps if steps_valid else {},
        "paper_own_kernel_steps": (
            sum(mod_kernel_steps[m] for m in paper_mod_names) if steps_valid else None
        ),
        "paper_own_elaboration_steps": (
            sum(mod_elab_steps[m] for m in paper_mod_names) if steps_valid else None
        ),
        "cross_library_encapsulation": cross_lib_encap,
        "axioms": {
            "foundation_axioms": foundation_set,
            "declared_assumptions": declared_set,
            "untracked_or_incomplete": sorted(set(untracked)),
            "native_extensions": native_exts,
        },
        "compile_timing": {
            "total_compile_seconds": report_sec,
            "kernel_audit_seconds": export_sec or 0.0,
            "antt_report_seconds": report_sec,
            "antt_export_seconds": export_sec,
            "antt_executable": antt_exe,
            "scope": "local_wall_clock_observation_not_fingerprinted",
        },
        "export_error": export_error,
    }


def audit_cohort_package_antt(
    loaded: dict,
    *,
    antt_bin: str | None = None,
    antt_export_bin: str | None = None,
    step_limit: int | None = None,
    timeout: int = 300,
    **kwargs,
) -> dict:
    """Audit the shared AnTT package directly so every package module gets unpruned DAG and step counts."""
    del kwargs
    pkg_root = Path(loaded["manifest"]["package"]["root"]).resolve()
    pkg_mod_names = set(loaded["package_blobs"])
    audit = audit_project_antt(
        pkg_root,
        antt_bin=antt_bin,
        antt_export_bin=antt_export_bin,
        step_limit=step_limit,
        timeout=timeout,
    )
    by_mod = audit.get("by_module") or {}
    mod_alpha_dag = {
        mod: int(row["alpha_kernel_dag_nodes"])
        for mod, row in by_mod.items()
        if mod in pkg_mod_names and type(row.get("alpha_kernel_dag_nodes")) is int
    }
    mod_kernel_steps = {
        mod: int(row["kernel_steps"])
        for mod, row in by_mod.items()
        if mod in pkg_mod_names and type(row.get("kernel_steps")) is int
    }
    mod_elab_steps = {
        mod: int(row["elaboration_steps"])
        for mod, row in by_mod.items()
        if mod in pkg_mod_names and type(row.get("elaboration_steps")) is int
    }
    return {
        "backend": "antt",
        "verdict": audit["verdict"],
        "complete": audit["complete"],
        "kernel_build": audit.get("kernel_build"),
        "compute_measurement_basis": audit.get("compute_measurement_basis"),
        "compute_deterministic": bool(audit.get("compute_deterministic") is True),
        "native_extensions": list(audit.get("native_extensions") or []),
        "module_alpha_dag_nodes": mod_alpha_dag,
        "module_kernel_steps": mod_kernel_steps,
        "module_elaboration_steps": mod_elab_steps,
        "axioms": audit["axioms"],
        "compile_timing": {
            "total_compile_seconds": audit["timing"]["antt_report_seconds"],
            "kernel_audit_seconds": audit["timing"]["antt_export_seconds"] or 0.0,
            "antt_report_seconds": audit["timing"]["antt_report_seconds"],
            "antt_export_seconds": audit["timing"]["antt_export_seconds"],
            "scope": "local_wall_clock_observation_not_fingerprinted",
        },
        "export_error": audit.get("export_error"),
    }


def static_axiom_summary_antt(paper: dict, pkg_mod_map: dict[str, dict]) -> dict:
    paper_axioms = []
    paper_holes = 0
    for mod in paper["modules"]:
        ss = mod.get("static_scan") or {}
        paper_axioms.extend(f"{mod['module']}.{a}" for a in ss.get("axiom_declarations", []))
        paper_holes += int(ss.get("hole_tokens", 0))

    pkg_axioms = []
    pkg_holes = 0
    for mod_name in paper.get("package_import_closure", []):
        mod = pkg_mod_map.get(mod_name)
        if not mod:
            continue
        ss = mod.get("static_scan") or {}
        pkg_axioms.extend(f"{mod_name}.{a}" for a in ss.get("axiom_declarations", []))
        pkg_holes += int(ss.get("hole_tokens", 0))

    antt_proj = paper.get("antt_project") or {}
    return {
        "paper_axiom_declarations": sorted(set(paper_axioms)),
        "package_closure_axiom_declarations": sorted(set(pkg_axioms)),
        "project_declared_axioms": sorted(set(antt_proj.get("axioms") or [])),
        "native_extensions": sorted(set(antt_proj.get("native_extensions") or [])),
        "hole_tokens_in_paper": paper_holes,
        "hole_tokens_in_package_closure": pkg_holes,
    }


def aggregate_axiom_ledger_antt(
    *,
    verify_kernel: bool,
    kernel_audits: dict[str, dict],
    per_paper_reports: list[dict],
    package_kernel_audit: dict | None = None,
) -> dict:
    if verify_kernel:
        all_audits = list(kernel_audits.values())
        if isinstance(package_kernel_audit, dict):
            all_audits.append(package_kernel_audit)
        foundation_set = sorted({a for ka in all_audits for a in (ka.get("axioms") or {}).get("foundation_axioms", [])})
        declared_set = sorted({a for ka in all_audits for a in (ka.get("axioms") or {}).get("declared_assumptions", [])})
        untracked_set = sorted({a for ka in all_audits for a in (ka.get("axioms") or {}).get("untracked_or_incomplete", [])})
        natives_by_paper = {
            pid: sorted(set(ka["axioms"]["native_extensions"]))
            for pid, ka in sorted(kernel_audits.items())
        }
        distinct_natives = {tuple(v) for v in natives_by_paper.values()}
        pkg_complete = bool(package_kernel_audit.get("complete")) if isinstance(package_kernel_audit, dict) else True
        all_complete = pkg_complete and all(bool(ka.get("complete")) for ka in kernel_audits.values())
        return {
            "verification_mode": "kernel_audited",
            "backend": "antt",
            "foundation_axioms": foundation_set,
            "declared_assumption_axioms": declared_set,
            "untracked_or_incomplete": untracked_set,
            "native_extensions_by_paper": natives_by_paper,
            "uniform_native_extensions": len(distinct_natives) <= 1,
            "package_complete": pkg_complete,
            "clean_kernel_axioms": all_complete and not untracked_set,
            "unconditional_foundation_only": all_complete and not untracked_set and not declared_set,
            "papers_with_declared_assumptions": sorted(
                pid for pid, ka in kernel_audits.items() if ka["axioms"]["declared_assumptions"]
            ),
            "papers_with_untracked_or_incomplete": sorted(
                pid for pid, ka in kernel_audits.items()
                if ka["axioms"]["untracked_or_incomplete"] or not ka.get("complete")
            ),
        }
    natives_by_paper = {
        r["paper_id"]: r["static_axioms"]["native_extensions"]
        for r in per_paper_reports
    }
    distinct_natives = {tuple(v) for v in natives_by_paper.values()}
    return {
        "verification_mode": "static_source_only",
        "backend": "antt",
        "papers_with_static_holes": sorted(
            r["paper_id"] for r in per_paper_reports
            if r["static_axioms"]["hole_tokens_in_paper"] > 0
            or r["static_axioms"]["hole_tokens_in_package_closure"] > 0
        ),
        "static_axiom_declarations_in_used_package": sorted({
            ax for r in per_paper_reports for ax in r["static_axioms"]["package_closure_axiom_declarations"]
        }),
        "static_axiom_declarations_in_papers": sorted({
            ax for r in per_paper_reports for ax in r["static_axioms"]["paper_axiom_declarations"]
        }),
        "project_declared_axioms_by_paper": {
            r["paper_id"]: r["static_axioms"]["project_declared_axioms"]
            for r in per_paper_reports
        },
        "native_extensions_by_paper": natives_by_paper,
        "uniform_native_extensions": len(distinct_natives) <= 1,
        "clean_kernel_axioms": None,
        "unconditional_foundation_only": None,
    }
