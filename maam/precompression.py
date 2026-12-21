"""Measure frozen complete source portfolios before and after a theory package.

v3 switches primary accounting to language-neutral module-level syntax tokens
(`module_syntax_tokens`) and optional strict alpha-equivalent kernel DAG nodes
(`alpha_kernel_dag_nodes`), tagged with `backend` and `measurement_basis`. Legacy
byte metrics remain available on opt-in (`include_legacy_bytes=True` /
`--legacy-byte-metrics`) for comparing against historical v1 archives.

Each route supplies every target. Selection is exact over those finite routes only.
Formal correctness and the search information boundary are external.
"""
from __future__ import annotations

from pathlib import Path

from . import __version__
from .attribution import portfolio_attribution
from .backend import assert_compatible_measurements, pareto_compare_static_kernel
from .backends.registry import get_backend
from .common import digest, inside, names, nonempty_string, read_object
from .compression import measure_sources_flat as measure_sources
from .corpus import CorpusError
from .structural_cost import measure_structural_sources

PRIMARY_METRICS = ("module_syntax_tokens",)
LEGACY_METRICS = ("source_utf8_bytes", "zlib_9_bytes", "bzip2_9_bytes")
METRICS = PRIMARY_METRICS
STAGES = ("historical", "prepared", "control", "treatment")


def load_study(path: str | Path) -> dict:
    path = Path(path).resolve()
    data = read_object(path)
    if type(data.get("schema_version")) is not int or data["schema_version"] not in {1, 2}:
        raise CorpusError("expected precompression schema_version 1 or 2")
    if data.get("phase") != "precompression_source_portfolios":
        raise CorpusError("expected precompression_source_portfolios phase")
    nonempty_string(data.get("study_id"), "study_id")
    targets = names(data.get("targets"), "targets")
    background = names(data.get("background_modules"), "background_modules")
    candidate = data.get("candidate")
    if not isinstance(candidate, dict) or set(candidate) != {"id", "modules"}:
        raise CorpusError("candidate requires id and modules")
    nonempty_string(candidate["id"], "candidate id")
    package = names(candidate["modules"], "candidate modules")
    if set(background) & set(package):
        raise CorpusError("new candidate modules cannot be free background")
    descriptors = data.get("sources")
    if not isinstance(descriptors, dict) or not descriptors:
        raise CorpusError("sources must map module names to frozen files")
    names(list(descriptors), "source modules")
    blobs, hashes = {}, {}
    for module, descriptor in descriptors.items():
        if not isinstance(descriptor, dict) or set(descriptor) != {"path", "sha256"}:
            raise CorpusError("source requires relative path and sha256")
        try:
            source = inside(path.parent, descriptor["path"], module).read_bytes()
        except OSError as exc:
            raise CorpusError(f"cannot read source {module}: {exc}") from exc
        if descriptor["sha256"] != digest(source):
            raise CorpusError(f"source fingerprint mismatch: {module}")
        try:
            source.decode("utf-8")
        except UnicodeError as exc:
            raise CorpusError(f"source must be UTF-8: {module}") from exc
        blobs[module], hashes[module] = source, digest(source)
    if not set(background + package) <= set(blobs):
        raise CorpusError("background or package source is missing")
    routes = data.get("routes")
    if not isinstance(routes, list) or not routes:
        raise CorpusError("routes must be nonempty")
    ids, used = set(), set(background + package)
    for route in routes:
        if not isinstance(route, dict) or set(route) != {"id", "stage", "modules", "targets"}:
            raise CorpusError("route requires id, stage, modules and targets")
        route_id = nonempty_string(route["id"], "route id")
        if route_id in ids:
            raise CorpusError("duplicate route id")
        ids.add(route_id)
        if not isinstance(route["stage"], str) or route["stage"] not in STAGES:
            raise CorpusError("invalid route stage")
        modules = names(route["modules"], "route modules")
        if not set(modules) <= set(blobs):
            raise CorpusError(f"unknown route source: {route_id}")
        if set(modules) & set(background):
            raise CorpusError("route modules must exclude the shared background")
        if set(names(route["targets"], "route targets")) != set(targets):
            raise CorpusError("every route must declare coverage of all fixed targets")
        used.update(modules)
    if used != set(blobs):
        raise CorpusError("source table contains unused modules")
    if not any(r["stage"] == "historical" for r in routes):
        raise CorpusError("a historical incumbent is required")
    return {
        "manifest": data,
        "blobs": blobs,
        "fingerprints": {
            "study_sha256": digest(path.read_bytes()),
            "source_sha256": hashes,
            "tool_version": __version__,
        },
    }


def _resolve_study_backend(data: dict) -> str:
    explicit = data.get("backend")
    if explicit is not None:
        if not isinstance(explicit, str) or not explicit.strip():
            raise CorpusError("study backend must be a nonempty string")
        return get_backend(explicit).backend_id
    descriptors = data.get("sources") or {}
    suffixes = {Path(d["path"]).suffix for d in descriptors.values() if isinstance(d, dict) and isinstance(d.get("path"), str)}
    if suffixes == {".antt"}:
        return "antt"
    if ".antt" in suffixes and ".lean" in suffixes:
        raise CorpusError("mixed .lean and .antt sources in one precompression study are forbidden")
    return "lean4"


def _flat_route_measure(
    sources: dict[str, bytes],
    *,
    backend: str,
    include_legacy_bytes: bool,
    kernel_dag_by_module: dict[str, int] | None,
    kernel_steps_by_module: dict[str, int] | None = None,
    elaboration_steps_by_module: dict[str, int] | None = None,
    compute_measurement_basis: str | None = None,
    compute_deterministic: bool = False,
    native_extensions: list[str] | tuple[str, ...] | None = None,
    kernel_build: str | None = None,
) -> dict:
    measured = measure_structural_sources(
        sources,
        backend=backend,
        include_legacy_bytes=include_legacy_bytes,
        kernel_dag_by_module=kernel_dag_by_module,
        kernel_steps_by_module=kernel_steps_by_module,
        elaboration_steps_by_module=elaboration_steps_by_module,
        compute_measurement_basis=compute_measurement_basis,
        compute_deterministic=compute_deterministic,
        native_extensions=native_extensions,
        kernel_build=kernel_build,
    )
    row = {
        "backend": measured["backend"],
        "measurement_basis": measured["measurement_basis"],
        "charged_modules": measured["modules"],
        "module_syntax_tokens": measured["module_syntax_tokens"],
        "header_tokens": measured["header_tokens"],
        "total_source_tokens": measured["total_source_tokens"],
        "source_utf8_bytes": measured["source_utf8_bytes"],
        "payload_sha256": measured["payload_sha256"],
    }
    if "kernel_build" in measured:
        row["kernel_build"] = measured["kernel_build"]
    if "native_extensions" in measured:
        row["native_extensions"] = measured["native_extensions"]
    if "alpha_kernel_dag_nodes" in measured:
        row["dag_measurement_basis"] = measured["dag_measurement_basis"]
        row["alpha_kernel_dag_nodes"] = measured["alpha_kernel_dag_nodes"]
    if "kernel_steps" in measured:
        row["kernel_steps"] = measured["kernel_steps"]
        row["compute_deterministic"] = measured["compute_deterministic"]
        if "compute_measurement_basis" in measured:
            row["compute_measurement_basis"] = measured["compute_measurement_basis"]
    if "elaboration_steps" in measured:
        row["elaboration_steps"] = measured["elaboration_steps"]
    if include_legacy_bytes and "legacy_byte_metrics" in measured:
        leg = measured["legacy_byte_metrics"]
        row["serialized_utf8_bytes"] = leg["serialized_utf8_bytes"]
        row["zlib_9_bytes"] = leg["zlib_9_bytes"]
        row["bzip2_9_bytes"] = leg["bzip2_9_bytes"]
        row["roundtrip_verified"] = leg["roundtrip_verified"]
    return row


def compare_study(
    path: str | Path,
    *,
    backend: str | None = None,
    include_legacy_bytes: bool = False,
    kernel_dag_by_module: dict[str, int] | None = None,
    kernel_steps_by_module: dict[str, int] | None = None,
    elaboration_steps_by_module: dict[str, int] | None = None,
    compute_measurement_basis: str | None = None,
    compute_deterministic: bool = False,
    native_extensions: list[str] | tuple[str, ...] | None = None,
    route_native_extensions: dict[str, list[str] | tuple[str, ...]] | None = None,
    kernel_build: str | None = None,
) -> dict:
    frozen = load_study(path)
    data, blobs = frozen["manifest"], frozen["blobs"]
    resolved_backend = get_backend(backend).backend_id if backend is not None else _resolve_study_backend(data)
    impl = get_backend(resolved_backend)
    package = set(data["candidate"]["modules"])
    measured = []
    for route in data["routes"]:
        modules = set(route["modules"])
        # Using part of the named package pays the whole cost, including control
        # rediscovery. A trimmed independently constructed package has its own ID.
        if modules & package:
            modules |= package
        r_natives = (
            route_native_extensions[route["id"]]
            if route_native_extensions and route["id"] in route_native_extensions
            else native_extensions
        )
        measures = {}
        for mode, charged in (
            ("complete", modules),
            ("mandatory", modules | package),
            ("installed", modules - package),
        ):
            measures[mode] = _flat_route_measure(
                {m: blobs[m] for m in charged},
                backend=resolved_backend,
                include_legacy_bytes=include_legacy_bytes,
                kernel_dag_by_module=kernel_dag_by_module,
                kernel_steps_by_module=kernel_steps_by_module,
                elaboration_steps_by_module=elaboration_steps_by_module,
                compute_measurement_basis=compute_measurement_basis,
                compute_deterministic=compute_deterministic,
                native_extensions=r_natives,
                kernel_build=kernel_build,
            )
        measured.append({"id": route["id"], "stage": route["stage"], "costs": measures})

    if len(measured) > 1:
        ref = measured[0]["costs"]["complete"]
        for item in measured[1:]:
            assert_compatible_measurements(ref, item["costs"]["complete"], context=f"precompression:{data['study_id']}")

    available = {
        "historical": {"historical"},
        "prepared": {"historical", "prepared"},
        "control": {"historical", "prepared", "control"},
        "treatment": {"historical", "prepared", "treatment"},
    }

    def select(stage, metric, mode="complete"):
        eligible = [r for r in measured if r["stage"] in available[stage]]
        best = min(eligible, key=lambda r: (r["costs"][mode][metric], r["id"]))
        return {
            "route_id": best["id"],
            "cost": best["costs"][mode][metric],
            "charged_modules": best["costs"][mode]["charged_modules"],
            "payload_sha256": best["costs"][mode]["payload_sha256"],
        }

    has_dag = all(
        "alpha_kernel_dag_nodes" in r["costs"][mode]
        for r in measured
        for mode in ("complete", "mandatory", "installed")
    )
    has_det_kernel_steps = all(
        r["costs"][mode].get("compute_deterministic") is True
        and type(r["costs"][mode].get("kernel_steps")) is int
        for r in measured
        for mode in ("complete", "mandatory", "installed")
    )
    active_metrics = list(PRIMARY_METRICS)
    if has_dag:
        active_metrics.append("alpha_kernel_dag_nodes")
    if has_det_kernel_steps:
        active_metrics.append("kernel_steps")
    if include_legacy_bytes:
        active_metrics.extend(LEGACY_METRICS)

    metrics = {}
    for metric in active_metrics:
        selected = {s: select(s, metric) for s in STAGES}
        costs = {s: r["cost"] for s, r in selected.items()}
        required = select("treatment", metric, "mandatory")
        installed = select("treatment", metric, "installed")
        metrics[metric] = {
            "optional_adoption": {
                "selected": selected,
                "attribution": portfolio_attribution(**costs, unit=metric),
            },
            "mandatory_adoption": {
                "selected": required,
                "attribution": portfolio_attribution(
                    **{**costs, "treatment": required["cost"]}, unit=metric, retain_prepared=False
                ),
            },
            "installed_reuse": {
                "selected": installed,
                "control_cost": costs["control"],
                "marginal_cost_difference": costs["control"] - installed["cost"],
                "background": "candidate already installed and paid for outside this decision",
            },
        }

    by_id = {r["id"]: r for r in measured}
    ctrl_opt_id = metrics["module_syntax_tokens"]["optional_adoption"]["selected"]["control"]["route_id"]
    treat_opt_id = metrics["module_syntax_tokens"]["optional_adoption"]["selected"]["treatment"]["route_id"]
    treat_mand_id = metrics["module_syntax_tokens"]["mandatory_adoption"]["selected"]["route_id"]
    pareto_vs_control = {
        "optional_adoption": pareto_compare_static_kernel(
            by_id[ctrl_opt_id]["costs"]["complete"],
            by_id[treat_opt_id]["costs"]["complete"],
            primary_static_key="module_syntax_tokens",
            context=f"precompression:{data['study_id']}:optional",
        ),
        "mandatory_adoption": pareto_compare_static_kernel(
            by_id[ctrl_opt_id]["costs"]["complete"],
            by_id[treat_mand_id]["costs"]["mandatory"],
            primary_static_key="module_syntax_tokens",
            context=f"precompression:{data['study_id']}:mandatory",
        ),
    }

    effective_natives = (
        measured[0]["costs"]["complete"].get("native_extensions", [])
        if measured
        else (sorted(set(native_extensions)) if native_extensions is not None else [])
    )
    return {
        "schema_version": 3,
        "status": "measured_source_portfolios",
        "backend": resolved_backend,
        "measurement_basis": impl.syntax_measurement_basis,
        "dag_measurement_basis": impl.dag_measurement_basis if has_dag else None,
        "compute_measurement_basis": compute_measurement_basis if has_det_kernel_steps else None,
        "compute_deterministic": has_det_kernel_steps,
        "native_extensions": effective_natives,
        "kernel_build": kernel_build,
        "primary_metric": "module_syntax_tokens",
        "secondary_structural_metrics": ["alpha_kernel_dag_nodes"] if has_dag else [],
        "secondary_compute_metrics": ["kernel_steps"] if has_det_kernel_steps else [],
        "pareto_vs_control": pareto_vs_control,
        "legacy_byte_metrics_included": bool(include_legacy_bytes),
        "study_id": data["study_id"],
        "candidate": data["candidate"],
        "targets": data["targets"],
        "background_modules": data["background_modules"],
        "fingerprints": frozen["fingerprints"],
        "routes": measured,
        "metrics": metrics,
        "evidence_scope": {
            "formal_verification": "not_run_by_source_measurer",
            "goal_coverage": "declared_by_manifest; requires independent formal verification",
            "search_executed": False,
            "causal_effect_established": False,
            "global_minimum_established": False,
            "selection_scope": "exact over supplied complete routes for each metric and mode",
            "accounting_scope": (
                f"module-level syntax tokens under {impl.syntax_measurement_basis} "
                "(comments, whitespace, and bare import headers stripped; module-level "
                "binders/notations/macros included); named candidate package charged once "
                "as a whole; common background modules excluded"
            ),
        },
    }


def read_precompression_report(path: str | Path) -> dict:
    """Read a v1, v2, or v3 precompression report with normalized scope metadata."""
    report = read_object(Path(path).resolve())
    version = report.get("schema_version")
    if version not in {1, 2, 3}:
        raise CorpusError(f"unsupported precompression report schema_version: {version!r}")
    if version == 1:
        report = dict(report)
        report.setdefault("primary_metric", "zlib_9_bytes")
        report.setdefault("legacy_byte_metrics_included", True)
        report.setdefault("evidence_scope", {
            "formal_verification": report.get("formal_verification", "not_run_by_source_measurer"),
            "goal_coverage": report.get("goal_coverage"),
            "search_executed": bool(report.get("search_executed", False)),
            "causal_effect_established": bool(report.get("causal_effect_established", False)),
            "global_minimum_established": bool(report.get("global_minimum_established", False)),
            "selection_scope": report.get("selection_scope"),
            "accounting_scope": report.get("accounting_scope"),
        })
    return report
