"""AnTT backend implementation conforming to SourceAnalysisBackend, KernelExportBackend, and CohortReuseBackend."""
from __future__ import annotations

from pathlib import Path

from ...backend import ModuleTokenCounts
from .audit import audit_project_antt
from .discovery import (
    aggregate_axiom_ledger_antt,
    audit_cohort_package_antt,
    audit_cohort_paper_antt,
    discover_antt_reuse_cohort,
    static_axiom_summary_antt,
)
from .exporter import export_antt_corpus
from .tokenizer import (
    COMPUTE_MEASUREMENT_BASIS,
    DAG_MEASUREMENT_BASIS,
    FOUNDATION_AXIOMS,
    STATEMENT_STOP_TOKENS,
    SYNTAX_MEASUREMENT_BASIS,
    detect_antt_implicit_macros,
    extract_antt_imports,
    tokenize_antt_module,
)


class AnTTBackend:
    """AnTT cubical dependent type theory backend."""

    backend_id: str = "antt"
    source_suffix: str = ".antt"
    syntax_measurement_basis: str = SYNTAX_MEASUREMENT_BASIS
    dag_measurement_basis: str = DAG_MEASUREMENT_BASIS
    compute_measurement_basis: str = COMPUTE_MEASUREMENT_BASIS
    foundation_axioms: tuple[str, ...] = FOUNDATION_AXIOMS
    statement_stop_tokens: frozenset[str] = STATEMENT_STOP_TOKENS

    def tokenize_module(self, text: str) -> ModuleTokenCounts:
        return tokenize_antt_module(text)

    def extract_imports(self, text: str) -> list[str]:
        return extract_antt_imports(text)

    def detect_implicit_automation_macros(
        self, source_texts: dict[str, str]
    ) -> dict[str, dict[str, list[str]]]:
        return detect_antt_implicit_macros(source_texts)

    def export_corpus(
        self,
        project: str | Path,
        output: str | Path,
        **kwargs,
    ) -> dict:
        return export_antt_corpus(
            project,
            output,
            module=kwargs.pop("module", None),
            propositions=kwargs.pop("propositions", None),
            revision=kwargs.pop("revision", None),
            condense_cycles=bool(kwargs.pop("condense_cycles", False)),
            antt_bin=kwargs.pop("antt_bin", None),
            antt_export_bin=kwargs.pop("antt_export_bin", None),
            step_limit=kwargs.pop("step_limit", None),
            timeout=int(kwargs.pop("timeout", 600)),
        )

    def audit_project(
        self,
        project: str | Path,
        **kwargs,
    ) -> dict:
        return audit_project_antt(
            project,
            antt_bin=kwargs.pop("antt_bin", None),
            antt_export_bin=kwargs.pop("antt_export_bin", None),
            step_limit=kwargs.pop("step_limit", None),
            timeout=int(kwargs.pop("timeout", 300)),
        )

    def discover_reuse_cohort(
        self,
        package_root: str | Path,
        paper_roots: list[str | Path] | tuple[str | Path, ...],
        **kwargs,
    ) -> dict:
        return discover_antt_reuse_cohort(package_root, paper_roots, **kwargs)

    def audit_cohort_paper(
        self,
        loaded: dict,
        paper: dict,
        **kwargs,
    ) -> dict:
        return audit_cohort_paper_antt(loaded, paper, **kwargs)

    def audit_cohort_package(
        self,
        loaded: dict,
        **kwargs,
    ) -> dict:
        return audit_cohort_package_antt(loaded, **kwargs)

    def static_axiom_summary(
        self,
        paper: dict,
        pkg_mod_map: dict[str, dict],
    ) -> dict:
        return static_axiom_summary_antt(paper, pkg_mod_map)

    def aggregate_axiom_ledger(
        self,
        *,
        verify_kernel: bool,
        kernel_audits: dict[str, dict],
        per_paper_reports: list[dict],
        package_kernel_audit: dict | None = None,
    ) -> dict:
        return aggregate_axiom_ledger_antt(
            verify_kernel=verify_kernel,
            kernel_audits=kernel_audits,
            per_paper_reports=per_paper_reports,
            package_kernel_audit=package_kernel_audit,
        )
