"""Shared stdlib-only helpers for the standalone compress-lean-proofs skill.

Design principle: zero dependency on MAAM, zero brittle self-hashing locks.
Soundness is enforced by Lean kernel verification (VerifyEquiv.lean), not by
freezing Python script hashes.
"""
from __future__ import annotations

import bz2
from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import zlib

SKILL_NAME = "compress-lean-proofs"
SKILL_VERSION = "0.2.0"
SKILL_ROOT = Path(__file__).resolve().parents[1]
LEAN_DIR = SKILL_ROOT / "lean"
VERIFY_EQUIV = LEAN_DIR / "VerifyEquiv.lean"
REFACTOR_SITES = LEAN_DIR / "RefactorSites.lean"
CORE_AXIOMS = ("propext", "Classical.choice", "Quot.sound")

_IMPORT_RE = re.compile(r"^\s*(?:public\s+)?import\s+([A-Za-z0-9_.'-]+)", re.MULTILINE)
_VERSION_RE = re.compile(r"version\s+(\d+)\.(\d+)\.(\d+)(?:-[A-Za-z0-9.]+)?")


class CompressionError(Exception):
    """Controlled failure inside the proof-compression pipeline."""


def canonical_json(value) -> bytes:
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_json(path: str | Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CompressionError(f"cannot read JSON {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise CompressionError(f"expected JSON object in {path}")
    return data


def write_json(path: str | Path, value, *, overwrite: bool = False) -> Path:
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if overwrite else "x"
    try:
        with dest.open(mode, encoding="utf-8") as handle:
            handle.write(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    except OSError as exc:
        raise CompressionError(f"cannot write JSON {dest}: {exc}") from exc
    return dest


def safe_inside(root: Path, rel_path: str) -> Path:
    if not isinstance(rel_path, str) or not rel_path.strip() or Path(rel_path).is_absolute():
        raise CompressionError(f"path must be relative: {rel_path!r}")
    root_resolved = root.resolve()
    candidate = (root_resolved / rel_path).resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise CompressionError(f"path escapes root {root_resolved}: {rel_path}") from exc
    return candidate


def module_to_relpath(module_name: str) -> Path:
    parts = module_name.split(".")
    if not parts or any(not part for part in parts):
        raise CompressionError(f"invalid module name: {module_name!r}")
    return Path(*parts).with_suffix(".lean")


def format_imports(modules: list[str] | tuple[str, ...]) -> str:
    return "".join(f"import {mod}\n" for mod in modules)


def scan_imports(source_text: str) -> list[str]:
    """Extract top-level Lean import module names in declaration order."""
    # Strip block comments roughly before scanning import lines.
    cleaned = re.sub(r"/-.*?-/", "", source_text, flags=re.DOTALL)
    imports: list[str] = []
    for line in cleaned.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        match = _IMPORT_RE.match(stripped)
        if match:
            mod = match.group(1)
            if mod not in imports:
                imports.append(mod)
        elif not stripped.startswith(("prelude", "module", "meta")):
            # Imports in Lean 4 appear only in the file header.
            break
    return imports


def topological_order(modules: list[str], deps_map: dict[str, list[str]]) -> list[str]:
    mod_set = set(modules)
    indegree = {m: 0 for m in modules}
    dependents: dict[str, list[str]] = {m: [] for m in modules}
    for mod in modules:
        for dep in deps_map.get(mod, ()):
            if dep in mod_set and dep != mod:
                indegree[mod] += 1
                dependents[dep].append(mod)
    queue = deque(sorted(m for m, deg in indegree.items() if deg == 0))
    ordered: list[str] = []
    while queue:
        node = queue.popleft()
        ordered.append(node)
        for user in sorted(dependents[node]):
            indegree[user] -= 1
            if indegree[user] == 0:
                queue.append(user)
    if len(ordered) != len(modules):
        raise CompressionError("cyclic module imports detected")
    return ordered


def _toolchain_to_elan_dir(toolchain_spec: str) -> str:
    return toolchain_spec.strip().replace("/", "--").replace(":", "---")


def resolve_lean(lean: str | None = None, *, project_root: Path | None = None) -> tuple[str, dict]:
    """Resolve a Lean executable and report its parsed semantic version."""
    env_override: dict[str, str] = {}
    executable: str | None = None

    if lean:
        candidate = Path(lean)
        if candidate.is_file():
            executable = str(candidate.resolve())
        else:
            executable = shutil.which(lean)
    elif project_root is not None:
        tc_file = Path(project_root) / "lean-toolchain"
        if tc_file.is_file():
            tc_spec = tc_file.read_text(encoding="utf-8").strip()
            if tc_spec:
                env_override["ELAN_TOOLCHAIN"] = tc_spec
                elan_bin = Path.home() / ".elan" / "toolchains" / _toolchain_to_elan_dir(tc_spec) / "bin" / "lean"
                if elan_bin.is_file():
                    executable = str(elan_bin)
    if executable is None:
        executable = shutil.which("lean")
    if executable is None:
        raise CompressionError(f"Lean executable not found: {lean or 'lean'}")

    exe_path = Path(executable).resolve()
    env = dict(os.environ, **env_override)
    env["PATH"] = str(exe_path.parent) + os.pathsep + env.get("PATH", "")
    proc = subprocess.run([executable, "--version"], env=env, capture_output=True, text=True, timeout=30, check=False)
    if proc.returncode != 0:
        raise CompressionError(f"Lean --version failed: {(proc.stdout + proc.stderr).strip()}")
    banner = (proc.stdout or proc.stderr).strip()
    match = _VERSION_RE.search(banner)
    semver = tuple(int(g) for g in match.groups()) if match else None

    prefix_proc = subprocess.run(
        [executable, "--print-prefix"], env=env, capture_output=True, text=True, timeout=30, check=False
    )
    sysroot = prefix_proc.stdout.strip() if prefix_proc.returncode == 0 and prefix_proc.stdout.strip() else None
    env_override["PATH"] = env["PATH"]
    if sysroot:
        env_override["LEAN_SYSROOT"] = sysroot
    if semver and "ELAN_TOOLCHAIN" not in env_override:
        env_override["ELAN_TOOLCHAIN"] = f"leanprover/lean4:v{semver[0]}.{semver[1]}.{semver[2]}"

    info = {
        "executable": executable,
        "banner": banner,
        "version": f"{semver[0]}.{semver[1]}.{semver[2]}" if semver else None,
        "semver": list(semver) if semver else None,
        "sysroot": sysroot,
        "supports_grind": bool(semver and semver >= (4, 22, 0)),
        "supports_unused_tactic_linter": bool(semver and semver >= (4, 10, 0)),
        "env_override": env_override,
    }
    return executable, info


def detect_lake_search_paths(project_root: Path | None) -> list[str]:
    """Discover existing .lake build lib directories without invoking lake."""
    if project_root is None:
        return []
    root = Path(project_root).resolve()
    paths: list[str] = []
    main_lib = root / ".lake" / "build" / "lib" / "lean"
    if main_lib.is_dir():
        paths.append(str(main_lib))
    pkgs_dir = root / ".lake" / "packages"
    if pkgs_dir.is_dir():
        for pkg in sorted(pkgs_dir.iterdir()):
            pkg_lib = pkg / ".lake" / "build" / "lib" / "lean"
            if pkg_lib.is_dir():
                paths.append(str(pkg_lib))
    return paths


def measure_payload(sources: dict[str, bytes]) -> dict:
    """Informational joint byte size metrics (never substitutes for MAAM evaluation)."""
    payload = canonical_json({name: blob.decode("utf-8") for name, blob in sources.items()})
    z_bytes = zlib.compress(payload, level=9, wbits=15)
    b_bytes = bz2.compress(payload, compresslevel=9)
    if zlib.decompress(z_bytes) != payload or bz2.decompress(b_bytes) != payload:
        raise CompressionError("joint compression roundtrip failed")
    return {
        "modules": sorted(sources),
        "source_utf8_bytes": sum(len(v) for v in sources.values()),
        "zlib_9_bytes": len(z_bytes),
        "bzip2_9_bytes": len(b_bytes),
        "payload_sha256": sha256_bytes(payload),
    }


def strategy_hints_for_version(lean_info: dict, *, has_mathlib: bool = False) -> list[dict]:
    """Return version-filtered refactoring strategy recommendations (Lean Refactor style)."""
    semver = tuple(lean_info["semver"]) if lean_info.get("semver") else None
    hints = [
        {
            "id": "dead_declarations",
            "tier": 1,
            "modes": ["compact", "modular", "fast"],
            "description": "Prune unreachable private/internal declarations reported by VerifyEquiv.lean.",
        },
        {
            "id": "redundant_imports",
            "tier": 1,
            "modes": ["compact", "modular", "fast"],
            "description": "Remove unused module imports to shrink closure and speed up compilation.",
        },
        {
            "id": "dead_have_and_compact",
            "tier": 1,
            "modes": ["compact", "modular", "fast"],
            "description": "Delete unused local have bindings and fold verbose have proofs into direct terms.",
        },
        {
            "id": "simpa_and_term_unwrap",
            "tier": 1,
            "modes": ["compact", "fast"],
            "description": "Apply verified simpa/exact/intro-merge local tactic simplifications.",
        },
        {
            "id": "cross_module_shared_lemmas",
            "tier": 2,
            "modes": ["compact", "modular"],
            "description": "Extract alpha-equivalent typed local have lemmas used across >=2 targets.",
        },
        {
            "id": "exact_and_simp_only",
            "tier": 3,
            "modes": ["compact", "modular", "fast"],
            "description": "Replace verbose proof blocks with exact? or lock down broad simp with simp? -> simp only [...].",
        },
    ]
    if semver is not None and semver >= (4, 22, 0):
        hints.append({
            "id": "grind_automation",
            "tier": 3,
            "modes": ["compact"],
            "min_lean": "4.22.0",
            "description": "Use native `grind` (congruence closure + E-matching + cutsat + Groebner) to collapse long algebraic/equational chains.",
        })
    if has_mathlib:
        hints.append({
            "id": "mathlib_automation_and_shake",
            "tier": 3,
            "modes": ["compact", "modular", "fast"],
            "description": "Try `omega`, `ring`, `aesop?`, `gcongr`, and `lake exe shake` / `#min_imports` where Mathlib is imported.",
        })
    return hints
