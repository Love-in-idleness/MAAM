"""Whole-package compression ledgers, amortization curves, and cross-paper cohort evaluation."""
from __future__ import annotations

from pathlib import Path

from . import __version__
from .compression import measure_sources
from .external_audit import aggregate_axiom_ledger, audit_paper_lean, static_axiom_summary
from .external_discovery import (
    COHORT_PHASE,
    COHORT_SCHEMA_VERSION,
    load_cohort,
    package_transitive_closure,
)


def _pack_label_pkg(mod: str) -> str:
    return "package/" + mod


def _pack_label_paper(paper_id: str, mod: str) -> str:
    return f"papers/{paper_id}/{mod}"


def _pack_label_baseline(paper_id: str, mod: str) -> str:
    return f"baseline/{paper_id}/{mod}"


def _build_controlled_comparison(
    manifest: dict,
    pkg_blobs: dict[str, bytes],
    pkg_mod_map: dict[str, dict],
    paper_blobs: dict[str, dict[str, bytes]],
    baseline_blobs: dict[str, dict[str, bytes]],
    declared_pkg_sources: dict[str, bytes],
    joint_whole_package_once_cost: dict,
    joint_shared_once_cost: dict,
) -> dict:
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
        cum_treat_pkg.update(
            package_transitive_closure(
                direct_pkg, {m: {"imports": pkg_mod_map[m]["imports"]} for m in pkg_mod_map}
            )
        )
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

    return {
        "whole_declared_package_charged": _delta_block(joint_whole_package_once_cost),
        "used_closure_charged": _delta_block(joint_shared_once_cost),
        "cumulative_prefix_curve": ctrl_prefix,
    }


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
        import_closure = package_transitive_closure(
            direct_pkg, {m: {"imports": pkg_mod_map[m]["imports"]} for m in pkg_mod_map}
        )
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
            "static_axioms": static_axiom_summary(paper, pkg_mod_map),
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

    controlled_comparison = (
        _build_controlled_comparison(
            manifest,
            pkg_blobs,
            pkg_mod_map,
            paper_blobs,
            baseline_blobs,
            declared_pkg_sources,
            joint_whole_package_once_cost,
            joint_shared_once_cost,
        )
        if baseline_blobs
        else None
    )

    axiom_ledger = aggregate_axiom_ledger(
        verify_lean=verify_lean,
        kernel_audits=kernel_audits,
        per_paper_reports=per_paper_reports,
    )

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
            "tool_version": __version__,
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
