"""Palomar / leanprover/comparator repository adapter for MAAM v2.1.

Maps a single Palomar-formatted Lean 4 submission repository (`Challenge.lean`,
`Solution.lean`, `comparator.json`, optional `formalization.yaml`) into:
1. A structured inspection record with module-level syntax token counts and SHA-256
   fingerprints;
2. A MAAM cross-paper cohort `paper` entry compatible with `maam.external_accounting`
   (without replacing MAAM's own shared-package manifest);
3. An optional external invocation wrapper for the `leanprover/comparator` / `NanoDa`
   verifier binary when installed on PATH.
"""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import time

from ...common import digest, inside, read_object
from ...corpus import CorpusError
from .discovery import package_transitive_closure
from .project import (
    git_head_commit,
    read_formalization_metadata,
    read_lake_config,
    read_toolchain,
    scan_lean_modules,
)
from .tokenizer import FOUNDATION_AXIOMS, SYNTAX_MEASUREMENT_BASIS, tokenize_lean_module

PALOMAR_ADAPTER_SCHEMA_VERSION = 1


def _resolve_module_file(root: Path, module_name: str) -> Path | None:
    rel = Path(*module_name.split(".")).with_suffix(".lean")
    try:
        candidate = inside(root, rel.as_posix(), module_name)
    except CorpusError:
        return None
    return candidate if candidate.is_file() else None


def _parse_comparator_config(root: Path) -> tuple[dict, str, Path] | tuple[None, None, None]:
    cfg_path = root / "comparator.json"
    if not cfg_path.is_file():
        return None, None, None
    raw = cfg_path.read_bytes()
    data = read_object(cfg_path)
    challenge_mod = data.get("challenge_module") or data.get("challenge") or "Challenge"
    solution_mod = data.get("solution_module") or data.get("solution") or "Solution"
    if not isinstance(challenge_mod, str) or not challenge_mod.strip():
        raise CorpusError("comparator.json challenge_module must be a nonempty string")
    if not isinstance(solution_mod, str) or not solution_mod.strip():
        raise CorpusError("comparator.json solution_module must be a nonempty string")
    theorems = data.get("theorem_names")
    if theorems is None:
        theorems = data.get("theorems")
    if theorems is not None:
        if not isinstance(theorems, list) or any(not isinstance(t, str) or not t.strip() for t in theorems):
            raise CorpusError("comparator.json theorem_names/theorems must be a list of nonempty strings")
    axioms = data.get("permitted_axioms")
    if axioms is None:
        axioms = data.get("axioms")
    if axioms is not None:
        if not isinstance(axioms, list) or any(not isinstance(a, str) or not a.strip() for a in axioms):
            raise CorpusError("comparator.json permitted_axioms/axioms must be a list of nonempty strings")
    normalized = {
        "challenge_module": challenge_mod.strip(),
        "solution_module": solution_mod.strip(),
        "theorem_names": list(theorems) if theorems is not None else [],
        "permitted_axioms": list(axioms) if axioms is not None else list(FOUNDATION_AXIOMS),
        "enable_nanoda": bool(data.get("enable_nanoda", data.get("use_nanoda", False))),
        "raw": data,
    }
    return normalized, digest(raw), cfg_path


def inspect_palomar_repo(repo_root: str | Path) -> dict:
    """Inspect a Palomar repository layout and compute structural token accounting."""
    root = Path(repo_root).resolve()
    if not root.is_dir():
        raise CorpusError(f"Palomar repository root does not exist: {root}")

    comp_cfg, comp_sha, comp_path = _parse_comparator_config(root)
    challenge_mod = comp_cfg["challenge_module"] if comp_cfg else "Challenge"
    solution_mod = comp_cfg["solution_module"] if comp_cfg else "Solution"

    challenge_file = _resolve_module_file(root, challenge_mod)
    solution_file = _resolve_module_file(root, solution_mod)
    if comp_cfg is not None:
        if challenge_file is None:
            raise CorpusError(f"Palomar challenge module file missing: {challenge_mod}")
        if solution_file is None:
            raise CorpusError(f"Palomar solution module file missing: {solution_mod}")
    elif challenge_file is None and solution_file is None:
        raise CorpusError(
            f"not a recognized Palomar repository (missing comparator.json and Challenge/Solution .lean): {root}"
        )

    lake = read_lake_config(root)
    toolchain = read_toolchain(root)
    formalization = read_formalization_metadata(root)
    all_mods = scan_lean_modules(root, include_source_bytes=True)

    module_rows = []
    challenge_tokens = None
    solution_tokens = None
    total_code_tokens = 0
    for mod_name, info in sorted(all_mods.items()):
        text = info["source_bytes"].decode("utf-8")
        tok = tokenize_lean_module(text)
        total_code_tokens += tok.module_syntax_tokens
        role = (
            "challenge" if mod_name == challenge_mod
            else "solution" if mod_name == solution_mod
            else "auxiliary"
        )
        if role == "challenge":
            challenge_tokens = tok.module_syntax_tokens
        elif role == "solution":
            solution_tokens = tok.module_syntax_tokens
        module_rows.append({
            "module": mod_name,
            "role": role,
            "path": info["path"],
            "relative_path": info["relative_path"],
            "sha256": info["sha256"],
            "utf8_bytes": info["utf8_bytes"],
            "module_syntax_tokens": tok.module_syntax_tokens,
            "header_tokens": tok.header_tokens,
            "imports": info["imports"],
            "static_axioms": info["static_axioms"],
        })

    return {
        "schema_version": PALOMAR_ADAPTER_SCHEMA_VERSION,
        "backend": "lean4",
        "measurement_basis": SYNTAX_MEASUREMENT_BASIS,
        "format": "palomar_submission",
        "root": str(root),
        "git_commit": git_head_commit(root),
        "toolchain": toolchain,
        "lake_config": lake,
        "formalization_metadata": formalization,
        "comparator_config_path": str(comp_path) if comp_path else None,
        "comparator_config_sha256": comp_sha,
        "comparator_config": comp_cfg,
        "challenge_module": challenge_mod if challenge_file else None,
        "solution_module": solution_mod if solution_file else None,
        "structural_summary": {
            "module_count": len(module_rows),
            "total_module_syntax_tokens": total_code_tokens,
            "challenge_syntax_tokens": challenge_tokens,
            "solution_syntax_tokens": solution_tokens,
            "solution_and_auxiliary_syntax_tokens": (
                total_code_tokens - (challenge_tokens or 0)
            ),
        },
        "modules": module_rows,
    }


def palomar_repo_to_cohort_paper(
    repo_root: str | Path,
    *,
    paper_id: str | None = None,
    package_prefixes: list[str] | tuple[str, ...] | None = None,
    package_modules_map: dict[str, dict] | None = None,
    include_challenge_module: bool = False,
) -> dict:
    """Convert a single Palomar repository into a MAAM cross-paper cohort `paper` entry.

    By default (`include_challenge_module=False`), `Challenge.lean` (the frozen problem
    specification containing `sorry` placeholders) is kept in `palomar` metadata and excluded
    from the scored solution `modules` unless another non-challenge module explicitly imports it.
    """
    info = inspect_palomar_repo(repo_root)
    root = Path(info["root"])
    pkg_prefixes = tuple(package_prefixes or ())
    pkg_mods = package_modules_map or {}

    if paper_id is None:
        fmeta = (info.get("formalization_metadata") or {}).get("parsed") or {}
        if isinstance(fmeta.get("paper"), dict) and isinstance(fmeta["paper"].get("id"), str):
            paper_id = fmeta["paper"]["id"].strip()
        else:
            paper_id = root.name

    challenge_mod = info["challenge_module"]
    non_challenge_imports = {
        imp
        for m in info["modules"]
        if m["module"] != challenge_mod
        for imp in m["imports"]
    }
    keep_challenge = include_challenge_module or (
        challenge_mod is not None and challenge_mod in non_challenge_imports
    )
    selected_modules = [
        m for m in info["modules"]
        if keep_challenge or m["module"] != challenge_mod
    ]
    if not selected_modules:
        selected_modules = list(info["modules"])

    paper_mod_names = {m["module"] for m in selected_modules}
    all_imports = [imp for m in selected_modules for imp in m["imports"]]

    def _matches_pkg(mod: str) -> bool:
        return any(mod == p or mod.startswith(p + ".") for p in pkg_prefixes)

    direct_pkg = sorted({imp for imp in all_imports if imp in pkg_mods or (pkg_prefixes and _matches_pkg(imp))})
    if pkg_mods:
        pkg_closure = package_transitive_closure(
            [m for m in direct_pkg if m in pkg_mods],
            {m: {"imports": pkg_mods[m]["imports"]} for m in pkg_mods},
        )
    else:
        pkg_closure = list(direct_pkg)

    ext_bg = sorted({
        imp for imp in all_imports
        if imp not in paper_mod_names and imp not in set(direct_pkg)
    })

    modules_for_manifest = [
        {
            "module": m["module"],
            "path": m["relative_path"],
            "sha256": m["sha256"],
            "utf8_bytes": m["utf8_bytes"],
            "imports": m["imports"],
            "static_axioms": m["static_axioms"],
        }
        for m in selected_modules
    ]

    return {
        "paper_id": paper_id,
        "root": info["root"],
        "git_commit": info["git_commit"],
        "toolchain": info["toolchain"],
        "lake_config": info["lake_config"],
        "formalization_metadata": info["formalization_metadata"],
        "modules": modules_for_manifest,
        "direct_package_imports": direct_pkg,
        "package_import_closure": pkg_closure,
        "external_background_imports": ext_bg,
        "baseline": None,
        "palomar": {
            "comparator_config_path": info["comparator_config_path"],
            "comparator_config_sha256": info["comparator_config_sha256"],
            "challenge_module": info["challenge_module"],
            "solution_module": info["solution_module"],
            "theorem_names": (info["comparator_config"] or {}).get("theorem_names", []),
            "permitted_axioms": (info["comparator_config"] or {}).get("permitted_axioms", list(FOUNDATION_AXIOMS)),
            "enable_nanoda": bool((info["comparator_config"] or {}).get("enable_nanoda", False)),
            "structural_summary": info["structural_summary"],
        },
    }


def run_comparator_check(
    repo_root: str | Path,
    *,
    comparator_bin: str = "comparator",
    timeout: int = 300,
) -> dict:
    """Optionally invoke external `leanprover/comparator` on a Palomar repository.

    Never claims verification when the external binary or `comparator.json` is absent.
    """
    root = Path(repo_root).resolve()
    cfg_path = root / "comparator.json"
    if not cfg_path.is_file():
        return {
            "status": "comparator_config_missing",
            "comparator_executed": False,
            "verified": None,
            "error": f"comparator.json not found in {root}",
        }
    exe = shutil.which(comparator_bin)
    if exe is None:
        candidate = Path(comparator_bin)
        if candidate.is_file():
            exe = str(candidate.resolve())
    if exe is None:
        return {
            "status": "comparator_unavailable",
            "comparator_executed": False,
            "verified": None,
            "comparator_bin": comparator_bin,
            "error": f"external comparator executable not found on PATH: {comparator_bin}",
        }
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [exe, str(cfg_path)],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "status": "comparator_timeout",
            "comparator_executed": True,
            "verified": False,
            "elapsed_seconds": round(time.perf_counter() - t0, 6),
            "error": f"comparator timed out after {timeout}s",
        }
    elapsed = round(time.perf_counter() - t0, 6)
    return {
        "status": "comparator_verified" if proc.returncode == 0 else "comparator_failed",
        "comparator_executed": True,
        "verified": proc.returncode == 0,
        "returncode": proc.returncode,
        "elapsed_seconds": elapsed,
        "stdout_tail": proc.stdout[-2000:],
        "stderr_tail": proc.stderr[-2000:],
        "scope": "external_comparator_delegation_not_fingerprinted",
    }
