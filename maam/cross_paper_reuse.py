"""Public facade for cross-paper theory-package reuse and whole-package compression evaluation.

Delegates to three focused Layer 2 modules:
- `maam.external_discovery`: cohort discovery, dependency closure, verified blob loading
- `maam.external_audit`: Lean toolchain resolution, `KernelAudit.lean` execution, stratified axioms
- `maam.external_accounting`: module-level structural cost ledgers (`module_lean_syntax_tokens` + `alpha_kernel_dag_nodes`) & amortization curves
"""
from __future__ import annotations

from .external_accounting import evaluate_cohort
from .external_audit import EXTERNAL_AUDITOR, audit_paper_lean
from .external_discovery import (
    COHORT_PHASE,
    COHORT_SCHEMA_VERSION,
    discover_reuse_cohort,
    load_cohort,
)

__all__ = [
    "COHORT_PHASE",
    "COHORT_SCHEMA_VERSION",
    "EXTERNAL_AUDITOR",
    "audit_paper_lean",
    "discover_reuse_cohort",
    "evaluate_cohort",
    "load_cohort",
]
