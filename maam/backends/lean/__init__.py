"""Lean 4 proof-assistant backend for MAAM."""
from __future__ import annotations

from pathlib import Path

from .tokenizer import (
    DAG_MEASUREMENT_BASIS,
    FOUNDATION_AXIOMS,
    SYNTAX_MEASUREMENT_BASIS,
)

KERNEL_AUDITOR = Path(__file__).with_name("KernelAudit.lean")
EXPORT_SCRIPT = Path(__file__).with_name("Export.lean")
SYNTAX_SHARED = Path(__file__).with_name("MAAMSyntax.lean")

__all__ = [
    "DAG_MEASUREMENT_BASIS",
    "EXPORT_SCRIPT",
    "FOUNDATION_AXIOMS",
    "KERNEL_AUDITOR",
    "SYNTAX_MEASUREMENT_BASIS",
    "SYNTAX_SHARED",
]
