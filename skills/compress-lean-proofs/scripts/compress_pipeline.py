#!/usr/bin/env python3
"""Composable CLI orchestrator for the standalone compress-lean-proofs skill.

Subcommands:
  analyze       Freeze baseline Challenge signatures & generate compact cluster map (`slice.md`).
  unroll        Mechanically prune/inline helpers or materialize a cluster dissolution workbench.
  check         Fast edit-loop Lean typecheck (~1-2s; skips VerifyEquiv & RefactorSites).
  scan          Freeze baseline Challenge signatures & surface Tier 1-3 opportunities.
  run           Execute automated Tier 0 -> Tier 1 -> Tier 2 compression & verification.
  verify        Verify manually/Agent-edited Lean files against a frozen Challenge file.
  export-study  Export verified before/after routes as a read-only study.json for MAAM.

Zero dependency on `maam`. Soundness is guaranteed solely by Lean kernel checking.
"""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path
import re
import shutil
import sys

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from _common import (
    CompressionError,
    SKILL_NAME,
    SKILL_VERSION,
    format_imports,
    inspect_lake_project,
    measure_payload,
    module_to_relpath,
    read_json,
    resolve_lean,
    safe_inside,
    scan_imports,
    sha256_bytes,
    strategy_hints_for_version,
    write_json,
)
from cone_analysis import analyze_local_cone, diff_refactor_ledger, render_unroll_slice_md
from extract_shared import apply_shared, shared_candidates, verify_shared_reachability
from local_rewrites import (
    apply_all_local_patterns,
    compact_local,
    line_indent,
    replace_theorem_proof_with_grind,
    replace_theorem_proof_with_tactic,
    splice_bytes,
)
from scan_sites import load_project_sources, scan_portfolio
from tree_shake import (
    candidate_redundant_imports,
    dead_declarations_by_module,
    prune_dead_declarations,
    remove_import_line,
)
from unroll_workbench import (
    materialize_cleanroom_challenge,
    materialize_cluster_workbench,
    mechanical_pre_unroll,
    splice_cleanroom_solution,
)
from verify_portfolio import check_modules, verify_modules

SHARED_MODULE_DEFAULT = "CompressedShared"
_TRY_THIS_EXACT_RE = re.compile(
    r"Try this:\s*(?:\[apply\]\s*)?exact[ \t]*(?:\r?\n[ \t]+)?([^\r\n]+)"
)


def _select_key(route: dict, mode: str, *, baseline_tokens: int | None = None):
    m = route["metrics"]
    tok = m.get("module_lean_syntax_tokens", m["source_tokens"])
    dag = m.get("alpha_kernel_dag_nodes", m["expr_nodes"])
    if mode == "fast":
        return (m["compile_seconds"], tok, dag, m["source_utf8_bytes"])
    if mode == "modular":
        # Prefer verified cross-target shared routes only when they do not bloat tokens beyond baseline.
        within_budget = baseline_tokens is None or tok <= baseline_tokens
        has_shared = 0 if (route.get("verified_shared_reused") and within_budget) else 1
        return (has_shared, tok, dag, m["source_utf8_bytes"])
    # Default: compact
    return (tok, dag, m["source_utf8_bytes"])


def _extract_try_this_term(attempt_dir: Path) -> str | None:
    """Extract a concrete term suggested by Lean's `exact?` (single-line or wrapped `Try this:`)."""
    for log_file in sorted(attempt_dir.glob("cmd-*.std*")):
        text = log_file.read_text(encoding="utf-8", errors="replace")
        match = _TRY_THIS_EXACT_RE.search(text)
        if match:
            suggestion = match.group(1).strip()
            if suggestion:
                return suggestion
    return None


def _append_import(source_text: str, module_name: str) -> str:
    if module_name in scan_imports(source_text):
        return source_text
    lines = source_text.splitlines(keepends=True)
    insert_at = 0
    block_depth = 0
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if block_depth > 0:
            block_depth += line.count("/-") - line.count("-/")
            if block_depth < 0:
                block_depth = 0
            insert_at = idx + 1
            continue
        if not stripped or stripped.startswith("--"):
            continue
        if stripped.startswith("/-"):
            block_depth = line.count("/-") - line.count("-/")
            if block_depth < 0:
                block_depth = 0
            insert_at = idx + 1
            continue
        if stripped in ("prelude", "module") or re.match(
            r"^(?:(?:public|private|meta)\s+)*import(?:\s+all)?\s+", stripped
        ):
            insert_at = idx + 1
            continue
        break
    lines.insert(insert_at, f"import {module_name}\n")
    return "".join(lines)


def _save_sources_snapshot(sources: dict[str, bytes], dest_dir: Path, modules: list[str]) -> dict[str, dict]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, dict] = {}
    for mod in modules:
        rel = module_to_relpath(mod)
        out = dest_dir / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(sources[mod])
        manifest[mod] = {"path": rel.as_posix(), "sha256": sha256_bytes(sources[mod])}
    return manifest


def _load_maam_suite_and_archive(suite_path: Path, archive_path: Path, condition: str = "baseline") -> dict:
    """Read a frozen MAAM suite + archive JSON bundle as plain JSON without importing maam."""
    suite_file = suite_path.resolve()
    suite_dir = suite_file.parent
    suite = read_json(suite_file)
    archive = read_json(archive_path)

    files_map = archive.get("files")
    if not isinstance(files_map, dict):
        raise CompressionError("archive bundle missing 'files' map")

    def decode_bundle_file(rel: str) -> bytes:
        entry = files_map.get(rel)
        if isinstance(entry, str):
            return entry.encode("utf-8")
        if isinstance(entry, dict) and "content_b64" in entry:
            return base64.b64decode(entry["content_b64"].encode("ascii"))
        raise CompressionError(f"missing archived file: {rel}")

    base_mods = list(suite["base"]["modules"])
    tasks = list(suite["tasks"])
    pkg_mods: list[str] = []
    if suite.get("package"):
        pkg = read_json(safe_inside(suite_dir, suite["package"]))
        pkg_mods = list(pkg.get("modules", []))

    background_sources: dict[str, bytes] = {}
    for mod in base_mods + [t["module"] for t in tasks]:
        desc = suite["sources"][mod]
        background_sources[mod] = safe_inside(suite_dir, desc["path"]).read_bytes()
    package_sources: dict[str, bytes] = {}
    for mod in pkg_mods:
        desc = suite["sources"][mod]
        package_sources[mod] = safe_inside(suite_dir, desc["path"]).read_bytes()

    # Select shortest verified attempt per task from archived session attempts.
    proof_terms: dict[str, str] = {}
    for task in tasks:
        tid = task["id"]
        best_tokens = None
        best_term = None
        prefix = f"attempts/{tid}/"
        attempt_nums = sorted(
            {
                rel[len(prefix) :].split("/", 1)[0]
                for rel in files_map
                if rel.startswith(prefix) and rel.endswith("/result.json")
            }
        )
        for num in attempt_nums:
            res = json.loads(decode_bundle_file(f"{prefix}{num}/result.json").decode("utf-8"))
            if res.get("status") != "verified":
                continue
            audit = res.get("audit") or {}
            src_rows = audit.get("sources") or []
            tokens = sum(r.get("source_tokens", 0) for r in src_rows if r.get("module") == "Proof")
            sub = json.loads(decode_bundle_file(f"{prefix}{num}/submission.json").decode("utf-8"))
            if best_tokens is None or tokens < best_tokens:
                best_tokens = tokens
                best_term = sub["proof"]
        if best_term is None:
            raise CompressionError(f"no verified archived proof found for task {tid} in {archive_path}")
        proof_terms[tid] = best_term

    def wrap_term(task: dict, term: str, *, extra_imports: list[str] = ()) -> bytes:
        imps = list(dict.fromkeys([*base_mods, task["module"], *extra_imports]))
        return (
            format_imports(imps)
            + f"\nnamespace Submission\ntheorem solve_{task['id']} : {task['goal']} :=\n{term}\nend Submission\n"
        ).encode("utf-8")

    extra = pkg_mods if condition == "treatment" else []
    proof_sources = {
        f"CompressedProofs.{t['id']}": wrap_term(t, proof_terms[t["id"]], extra_imports=extra)
        for t in tasks
    }
    all_sources = {**background_sources, **(package_sources if condition == "treatment" else {}), **proof_sources}
    targets = [
        {"name": f"Submission.solve_{t['id']}", "expectedConst": t["goal"], "task_id": t["id"]}
        for t in tasks
    ]
    return {
        "suite_id": suite.get("suite_id", suite_file.stem),
        "lean_version": suite.get("lean_version"),
        "base_modules": base_mods,
        "task_modules": [t["module"] for t in tasks],
        "background_modules": list(dict.fromkeys([*base_mods, *[t["module"] for t in tasks]])),
        "package_modules": pkg_mods,
        "package_sources": package_sources,
        "proof_modules": [f"CompressedProofs.{t['id']}" for t in tasks],
        "sources": all_sources,
        "targets": targets,
        "tasks": tasks,
        "proof_terms": proof_terms,
        "allowed_module_prefixes": ["Init", *all_sources.keys(), SHARED_MODULE_DEFAULT, *pkg_mods],
    }


def analyze_local_portfolio(
    sources: dict[str, bytes],
    *,
    audited_modules: list[str],
    targets: list[dict],
    workdir: Path,
    background_modules: list[str] | None = None,
    lean: str | None = None,
    project_root: Path | None = None,
    allowed_module_prefixes: list[str] | None = None,
    declared_assumption_axioms: list[str] | None = None,
    declared_assumption_prefixes: list[str] | None = None,
    use_lake_env: bool = True,
    auto_discover_targets: bool = False,
    study_id: str = "local-cone-refactor",
) -> dict:
    """Freeze root target contract G and generate local Unroll/Weaken/Bypass cone diagnostics & slice.md."""
    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=False)
    bg_modules = list(dict.fromkeys(background_modules or []))
    bg_set = set(bg_modules)
    _, lean_info = resolve_lean(lean, project_root=project_root)
    lake_info = inspect_lake_project(project_root, lean_info=lean_info, use_lake_env=use_lake_env)

    prefixes = allowed_module_prefixes
    if prefixes is not None:
        prefixes = list(dict.fromkeys([*prefixes, *sources.keys()]))
    baseline = verify_modules(
        sources,
        audited_modules=audited_modules,
        targets=targets,
        artifact_dir=work / "baseline-verify",
        lean=lean,
        project_root=project_root,
        allowed_module_prefixes=prefixes,
        declared_assumption_axioms=declared_assumption_axioms,
        declared_assumption_prefixes=declared_assumption_prefixes,
        inspect_sites=True,
        use_lake_env=use_lake_env,
        auto_discover_targets=auto_discover_targets,
    )
    if baseline["status"] != "verified":
        return {
            "schema_version": 1,
            "skill": SKILL_NAME,
            "skill_version": SKILL_VERSION,
            "status": baseline["status"],
            "failure": baseline.get("failure"),
            "lean": {k: v for k, v in lean_info.items() if k != "env_override"},
            "diagnostics": baseline.get("diagnostics", {}),
        }

    challenge_targets = [
        {
            "name": t["name"],
            "expectedConst": t.get("expected_const"),
            "expectedTypeKey": t["type_key"],
            "expectedLevelParams": t["level_params"],
        }
        for t in baseline["audit"]["targets"]
    ]
    challenge_doc = {
        "schema_version": 1,
        "skill": SKILL_NAME,
        "study_id": study_id,
        "lean_version": lean_info["version"],
        "background_modules": bg_modules,
        "audited_modules": list(audited_modules),
        "targets": challenge_targets,
        "allowed_module_prefixes": allowed_module_prefixes or [],
        "declared_assumption_axioms": declared_assumption_axioms or [],
        "declared_assumption_prefixes": declared_assumption_prefixes or [],
    }
    write_json(work / "challenge.json", challenge_doc)
    write_json(work / "baseline-audit.json", baseline["audit"])
    baseline_manifest = _save_sources_snapshot(sources, work / "baseline", list(sources))

    cone = analyze_local_cone(
        baseline["audit"],
        sources,
        sites=baseline.get("sites", {}),
        protected_modules=bg_set,
    )
    write_json(work / "cone-analysis.json", cone)
    slice_md = render_unroll_slice_md(cone, sources)
    (work / "slice.md").write_text(slice_md, encoding="utf-8")

    has_mathlib = any(
        m == "Mathlib" or m.startswith("Mathlib.") for m in baseline["audit"].get("imported_modules", [])
    )
    report = {
        "schema_version": 1,
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "study_id": study_id,
        "status": "analyzed",
        "lean": {k: v for k, v in lean_info.items() if k != "env_override"},
        "lake": lake_info,
        "targets": [t["name"] for t in challenge_targets],
        "metrics": baseline["metrics"],
        "axioms": baseline["audit"]["axioms"],
        "diagnostics": baseline.get("diagnostics", {}),
        "cone_summary": cone["summary"],
        "artifacts": {
            "challenge": str(work / "challenge.json"),
            "baseline_audit": str(work / "baseline-audit.json"),
            "cone_analysis": str(work / "cone-analysis.json"),
            "unroll_slice_md": str(work / "slice.md"),
            "baseline_dir": str(work / "baseline"),
        },
        "baseline_files": baseline_manifest,
        "strategy_hints": strategy_hints_for_version(lean_info, has_mathlib=has_mathlib),
    }
    write_json(work / "analyze-receipt.json", report)
    return report


def run_compression(
    sources: dict[str, bytes],
    *,
    audited_modules: list[str],
    targets: list[dict],
    workdir: Path,
    background_modules: list[str] | None = None,
    lean: str | None = None,
    project_root: Path | None = None,
    mode: str = "compact",
    edition: str | None = None,
    max_shared: int = 2,
    try_exact_reproof: bool = True,
    try_grind: bool = True,
    max_grind_sites: int = 2,
    use_lake_env: bool = True,
    auto_discover_targets: bool = False,
    allowed_module_prefixes: list[str] | None = None,
    declared_assumption_axioms: list[str] | None = None,
    declared_assumption_prefixes: list[str] | None = None,
    shared_module: str = SHARED_MODULE_DEFAULT,
    study_id: str = "compressed-proof-portfolio",
) -> dict:
    """Execute mechanical pre/post-pass compression with Tier 0 cone freeze and kernel verification."""
    if edition == "readable":
        try_grind = False
        if mode == "compact":
            mode = "modular"
    elif edition == "fast":
        mode = "fast"
    elif edition == "compact":
        mode = "compact"
    work = Path(workdir).resolve()
    work.mkdir(parents=True, exist_ok=False)
    bg_modules = list(dict.fromkeys(background_modules or []))
    bg_set = set(bg_modules)
    _, lean_info = resolve_lean(lean, project_root=project_root)
    lake_info = inspect_lake_project(project_root, lean_info=lean_info, use_lake_env=use_lake_env)

    attempts: dict[str, dict] = {}
    verified_routes: dict[str, dict] = {}
    route_sources: dict[str, dict[str, bytes]] = {}
    route_audited: dict[str, list[str]] = {}
    challenge_targets: list[dict] = list(targets)

    def check_candidate(
        label: str,
        cand_sources: dict[str, bytes],
        cand_audited: list[str],
        *,
        inspect: bool = False,
        stage: str = "prepared",
        extra_meta: dict | None = None,
        allow_auto_targets: bool = False,
    ) -> dict:
        prefixes = allowed_module_prefixes
        if prefixes is not None:
            prefixes = list(dict.fromkeys([*prefixes, *cand_sources.keys()]))
        res = verify_modules(
            cand_sources,
            audited_modules=cand_audited,
            targets=challenge_targets,
            artifact_dir=work / "attempts" / label,
            lean=lean,
            project_root=project_root,
            allowed_module_prefixes=prefixes,
            declared_assumption_axioms=declared_assumption_axioms,
            declared_assumption_prefixes=declared_assumption_prefixes,
            inspect_sites=inspect,
            use_lake_env=use_lake_env,
            auto_discover_targets=allow_auto_targets,
        )
        summary = {
            "label": label,
            "stage": stage,
            "status": res["status"],
            "audited_modules": list(cand_audited),
            "metrics": res.get("metrics"),
            "failure": res.get("failure"),
            "diagnostics": res.get("diagnostics"),
            **(extra_meta or {}),
        }
        attempts[label] = summary
        if res["status"] == "verified":
            verified_routes[label] = {**res, "stage": stage, **(extra_meta or {})}
            route_sources[label] = dict(cand_sources)
            route_audited[label] = list(cand_audited)
        return res

    # ---- Tier 0: Baseline verification, Challenge freeze, and Local Cone Diagnostics ----
    baseline = check_candidate(
        "baseline",
        sources,
        audited_modules,
        inspect=True,
        stage="historical",
        allow_auto_targets=auto_discover_targets,
    )
    if baseline["status"] != "verified":
        receipt = {
            "schema_version": 1,
            "skill": SKILL_NAME,
            "skill_version": SKILL_VERSION,
            "study_id": study_id,
            "status": "baseline_verification_failed",
            "failure": baseline.get("failure"),
            "lean": {k: v for k, v in lean_info.items() if k != "env_override"},
            "attempts": attempts,
        }
        write_json(work / "compression-receipt.json", receipt)
        raise CompressionError(f"baseline verification failed: {baseline.get('failure')}")

    # Lock Challenge targets to exact kernel type_key and level_params observed on baseline.
    challenge_targets = [
        {
            "name": t["name"],
            "expectedConst": t.get("expected_const"),
            "expectedTypeKey": t["type_key"],
            "expectedLevelParams": t["level_params"],
        }
        for t in baseline["audit"]["targets"]
    ]
    challenge_doc = {
        "schema_version": 1,
        "skill": SKILL_NAME,
        "study_id": study_id,
        "lean_version": lean_info["version"],
        "background_modules": bg_modules,
        "audited_modules": list(audited_modules),
        "targets": challenge_targets,
        "allowed_module_prefixes": allowed_module_prefixes or [],
        "declared_assumption_axioms": declared_assumption_axioms or [],
        "declared_assumption_prefixes": declared_assumption_prefixes or [],
    }
    write_json(work / "challenge.json", challenge_doc)
    write_json(work / "baseline-audit.json", baseline["audit"])
    baseline_cone = analyze_local_cone(
        baseline["audit"],
        sources,
        sites=baseline.get("sites", {}),
        protected_modules=bg_set,
    )
    write_json(work / "cone-analysis.json", baseline_cone)
    (work / "slice.md").write_text(render_unroll_slice_md(baseline_cone, sources), encoding="utf-8")

    current_label = "baseline"
    current_res = baseline
    current_sources = dict(sources)
    current_audited = list(audited_modules)
    baseline_tokens = baseline["metrics"].get("module_lean_syntax_tokens", baseline["metrics"]["source_tokens"])

    # ---- Tier 1A: Dead declaration tree-shaking ----
    target_names = {t["name"] for t in baseline["audit"]["targets"]}
    dead_by_mod = dead_declarations_by_module(
        current_res["audit"]["declarations"],
        protected_modules=bg_set,
        protected_names=target_names,
    )
    if dead_by_mod:
        shaken = dict(current_sources)
        pruned_log: list[dict] = []
        for mod, dead_list in dead_by_mod.items():
            updated_text, removed = prune_dead_declarations(shaken[mod].decode("utf-8"), dead_list)
            if removed:
                shaken[mod] = updated_text.encode("utf-8")
                pruned_log.extend(removed)
        if pruned_log and shaken != current_sources:
            res = check_candidate(
                "tier1-tree-shake",
                shaken,
                current_audited,
                inspect=True,
                extra_meta={"pruned_declarations": pruned_log},
            )
            if res["status"] == "verified" and _select_key(res, mode) <= _select_key(current_res, mode):
                current_label, current_res, current_sources = "tier1-tree-shake", res, shaken

    # ---- Tier 1B: Redundant import minimization ----
    mod_decls: dict[str, set[str]] = {}
    for decl in current_res["audit"]["declarations"]:
        mod_decls.setdefault(decl["module"], set()).add(decl["name"])
    trimmed_sources = dict(current_sources)
    dropped_imports: list[dict] = []
    import_try_idx = 0
    for mod in current_audited:
        if mod in bg_set:
            continue
        cands = candidate_redundant_imports(
            trimmed_sources[mod].decode("utf-8"),
            module_name=mod,
            declarations=current_res["audit"]["declarations"],
            module_decl_map=mod_decls,
        )
        for imp in cands:
            proposal_text, removed = remove_import_line(trimmed_sources[mod].decode("utf-8"), imp)
            if not removed:
                continue
            trial = {**trimmed_sources, mod: proposal_text.encode("utf-8")}
            import_try_idx += 1
            lbl = f"tier1-drop-import-{import_try_idx}"
            res = check_candidate(
                lbl,
                trial,
                current_audited,
                inspect=True,
                extra_meta={"dropped_import": {"module": mod, "import": imp}},
            )
            if res["status"] == "verified":
                trimmed_sources = trial
                dropped_imports.append({"module": mod, "import": imp})
                if _select_key(res, mode) <= _select_key(current_res, mode):
                    current_label, current_res, current_sources = lbl, res, dict(trimmed_sources)

    # ---- Tier 1C: Local have compaction + dead have pruning + deterministic tactic patterns ----
    # Group targets per module so non-overlapping edits per module are applied cleanly.
    targets_by_mod: dict[str, list[str]] = {}
    for t in current_res["audit"]["targets"]:
        if t["module"] in current_audited:
            targets_by_mod.setdefault(t["module"], []).append(t["name"])

    local_sources = dict(current_sources)
    local_ops_log: dict[str, list[dict]] = {}
    for mod in current_audited:
        if mod in bg_set:
            continue
        text = local_sources[mod].decode("utf-8")
        mod_sites: list[dict] = []
        for tname in targets_by_mod.get(mod, ()):
            mod_sites.extend(current_res.get("sites", {}).get(tname, ()))
        compacted, ops = compact_local(text, mod_sites)
        patterned, pat_ops = apply_all_local_patterns(compacted)
        if ops or pat_ops:
            local_sources[mod] = patterned.encode("utf-8")
            local_ops_log[mod] = [*ops, *pat_ops]

    if local_sources != current_sources:
        res = check_candidate(
            "tier1-local",
            local_sources,
            current_audited,
            inspect=True,
            extra_meta={"local_ops": local_ops_log},
        )
        if res["status"] == "verified":
            # Retain module-wise shorter proof under primary token count (prevents one regression blocking others).
            retained = dict(current_sources)
            for mod in current_audited:
                old_tok = current_res["metrics"]["by_module"][mod]["source_tokens"]
                new_tok = res["metrics"]["by_module"][mod]["source_tokens"]
                if new_tok < old_tok:
                    retained[mod] = local_sources[mod]
            if retained not in (current_sources, local_sources):
                merged = check_candidate(
                    "tier1-local-retained",
                    retained,
                    current_audited,
                    inspect=True,
                    extra_meta={"selection": "per_module_strict_shorter_tokens"},
                )
                if merged["status"] == "verified" and _select_key(merged, mode) < _select_key(res, mode):
                    res = merged
                    local_sources = retained
                    local_lbl = "tier1-local-retained"
                else:
                    local_lbl = "tier1-local"
            else:
                local_lbl = "tier1-local"
            if _select_key(res, mode) <= _select_key(current_res, mode):
                current_label, current_res, current_sources = local_lbl, res, dict(local_sources)

    # ---- Tier 2A-local: Intra-module shared local helper extraction (single-module focus) ----
    if max_shared > 0:
        local_shared_sources = dict(current_sources)
        local_shared_details: dict[str, dict] = {}
        for mod, tnames in targets_by_mod.items():
            if mod in bg_set or mod not in local_shared_sources:
                continue
            mod_text = local_shared_sources[mod].decode("utf-8")
            mod_sites: list[dict] = []
            for tname in tnames:
                mod_sites.extend(current_res.get("sites", {}).get(tname, ()))
            if len(mod_sites) < 2:
                continue
            proposals = shared_candidates({mod: mod_text}, {mod: mod_sites}, [mod])
            if not proposals:
                continue
            changed_texts, _, _, details = apply_shared(
                {mod: mod_text},
                {mod: mod_sites},
                proposals[:max_shared],
                [],
                local=True,
            )
            if details["lemmas"] and changed_texts[mod] != mod_text:
                local_shared_sources[mod] = changed_texts[mod].encode("utf-8")
                local_shared_details[mod] = details
        if local_shared_details and local_shared_sources != current_sources:
            res = check_candidate(
                "tier2-local-shared",
                local_shared_sources,
                current_audited,
                inspect=True,
                extra_meta={"local_shared_extraction": local_shared_details},
            )
            if res["status"] == "verified" and _select_key(
                verified_routes["tier2-local-shared"], mode, baseline_tokens=baseline_tokens
            ) < _select_key(current_res, mode, baseline_tokens=baseline_tokens):
                current_label = "tier2-local-shared"
                current_res = verified_routes["tier2-local-shared"]
                current_sources = local_shared_sources

    # ---- Tier 2: Cross-module shared lemma extraction ----
    # Only operate on modules with a 1:1 target mapping (clean byte spans) for safe multi-module factoring.
    single_target_mods = {
        mod: tnames[0]
        for mod, tnames in targets_by_mod.items()
        if len(tnames) == 1 and mod not in bg_set
    }
    if len(single_target_mods) >= 2 and max_shared > 0:
        mod_texts = {mod: current_sources[mod].decode("utf-8") for mod in single_target_mods}
        mod_sites = {
            mod: current_res.get("sites", {}).get(tname, [])
            for mod, tname in single_target_mods.items()
        }
        proposals = shared_candidates(mod_texts, mod_sites, list(single_target_mods))
        # Determine minimal common imports actually shared by all candidate modules (excluding audited proof modules).
        per_mod_imps = [
            [m for m in scan_imports(text) if m not in set(current_audited)]
            for text in mod_texts.values()
        ]
        shared_imp_set = set(per_mod_imps[0]).intersection(*per_mod_imps[1:]) if per_mod_imps else set()
        common_imports = [m for m in per_mod_imps[0] if m in shared_imp_set] if per_mod_imps else []
        if not common_imports:
            common_imports = [m for m in bg_modules if m in current_sources and m not in set(current_audited)]

        seen_shared_keys: set[str] = set()
        for count in range(1, min(max_shared, len(proposals)) + 1):
            changed_texts, helper_src, used_mods, details = apply_shared(
                mod_texts,
                mod_sites,
                proposals[:count],
                common_imports,
                namespace=shared_module,
                local=False,
            )
            if not helper_src or not details["lemmas"]:
                continue
            dedup_key = sha256_bytes((helper_src + "".join(changed_texts.values())).encode("utf-8"))
            if dedup_key in seen_shared_keys:
                continue
            seen_shared_keys.add(dedup_key)

            cand_sources = dict(current_sources)
            cand_sources[shared_module] = helper_src.encode("utf-8")
            for mod in used_mods:
                cand_sources[mod] = _append_import(changed_texts[mod], shared_module).encode("utf-8")
            cand_audited = list(dict.fromkeys([shared_module, *current_audited]))

            lbl = f"tier2-shared-{count}"
            res = check_candidate(
                lbl,
                cand_sources,
                cand_audited,
                inspect=True,
                extra_meta={"shared_extraction": details},
            )
            if res["status"] == "verified":
                reach = verify_shared_reachability(res["audit"]["declarations"], shared_module)
                distinct_users = {t for ts in reach.values() for t in ts}
                reused_ok = len(distinct_users) >= 2
                attempts[lbl]["shared_reachability"] = reach
                attempts[lbl]["verified_shared_reused"] = reused_ok
                verified_routes[lbl]["shared_reachability"] = reach
                verified_routes[lbl]["verified_shared_reused"] = reused_ok
                if reused_ok and _select_key(
                    verified_routes[lbl], mode, baseline_tokens=baseline_tokens
                ) <= _select_key(current_res, mode, baseline_tokens=baseline_tokens):
                    current_label = lbl
                    current_res = verified_routes[lbl]
                    current_sources = cand_sources
                    current_audited = cand_audited

    # ---- Tier 2B (optional): Bounded `exact?` reproof on longest remaining live site ----
    if try_exact_reproof:
        live_sites: list[tuple[str, str, dict]] = []
        for mod, tnames in targets_by_mod.items():
            if mod in bg_set:
                continue
            for tname in tnames:
                for s in current_res.get("sites", {}).get(tname, ()):
                    if s["live"]:
                        live_sites.append((mod, tname, s))
        if live_sites:
            mod, tname, longest = max(live_sites, key=lambda item: item[2]["stop"] - item[2]["start"])
            text = current_sources[mod].decode("utf-8")
            indent_str = line_indent(text.encode("utf-8"), longest["start"])
            tactic = f"have {longest['name']} : {longest['type']} := by exact?".replace(
                "\n", "\n" + indent_str + "  "
            )
            rewritten = splice_bytes(text, [(longest, tactic)], require_have_prefix=True)
            cand_sources = {**current_sources, mod: rewritten.encode("utf-8")}
            if shared_module in cand_sources:
                cand_sources[mod] = _append_import(rewritten, shared_module).encode("utf-8")
            res = check_candidate(
                "tier2-reprove-exact",
                cand_sources,
                current_audited,
                inspect=True,
                extra_meta={"reproved_target": tname, "reproved_site": longest["name"]},
            )
            if res["status"] == "verified":
                if shared_module in current_audited:
                    reach = verify_shared_reachability(res["audit"]["declarations"], shared_module)
                    reused_ok = len({t for ts in reach.values() for t in ts}) >= 2
                    attempts["tier2-reprove-exact"]["shared_reachability"] = reach
                    attempts["tier2-reprove-exact"]["verified_shared_reused"] = reused_ok
                    verified_routes["tier2-reprove-exact"]["shared_reachability"] = reach
                    verified_routes["tier2-reprove-exact"]["verified_shared_reused"] = reused_ok
                if _select_key(
                    verified_routes["tier2-reprove-exact"], mode, baseline_tokens=baseline_tokens
                ) <= _select_key(current_res, mode, baseline_tokens=baseline_tokens):
                    current_label = "tier2-reprove-exact"
                    current_res = verified_routes["tier2-reprove-exact"]
                    current_sources = cand_sources
                # Replace slow search tactic `by exact?` with Lean's concrete `Try this:` term when available.
                suggested = _extract_try_this_term(work / "attempts" / "tier2-reprove-exact")
                if suggested:
                    concrete_stmt = f"have {longest['name']} : {longest['type']} := {suggested}".replace(
                        "\n", "\n" + indent_str + "  "
                    )
                    concrete_text = splice_bytes(text, [(longest, concrete_stmt)], require_have_prefix=True)
                    concrete_sources = {**current_sources, mod: concrete_text.encode("utf-8")}
                    if shared_module in concrete_sources:
                        concrete_sources[mod] = _append_import(concrete_text, shared_module).encode("utf-8")
                    cres = check_candidate(
                        "tier2-reprove-concrete",
                        concrete_sources,
                        current_audited,
                        inspect=True,
                        extra_meta={"reproved_target": tname, "reproved_site": longest["name"], "concrete_term": suggested},
                    )
                    if cres["status"] == "verified":
                        if shared_module in current_audited:
                            reach = verify_shared_reachability(cres["audit"]["declarations"], shared_module)
                            reused_ok = len({t for ts in reach.values() for t in ts}) >= 2
                            attempts["tier2-reprove-concrete"]["shared_reachability"] = reach
                            attempts["tier2-reprove-concrete"]["verified_shared_reused"] = reused_ok
                            verified_routes["tier2-reprove-concrete"]["shared_reachability"] = reach
                            verified_routes["tier2-reprove-concrete"]["verified_shared_reused"] = reused_ok
                        if _select_key(
                            verified_routes["tier2-reprove-concrete"], mode, baseline_tokens=baseline_tokens
                        ) <= _select_key(current_res, mode, baseline_tokens=baseline_tokens):
                            current_label = "tier2-reprove-concrete"
                            current_res = verified_routes["tier2-reprove-concrete"]
                            current_sources = concrete_sources

    # ---- Tier 2C (Lean >= 4.22.0): Kernel-verified `grind` proof collapse ----
    if try_grind and mode != "fast" and lean_info.get("supports_grind"):
        grind_idx = 0
        # 1) Try whole-target proof collapse (`:= by grind`) per audited target.
        for mod, tnames in targets_by_mod.items():
            if mod in bg_set or mod not in current_sources:
                continue
            for tname in tnames:
                text = current_sources[mod].decode("utf-8")
                cand_text, ginfo = replace_theorem_proof_with_grind(text, tname)
                if not ginfo.get("matched") or cand_text == text:
                    continue
                grind_idx += 1
                lbl = f"tier2-grind-target-{grind_idx}"
                cand_sources = {**current_sources, mod: cand_text.encode("utf-8")}
                gres = check_candidate(
                    lbl,
                    cand_sources,
                    current_audited,
                    inspect=True,
                    extra_meta={"grind_target": tname, "grind_info": ginfo},
                )
                if gres["status"] == "verified":
                    if shared_module in current_audited:
                        reach = verify_shared_reachability(gres["audit"]["declarations"], shared_module)
                        reused_ok = len({t for ts in reach.values() for t in ts}) >= 2
                        attempts[lbl]["shared_reachability"] = reach
                        attempts[lbl]["verified_shared_reused"] = reused_ok
                        verified_routes[lbl]["shared_reachability"] = reach
                        verified_routes[lbl]["verified_shared_reused"] = reused_ok
                    if _select_key(
                        verified_routes[lbl], mode, baseline_tokens=baseline_tokens
                    ) < _select_key(current_res, mode, baseline_tokens=baseline_tokens):
                        current_label = lbl
                        current_res = verified_routes[lbl]
                        current_sources = cand_sources
                elif ginfo.get("universal_hyp_binders"):
                    # Fallback: try hypothesis-guided `by grind [h1, h2]` for universal Prop binders.
                    hyps = ", ".join(ginfo["universal_hyp_binders"][:6])
                    guided_tactic = f"by grind [{hyps}]"
                    guided_text, guided_info = replace_theorem_proof_with_tactic(
                        text, tname, tactic=guided_tactic
                    )
                    if guided_info.get("matched") and guided_text != text:
                        glbl = f"tier2-grind-guided-{grind_idx}"
                        gcand_sources = {**current_sources, mod: guided_text.encode("utf-8")}
                        ggres = check_candidate(
                            glbl,
                            gcand_sources,
                            current_audited,
                            inspect=True,
                            extra_meta={"grind_target": tname, "grind_info": guided_info},
                        )
                        if ggres["status"] == "verified":
                            if shared_module in current_audited:
                                reach = verify_shared_reachability(ggres["audit"]["declarations"], shared_module)
                                reused_ok = len({t for ts in reach.values() for t in ts}) >= 2
                                attempts[glbl]["shared_reachability"] = reach
                                attempts[glbl]["verified_shared_reused"] = reused_ok
                                verified_routes[glbl]["shared_reachability"] = reach
                                verified_routes[glbl]["verified_shared_reused"] = reused_ok
                            if _select_key(
                                verified_routes[glbl], mode, baseline_tokens=baseline_tokens
                            ) < _select_key(current_res, mode, baseline_tokens=baseline_tokens):
                                current_label = glbl
                                current_res = verified_routes[glbl]
                                current_sources = gcand_sources

        # 2) Try bounded `by grind` collapse on longest remaining live `have` sites.
        for site_try in range(max_grind_sites):
            live_sites: list[tuple[str, str, dict]] = []
            for mod, tnames in targets_by_mod.items():
                if mod in bg_set or mod not in current_sources:
                    continue
                for tname in tnames:
                    for s in current_res.get("sites", {}).get(tname, ()):
                        if s["live"] and (s["stop"] - s["start"]) > 36:
                            live_sites.append((mod, tname, s))
            if not live_sites:
                break
            live_sites.sort(key=lambda item: item[2]["stop"] - item[2]["start"], reverse=True)
            chosen = live_sites[site_try] if site_try < len(live_sites) else None
            if chosen is None:
                break
            mod, tname, site = chosen
            text = current_sources[mod].decode("utf-8")
            indent_str = line_indent(text.encode("utf-8"), site["start"])
            tactic = f"have {site['name']} : {site['type']} := by grind".replace(
                "\n", "\n" + indent_str + "  "
            )
            if len(tactic.encode("utf-8")) >= site["stop"] - site["start"]:
                continue
            rewritten = splice_bytes(text, [(site, tactic)], require_have_prefix=True)
            cand_sources = {**current_sources, mod: rewritten.encode("utf-8")}
            lbl = f"tier2-grind-site-{site_try + 1}"
            gres = check_candidate(
                lbl,
                cand_sources,
                current_audited,
                inspect=True,
                extra_meta={"grind_target": tname, "grind_site": site["name"]},
            )
            if gres["status"] == "verified":
                if shared_module in current_audited:
                    reach = verify_shared_reachability(gres["audit"]["declarations"], shared_module)
                    reused_ok = len({t for ts in reach.values() for t in ts}) >= 2
                    attempts[lbl]["shared_reachability"] = reach
                    attempts[lbl]["verified_shared_reused"] = reused_ok
                    verified_routes[lbl]["shared_reachability"] = reach
                    verified_routes[lbl]["verified_shared_reused"] = reused_ok
                if _select_key(
                    verified_routes[lbl], mode, baseline_tokens=baseline_tokens
                ) < _select_key(current_res, mode, baseline_tokens=baseline_tokens):
                    current_label = lbl
                    current_res = verified_routes[lbl]
                    current_sources = cand_sources

        # If `grind` collapsed all callers of CompressedShared, drop unused shared module cleanly.
        if shared_module in current_audited:
            reach = verify_shared_reachability(current_res["audit"]["declarations"], shared_module)
            if not any(reach.values()):
                pruned_sources = {
                    m: (remove_import_line(blob.decode("utf-8"), shared_module)[0].encode("utf-8") if m != shared_module else blob)
                    for m, blob in current_sources.items()
                    if m != shared_module
                }
                pruned_audited = [m for m in current_audited if m != shared_module]
                pres = check_candidate(
                    "tier2-grind-drop-unused-shared",
                    pruned_sources,
                    pruned_audited,
                    inspect=True,
                )
                if pres["status"] == "verified" and _select_key(
                    verified_routes["tier2-grind-drop-unused-shared"], mode, baseline_tokens=baseline_tokens
                ) <= _select_key(current_res, mode, baseline_tokens=baseline_tokens):
                    current_label = "tier2-grind-drop-unused-shared"
                    current_res = verified_routes["tier2-grind-drop-unused-shared"]
                    current_sources = pruned_sources
                    current_audited = pruned_audited

    # Select best overall verified route according to requested mode.
    best_label = min(
        verified_routes, key=lambda lbl: _select_key(verified_routes[lbl], mode, baseline_tokens=baseline_tokens)
    )
    best_route = verified_routes[best_label]
    best_sources = route_sources[best_label]
    best_audited = route_audited[best_label]

    # Save verified baseline & compressed snapshots cleanly.
    baseline_manifest = _save_sources_snapshot(sources, work / "baseline", list(sources))
    compressed_manifest = _save_sources_snapshot(best_sources, work / "compressed", list(best_sources))
    refactor_ledger = diff_refactor_ledger(
        baseline["audit"],
        best_route["audit"],
        sources,
        best_sources,
        audited_modules=best_audited,
    )
    write_json(work / "refactor-ledger.json", refactor_ledger)

    has_mathlib = any(
        m == "Mathlib" or m.startswith("Mathlib.") for m in baseline["audit"].get("imported_modules", [])
    )
    b_met = baseline["metrics"]
    c_met = best_route["metrics"]
    receipt = {
        "schema_version": 1,
        "skill": SKILL_NAME,
        "skill_version": SKILL_VERSION,
        "study_id": study_id,
        "status": "compressed_verified",
        "mode": mode,
        "edition": edition or mode,
        "lean": {k: v for k, v in lean_info.items() if k != "env_override"},
        "lake": lake_info,
        "background_modules": bg_modules,
        "targets": [t["name"] for t in challenge_targets],
        "selected_route": best_label,
        "selected_audited_modules": best_audited,
        "baseline_metrics": b_met,
        "compressed_metrics": c_met,
        "delta": {
            "module_lean_syntax_tokens_saved": (
                b_met.get("module_lean_syntax_tokens", b_met["source_tokens"])
                - c_met.get("module_lean_syntax_tokens", c_met["source_tokens"])
            ),
            "alpha_kernel_dag_nodes_saved": (
                b_met.get("alpha_kernel_dag_nodes", b_met["expr_nodes"])
                - c_met.get("alpha_kernel_dag_nodes", c_met["expr_nodes"])
            ),
            "source_tokens_saved": b_met["source_tokens"] - c_met["source_tokens"],
            "source_utf8_bytes_saved": b_met["source_utf8_bytes"] - c_met["source_utf8_bytes"],
            "zlib_9_bytes_saved": b_met["zlib_9_bytes"] - c_met["zlib_9_bytes"],
            "bzip2_9_bytes_saved": b_met["bzip2_9_bytes"] - c_met["bzip2_9_bytes"],
            "expr_nodes_saved": b_met["expr_nodes"] - c_met["expr_nodes"],
        },
        "axioms": best_route["audit"]["axioms"],
        "cone_summary": baseline_cone["summary"],
        "refactor_ledger": refactor_ledger,
        "baseline_files": baseline_manifest,
        "compressed_files": compressed_manifest,
        "attempts": attempts,
        "next_step_hints": strategy_hints_for_version(lean_info, has_mathlib=has_mathlib),
        "scope": (
            "Verified proof-compression artifact produced by compress-lean-proofs. "
            "Certifies goal preservation and kernel axiom policy on the supplied targets only; "
            "does not assert global minimality or general mathematical value."
        ),
    }
    write_json(work / "compression-receipt.json", receipt)
    return receipt


def export_maam_study(
    receipt_path: Path,
    output_dir: Path,
    *,
    candidate_id: str = "compressed-shared-or-external",
    candidate_modules: list[str] | None = None,
    candidate_sources_dir: Path | None = None,
    treatment_route_dir: Path | None = None,
    treatment_modules: list[str] | None = None,
    extra_stage_routes: list[dict] | None = None,
) -> dict:
    """Export a read-only study.json compatible with `python -m maam precompression --study`."""
    receipt_file = Path(receipt_path).resolve()
    work = receipt_file.parent
    receipt = read_json(receipt_file)
    if receipt.get("status") != "compressed_verified":
        raise CompressionError("export-study requires a compressed_verified receipt")

    out = Path(output_dir).resolve()
    out.mkdir(parents=True, exist_ok=False)

    bg_modules = list(receipt.get("background_modules", []))
    targets = list(receipt["targets"])

    # Copy all unique sources under collision-free module labels for MAAM's precompression schema.
    source_descriptors: dict[str, dict] = {}

    def register_module(mod_name: str, blob: bytes, filename: str) -> None:
        if mod_name in source_descriptors:
            if source_descriptors[mod_name]["sha256"] != sha256_bytes(blob):
                raise CompressionError(f"conflicting source content for module {mod_name}")
            return
        dest = out / filename
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)
        source_descriptors[mod_name] = {"path": filename, "sha256": sha256_bytes(blob)}

    # Register background modules (MAAM precompression schema v1 requires >=1 background module;
    # background bytes are excluded from route costs, so a placeholder is cost-neutral).
    if not bg_modules:
        bg_placeholder = "BackgroundPlaceholder"
        register_module(bg_placeholder, b"-- no shared background modules declared\n", "bg/Placeholder.lean")
        bg_modules = [bg_placeholder]
    else:
        for mod in bg_modules:
            rel = receipt["baseline_files"][mod]["path"]
            blob = (work / "baseline" / rel).read_bytes()
            register_module(mod, blob, f"bg/{rel}")

    # Register baseline (historical) audited modules under Historical.<mod>.
    base_audited = [m for m in receipt["attempts"]["baseline"]["audited_modules"] if m not in set(bg_modules)]
    hist_route_mods: list[str] = []
    for mod in base_audited:
        rel = receipt["baseline_files"][mod]["path"]
        blob = (work / "baseline" / rel).read_bytes()
        alias = f"Historical.{mod}"
        register_module(alias, blob, f"historical/{rel}")
        hist_route_mods.append(alias)

    # Register compressed (prepared) audited modules under Prepared.<mod>.
    comp_audited = [m for m in receipt["selected_audited_modules"] if m not in set(bg_modules)]
    prep_route_mods: list[str] = []
    for mod in comp_audited:
        rel = receipt["compressed_files"][mod]["path"]
        blob = (work / "compressed" / rel).read_bytes()
        alias = f"Prepared.{mod}"
        register_module(alias, blob, f"prepared/{rel}")
        prep_route_mods.append(alias)

    # Candidate modules: only bind an explicitly supplied external candidate package;
    # shared helpers created during old-tool preparation stay strictly inside the prepared route.
    cand_mods: list[str] = []
    if candidate_modules and candidate_sources_dir:
        cdir = Path(candidate_sources_dir).resolve()
        for mod in candidate_modules:
            rel = module_to_relpath(mod)
            blob = (cdir / rel).read_bytes()
            register_module(mod, blob, f"candidate/{rel.as_posix()}")
            cand_mods.append(mod)
    else:
        cand_mod = "CandidatePlaceholder"
        register_module(cand_mod, b"-- no external candidate package supplied\n", "candidate/Placeholder.lean")
        cand_mods = [cand_mod]

    routes = [
        {"id": "historical", "stage": "historical", "modules": hist_route_mods, "targets": targets},
        {"id": receipt["selected_route"], "stage": "prepared", "modules": prep_route_mods, "targets": targets},
    ]

    if treatment_route_dir and treatment_modules:
        tdir = Path(treatment_route_dir).resolve()
        treat_mods: list[str] = list(cand_mods)
        for mod in treatment_modules:
            rel = module_to_relpath(mod)
            blob = (tdir / rel).read_bytes()
            alias = f"Treatment.{mod}"
            register_module(alias, blob, f"treatment/{rel.as_posix()}")
            treat_mods.append(alias)
        routes.append({"id": "treatment", "stage": "treatment", "modules": treat_mods, "targets": targets})

    for extra in extra_stage_routes or []:
        extra_mods: list[str] = []
        edir = Path(extra["dir"]).resolve()
        prefix = extra["prefix"]
        for mod in extra["modules"]:
            if mod in source_descriptors:
                extra_mods.append(mod)
            else:
                rel = module_to_relpath(mod)
                blob = (edir / rel).read_bytes()
                alias = f"{prefix}.{mod}"
                register_module(alias, blob, f"{prefix.lower()}/{rel.as_posix()}")
                extra_mods.append(alias)
        routes.append(
            {"id": extra["id"], "stage": extra["stage"], "modules": extra_mods, "targets": targets}
        )

    study = {
        "schema_version": 1,
        "phase": "precompression_source_portfolios",
        "study_id": receipt["study_id"],
        "targets": targets,
        "background_modules": bg_modules,
        "candidate": {"id": candidate_id, "modules": cand_mods},
        "sources": source_descriptors,
        "routes": routes,
    }
    write_json(out / "study.json", study)

    # Export per-module alpha_kernel_dag_nodes when complete coverage is available in the receipt.
    kernel_dag_by_mod: dict[str, int] = {}
    base_by_mod = receipt.get("baseline_metrics", {}).get("by_module", {})
    comp_by_mod = receipt.get("compressed_metrics", {}).get("by_module", {})
    for mod in base_audited:
        row = base_by_mod.get(mod)
        if isinstance(row, dict) and ("alpha_kernel_dag_nodes" in row or "expr_nodes" in row):
            kernel_dag_by_mod[f"Historical.{mod}"] = int(row.get("alpha_kernel_dag_nodes", row["expr_nodes"]))
    for mod in comp_audited:
        row = comp_by_mod.get(mod)
        if isinstance(row, dict) and ("alpha_kernel_dag_nodes" in row or "expr_nodes" in row):
            kernel_dag_by_mod[f"Prepared.{mod}"] = int(row.get("alpha_kernel_dag_nodes", row["expr_nodes"]))
    if cand_mods == ["CandidatePlaceholder"]:
        kernel_dag_by_mod["CandidatePlaceholder"] = 0
    required_route_mods = {m for r in routes for m in r["modules"]} | set(cand_mods)
    if kernel_dag_by_mod and required_route_mods <= set(kernel_dag_by_mod):
        write_json(out / "kernel-dag-by-module.json", kernel_dag_by_mod)

    return study


def verify_against_challenge(
    challenge_path: Path,
    source_dir: Path,
    workdir: Path,
    *,
    audited_modules: list[str] | None = None,
    lean: str | None = None,
    project_root: Path | None = None,
    use_lake_env: bool = True,
    baseline_audit_path: Path | None = None,
    baseline_dir: Path | None = None,
    inspect_sites: bool = False,
    overwrite: bool = False,
    strict_mathlib_linters: bool = False,
) -> dict:
    """Verify manually/Agent-edited Lean modules against a frozen Challenge file and emit refactor ledger."""
    challenge_file = Path(challenge_path).resolve()
    challenge = read_json(challenge_file)
    bg_modules = list(challenge.get("background_modules", []))
    audited = list(audited_modules or challenge["audited_modules"])
    sources = load_project_sources(source_dir, audited, bg_modules)
    prefixes = challenge.get("allowed_module_prefixes") or None
    if prefixes:
        prefixes = list(dict.fromkeys([*prefixes, *sources.keys()]))
    work = Path(workdir).resolve()
    if overwrite and work.exists():
        shutil.rmtree(work)
    res = verify_modules(
        sources,
        audited_modules=audited,
        targets=challenge["targets"],
        artifact_dir=work,
        lean=lean,
        project_root=project_root or source_dir,
        allowed_module_prefixes=prefixes,
        declared_assumption_axioms=challenge.get("declared_assumption_axioms"),
        declared_assumption_prefixes=challenge.get("declared_assumption_prefixes"),
        inspect_sites=inspect_sites,
        use_lake_env=use_lake_env,
        strict_mathlib_linters=strict_mathlib_linters,
    )
    if res["status"] == "verified":
        base_audit_file = baseline_audit_path or (challenge_file.parent / "baseline-audit.json")
        base_src_dir = baseline_dir or (challenge_file.parent / "baseline")
        if base_audit_file.is_file():
            before_audit = read_json(base_audit_file)
            before_sources: dict[str, bytes] = {}
            if base_src_dir.is_dir():
                for mod in challenge.get("audited_modules", audited):
                    rel = module_to_relpath(mod)
                    p = base_src_dir / rel
                    if p.is_file():
                        before_sources[mod] = p.read_bytes()
            ledger = diff_refactor_ledger(
                before_audit,
                res["audit"],
                before_sources,
                sources,
                audited_modules=audited,
            )
            write_json(Path(workdir).resolve() / "refactor-ledger.json", ledger, overwrite=True)
            res["refactor_ledger"] = ledger
    return res


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="command", required=True)

    for cmd in ("analyze", "scan", "run"):
        p = sub.add_parser(cmd)
        p.add_argument("--project-dir", type=Path, help="Lean project root directory")
        p.add_argument("--module", action="append", default=[], help="audited proof module (repeatable)")
        p.add_argument("--background-module", action="append", default=[], help="fixed background module")
        p.add_argument("--target", action="append", default=[], help="root target theorem name (repeatable; prefer final goal G only)")
        p.add_argument("--auto-targets", action="store_true", help="auto-discover all public named theorems in audited modules")
        p.add_argument("--maam-suite", type=Path, help="optional frozen MAAM suite JSON")
        p.add_argument("--archive-bundle", type=Path, help="archived baseline bundle JSON (with --maam-suite)")
        p.add_argument("--lean", help="explicit Lean executable path")
        p.add_argument("--no-lake-env", action="store_true", help="skip `lake env printenv LEAN_PATH` auto-probing")
        p.add_argument("--study-id", default="compressed-proof-portfolio")
        p.add_argument("--output", type=Path, help="write a copy of JSON output to a new file")
        if cmd in ("analyze", "run"):
            p.add_argument("--workdir", required=True, type=Path, help="new output directory")
        else:
            p.add_argument("--workdir", type=Path, help="optional directory to keep scan artifacts")
        if cmd == "run":
            p.add_argument("--mode", choices=("compact", "modular", "fast"), default="compact")
            p.add_argument("--edition", choices=("readable", "compact", "fast"), help="delivery edition (`readable` disables opaque grind golf)")
            p.add_argument("--max-shared", type=int, default=2)
            p.add_argument("--no-exact-reproof", action="store_true")
            p.add_argument("--no-grind", action="store_true", help="disable Lean >= 4.22 `by grind` proof collapse")

    pu = sub.add_parser("unroll", help="mechanically inline, build cluster workbench, emit clean-room challenge, or splice solution")
    pu.add_argument("--analyze-dir", type=Path, help="directory produced by `analyze` (required for inline/cluster/clean-room)")
    pu.add_argument("--mode", choices=("inline", "cluster", "clean-room", "splice"), default="inline")
    pu.add_argument("--cluster", help="cluster ID (e.g. C1, C2) for --mode cluster / clean-room")
    pu.add_argument("--target-decl", action="append", default=[], help="override exit theorem(s) for --mode clean-room")
    pu.add_argument("--manifest", type=Path, help="splice-manifest.json produced by --mode clean-room (for --mode splice)")
    pu.add_argument("--solution-dir", type=Path, help="directory containing solved Clean-Room file (for --mode splice)")
    pu.add_argument("--source-dir", type=Path, help="base source directory to splice into (for --mode splice)")
    pu.add_argument("--project-dir", type=Path, help="Lean/Lake project root for dependency paths")
    pu.add_argument("--workdir", required=True, type=Path, help="output directory for unrolled copy or cluster workbench")
    pu.add_argument("--lean", help="explicit Lean executable path")
    pu.add_argument("--no-lake-env", action="store_true")
    pu.add_argument("--strict-mathlib-linters", action="store_true")
    pu.add_argument("--max-inline-lines", type=int, default=35)
    pu.add_argument("--max-inlines", type=int, default=12)
    pu.add_argument("--no-prune-dead", action="store_true")
    pu.add_argument("--no-prune-imports", action="store_true")
    pu.add_argument("--output", type=Path)

    pc = sub.add_parser("check", help="fast edit-loop Lean typecheck (~1-2s; skips VerifyEquiv & RefactorSites)")
    pc.add_argument("--project-dir", required=True, type=Path, help="Lean project root directory")
    pc.add_argument("--module", action="append", default=[], required=True, help="module to typecheck (repeatable)")
    pc.add_argument("--background-module", action="append", default=[], help="fixed background module")
    pc.add_argument("--lean", help="explicit Lean executable path")
    pc.add_argument("--no-lake-env", action="store_true", help="skip `lake env printenv LEAN_PATH` auto-probing")
    pc.add_argument("--no-linters", action="store_true", help="disable unusedVariables linter during fast check")
    pc.add_argument("--strict-mathlib-linters", action="store_true", help="enforce Mathlib standard linter set + warningAsError")
    pc.add_argument("--workdir", type=Path, help="optional persistent scratch dir (defaults to temp dir)")
    pc.add_argument("--output", type=Path, help="write a copy of JSON output to a new file")

    pv = sub.add_parser("verify", help="verify edited sources against a frozen challenge.json and emit refactor-ledger.json")
    pv.add_argument("--challenge", required=True, type=Path)
    pv.add_argument("--source-dir", required=True, type=Path)
    pv.add_argument("--project-dir", type=Path, help="optional Lake project root (defaults to --source-dir)")
    pv.add_argument("--module", action="append", default=[], help="override audited modules (e.g., if shared helper added)")
    pv.add_argument("--baseline-audit", type=Path, help="optional baseline-audit.json (auto-detected next to --challenge)")
    pv.add_argument("--workdir", required=True, type=Path)
    pv.add_argument("--lean", help="explicit Lean executable path")
    pv.add_argument("--no-lake-env", action="store_true")
    pv.add_argument("--inspect-sites", action="store_true", help="also run RefactorSites.lean (disabled by default for speed)")
    pv.add_argument("--overwrite", action="store_true", help="replace existing --workdir before running verify")
    pv.add_argument("--strict-mathlib-linters", action="store_true", help="enforce Mathlib standard linter set + warningAsError")
    pv.add_argument("--output", type=Path)

    pe = sub.add_parser("export-study", help="export a read-only study.json for `maam precompression`")
    pe.add_argument("--receipt", required=True, type=Path)
    pe.add_argument("--output-dir", required=True, type=Path)
    pe.add_argument("--candidate-id", default="compressed-shared-or-external")
    pe.add_argument("--candidate-module", action="append", default=[])
    pe.add_argument("--candidate-dir", type=Path)
    pe.add_argument("--treatment-dir", type=Path)
    pe.add_argument("--treatment-module", action="append", default=[])

    return root


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command in ("analyze", "scan", "run"):
            if args.maam_suite:
                if not args.archive_bundle:
                    raise CompressionError("--maam-suite requires --archive-bundle")
                loaded = _load_maam_suite_and_archive(args.maam_suite, args.archive_bundle)
                sources = loaded["sources"]
                audited = loaded["proof_modules"]
                background = loaded["background_modules"]
                targets = [{"name": t["name"], "expectedConst": t["expectedConst"]} for t in loaded["targets"]]
                allowed_prefixes = loaded["allowed_module_prefixes"]
                project_root = None
                study_id = loaded["suite_id"] if args.study_id == "compressed-proof-portfolio" else args.study_id
            else:
                if not args.project_dir or not args.module or (not args.target and not args.auto_targets):
                    raise CompressionError("specify --project-dir, --module, and --target (or --auto-targets / --maam-suite)")
                sources = load_project_sources(args.project_dir, args.module, args.background_module)
                audited = args.module
                background = args.background_module
                targets = [{"name": t} for t in args.target]
                allowed_prefixes = None
                project_root = args.project_dir
                study_id = args.study_id

            if args.command == "analyze":
                report = analyze_local_portfolio(
                    sources,
                    audited_modules=audited,
                    targets=targets,
                    workdir=args.workdir,
                    background_modules=background,
                    lean=args.lean,
                    project_root=project_root,
                    allowed_module_prefixes=allowed_prefixes,
                    use_lake_env=not args.no_lake_env,
                    auto_discover_targets=args.auto_targets,
                    study_id=study_id,
                )
            elif args.command == "scan":
                report = scan_portfolio(
                    sources,
                    audited_modules=audited,
                    targets=targets,
                    background_modules=background,
                    lean=args.lean,
                    project_root=project_root,
                    workdir=args.workdir,
                    allowed_module_prefixes=allowed_prefixes,
                    use_lake_env=not args.no_lake_env,
                    auto_discover_targets=args.auto_targets,
                )
            else:
                report = run_compression(
                    sources,
                    audited_modules=audited,
                    targets=targets,
                    workdir=args.workdir,
                    background_modules=background,
                    lean=args.lean,
                    project_root=project_root,
                    mode=args.mode,
                    edition=args.edition,
                    max_shared=args.max_shared,
                    try_exact_reproof=not args.no_exact_reproof,
                    try_grind=not args.no_grind,
                    use_lake_env=not args.no_lake_env,
                    auto_discover_targets=args.auto_targets,
                    allowed_module_prefixes=allowed_prefixes,
                    study_id=study_id,
                )
            if args.output:
                write_json(args.output, report)
            else:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report.get("status") in {"analyzed", "scanned", "compressed_verified"} else 2

        if args.command == "unroll":
            if args.mode == "cluster":
                if not args.analyze_dir or not args.cluster:
                    raise CompressionError("--mode cluster requires --analyze-dir and --cluster <ID> (e.g. C1)")
                report = materialize_cluster_workbench(
                    args.analyze_dir,
                    args.workdir,
                    cluster_id=args.cluster,
                )
            elif args.mode == "clean-room":
                if not args.analyze_dir or not args.cluster:
                    raise CompressionError("--mode clean-room requires --analyze-dir and --cluster <ID> (e.g. C2)")
                report = materialize_cleanroom_challenge(
                    args.analyze_dir,
                    args.workdir,
                    cluster_id=args.cluster,
                    target_decls=args.target_decl or None,
                )
            elif args.mode == "splice":
                if not args.manifest or not args.solution_dir or not args.source_dir:
                    raise CompressionError("--mode splice requires --manifest, --solution-dir, and --source-dir")
                report = splice_cleanroom_solution(
                    args.manifest,
                    args.solution_dir,
                    args.source_dir,
                    args.workdir,
                    project_root=args.project_dir,
                    lean=args.lean,
                    use_lake_env=not args.no_lake_env,
                    strict_mathlib_linters=args.strict_mathlib_linters,
                )
            else:
                if not args.analyze_dir:
                    raise CompressionError("--mode inline requires --analyze-dir")
                report = mechanical_pre_unroll(
                    args.analyze_dir,
                    args.workdir,
                    project_root=args.project_dir,
                    lean=args.lean,
                    use_lake_env=not args.no_lake_env,
                    strict_mathlib_linters=args.strict_mathlib_linters,
                    max_inline_lines=args.max_inline_lines,
                    max_inlines=args.max_inlines,
                    prune_dead=not args.no_prune_dead,
                    prune_imports=not args.no_prune_imports,
                )
            if args.output:
                write_json(args.output, report, overwrite=True)
            else:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report.get("status", "ok") != "failed" else 3

        if args.command == "check":
            sources = load_project_sources(args.project_dir, args.module, args.background_module)
            report = check_modules(
                sources,
                audited_modules=args.module,
                lean=args.lean,
                project_root=args.project_dir,
                enable_linters=not args.no_linters,
                use_lake_env=not args.no_lake_env,
                workdir=args.workdir,
                strict_mathlib_linters=args.strict_mathlib_linters,
            )
            if args.output:
                write_json(args.output, report)
            else:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["status"] == "ok" else 3

        if args.command == "verify":
            report = verify_against_challenge(
                args.challenge,
                args.source_dir,
                args.workdir,
                audited_modules=args.module or None,
                lean=args.lean,
                project_root=args.project_dir or args.source_dir,
                use_lake_env=not args.no_lake_env,
                baseline_audit_path=args.baseline_audit,
                inspect_sites=args.inspect_sites,
                overwrite=args.overwrite,
                strict_mathlib_linters=args.strict_mathlib_linters,
            )
            if args.output:
                write_json(args.output, report)
            else:
                print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0 if report["status"] == "verified" else 3

        if args.command == "export-study":
            study = export_maam_study(
                args.receipt,
                args.output_dir,
                candidate_id=args.candidate_id,
                candidate_modules=args.candidate_module or None,
                candidate_sources_dir=args.candidate_dir,
                treatment_route_dir=args.treatment_dir,
                treatment_modules=args.treatment_module or None,
            )
            print(json.dumps({"status": "exported", "study": str(args.output_dir / "study.json"), "routes": len(study["routes"])}, ensure_ascii=False, indent=2))
            return 0
    except (CompressionError, OSError, ValueError) as exc:
        print(json.dumps({"status": "error", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
