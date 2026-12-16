#!/usr/bin/env python3
"""Scan a Lean 4 module set and report concrete proof-compression opportunities."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import tempfile

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _common import (
    CompressionError,
    SKILL_NAME,
    SKILL_VERSION,
    detect_lake_src_dirs,
    inspect_lake_project,
    module_to_relpath,
    resolve_lean,
    strategy_hints_for_version,
    write_json,
)
from cone_analysis import analyze_local_cone
from extract_shared import shared_candidates
from local_rewrites import apply_all_local_patterns, compact_local
from tree_shake import candidate_redundant_imports, dead_declarations_by_module
from verify_portfolio import verify_modules


def load_project_sources(
    project_dir: Path,
    modules: list[str],
    background_modules: list[str] | None = None,
) -> dict[str, bytes]:
    root = Path(project_dir).resolve()
    search_roots = detect_lake_src_dirs(root)
    all_mods = list(dict.fromkeys([*(background_modules or []), *modules]))
    sources: dict[str, bytes] = {}
    for mod in all_mods:
        rel = module_to_relpath(mod)
        found: Path | None = None
        for base in search_roots:
            candidate = base / rel
            if candidate.is_file():
                found = candidate
                break
        if found is None:
            raise CompressionError(f"Lean source file not found for module {mod}: {root / rel}")
        sources[mod] = found.read_bytes()
    return sources


def scan_portfolio(
    sources: dict[str, bytes],
    *,
    audited_modules: list[str],
    targets: list[dict],
    background_modules: list[str] | None = None,
    lean: str | None = None,
    project_root: Path | None = None,
    workdir: Path | None = None,
    allowed_module_prefixes: list[str] | None = None,
    declared_assumption_axioms: list[str] | None = None,
    declared_assumption_prefixes: list[str] | None = None,
    use_lake_env: bool = True,
    auto_discover_targets: bool = False,
) -> dict:
    """Compile and audit baseline sources, then summarize local cone & compression opportunities."""
    _, lean_info = resolve_lean(lean, project_root=project_root)
    lake_info = inspect_lake_project(project_root, lean_info=lean_info, use_lake_env=use_lake_env)
    bg_set = set(background_modules or [])

    def _run(work_path: Path) -> dict:
        verified = verify_modules(
            sources,
            audited_modules=audited_modules,
            targets=targets,
            artifact_dir=work_path,
            lean=lean,
            project_root=project_root,
            allowed_module_prefixes=allowed_module_prefixes,
            declared_assumption_axioms=declared_assumption_axioms,
            declared_assumption_prefixes=declared_assumption_prefixes,
            inspect_sites=True,
            use_lake_env=use_lake_env,
            auto_discover_targets=auto_discover_targets,
        )
        if verified["status"] != "verified":
            return {
                "schema_version": 1,
                "skill": SKILL_NAME,
                "skill_version": SKILL_VERSION,
                "status": verified["status"],
                "failure": verified.get("failure"),
                "lean": {k: v for k, v in lean_info.items() if k != "env_override"},
                "diagnostics": verified.get("diagnostics", {}),
            }

        audit = verified["audit"]
        declarations = audit.get("declarations", [])
        target_names = {t["name"] for t in audit["targets"]}

        dead_by_mod = dead_declarations_by_module(
            declarations,
            protected_modules=bg_set,
            protected_names=target_names,
        )

        # Build module -> declaration name set for redundant import hints.
        mod_decls: dict[str, set[str]] = {}
        for decl in declarations:
            mod_decls.setdefault(decl["module"], set()).add(decl["name"])

        redundant_imports: dict[str, list[str]] = {}
        local_pattern_hits: dict[str, list[dict]] = {}
        local_have_hits: dict[str, list[dict]] = {}
        texts_by_target: dict[str, str] = {}
        sites_by_target: dict[str, list[dict]] = {}

        for mod in audited_modules:
            text = sources[mod].decode("utf-8")
            if mod not in bg_set:
                cands = candidate_redundant_imports(
                    text,
                    module_name=mod,
                    declarations=declarations,
                    module_decl_map=mod_decls,
                )
                if cands:
                    redundant_imports[mod] = cands
                _, pat_applied = apply_all_local_patterns(text)
                if pat_applied:
                    local_pattern_hits[mod] = pat_applied

        for t in audit["targets"]:
            tname = t["name"]
            mod = t["module"]
            if mod in audited_modules:
                text = sources[mod].decode("utf-8")
                texts_by_target[tname] = text
                t_sites = verified.get("sites", {}).get(tname, [])
                sites_by_target[tname] = t_sites
                _, compact_ops = compact_local(text, t_sites)
                if compact_ops:
                    local_have_hits[tname] = compact_ops

        # Cross-target shared lemma candidates.
        target_ids = list(texts_by_target)
        shared_cands = shared_candidates(texts_by_target, sites_by_target, target_ids) if len(target_ids) >= 2 else []
        shared_summary = [
            {
                "seed_target": c["seed"][0],
                "seed_local_name": c["seed"][1]["name"],
                "call_count": len(c["calls"]),
                "distinct_targets": sorted({call[0] for call in c["calls"]}),
                "rough_byte_saving": c["rough_saving"],
            }
            for c in shared_cands
        ]

        has_mathlib = any(m == "Mathlib" or m.startswith("Mathlib.") for m in audit.get("imported_modules", []))
        challenge = {
            "schema_version": 1,
            "targets": [
                {
                    "name": t["name"],
                    "expectedConst": t.get("expected_const"),
                    "expectedTypeKey": t["type_key"],
                    "expectedLevelParams": t["level_params"],
                }
                for t in audit["targets"]
            ],
            "allowed_module_prefixes": allowed_module_prefixes or [],
            "declared_assumption_axioms": declared_assumption_axioms or [],
            "declared_assumption_prefixes": declared_assumption_prefixes or [],
        }

        cone = analyze_local_cone(
            audit,
            sources,
            sites=verified.get("sites", {}),
            protected_modules=bg_set,
        )

        return {
            "schema_version": 1,
            "skill": SKILL_NAME,
            "skill_version": SKILL_VERSION,
            "status": "scanned",
            "lean": {k: v for k, v in lean_info.items() if k != "env_override"},
            "lake": lake_info,
            "metrics": verified["metrics"],
            "axioms": audit["axioms"],
            "challenge": challenge,
            "diagnostics": verified.get("diagnostics", {}),
            "cone_analysis": cone,
            "opportunities": {
                "dead_declarations": dead_by_mod,
                "redundant_imports": redundant_imports,
                "local_have_rewrites": local_have_hits,
                "local_tactic_patterns": local_pattern_hits,
                "cross_target_shared_lemmas": shared_summary,
                "unroll_inline_candidates": cone["unroll_inline_candidates"],
                "weaken_interface_candidates": cone["weaken_interface_candidates"],
                "bypass_bottleneck_candidates": cone["bypass_bottleneck_candidates"],
                "intra_module_reroll_candidates": cone["intra_module_reroll_candidates"],
            },
            "strategy_hints": strategy_hints_for_version(lean_info, has_mathlib=has_mathlib),
        }

    if workdir is not None:
        return _run(Path(workdir))
    with tempfile.TemporaryDirectory(prefix="compress-lean-scan-") as tmp:
        return _run(Path(tmp) / "scan")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", required=True, type=Path)
    parser.add_argument("--module", action="append", required=True, help="audited proof module (repeatable)")
    parser.add_argument("--background-module", action="append", default=[], help="fixed background module (repeatable)")
    parser.add_argument("--target", action="append", required=True, help="root target theorem name (repeatable)")
    parser.add_argument("--lean", help="explicit Lean executable path")
    parser.add_argument("--workdir", type=Path, help="optional directory to keep verification artifacts")
    parser.add_argument("--output", type=Path, help="write JSON report to a new file")
    args = parser.parse_args(argv)

    sources = load_project_sources(args.project_dir, args.module, args.background_module)
    targets = [{"name": t} for t in args.target]
    report = scan_portfolio(
        sources,
        audited_modules=args.module,
        targets=targets,
        background_modules=args.background_module,
        lean=args.lean,
        project_root=args.project_dir,
        workdir=args.workdir,
    )
    if args.output:
        write_json(args.output, report)
    else:
        import json

        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "scanned" else 2


if __name__ == "__main__":
    raise SystemExit(main())
