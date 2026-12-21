"""Whole-package structural cost ledgers, amortization curves, and cross-paper cohort evaluation.

Primary ledgers:
- `module_syntax_tokens`: backend-tokenized module syntax tokens tagged with
  `measurement_basis` (e.g. `lean4-syntax-v1`, `antt-syntax-v1`).
- `alpha_kernel_dag_nodes`: strict alpha-normalized kernel DAG node counts when
  `--verify-kernel` is enabled, tagged with `dag_measurement_basis`.
- `compile_timing_summary`: local wall-clock compile/audit seconds observation (excluded
  from cross-machine data fingerprints).

Legacy `zlib-9` / `bzip2-9` byte metrics remain available via `include_legacy_bytes=True`
(`--legacy-byte-metrics`).
"""
from __future__ import annotations

from pathlib import Path

from . import __version__
from .backend import (
    CohortReuseBackend,
    assert_compatible_measurements,
    pareto_compare_static_kernel,
    require_matching_native_extensions,
)
from .backends.registry import get_backend
from .cohort import (
    COHORT_PHASE,
    COHORT_SCHEMA_VERSION,
    load_cohort,
    package_transitive_closure,
)
from .corpus import CorpusError
from .structural_cost import measure_structural_sources

REPORT_SCHEMA_VERSION = 3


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
    *,
    backend: str,
    include_legacy_bytes: bool,
    kernel_dag_by_label: dict[str, int] | None,
    kernel_tokens_by_label: dict[str, int] | None,
) -> dict:
    for paper in manifest["papers"]:
        t_proj = paper.get("antt_project") or {}
        b_proj = (paper.get("baseline") or {}).get("antt_project") or {}
        if t_proj or b_proj:
            require_matching_native_extensions(
                b_proj.get("native_extensions"),
                t_proj.get("native_extensions"),
                context=f"controlled_comparison:{paper['paper_id']}",
            )
    baseline_all_sources = {
        _pack_label_baseline(paper["paper_id"], mod): blob
        for paper in manifest["papers"]
        for mod, blob in baseline_blobs[paper["paper_id"]].items()
    }
    baseline_joint = measure_structural_sources(
        baseline_all_sources,
        backend=backend,
        include_legacy_bytes=include_legacy_bytes,
    )

    def _delta_block(treatment_cost: dict) -> dict:
        assert_compatible_measurements(baseline_joint, treatment_cost, context="controlled_comparison")
        dtok = baseline_joint["module_syntax_tokens"] - treatment_cost["module_syntax_tokens"]
        du = baseline_joint["source_utf8_bytes"] - treatment_cost["source_utf8_bytes"]
        block: dict = {
            "baseline_cost": baseline_joint,
            "treatment_cost": treatment_cost,
            "net_syntax_tokens_saved": dtok,
            "outcome_syntax_tokens": "improved" if dtok > 0 else "tied" if dtok == 0 else "higher_cost",
            "net_utf8_bytes_saved": du,
        }
        if include_legacy_bytes and "legacy_byte_metrics" in baseline_joint and "legacy_byte_metrics" in treatment_cost:
            bl = baseline_joint["legacy_byte_metrics"]
            tl = treatment_cost["legacy_byte_metrics"]
            dz = bl["zlib_9_bytes"] - tl["zlib_9_bytes"]
            db = bl["bzip2_9_bytes"] - tl["bzip2_9_bytes"]
            block["legacy_byte_delta"] = {
                "net_zlib_bytes_saved": dz,
                "net_bzip2_bytes_saved": db,
                "compressor_sensitive": (dz > 0 and db < 0) or (dz < 0 and db > 0),
                "outcome_zlib": "improved" if dz > 0 else "tied" if dz == 0 else "higher_cost",
                "outcome_bzip2": "improved" if db > 0 else "tied" if db == 0 else "higher_cost",
            }
        return block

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
        base_m = measure_structural_sources(cum_base_sources, backend=backend, include_legacy_bytes=include_legacy_bytes)
        treat_whole_m = measure_structural_sources(
            {**declared_pkg_sources, **cum_treat_sources},
            backend=backend,
            include_legacy_bytes=include_legacy_bytes,
            kernel_dag_by_module=kernel_dag_by_label,
            kernel_tokens_by_module=kernel_tokens_by_label,
        )
        treat_used_m = measure_structural_sources(
            {
                **{_pack_label_pkg(m): pkg_blobs[m] for m in sorted(cum_treat_pkg)},
                **cum_treat_sources,
            },
            backend=backend,
            include_legacy_bytes=include_legacy_bytes,
            kernel_dag_by_module=kernel_dag_by_label,
            kernel_tokens_by_module=kernel_tokens_by_label,
        )
        assert_compatible_measurements(base_m, treat_whole_m, context=f"controlled_prefix:{pid}")
        row: dict = {
            "papers_count": len(ctrl_prefix) + 1,
            "added_paper_id": pid,
            "baseline_syntax_tokens": base_m["module_syntax_tokens"],
            "treatment_whole_package_syntax_tokens": treat_whole_m["module_syntax_tokens"],
            "treatment_used_closure_syntax_tokens": treat_used_m["module_syntax_tokens"],
            "net_syntax_tokens_saved_whole_package": (
                base_m["module_syntax_tokens"] - treat_whole_m["module_syntax_tokens"]
            ),
            "net_syntax_tokens_saved_used_closure": (
                base_m["module_syntax_tokens"] - treat_used_m["module_syntax_tokens"]
            ),
        }
        if include_legacy_bytes:
            bl = base_m["legacy_byte_metrics"]
            twl = treat_whole_m["legacy_byte_metrics"]
            tul = treat_used_m["legacy_byte_metrics"]
            row["legacy_byte_metrics"] = {
                "baseline_zlib_bytes": bl["zlib_9_bytes"],
                "treatment_whole_package_zlib_bytes": twl["zlib_9_bytes"],
                "treatment_used_closure_zlib_bytes": tul["zlib_9_bytes"],
                "net_zlib_saved_whole_package": bl["zlib_9_bytes"] - twl["zlib_9_bytes"],
                "net_zlib_saved_used_closure": bl["zlib_9_bytes"] - tul["zlib_9_bytes"],
                "net_bzip2_saved_whole_package": bl["bzip2_9_bytes"] - twl["bzip2_9_bytes"],
                "net_bzip2_saved_used_closure": bl["bzip2_9_bytes"] - tul["bzip2_9_bytes"],
            }
        ctrl_prefix.append(row)

    return {
        "primary_metric": "module_syntax_tokens",
        "measurement_basis": baseline_joint["measurement_basis"],
        "whole_declared_package_charged": _delta_block(joint_whole_package_once_cost),
        "used_closure_charged": _delta_block(joint_shared_once_cost),
        "cumulative_prefix_curve": ctrl_prefix,
    }


def evaluate_cohort(
    manifest_or_path: str | Path | dict,
    *,
    verify_kernel: bool = False,
    lean: str | None = None,
    compile_in_temp: bool = True,
    antt_bin: str | None = None,
    antt_export_bin: str | None = None,
    step_limit: int | None = None,
    timeout: int = 180,
    include_legacy_bytes: bool = False,
) -> dict:
    """Evaluate cross-paper package reuse, stratified axioms, and whole-package structural cost."""
    loaded = load_cohort(manifest_or_path)
    manifest = loaded["manifest"]
    backend_id = manifest.get("backend") or "lean4"
    backend_impl = get_backend(backend_id)
    if not isinstance(backend_impl, CohortReuseBackend):
        raise CorpusError(f"backend {backend_id!r} does not implement CohortReuseBackend")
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
    kernel_dag_by_label: dict[str, int] = {}
    kernel_tokens_by_label: dict[str, int] = {}
    kernel_steps_by_label: dict[str, int] = {}
    elab_steps_by_label: dict[str, int] = {}
    compute_bases_observed: set[str] = set()
    compute_det_flags: list[bool] = []
    kernel_builds_observed: set[str] = set()
    toolchains_observed: set[str] = set()
    if pkg.get("toolchain") and pkg["toolchain"].get("raw"):
        toolchains_observed.add(pkg["toolchain"]["raw"])

    all_used_pkg_closure: set[str] = set()
    all_kernel_pkg_closure: set[str] = set()
    package_kernel_audit: dict | None = None

    # Pass 0: if the backend supports an authoritative standalone package audit (e.g. AnTT, where
    # downstream exports prune unreached package declarations), run it once for unpruned package metrics.
    if verify_kernel:
        pkg_audit_fn = getattr(backend_impl, "audit_cohort_package", None)
        if callable(pkg_audit_fn):
            package_kernel_audit = pkg_audit_fn(
                loaded,
                lean=lean,
                compile_in_temp=compile_in_temp,
                antt_bin=antt_bin,
                antt_export_bin=antt_export_bin,
                step_limit=step_limit,
                timeout=timeout,
            )
            if isinstance(package_kernel_audit.get("kernel_build"), str) and package_kernel_audit["kernel_build"]:
                kernel_builds_observed.add(package_kernel_audit["kernel_build"])
            if (
                isinstance(package_kernel_audit.get("compute_measurement_basis"), str)
                and package_kernel_audit["compute_measurement_basis"]
            ):
                compute_bases_observed.add(package_kernel_audit["compute_measurement_basis"])
            compute_det_flags.append(bool(package_kernel_audit.get("compute_deterministic") is True))
            for mod, dag_n in (package_kernel_audit.get("module_alpha_dag_nodes") or {}).items():
                if mod in pkg_blobs and type(dag_n) is int:
                    kernel_dag_by_label[_pack_label_pkg(mod)] = dag_n
            if package_kernel_audit.get("compute_deterministic") is True:
                for mod, ks in (package_kernel_audit.get("module_kernel_steps") or {}).items():
                    if mod in pkg_blobs and type(ks) is int:
                        kernel_steps_by_label[_pack_label_pkg(mod)] = ks
                for mod, es in (package_kernel_audit.get("module_elaboration_steps") or {}).items():
                    if mod in pkg_blobs and type(es) is int:
                        elab_steps_by_label[_pack_label_pkg(mod)] = es

    # Pass 1: run optional kernel audits first so module-level alpha-DAG, parsed token,
    # and deterministic compute-step tables are available for every structural ledger block below.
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

        if verify_kernel:
            ka = backend_impl.audit_cohort_paper(
                loaded,
                paper,
                lean=lean,
                compile_in_temp=compile_in_temp,
                antt_bin=antt_bin,
                antt_export_bin=antt_export_bin,
                step_limit=step_limit,
                timeout=timeout,
            )
            kernel_audits[pid] = ka
            if isinstance(ka.get("kernel_build"), str) and ka["kernel_build"]:
                kernel_builds_observed.add(ka["kernel_build"])
            if isinstance(ka.get("compute_measurement_basis"), str) and ka["compute_measurement_basis"]:
                compute_bases_observed.add(ka["compute_measurement_basis"])
            compute_det_flags.append(bool(ka.get("compute_deterministic") is True))
            all_kernel_pkg_closure.update(
                m for m in ka.get("transitive_package_modules", []) if m in pkg_blobs
            )
            mod_dag = ka.get("module_alpha_dag_nodes") or {}
            for mod, dag_n in mod_dag.items():
                if mod in pkg_blobs:
                    kernel_dag_by_label[_pack_label_pkg(mod)] = int(dag_n)
                if mod in paper_blobs[pid]:
                    kernel_dag_by_label[_pack_label_paper(pid, mod)] = int(dag_n)
            for src_row in ka.get("sources") or []:
                mod = src_row.get("module")
                tok = src_row.get("module_code_tokens")
                if isinstance(mod, str) and isinstance(tok, int):
                    if mod in pkg_blobs:
                        kernel_tokens_by_label[_pack_label_pkg(mod)] = tok
                    if mod in paper_blobs[pid]:
                        kernel_tokens_by_label[_pack_label_paper(pid, mod)] = tok
            if ka.get("compute_deterministic") is True:
                for mod, ks in (ka.get("module_kernel_steps") or {}).items():
                    if type(ks) is int:
                        if mod in pkg_blobs:
                            kernel_steps_by_label[_pack_label_pkg(mod)] = ks
                        if mod in paper_blobs[pid]:
                            kernel_steps_by_label[_pack_label_paper(pid, mod)] = ks
                for mod, es in (ka.get("module_elaboration_steps") or {}).items():
                    if type(es) is int:
                        if mod in pkg_blobs:
                            elab_steps_by_label[_pack_label_pkg(mod)] = es
                        if mod in paper_blobs[pid]:
                            elab_steps_by_label[_pack_label_paper(pid, mod)] = es

    dag_map = kernel_dag_by_label if verify_kernel else None
    ktok_map = kernel_tokens_by_label if verify_kernel else None
    all_compute_det = bool(
        verify_kernel
        and compute_det_flags
        and all(compute_det_flags)
        and len(compute_bases_observed) == 1
        and kernel_steps_by_label
    )
    compute_basis = next(iter(compute_bases_observed)) if all_compute_det else None
    ksteps_map = kernel_steps_by_label if all_compute_det else None
    esteps_map = elab_steps_by_label if all_compute_det and elab_steps_by_label else None
    uniform_kernel_build = next(iter(kernel_builds_observed)) if len(kernel_builds_observed) == 1 else None

    standalone_tokens_sum = 0
    standalone_utf8_sum = 0
    standalone_dag_sum: int | None = 0 if verify_kernel else None
    standalone_kernel_steps_sum: int | None = 0 if all_compute_det else None
    standalone_zlib_sum = 0
    standalone_bzip2_sum = 0
    closure_tokens_sum_across_papers = 0

    papers_only_sources: dict[str, bytes] = {}
    prefix_curve = []
    cumulative_paper_sources: dict[str, bytes] = {}
    cumulative_pkg_closure: set[str] = set()
    cumulative_standalone_tokens = 0
    cumulative_standalone_zlib = 0
    cumulative_standalone_bzip2 = 0

    # Precompute single-module token counts for fast package-closure coverage accounting.
    pkg_measure_single = {
        m: measure_structural_sources({_pack_label_pkg(m): pkg_blobs[m]}, backend=backend_id)["module_syntax_tokens"]
        for m in pkg_blobs
    }

    def _measure_block(sources: dict[str, bytes]) -> dict:
        return measure_structural_sources(
            sources,
            backend=backend_id,
            include_legacy_bytes=include_legacy_bytes,
            kernel_dag_by_module=dag_map,
            kernel_tokens_by_module=ktok_map,
            kernel_steps_by_module=ksteps_map,
            elaboration_steps_by_module=esteps_map,
            compute_measurement_basis=compute_basis,
            compute_deterministic=all_compute_det,
            kernel_build=uniform_kernel_build,
        )

    for paper in manifest["papers"]:
        pid = paper["paper_id"]
        direct_pkg = sorted(m for m in paper.get("direct_package_imports", []) if m in pkg_blobs)
        import_closure = package_transitive_closure(
            direct_pkg, {m: {"imports": pkg_mod_map[m]["imports"]} for m in pkg_mod_map}
        )
        closure_tokens_sum_across_papers += sum(pkg_measure_single[m] for m in import_closure)

        own_sources = {_pack_label_paper(pid, mod): blob for mod, blob in paper_blobs[pid].items()}
        papers_only_sources.update(own_sources)
        standalone_sources = {
            **{_pack_label_pkg(mod): pkg_blobs[mod] for mod in import_closure},
            **own_sources,
        }
        own_measure = _measure_block(own_sources)
        standalone_measure = _measure_block(standalone_sources)

        standalone_tokens_sum += standalone_measure["module_syntax_tokens"]
        standalone_utf8_sum += standalone_measure["source_utf8_bytes"]
        if standalone_dag_sum is not None:
            if "alpha_kernel_dag_nodes" in standalone_measure:
                standalone_dag_sum += standalone_measure["alpha_kernel_dag_nodes"]
            else:
                standalone_dag_sum = None
        if standalone_kernel_steps_sum is not None:
            if type(standalone_measure.get("kernel_steps")) is int:
                standalone_kernel_steps_sum += standalone_measure["kernel_steps"]
            else:
                standalone_kernel_steps_sum = None
        if include_legacy_bytes:
            leg = standalone_measure["legacy_byte_metrics"]
            standalone_zlib_sum += leg["zlib_9_bytes"]
            standalone_bzip2_sum += leg["bzip2_9_bytes"]
            cumulative_standalone_zlib += leg["zlib_9_bytes"]
            cumulative_standalone_bzip2 += leg["bzip2_9_bytes"]

        cumulative_paper_sources.update(own_sources)
        cumulative_pkg_closure.update(import_closure)
        cumulative_standalone_tokens += standalone_measure["module_syntax_tokens"]

        cum_shared = _measure_block({
            **{_pack_label_pkg(mod): pkg_blobs[mod] for mod in sorted(cumulative_pkg_closure)},
            **cumulative_paper_sources,
        })
        cum_whole = _measure_block({
            **{_pack_label_pkg(mod): pkg_blobs[mod] for mod in declared_pkg_names},
            **cumulative_paper_sources,
        })
        k = len(prefix_curve) + 1
        cum_pkg_tokens = sum(pkg_measure_single[m] for m in cumulative_pkg_closure)
        cum_pkg_utf8 = sum(len(pkg_blobs[m]) for m in cumulative_pkg_closure)
        curve_row: dict = {
            "papers_count": k,
            "added_paper_id": pid,
            "cumulative_used_package_modules": len(cumulative_pkg_closure),
            "amortized_package_syntax_tokens_per_paper": cum_pkg_tokens / k,
            "amortized_package_utf8_bytes_per_paper": cum_pkg_utf8 / k,
            "joint_shared_once_syntax_tokens": cum_shared["module_syntax_tokens"],
            "joint_whole_package_once_syntax_tokens": cum_whole["module_syntax_tokens"],
            "sum_standalone_syntax_tokens": cumulative_standalone_tokens,
            "shared_distribution_deduplication_tokens": (
                cumulative_standalone_tokens - cum_shared["module_syntax_tokens"]
            ),
        }
        if type(cum_shared.get("kernel_steps")) is int:
            curve_row["joint_shared_once_kernel_steps"] = cum_shared["kernel_steps"]
        if include_legacy_bytes:
            csl = cum_shared["legacy_byte_metrics"]
            cwl = cum_whole["legacy_byte_metrics"]
            curve_row["legacy_byte_metrics"] = {
                "joint_shared_once_zlib_bytes": csl["zlib_9_bytes"],
                "joint_shared_once_bzip2_bytes": csl["bzip2_9_bytes"],
                "joint_whole_package_once_zlib_bytes": cwl["zlib_9_bytes"],
                "joint_whole_package_once_bzip2_bytes": cwl["bzip2_9_bytes"],
                "sum_standalone_zlib_bytes": cumulative_standalone_zlib,
                "sum_standalone_bzip2_bytes": cumulative_standalone_bzip2,
                "shared_distribution_zlib_saving": cumulative_standalone_zlib - csl["zlib_9_bytes"],
                "shared_distribution_bzip2_saving": cumulative_standalone_bzip2 - csl["bzip2_9_bytes"],
            }
        prefix_curve.append(curve_row)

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
            "static_axioms": backend_impl.static_axiom_summary(paper, pkg_mod_map),
            "kernel_audit": kernel_audits.get(pid),
        })

    declared_pkg_sources = {_pack_label_pkg(m): pkg_blobs[m] for m in declared_pkg_names}
    used_pkg_names = sorted(all_used_pkg_closure)
    used_pkg_sources = {_pack_label_pkg(m): pkg_blobs[m] for m in used_pkg_names}

    whole_declared_pkg_cost = _measure_block(declared_pkg_sources)
    used_pkg_closure_cost = _measure_block(used_pkg_sources) if used_pkg_sources else None
    joint_papers_only_cost = _measure_block(papers_only_sources)
    joint_shared_once_cost = _measure_block({**used_pkg_sources, **papers_only_sources})
    joint_whole_package_once_cost = _measure_block({**declared_pkg_sources, **papers_only_sources})

    kernel_closure_cost = None
    if verify_kernel and all_kernel_pkg_closure:
        kernel_pkg_sources = {_pack_label_pkg(m): pkg_blobs[m] for m in sorted(all_kernel_pkg_closure)}
        kernel_closure_cost = {
            "modules": sorted(all_kernel_pkg_closure),
            "package_only": _measure_block(kernel_pkg_sources),
            "joint_with_papers": _measure_block({**kernel_pkg_sources, **papers_only_sources}),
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
            backend=backend_id,
            include_legacy_bytes=include_legacy_bytes,
            kernel_dag_by_label=dag_map,
            kernel_tokens_by_label=ktok_map,
        )
        if baseline_blobs
        else None
    )

    axiom_ledger = backend_impl.aggregate_axiom_ledger(
        verify_kernel=verify_kernel,
        kernel_audits=kernel_audits,
        per_paper_reports=per_paper_reports,
        package_kernel_audit=package_kernel_audit,
    )

    fanout_rows = [
        {
            "module": mod,
            "in_declared_package": mod in declared_pkg_names,
            "module_syntax_tokens": pkg_measure_single[mod],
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

    pkg_util_ratio = len(set(used_pkg_names) & set(declared_pkg_names)) / len(declared_pkg_names)
    whole_pkg_tokens = whole_declared_pkg_cost["module_syntax_tokens"]
    obs_coverage_multiplier = (
        closure_tokens_sum_across_papers / whole_pkg_tokens if whole_pkg_tokens > 0 else 0.0
    )
    shared_dedup_tokens = standalone_tokens_sum - joint_shared_once_cost["module_syntax_tokens"]

    shared_savings_block: dict = {
        "module_syntax_tokens": shared_dedup_tokens,
        "measurement_basis": backend_impl.syntax_measurement_basis,
        "interpretation": (
            "Deduplication difference between packaging P once across all papers vs. bundling "
            "P's closure independently inside each paper; not a causal no-package baseline comparison."
        ),
    }
    if standalone_dag_sum is not None and "alpha_kernel_dag_nodes" in joint_shared_once_cost:
        shared_savings_block["dag_measurement_basis"] = backend_impl.dag_measurement_basis
        shared_savings_block["alpha_kernel_dag_nodes"] = (
            standalone_dag_sum - joint_shared_once_cost["alpha_kernel_dag_nodes"]
        )
    if standalone_kernel_steps_sum is not None and type(joint_shared_once_cost.get("kernel_steps")) is int:
        shared_savings_block["compute_measurement_basis"] = compute_basis
        shared_savings_block["kernel_steps"] = (
            standalone_kernel_steps_sum - joint_shared_once_cost["kernel_steps"]
        )
    if include_legacy_bytes:
        jsl = joint_shared_once_cost["legacy_byte_metrics"]
        sz = standalone_zlib_sum - jsl["zlib_9_bytes"]
        sb = standalone_bzip2_sum - jsl["bzip2_9_bytes"]
        shared_savings_block["zlib_9_bytes"] = sz
        shared_savings_block["bzip2_9_bytes"] = sb
        shared_savings_block["compressor_sensitive"] = (sz > 0 and sb < 0) or (sz < 0 and sb > 0)

    sum_standalone_block: dict = {
        "paper_count": len(per_paper_reports),
        "module_syntax_tokens": standalone_tokens_sum,
        "measurement_basis": backend_impl.syntax_measurement_basis,
        "source_utf8_bytes": standalone_utf8_sum,
    }
    if standalone_dag_sum is not None:
        sum_standalone_block["dag_measurement_basis"] = backend_impl.dag_measurement_basis
        sum_standalone_block["alpha_kernel_dag_nodes"] = standalone_dag_sum
    if standalone_kernel_steps_sum is not None:
        sum_standalone_block["compute_measurement_basis"] = compute_basis
        sum_standalone_block["kernel_steps"] = standalone_kernel_steps_sum
    if include_legacy_bytes:
        sum_standalone_block["zlib_9_bytes"] = standalone_zlib_sum
        sum_standalone_block["bzip2_9_bytes"] = standalone_bzip2_sum

    compile_timing_summary = None
    if verify_kernel:
        per_paper_compile = {
            pid: ka.get("compile_timing")
            for pid, ka in sorted(kernel_audits.items())
            if isinstance(ka.get("compile_timing"), dict)
        }
        pkg_compile = (
            package_kernel_audit.get("compile_timing")
            if isinstance(package_kernel_audit, dict)
            and isinstance(package_kernel_audit.get("compile_timing"), dict)
            else None
        )
        all_timings = list(per_paper_compile.values()) + ([pkg_compile] if pkg_compile is not None else [])
        total_compile = sum(
            v["total_compile_seconds"]
            for v in all_timings
            if isinstance(v.get("total_compile_seconds"), (int, float))
        )
        total_audit = sum(
            v["kernel_audit_seconds"]
            for v in all_timings
            if isinstance(v.get("kernel_audit_seconds"), (int, float))
        )
        include_compile_total = compile_in_temp or backend_id != "lean4"
        compile_timing_summary = {
            "total_compile_seconds": round(total_compile, 6) if include_compile_total else None,
            "total_kernel_audit_seconds": round(total_audit, 6),
            "package": pkg_compile,
            "per_paper": per_paper_compile,
            "scope": "local_wall_clock_observation_not_fingerprinted",
        }

    observational_ledger = {
        "package_utilization_ratio": pkg_util_ratio,
        "sum_paper_package_closure_syntax_tokens": closure_tokens_sum_across_papers,
        "whole_declared_package_syntax_tokens": whole_pkg_tokens,
        "observational_shared_coverage_multiplier": obs_coverage_multiplier,
        "shared_distribution_deduplication_tokens": shared_dedup_tokens,
        "causal_effect_established": False,
        "note": (
            "Observational coverage and deduplication ledger only; does not establish net savings "
            "against an independent no-package baseline."
        ),
    }

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "cohort_manifest_schema_version": COHORT_SCHEMA_VERSION,
        "phase": COHORT_PHASE,
        "backend": backend_id,
        "measurement_basis": backend_impl.syntax_measurement_basis,
        "dag_measurement_basis": backend_impl.dag_measurement_basis if verify_kernel else None,
        "compute_measurement_basis": compute_basis,
        "compute_deterministic": all_compute_det,
        "kernel_builds": {
            "observed": sorted(kernel_builds_observed),
            "uniform_kernel_build": len(kernel_builds_observed) <= 1,
        },
        "status": "kernel_verified_cross_paper_reuse" if verify_kernel else "static_measured_cross_paper_reuse",
        "study_id": manifest["study_id"],
        "comparison_kind": "controlled_baseline_vs_shared_package" if controlled_comparison else "observational_reuse_ledger",
        "legacy_byte_metrics_included": bool(include_legacy_bytes),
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
            "package_utilization_ratio": pkg_util_ratio,
            "shared_by_multiple_papers_modules": [
                r["module"] for r in fanout_rows if r["transitive_paper_count"] >= 2
            ],
            "module_fanout": fanout_rows,
        },
        "compression": {
            "primary_metric": f"module_syntax_tokens ({backend_impl.syntax_measurement_basis})",
            "secondary_structural_metric": (
                f"alpha_kernel_dag_nodes ({backend_impl.dag_measurement_basis})"
                if verify_kernel
                else None
            ),
            "legacy_byte_metrics_included": bool(include_legacy_bytes),
            "whole_declared_package": whole_declared_pkg_cost,
            "used_package_closure": used_pkg_closure_cost,
            "joint_papers_only": joint_papers_only_cost,
            "joint_shared_once": joint_shared_once_cost,
            "joint_whole_package_once": joint_whole_package_once_cost,
            "sum_standalone_papers": sum_standalone_block,
            "shared_distribution_savings": shared_savings_block,
            "observational_reuse_ledger": observational_ledger,
            "kernel_used_package_closure": kernel_closure_cost,
            "cumulative_prefix_curve": prefix_curve,
            "controlled_comparison": controlled_comparison,
        },
        "compile_timing": compile_timing_summary,
        "package_kernel_audit": package_kernel_audit,
        "axiom_ledger": axiom_ledger,
        "papers": per_paper_reports,
        "scope": {
            "mathlib_only": False,
            "kernel_verified": verify_kernel,
            "baseline_without_package_available": controlled_comparison is not None,
            "causal_effect_established": False,
            "informal_statement_faithfulness_verified": False,
            "global_minimum_established": False,
            "training_eligible": False,
            "notes": [
                f"Primary accounting uses module-level syntax tokens ({backend_impl.syntax_measurement_basis}) and (when --verify-kernel is enabled) strict alpha-normalized kernel DAG nodes ({backend_impl.dag_measurement_basis}), eliminating variable-name length and text-compressor window artifacts.",
                "External background libraries are tracked by package manifest/imports and excluded from local package source tokens.",
                "Declared assumption axioms are accounted separately from backend foundation axioms and incomplete/untracked placeholders.",
                "Kernel checks certify derivation from stated definitions/axioms only, not faithfulness to an original informal paper.",
            ],
        },
    }


def _sum_structural_payloads(payloads: list[dict], *, context: str) -> dict:
    """Strictly sum compatible structural+compute measurement payloads."""
    if not payloads:
        raise CorpusError(f"{context}: at least one measurement payload is required")
    ref = payloads[0]
    for item in payloads[1:]:
        assert_compatible_measurements(ref, item, context=context)

    out: dict = {
        "backend": ref.get("backend"),
        "measurement_basis": ref.get("measurement_basis"),
    }
    if all(type(p.get("module_syntax_tokens")) is int and p["module_syntax_tokens"] >= 0 for p in payloads):
        out["module_syntax_tokens"] = sum(p["module_syntax_tokens"] for p in payloads)
    if ref.get("kernel_build") is not None:
        out["kernel_build"] = ref["kernel_build"]
    if ref.get("native_extensions") is not None:
        out["native_extensions"] = list(ref["native_extensions"])
    if all(type(p.get("alpha_kernel_dag_nodes")) is int and p["alpha_kernel_dag_nodes"] >= 0 for p in payloads):
        out["dag_measurement_basis"] = ref.get("dag_measurement_basis")
        out["alpha_kernel_dag_nodes"] = sum(p["alpha_kernel_dag_nodes"] for p in payloads)
    all_det = all(
        p.get("compute_deterministic") is True
        and type(p.get("kernel_steps")) is int
        and p["kernel_steps"] >= 0
        for p in payloads
    )
    if all_det:
        out["compute_measurement_basis"] = ref.get("compute_measurement_basis")
        out["compute_deterministic"] = True
        out["kernel_steps"] = sum(p["kernel_steps"] for p in payloads)
    else:
        out["compute_deterministic"] = False
    if all(type(p.get("elaboration_steps")) is int and p["elaboration_steps"] >= 0 for p in payloads):
        out["elaboration_steps"] = sum(p["elaboration_steps"] for p in payloads)
    return out


def evaluate_algorithm_amortization(
    *,
    algorithm_id: str,
    package_cost: dict,
    instances: list[dict],
    primary_static_key: str = "module_syntax_tokens",
) -> dict:
    """Evaluate a reusable algorithm / decision procedure across development and held-out instances.

    Charges the algorithm package ONCE as a whole (`package_cost`), sums marginal per-instance
    invocation costs (`candidate`), compares against ad-hoc per-instance proofs (`baseline`) under
    deterministic `(L, T_kernel)` Pareto dominance (`pareto_compare_static_kernel`), and audits
    `development` vs `held_out` marginal performance separately to detect lookup-table overfitting.
    """
    if not isinstance(algorithm_id, str) or not algorithm_id.strip():
        raise CorpusError("algorithm_id must be a non-empty string")
    if not instances:
        raise CorpusError("algorithm amortization requires at least one problem instance")

    seen_ids: set[str] = set()
    valid_splits = {"development", "held_out"}
    for idx, inst in enumerate(instances):
        iid = inst.get("instance_id")
        split = inst.get("split")
        if not isinstance(iid, str) or not iid.strip():
            raise CorpusError(f"instance[{idx}] requires non-empty instance_id")
        if iid in seen_ids:
            raise CorpusError(f"duplicate instance_id: {iid}")
        seen_ids.add(iid)
        if split not in valid_splits:
            raise CorpusError(f"instance {iid!r} split must be 'development' or 'held_out'")
        base = inst.get("baseline")
        cand = inst.get("candidate")
        if not isinstance(base, dict) or not isinstance(cand, dict):
            raise CorpusError(f"instance {iid!r} requires baseline and candidate measurement dicts")
        assert_compatible_measurements(package_cost, base, context=f"algorithm:{algorithm_id}:{iid}:baseline")
        assert_compatible_measurements(package_cost, cand, context=f"algorithm:{algorithm_id}:{iid}:candidate")

    all_base = _sum_structural_payloads(
        [i["baseline"] for i in instances], context=f"algorithm:{algorithm_id}:baseline"
    )
    all_treat = _sum_structural_payloads(
        [package_cost, *(i["candidate"] for i in instances)],
        context=f"algorithm:{algorithm_id}:treatment",
    )
    overall_pareto = pareto_compare_static_kernel(
        all_base,
        all_treat,
        primary_static_key=primary_static_key,
        context=f"algorithm:{algorithm_id}:overall",
    )

    # Cumulative break-even amortization curve (1..N) charging `package_cost` once.
    curve: list[dict] = []
    break_even_static: int | None = None
    break_even_kernel: int | None = None
    for k in range(1, len(instances) + 1):
        prefix = instances[:k]
        pb = _sum_structural_payloads(
            [i["baseline"] for i in prefix], context=f"algorithm:{algorithm_id}:prefix:{k}:base"
        )
        pt = _sum_structural_payloads(
            [package_cost, *(i["candidate"] for i in prefix)],
            context=f"algorithm:{algorithm_id}:prefix:{k}:treat",
        )
        comp = pareto_compare_static_kernel(
            pb,
            pt,
            primary_static_key=primary_static_key,
            context=f"algorithm:{algorithm_id}:prefix:{k}",
        )
        static_saved = comp["static_delta"]["saved"]
        if break_even_static is None and static_saved > 0:
            break_even_static = k
        k_delta = comp["kernel_steps_delta"]
        kernel_saved = k_delta["saved"] if k_delta is not None else None
        if break_even_kernel is None and kernel_saved is not None and kernel_saved > 0:
            break_even_kernel = k
        curve.append({
            "instances_count": k,
            "added_instance_id": prefix[-1]["instance_id"],
            "added_split": prefix[-1]["split"],
            "pareto_status": comp["pareto_status"],
            "tradeoff_direction": comp["tradeoff_direction"],
            "net_static_saved": static_saved,
            "net_kernel_steps_saved": kernel_saved,
        })

    # Split-level marginal evaluation (excluding one-time package cost) to expose dev-vs-held-out memorization.
    split_summaries: dict[str, dict | None] = {}
    for split_name in ("development", "held_out"):
        subset = [i for i in instances if i["split"] == split_name]
        if not subset:
            split_summaries[split_name] = None
            continue
        sb = _sum_structural_payloads(
            [i["baseline"] for i in subset], context=f"algorithm:{algorithm_id}:{split_name}:base"
        )
        sc = _sum_structural_payloads(
            [i["candidate"] for i in subset], context=f"algorithm:{algorithm_id}:{split_name}:cand"
        )
        sp = pareto_compare_static_kernel(
            sb,
            sc,
            primary_static_key=primary_static_key,
            context=f"algorithm:{algorithm_id}:{split_name}:marginal",
        )
        n = len(subset)
        split_summaries[split_name] = {
            "instance_count": n,
            "marginal_pareto": sp,
            "mean_static_saved_per_instance": round(sp["static_delta"]["saved"] / n, 4),
            "mean_kernel_steps_saved_per_instance": (
                round(sp["kernel_steps_delta"]["saved"] / n, 4)
                if sp["kernel_steps_delta"] is not None
                else None
            ),
        }

    held_out_summary = split_summaries["held_out"]
    dev_summary = split_summaries["development"]
    generalization_warning = False
    if dev_summary is not None and held_out_summary is not None:
        if (
            dev_summary["mean_static_saved_per_instance"] > 0
            and held_out_summary["mean_static_saved_per_instance"] <= 0
        ):
            generalization_warning = True

    return {
        "schema_version": 1,
        "status": "evaluated_algorithm_amortization",
        "algorithm_id": algorithm_id,
        "primary_static_key": primary_static_key,
        "instance_count": len(instances),
        "package_cost": package_cost,
        "overall_whole_package_pareto": overall_pareto,
        "break_even_instance_static": break_even_static,
        "break_even_instance_kernel_steps": break_even_kernel,
        "split_marginal_summaries": split_summaries,
        "generalization_warning_dev_only_gain": generalization_warning,
        "cumulative_amortization_curve": curve,
    }
