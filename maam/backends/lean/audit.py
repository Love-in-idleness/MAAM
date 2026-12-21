"""Lean kernel dependency auditing and stratified axiom summaries for external Lake repositories."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from ...common import inside, read_object
from ...corpus import CorpusError
from . import KERNEL_AUDITOR
from .discovery import topological_order
from .project import resolve_lean_search_paths, toolchain_sysroot
from .tokenizer import DAG_MEASUREMENT_BASIS, FOUNDATION_AXIOMS, SYNTAX_MEASUREMENT_BASIS

EXTERNAL_AUDITOR = KERNEL_AUDITOR


def resolve_lean_binary(toolchain: dict | None, explicit_lean: str | None) -> str:
    if explicit_lean:
        found = shutil.which(explicit_lean)
        if found:
            return found
        candidate = Path(explicit_lean)
        if candidate.is_file():
            return str(candidate)
        raise CorpusError(f"requested Lean executable not found: {explicit_lean}")
    if toolchain and isinstance(toolchain.get("raw"), str):
        sysroot_lean = toolchain_sysroot(toolchain["raw"]) / "bin" / "lean"
        if sysroot_lean.is_file():
            return str(sysroot_lean)
    found = shutil.which("lean")
    if found:
        return found
    raise CorpusError("no Lean executable found; install the pinned toolchain or pass --lean")


def check_lean_version(executable: str, expected_toolchain: dict | None, env: dict[str, str]) -> str:
    try:
        proc = subprocess.run([executable, "--version"], env=env, capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CorpusError(f"Lean version check failed: {exc}") from exc
    if proc.returncode != 0:
        raise CorpusError(f"Lean version check failed: {proc.stderr or proc.stdout}")
    version_text = proc.stdout.strip()
    if expected_toolchain and isinstance(expected_toolchain.get("version"), str):
        expected_v = expected_toolchain["version"]
        if not re.search(r"version " + re.escape(expected_v) + r"(?:[^0-9A-Za-z.-]|$)", version_text):
            raise CorpusError(f"Lean version mismatch: expected {expected_v}, got {version_text}")
    return version_text


def audit_paper_lean(
    loaded: dict,
    paper: dict,
    *,
    lean: str | None = None,
    compile_in_temp: bool = True,
    timeout: int = 180,
) -> dict:
    """Run KernelAudit.lean against one paper (optionally compiling in an isolated temp dir)."""
    manifest = loaded["manifest"]
    pkg = manifest["package"]
    pid = paper["paper_id"]
    pkg_root = Path(pkg["root"]).resolve()
    paper_root = Path(paper["root"]).resolve()
    expected_tc = paper.get("toolchain") or pkg.get("toolchain")
    executable = resolve_lean_binary(expected_tc, lean)
    lean_bin_dir = str(Path(executable).resolve().parent)
    lean_sysroot = Path(executable).resolve().parent.parent

    env = os.environ.copy()
    env["PATH"] = lean_bin_dir + (os.pathsep + env["PATH"] if env.get("PATH") else "")
    if (lean_sysroot / "lib" / "lean").is_dir():
        env["LEAN_SYSROOT"] = str(lean_sysroot)
    if expected_tc and isinstance(expected_tc.get("raw"), str):
        env["ELAN_TOOLCHAIN"] = expected_tc["raw"]
    version_str = check_lean_version(executable, expected_tc, env)

    search_paths = resolve_lean_search_paths(paper_root, extra_roots=(pkg_root,))
    pkg_mods = {m["module"]: m for m in pkg["modules"]}
    paper_mods = {m["module"]: m for m in paper["modules"]}
    paper_prefixes = sorted({m.split(".")[0] for m in paper_mods})
    policy = manifest.get("axiom_policy") or {}

    with tempfile.TemporaryDirectory(prefix="maam-ext-audit-") as tmp:
        work = Path(tmp)
        env["LEAN_PATH"] = os.pathsep.join([str(work), *(str(p) for p in search_paths)])

        needed_pkg = list(paper.get("package_import_closure", []))
        needed_paper = sorted(paper_mods)
        compile_seconds_by_module: dict[str, float] = {}
        source_entries: list[dict] = []

        if compile_in_temp:
            deps_map = {
                **{m: pkg_mods[m]["imports"] for m in needed_pkg},
                **{m: paper_mods[m]["imports"] for m in needed_paper},
            }
            compile_order = topological_order(needed_pkg + needed_paper, deps_map)
            for mod in compile_order:
                blob = loaded["package_blobs"][mod] if mod in pkg_mods else loaded["paper_blobs"][pid][mod]
                rel = Path(*mod.split("."))
                src_file = work / rel.with_suffix(".lean")
                src_file.parent.mkdir(parents=True, exist_ok=True)
                src_file.write_bytes(blob)
                source_entries.append({"moduleName": mod, "path": str(src_file)})
            for mod in compile_order:
                rel = Path(*mod.split("."))
                t0 = time.perf_counter()
                try:
                    proc = subprocess.run(
                        [executable, "-o", str(rel.with_suffix(".olean")), str(rel.with_suffix(".lean"))],
                        cwd=work,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except subprocess.TimeoutExpired as exc:
                    raise CorpusError(f"Lean compilation timed out for {pid}:{mod} after {timeout}s") from exc
                elapsed = round(time.perf_counter() - t0, 6)
                compile_seconds_by_module[mod] = elapsed
                if proc.returncode != 0:
                    raise CorpusError(
                        f"Lean compilation failed for {pid}:{mod}:\n{(proc.stdout + proc.stderr)[-4000:]}"
                    )
        else:
            def _resolve_mod_source(base_root: Path, mod_entry: dict, mod_name: str) -> Path | None:
                raw_p = mod_entry.get("path")
                if not isinstance(raw_p, str) or not raw_p:
                    return None
                p = Path(raw_p)
                if p.is_absolute():
                    return p if p.is_file() else None
                try:
                    resolved = inside(base_root, raw_p, mod_name)
                except CorpusError:
                    return None
                return resolved if resolved.is_file() else None

            for mod in sorted(set(needed_pkg)):
                if mod in pkg_mods:
                    sp = _resolve_mod_source(pkg_root, pkg_mods[mod], mod)
                    if sp is not None:
                        source_entries.append({"moduleName": mod, "path": str(sp)})
            for mod in needed_paper:
                sp = _resolve_mod_source(paper_root, paper_mods[mod], mod)
                if sp is not None:
                    source_entries.append({"moduleName": mod, "path": str(sp)})

        audit_in = work / "external-audit-input.json"
        audit_out = work / "external-audit-output.json"
        cfg = {
            "moduleNames": sorted(paper_mods),
            "auditedModules": sorted(paper_mods),
            "packagePrefixes": pkg["prefixes"],
            "paperPrefixes": paper_prefixes,
            "allowedCoreAxioms": policy.get("foundation_axioms", list(FOUNDATION_AXIOMS)),
            "declaredAssumptionAxioms": policy.get("declared_assumption_axioms", []),
            "declaredAssumptionPrefixes": policy.get("declared_assumption_prefixes", []),
            "sources": source_entries,
        }
        audit_in.write_text(json.dumps(cfg), encoding="utf-8")
        t_audit = time.perf_counter()
        try:
            proc = subprocess.run(
                [executable, "--run", str(EXTERNAL_AUDITOR.resolve()), str(audit_in), str(audit_out)],
                cwd=work,
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise CorpusError(f"KernelAudit.lean timed out for {pid} after {timeout}s") from exc
        audit_seconds = round(time.perf_counter() - t_audit, 6)
        if proc.returncode != 0 or not audit_out.is_file():
            raise CorpusError(
                f"KernelAudit.lean failed for {pid}:\n{(proc.stdout + proc.stderr)[-4000:]}"
            )
        audit = read_object(audit_out)
        audit["backend"] = "lean4"
        audit["measurement_basis"] = SYNTAX_MEASUREMENT_BASIS
        audit["dag_measurement_basis"] = DAG_MEASUREMENT_BASIS
        audit["toolchain_banner"] = version_str
        audit["kernel_build"] = version_str
        audit["compile_timing"] = {
            "compiled_in_temp": bool(compile_in_temp),
            "compile_seconds_by_module": compile_seconds_by_module,
            "total_compile_seconds": round(sum(compile_seconds_by_module.values()), 6) if compile_in_temp else None,
            "kernel_audit_seconds": audit_seconds,
            "scope": "local_wall_clock_observation_not_fingerprinted",
        }
        return audit


def static_axiom_summary(paper: dict, pkg_mod_map: dict[str, dict]) -> dict:
    paper_axioms = []
    paper_mega = 0
    paper_mega_cor = 0
    paper_sorry = 0
    for mod in paper["modules"]:
        sa = mod.get("static_axioms") or {}
        paper_axioms.extend(f"{mod['module']}.{a}" for a in sa.get("axiom_declarations", []))
        paper_mega += int(sa.get("megatheorem_tags", 0))
        paper_mega_cor += int(sa.get("megatheorem_corollary_tags", 0))
        paper_sorry += int(sa.get("sorry_or_admit_tokens", 0))

    pkg_axioms = []
    pkg_mega = 0
    pkg_sorry = 0
    for mod_name in paper.get("package_import_closure", []):
        mod = pkg_mod_map.get(mod_name)
        if not mod:
            continue
        sa = mod.get("static_axioms") or {}
        pkg_axioms.extend(f"{mod_name}.{a}" for a in sa.get("axiom_declarations", []))
        pkg_mega += int(sa.get("megatheorem_tags", 0))
        pkg_sorry += int(sa.get("sorry_or_admit_tokens", 0))

    return {
        "paper_axiom_declarations": sorted(set(paper_axioms)),
        "package_closure_axiom_declarations": sorted(set(pkg_axioms)),
        "megatheorem_tags_in_paper": paper_mega,
        "megatheorem_corollary_tags_in_paper": paper_mega_cor,
        "megatheorem_tags_in_package_closure": pkg_mega,
        "sorry_or_admit_tokens_in_paper": paper_sorry,
        "sorry_or_admit_tokens_in_package_closure": pkg_sorry,
    }


def aggregate_axiom_ledger(*, verify_kernel: bool, kernel_audits: dict[str, dict], per_paper_reports: list[dict]) -> dict:
    if verify_kernel:
        foundation_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["core_axioms"]})
        declared_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["declared_assumption_axioms"]})
        untracked_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["untracked_or_sorry_axioms"]})
        unsafe_set = sorted({u for ka in kernel_audits.values() for u in ka["axioms"]["unsafe_dependencies"]})
        return {
            "verification_mode": "kernel_audited",
            "backend": "lean4",
            "foundation_axioms": foundation_set,
            "declared_assumption_axioms": declared_set,
            "untracked_or_sorry_axioms": untracked_set,
            "unsafe_dependencies": unsafe_set,
            "clean_kernel_axioms": not untracked_set and not unsafe_set,
            "unconditional_foundation_only": not untracked_set and not unsafe_set and not declared_set,
            "papers_with_declared_assumptions": sorted(
                pid for pid, ka in kernel_audits.items() if ka["axioms"]["declared_assumption_axioms"]
            ),
            "papers_with_untracked_or_sorry": sorted(
                pid for pid, ka in kernel_audits.items() if ka["axioms"]["untracked_or_sorry_axioms"]
            ),
        }
    return {
        "verification_mode": "static_source_only",
        "backend": "lean4",
        "papers_with_static_sorry_or_admit": sorted(
            r["paper_id"] for r in per_paper_reports
            if r["static_axioms"]["sorry_or_admit_tokens_in_paper"] > 0
            or r["static_axioms"]["sorry_or_admit_tokens_in_package_closure"] > 0
        ),
        "papers_with_megatheorem_tags": sorted(
            r["paper_id"] for r in per_paper_reports
            if r["static_axioms"]["megatheorem_tags_in_paper"] > 0
            or r["static_axioms"]["megatheorem_tags_in_package_closure"] > 0
        ),
        "static_axiom_declarations_in_used_package": sorted({
            ax for r in per_paper_reports for ax in r["static_axioms"]["package_closure_axiom_declarations"]
        }),
        "static_axiom_declarations_in_papers": sorted({
            ax for r in per_paper_reports for ax in r["static_axioms"]["paper_axiom_declarations"]
        }),
        "clean_kernel_axioms": None,
        "unconditional_foundation_only": None,
    }
