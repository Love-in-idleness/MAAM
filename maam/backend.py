"""Language-neutral formal backend protocols, measurement bases, and canonical IR helpers.

Architecture principle:
MAAM's mathematical core (T0/I0/I1, PageRank, whole-package accounting, amortization,
and macro mining) depends strictly on three backend-produced artifacts:
1. A cost-annotated dependency graph (`CorpusIR`),
2. A structured kernel/static verification verdict (`AuditIR`), and
3. Explicit `measurement_basis` + `kernel_build` tags that forbid silent cross-backend
   or cross-build metric comparisons.

Backend capabilities are split into three small composable protocols so new proof
assistants (e.g. AnTT) only implement the capabilities that are meaningful for them,
without empty stub methods.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from .corpus import CorpusError


@dataclass(frozen=True)
class ModuleTokenCounts:
    """Language-neutral module-level syntax token counts."""

    backend: str
    measurement_basis: str
    module_syntax_tokens: int
    header_tokens: int
    total_source_tokens: int
    code_tokens: tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "backend": self.backend,
            "measurement_basis": self.measurement_basis,
            "module_syntax_tokens": self.module_syntax_tokens,
            "header_tokens": self.header_tokens,
            "total_source_tokens": self.total_source_tokens,
        }


def require_matching_basis(
    basis_a: str | None,
    basis_b: str | None,
    *,
    context: str,
) -> None:
    """Reject silent comparisons across incompatible measurement bases."""
    if basis_a is None or basis_b is None:
        return
    if basis_a != basis_b:
        raise CorpusError(
            f"incompatible measurement_basis in {context}: {basis_a!r} vs {basis_b!r}; "
            "metrics from different proof-assistant encodings or tokenizers cannot be compared directly"
        )


def require_matching_kernel_build(
    build_a: str | None,
    build_b: str | None,
    *,
    context: str,
) -> None:
    """Reject silent comparisons across mismatched elaborator/kernel builds."""
    if build_a is None or build_b is None:
        return
    if build_a != build_b:
        raise CorpusError(
            f"incompatible kernel_build in {context}: {build_a!r} vs {build_b!r}; "
            "baseline and treatment must be elaborated under the same kernel build"
        )


def _normalize_native_extensions(exts: list[str] | tuple[str, ...] | None) -> tuple[str, ...] | None:
    if exts is None:
        return None
    if not isinstance(exts, (list, tuple)) or any(not isinstance(x, str) or not x.strip() for x in exts):
        raise CorpusError("native_extensions must be a list of non-empty strings when provided")
    return tuple(sorted(set(exts)))


def require_matching_native_extensions(
    ext_a: list[str] | tuple[str, ...] | None,
    ext_b: list[str] | tuple[str, ...] | None,
    *,
    context: str,
) -> None:
    """Reject silent comparisons across mismatched native kernel extensions (TCB boundary)."""
    norm_a = _normalize_native_extensions(ext_a)
    norm_b = _normalize_native_extensions(ext_b)
    if norm_a is None and norm_b is None:
        return
    if norm_a is None:
        if norm_b:
            raise CorpusError(
                f"incompatible native_extensions in {context}: untagged vs {list(norm_b)!r}; "
                "native-accelerated runs cannot be compared silently with untagged or pure-kernel runs"
            )
        return
    if norm_b is None:
        if norm_a:
            raise CorpusError(
                f"incompatible native_extensions in {context}: {list(norm_a)!r} vs untagged; "
                "native-accelerated runs cannot be compared silently with untagged or pure-kernel runs"
            )
        return
    if norm_a != norm_b:
        raise CorpusError(
            f"incompatible native_extensions in {context}: {list(norm_a)!r} vs {list(norm_b)!r}; "
            "baseline and candidate must share the exact same native kernel TCB extensions"
        )


def assert_compatible_measurements(
    left: dict,
    right: dict,
    *,
    context: str = "structural comparison",
) -> None:
    """Verify two structural measurement payloads share compatible bases, builds, and native TCB."""
    require_matching_basis(
        left.get("measurement_basis"),
        right.get("measurement_basis"),
        context=f"{context} (syntax)",
    )
    require_matching_basis(
        left.get("dag_measurement_basis"),
        right.get("dag_measurement_basis"),
        context=f"{context} (kernel DAG)",
    )
    require_matching_basis(
        left.get("compute_measurement_basis"),
        right.get("compute_measurement_basis"),
        context=f"{context} (compute steps)",
    )
    require_matching_kernel_build(
        left.get("kernel_build"),
        right.get("kernel_build"),
        context=context,
    )
    require_matching_native_extensions(
        left.get("native_extensions"),
        right.get("native_extensions"),
        context=context,
    )


def _pct_delta(baseline_val: int, candidate_val: int) -> float | None:
    if baseline_val == 0:
        return 0.0 if candidate_val == 0 else None
    return round((candidate_val - baseline_val) / baseline_val * 100.0, 4)


def pareto_compare_static_kernel(
    baseline: dict,
    candidate: dict,
    *,
    primary_static_key: str = "module_syntax_tokens",
    context: str = "pareto comparison",
) -> dict:
    """Evaluate two-tier Pareto dominance over `(L_static, T_kernel)` with separate `T_elab` diagnostics.

    Layer 1 (hard Pareto verdict):
    - Compares static structure `L` (`primary_static_key`, default `module_syntax_tokens`) against
      deterministic kernel checking cost `T_kernel` (`kernel_steps`) when both payloads carry
      `compute_deterministic == True` and integer `kernel_steps`.
    - Classifies into `strictly_improved`, `tied`, `space_time_tradeoff`, or `strictly_worse`,
      exposing `compressed_static_inflated_kernel` when shorter syntax/DAG secretly smuggles cost
      into kernel reduction steps.
    - When deterministic kernel steps are unavailable (e.g. Lean 4 wall-clock/heartbeat runs or
      incomplete/cached runs), degrades honestly to `mode = "static_only"` without fabricating steps.

    Layer 2 (diagnostic only):
    - Reports `elaboration_steps` delta separately (`gates_pareto_verdict = False`) so minor
      front-end tactic/elaborator differences never trigger false Pareto rejections.
    """
    assert_compatible_measurements(baseline, candidate, context=context)

    l_base = baseline.get(primary_static_key)
    l_cand = candidate.get(primary_static_key)
    if type(l_base) is not int or type(l_cand) is not int or l_base < 0 or l_cand < 0:
        raise CorpusError(
            f"{context}: both payloads must provide non-negative integer {primary_static_key!r} values"
        )

    static_delta = {
        "metric": primary_static_key,
        "measurement_basis": (
            baseline.get("dag_measurement_basis")
            if primary_static_key == "alpha_kernel_dag_nodes"
            else baseline.get("measurement_basis")
        ),
        "baseline": l_base,
        "candidate": l_cand,
        "saved": l_base - l_cand,
        "delta_pct": _pct_delta(l_base, l_cand),
    }

    dag_base = baseline.get("alpha_kernel_dag_nodes")
    dag_cand = candidate.get("alpha_kernel_dag_nodes")
    dag_delta = None
    if type(dag_base) is int and type(dag_cand) is int:
        dag_delta = {
            "measurement_basis": baseline.get("dag_measurement_basis"),
            "baseline": dag_base,
            "candidate": dag_cand,
            "saved": dag_base - dag_cand,
            "delta_pct": _pct_delta(dag_base, dag_cand),
        }

    det_both = (
        baseline.get("compute_deterministic") is True
        and candidate.get("compute_deterministic") is True
    )
    t_base = baseline.get("kernel_steps")
    t_cand = candidate.get("kernel_steps")
    if (type(t_base) is int and t_base < 0) or (type(t_cand) is int and t_cand < 0):
        raise CorpusError(f"{context}: kernel_steps must be non-negative")
    has_det_kernel = det_both and type(t_base) is int and type(t_cand) is int

    tradeoff_direction: str | None = None
    kernel_delta: dict | None = None
    if has_det_kernel:
        mode = "static_vs_kernel_steps"
        kernel_delta = {
            "compute_measurement_basis": baseline.get("compute_measurement_basis"),
            "baseline": t_base,
            "candidate": t_cand,
            "saved": t_base - t_cand,
            "delta_pct": _pct_delta(t_base, t_cand),
        }
        if l_cand == l_base and t_cand == t_base:
            verdict = "tied"
        elif l_cand <= l_base and t_cand <= t_base:
            verdict = "strictly_improved"
        elif l_cand >= l_base and t_cand >= t_base:
            verdict = "strictly_worse"
        else:
            verdict = "space_time_tradeoff"
            tradeoff_direction = (
                "compressed_static_inflated_kernel"
                if l_cand < l_base and t_cand > t_base
                else "expanded_static_reduced_kernel"
            )
    else:
        mode = "static_only"
        if l_cand < l_base:
            verdict = "static_only_improved"
        elif l_cand == l_base:
            verdict = "static_only_tied"
        else:
            verdict = "static_only_worse"

    e_base = baseline.get("elaboration_steps")
    e_cand = candidate.get("elaboration_steps")
    elab_diag = None
    if type(e_base) is int and type(e_cand) is int:
        elab_diag = {
            "baseline_elaboration_steps": e_base,
            "candidate_elaboration_steps": e_cand,
            "saved_elaboration_steps": e_base - e_cand,
            "delta_elaboration_pct": _pct_delta(e_base, e_cand),
            "compute_deterministic": det_both,
            "gates_pareto_verdict": False,
        }

    norm_ext = _normalize_native_extensions(
        baseline.get("native_extensions")
        if baseline.get("native_extensions") is not None
        else candidate.get("native_extensions")
    )
    return {
        "mode": mode,
        "pareto_status": verdict,
        "tradeoff_direction": tradeoff_direction,
        "compute_deterministic": has_det_kernel,
        "compute_measurement_basis": baseline.get("compute_measurement_basis") if has_det_kernel else None,
        "native_extensions": list(norm_ext) if norm_ext is not None else [],
        "static_delta": static_delta,
        "dag_delta": dag_delta,
        "kernel_steps_delta": kernel_delta,
        "elaboration_diagnostic": elab_diag,
    }


@runtime_checkable
class SourceAnalysisBackend(Protocol):
    """Static source tokenization, import extraction, and implicit-macro detection."""

    backend_id: str
    source_suffix: str
    syntax_measurement_basis: str
    dag_measurement_basis: str
    foundation_axioms: tuple[str, ...]
    statement_stop_tokens: frozenset[str]

    def tokenize_module(self, text: str) -> ModuleTokenCounts:
        ...

    def extract_imports(self, text: str) -> list[str]:
        ...

    def detect_implicit_automation_macros(
        self, source_texts: dict[str, str]
    ) -> dict[str, dict[str, list[str]]]:
        ...


@runtime_checkable
class KernelExportBackend(Protocol):
    """Corpus export and single-project kernel auditing."""

    backend_id: str

    def export_corpus(
        self,
        project: str | Path,
        output: str | Path,
        **kwargs,
    ) -> dict:
        ...

    def audit_project(
        self,
        project: str | Path,
        **kwargs,
    ) -> dict:
        ...


@runtime_checkable
class CohortReuseBackend(Protocol):
    """Optional cross-paper reuse discovery, static axiom summary, and cohort auditing."""

    backend_id: str

    def discover_reuse_cohort(
        self,
        package_root: str | Path,
        paper_roots: list[str | Path] | tuple[str | Path, ...],
        **kwargs,
    ) -> dict:
        ...

    def audit_cohort_paper(
        self,
        loaded: dict,
        paper: dict,
        **kwargs,
    ) -> dict:
        ...

    def static_axiom_summary(
        self,
        paper: dict,
        pkg_mod_map: dict[str, dict],
    ) -> dict:
        ...

    def aggregate_axiom_ledger(
        self,
        *,
        verify_kernel: bool,
        kernel_audits: dict[str, dict],
        per_paper_reports: list[dict],
        package_kernel_audit: dict | None = None,
    ) -> dict:
        ...
