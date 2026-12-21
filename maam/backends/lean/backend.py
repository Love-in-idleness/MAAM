"""Lean 4 backend implementation conforming to MAAM's split backend protocols."""
from __future__ import annotations

from pathlib import Path

from ...backend import ModuleTokenCounts
from ...corpus import CorpusError
from .audit import aggregate_axiom_ledger, audit_paper_lean, static_axiom_summary
from .discovery import discover_reuse_cohort
from .exporter import export as export_lean_corpus
from .project import extract_imports as extract_lean_imports, read_toolchain, scan_lean_modules
from .tokenizer import (
    DAG_MEASUREMENT_BASIS,
    FOUNDATION_AXIOMS,
    STATEMENT_STOP_TOKENS,
    SYNTAX_MEASUREMENT_BASIS,
    detect_lean_implicit_macros,
    tokenize_lean_module,
)


class Lean4Backend:
    """Lean 4 / Lake formal proof-assistant backend."""

    backend_id: str = "lean4"
    source_suffix: str = ".lean"
    syntax_measurement_basis: str = SYNTAX_MEASUREMENT_BASIS
    dag_measurement_basis: str = DAG_MEASUREMENT_BASIS
    foundation_axioms: tuple[str, ...] = FOUNDATION_AXIOMS
    statement_stop_tokens: frozenset[str] = STATEMENT_STOP_TOKENS

    def tokenize_module(self, text: str) -> ModuleTokenCounts:
        return tokenize_lean_module(text)

    def extract_imports(self, text: str) -> list[str]:
        return extract_lean_imports(text)

    def detect_implicit_automation_macros(
        self, source_texts: dict[str, str]
    ) -> dict[str, dict[str, list[str]]]:
        return detect_lean_implicit_macros(source_texts)

    def export_corpus(
        self,
        project: str | Path,
        output: str | Path,
        **kwargs,
    ) -> dict:
        module = kwargs.pop("module", None)
        if not module:
            raise CorpusError("Lean 4 export requires --module")
        return export_lean_corpus(
            str(project),
            module,
            str(output),
            targets=kwargs.pop("targets", []),
            expand_prefixes=kwargs.pop("expand_prefixes", []),
            source_root=kwargs.pop("source_root", None),
            revision=kwargs.pop("revision", None),
            include_non_safe=bool(kwargs.pop("include_non_safe", False)),
            condense_cycles=bool(kwargs.pop("condense_cycles", False)),
            self_check=bool(kwargs.pop("self_check", False)),
            runner=kwargs.pop("runner", "lake"),
            timeout=int(kwargs.pop("timeout", 600)),
        )

    def audit_project(
        self,
        project: str | Path,
        *,
        lean: str | None = None,
        compile_in_temp: bool = True,
        timeout: int = 180,
    ) -> dict:
        """Audit all Lean modules in a standalone project directory using KernelAudit.lean."""
        root = Path(project).resolve()
        if not root.is_dir():
            raise CorpusError(f"Lean project directory does not exist: {root}")
        scanned = scan_lean_modules(root, include_source_bytes=True)
        if not scanned:
            raise CorpusError(f"no Lean modules found under {root}")
        toolchain = read_toolchain(root)
        paper_mods = [
            {
                "module": name,
                "path": info["relative_path"],
                "sha256": info["sha256"],
                "utf8_bytes": info["utf8_bytes"],
                "imports": info["imports"],
                "static_axioms": info["static_axioms"],
            }
            for name, info in sorted(scanned.items())
        ]
        paper_blobs = {name: info["source_bytes"] for name, info in scanned.items()}
        paper = {
            "paper_id": root.name,
            "root": str(root),
            "toolchain": toolchain,
            "modules": paper_mods,
            "package_import_closure": [],
        }
        loaded = {
            "manifest": {
                "package": {
                    "root": str(root),
                    "toolchain": toolchain,
                    "prefixes": [],
                    "modules": [],
                },
                "axiom_policy": {
                    "foundation_axioms": list(FOUNDATION_AXIOMS),
                    "declared_assumption_axioms": [],
                    "declared_assumption_prefixes": [],
                },
            },
            "package_blobs": {},
            "paper_blobs": {root.name: paper_blobs},
        }
        raw_audit = audit_paper_lean(
            loaded,
            paper,
            lean=lean,
            compile_in_temp=compile_in_temp,
            timeout=timeout,
        )
        ax = raw_audit.get("axioms") or {}
        foundation = list(ax.get("core_axioms", []))
        declared = list(ax.get("declared_assumption_axioms", []))
        untracked = list(ax.get("untracked_or_sorry_axioms", []))
        unsafe = list(ax.get("unsafe_dependencies", []))
        complete = not untracked and not unsafe
        if not complete:
            verdict = "incomplete"
        elif declared:
            verdict = "verified_with_assumptions"
        elif foundation:
            verdict = "verified_with_foundation_axioms"
        else:
            verdict = "verified_clean"

        by_module: dict[str, dict] = {}
        mod_dag = raw_audit.get("module_alpha_dag_nodes") or {}
        total_syntax = 0
        total_dag = 0
        for name in sorted(scanned):
            tok = tokenize_lean_module(paper_blobs[name].decode("utf-8"))
            total_syntax += tok.module_syntax_tokens
            dag_val = int(mod_dag[name]) if name in mod_dag else None
            if dag_val is not None:
                total_dag += dag_val
            by_module[name] = {
                "module_syntax_tokens": tok.module_syntax_tokens,
                "header_tokens": tok.header_tokens,
                "alpha_kernel_dag_nodes": dag_val,
            }
        return {
            "backend": "lean4",
            "project": str(root),
            "verdict": verdict,
            "complete": complete,
            "kernel_maturity": "lean4_kernel",
            "kernel_build": raw_audit.get("kernel_build"),
            "measurement_basis": SYNTAX_MEASUREMENT_BASIS,
            "dag_measurement_basis": DAG_MEASUREMENT_BASIS,
            "compute_measurement_basis": None,
            "compute_deterministic": False,
            "native_extensions": [],
            "module_syntax_tokens": total_syntax,
            "alpha_kernel_dag_nodes": total_dag if len(mod_dag) >= len(scanned) else None,
            "kernel_steps": None,
            "elaboration_steps": None,
            "axioms": {
                "foundation_axioms": foundation,
                "declared_assumptions": declared,
                "untracked_or_incomplete": sorted(set(untracked + unsafe)),
                "native_extensions": [],
            },
            "by_module": by_module,
            "raw_audit": raw_audit,
        }

    def discover_reuse_cohort(
        self,
        package_root: str | Path,
        paper_roots: list[str | Path] | tuple[str | Path, ...],
        **kwargs,
    ) -> dict:
        return discover_reuse_cohort(package_root, paper_roots, **kwargs)

    def audit_cohort_paper(
        self,
        loaded: dict,
        paper: dict,
        **kwargs,
    ) -> dict:
        return audit_paper_lean(
            loaded,
            paper,
            lean=kwargs.get("lean"),
            compile_in_temp=bool(kwargs.get("compile_in_temp", True)),
            timeout=int(kwargs.get("timeout", 180)),
        )

    def static_axiom_summary(
        self,
        paper: dict,
        pkg_mod_map: dict[str, dict],
    ) -> dict:
        return static_axiom_summary(paper, pkg_mod_map)

    def aggregate_axiom_ledger(
        self,
        *,
        verify_kernel: bool,
        kernel_audits: dict[str, dict],
        per_paper_reports: list[dict],
        package_kernel_audit: dict | None = None,
    ) -> dict:
        del package_kernel_audit
        return aggregate_axiom_ledger(
            verify_kernel=verify_kernel,
            kernel_audits=kernel_audits,
            per_paper_reports=per_paper_reports,
        )
