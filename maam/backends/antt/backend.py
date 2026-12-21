"""AnTT backend implementation conforming to SourceAnalysisBackend and KernelExportBackend."""
from __future__ import annotations

from pathlib import Path

from ...backend import ModuleTokenCounts
from .audit import audit_project_antt
from .exporter import export_antt_corpus
from .tokenizer import (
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
