"""Lean kernel dependency auditing and stratified axiom summaries for external Lake repositories."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from .common import CORE_AXIOMS, KERNEL_AUDITOR, read_object
from .corpus import CorpusError
from .external_discovery import topological_order
from .lake_project import resolve_lean_search_paths, toolchain_sysroot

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

        if compile_in_temp:
            needed_pkg = paper.get("package_import_closure", [])
            needed_paper = sorted(paper_mods)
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
            for mod in compile_order:
                rel = Path(*mod.split("."))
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
                if proc.returncode != 0:
                    raise CorpusError(
                        f"Lean compilation failed for {pid}:{mod}:\n{(proc.stdout + proc.stderr)[-4000:]}"
                    )

        audit_in = work / "external-audit-input.json"
        audit_out = work / "external-audit-output.json"
        cfg = {
            "moduleNames": sorted(paper_mods),
            "packagePrefixes": pkg["prefixes"],
            "paperPrefixes": paper_prefixes,
            "allowedCoreAxioms": policy.get("core_axioms", list(CORE_AXIOMS)),
            "declaredAssumptionAxioms": policy.get("declared_assumption_axioms", []),
            "declaredAssumptionPrefixes": policy.get("declared_assumption_prefixes", []),
        }
        audit_in.write_text(json.dumps(cfg), encoding="utf-8")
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
        if proc.returncode != 0 or not audit_out.is_file():
            raise CorpusError(
                f"KernelAudit.lean failed for {pid}:\n{(proc.stdout + proc.stderr)[-4000:]}"
            )
        audit = read_object(audit_out)
        audit["toolchain_banner"] = version_str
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


def aggregate_axiom_ledger(*, verify_lean: bool, kernel_audits: dict[str, dict], per_paper_reports: list[dict]) -> dict:
    if verify_lean:
        core_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["core_axioms"]})
        declared_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["declared_assumption_axioms"]})
        untracked_set = sorted({a for ka in kernel_audits.values() for a in ka["axioms"]["untracked_or_sorry_axioms"]})
        unsafe_set = sorted({u for ka in kernel_audits.values() for u in ka["axioms"]["unsafe_dependencies"]})
        return {
            "verification_mode": "lean_kernel_audited",
            "core_axioms": core_set,
            "declared_assumption_axioms": declared_set,
            "untracked_or_sorry_axioms": untracked_set,
            "unsafe_dependencies": unsafe_set,
            "clean_kernel_axioms": not untracked_set and not unsafe_set,
            "unconditional_core_only": not untracked_set and not unsafe_set and not declared_set,
            "papers_with_declared_assumptions": sorted(
                pid for pid, ka in kernel_audits.items() if ka["axioms"]["declared_assumption_axioms"]
            ),
            "papers_with_untracked_or_sorry": sorted(
                pid for pid, ka in kernel_audits.items() if ka["axioms"]["untracked_or_sorry_axioms"]
            ),
        }
    return {
        "verification_mode": "static_source_only",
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
        "unconditional_core_only": None,
    }
