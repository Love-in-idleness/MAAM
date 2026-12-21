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


def assert_compatible_measurements(
    left: dict,
    right: dict,
    *,
    context: str = "structural comparison",
) -> None:
    """Verify two structural measurement payloads share compatible measurement bases and builds."""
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
    require_matching_kernel_build(
        left.get("kernel_build"),
        right.get("kernel_build"),
        context=context,
    )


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
    ) -> dict:
        ...
