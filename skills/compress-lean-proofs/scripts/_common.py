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
import unicodedata
import zlib

SKILL_NAME = "compress-lean-proofs"
SKILL_VERSION = "0.4.2"
SKILL_ROOT = Path(__file__).resolve().parents[1]
LEAN_DIR = SKILL_ROOT / "lean"
VERIFY_EQUIV = LEAN_DIR / "VerifyEquiv.lean"
REFACTOR_SITES = LEAN_DIR / "RefactorSites.lean"
CORE_AXIOMS = ("propext", "Classical.choice", "Quot.sound")

_IMPORT_RE = re.compile(
    r"^\s*(?:(?:public|private|meta)\s+)*import(?:\s+all)?\s+([A-Za-z0-9_.'-]+)",
    re.MULTILINE,
)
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


_LAKE_ENV_CACHE: dict[tuple[str, str], list[str]] = {}
_LAKE_SRCDIR_TOML_RE = re.compile(r'^\s*srcDir\s*=\s*"([^"]+)"', re.MULTILINE)
_LAKE_SRCDIR_LEAN_RE = re.compile(r'srcDir\s*:=\s*"([^"]+)"')
_SAFE_LEAN_OPT_KEYS = {
    "autoImplicit",
    "relaxedAutoImplicit",
    "warn.sorry",
    "warningAsError",
    "weak.linter.flexible",
    "weak.linter.mathlibStandardSet",
    "weak.linter.sorryStatement",
    "weak.linter.structurePropField",
    "weak.linter.unusedVariables",
    "weak.linter.unusedTactic",
    "weak.linter.style.longLine",
}
STRICT_MATHLIB_LEAN_OPTS = [
    "-DautoImplicit=false",
    "-DrelaxedAutoImplicit=false",
    "-Dwarn.sorry=true",
    "-DwarningAsError=true",
    "-Dweak.linter.flexible=true",
    "-Dweak.linter.mathlibStandardSet=true",
    "-Dweak.linter.sorryStatement=true",
    "-Dweak.linter.structurePropField=true",
]


def detect_lake_lean_options(project_root: Path | None) -> list[str]:
    """Read safe linter/hygiene `-D...` flags from `[leanOptions]` in `lakefile.toml` if present."""
    if project_root is None:
        return []
    lake_root = find_lake_root(project_root)
    if lake_root is None:
        return []
    toml_file = lake_root / "lakefile.toml"
    if not toml_file.is_file():
        return []
    text = toml_file.read_text(encoding="utf-8", errors="ignore")
    in_opts = False
    flags: list[str] = []
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            in_opts = line == "[leanOptions]"
            continue
        if not in_opts or "=" not in line:
            continue
        key, val = (part.strip() for part in line.split("=", 1))
        if key in _SAFE_LEAN_OPT_KEYS and val in {"true", "false"}:
            flags.append(f"-D{key}={val}")
    return flags


def find_lake_root(start: Path | None) -> Path | None:
    """Walk upward from `start` to locate a Lake project root (lakefile.toml / lakefile.lean)."""
    if start is None:
        return None
    cur = Path(start).resolve()
    if cur.is_file():
        cur = cur.parent
    for directory in (cur, *cur.parents):
        if (directory / "lakefile.toml").is_file() or (directory / "lakefile.lean").is_file():
            return directory
    return None


def detect_lake_src_dirs(project_root: Path | None) -> list[Path]:
    """Return candidate Lean source roots for a standalone or Lake project (honoring srcDir)."""
    if project_root is None:
        return []
    root = Path(project_root).resolve()
    lake_root = find_lake_root(root)
    candidates: list[Path] = [root]
    if lake_root is not None:
        if lake_root not in candidates:
            candidates.append(lake_root)
        toml_file = lake_root / "lakefile.toml"
        lean_file = lake_root / "lakefile.lean"
        if toml_file.is_file():
            text = toml_file.read_text(encoding="utf-8", errors="ignore")
            for match in _LAKE_SRCDIR_TOML_RE.finditer(text):
                src_dir = (lake_root / match.group(1)).resolve()
                if src_dir.is_dir() and src_dir not in candidates:
                    candidates.append(src_dir)
        elif lean_file.is_file():
            text = lean_file.read_text(encoding="utf-8", errors="ignore")
            for match in _LAKE_SRCDIR_LEAN_RE.finditer(text):
                src_dir = (lake_root / match.group(1)).resolve()
                if src_dir.is_dir() and src_dir not in candidates:
                    candidates.append(src_dir)
    return candidates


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
        search_roots = [Path(project_root).resolve()]
        lake_root = find_lake_root(project_root)
        if lake_root is not None and lake_root not in search_roots:
            search_roots.append(lake_root)
        for tc_dir in search_roots:
            tc_file = tc_dir / "lean-toolchain"
            if tc_file.is_file():
                tc_spec = tc_file.read_text(encoding="utf-8").strip()
                if tc_spec:
                    env_override["ELAN_TOOLCHAIN"] = tc_spec
                    elan_bin = Path.home() / ".elan" / "toolchains" / _toolchain_to_elan_dir(tc_spec) / "bin" / "lean"
                    if elan_bin.is_file():
                        executable = str(elan_bin)
                    break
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


def _probe_lake_env_paths(lake_root: Path, *, lean_info: dict | None = None, timeout: float = 15.0) -> tuple[list[str], bool]:
    """Query `lake env printenv LEAN_PATH` once per (lake_root, lake_bin) and cache results."""
    lake_bin: str | None = None
    if lean_info and lean_info.get("executable"):
        sibling = Path(lean_info["executable"]).resolve().parent / "lake"
        if sibling.is_file():
            lake_bin = str(sibling)
    if lake_bin is None:
        lake_bin = shutil.which("lake")
    if lake_bin is None:
        return [], False

    cache_key = (str(lake_root), lake_bin)
    if cache_key in _LAKE_ENV_CACHE:
        return list(_LAKE_ENV_CACHE[cache_key]), True

    env = dict(os.environ)
    if lean_info and lean_info.get("env_override"):
        env.update(lean_info["env_override"])
    try:
        proc = subprocess.run(
            [lake_bin, "env", "printenv", "LEAN_PATH"],
            cwd=lake_root,
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        _LAKE_ENV_CACHE[cache_key] = []
        return [], False

    if proc.returncode != 0 or not proc.stdout.strip():
        _LAKE_ENV_CACHE[cache_key] = []
        return [], False

    found: list[str] = []
    for entry in proc.stdout.strip().split(os.pathsep):
        cleaned = entry.strip()
        if cleaned and Path(cleaned).is_dir() and cleaned not in found:
            found.append(cleaned)
    _LAKE_ENV_CACHE[cache_key] = found
    return list(found), True


def detect_lake_search_paths(
    project_root: Path | None,
    *,
    lean_info: dict | None = None,
    use_lake_env: bool = True,
    lake_timeout: float = 15.0,
) -> list[str]:
    """Discover Lake `.olean` search paths via `lake-manifest.json`, `.lake/`, and cached `lake env`."""
    if project_root is None:
        return []
    root = Path(project_root).resolve()
    lake_root = find_lake_root(root) or root
    paths: list[str] = []

    def _add(p: Path) -> None:
        if p.is_dir():
            s = str(p.resolve())
            if s not in paths:
                paths.append(s)

    if use_lake_env and ((lake_root / "lakefile.toml").is_file() or (lake_root / "lakefile.lean").is_file()):
        env_paths, _ = _probe_lake_env_paths(lake_root, lean_info=lean_info, timeout=lake_timeout)
        for ep in env_paths:
            if ep not in paths:
                paths.append(ep)

    _add(lake_root / ".lake" / "build" / "lib" / "lean")

    packages_dir = lake_root / ".lake" / "packages"
    manifest_file = lake_root / "lake-manifest.json"
    if manifest_file.is_file():
        try:
            manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
            if isinstance(manifest, dict):
                if isinstance(manifest.get("packagesDir"), str) and manifest["packagesDir"].strip():
                    packages_dir = (lake_root / manifest["packagesDir"]).resolve()
                for pkg in manifest.get("packages", []):
                    if isinstance(pkg, dict) and pkg.get("type") == "path" and isinstance(pkg.get("dir"), str):
                        dep_root = (lake_root / pkg["dir"]).resolve()
                        _add(dep_root / ".lake" / "build" / "lib" / "lean")
                        _add(dep_root)
        except (OSError, ValueError):
            pass

    if packages_dir.is_dir():
        for pkg in sorted(packages_dir.iterdir()):
            _add(pkg / ".lake" / "build" / "lib" / "lean")
    return paths


def inspect_lake_project(
    project_root: Path | None,
    *,
    lean_info: dict | None = None,
    use_lake_env: bool = True,
) -> dict:
    """Summarize detected Lake project configuration for receipt provenance."""
    lake_root = find_lake_root(project_root)
    if lake_root is None:
        return {"detected": False, "lake_root": None, "config_file": None, "src_dirs": [], "search_paths": []}
    cfg = "lakefile.toml" if (lake_root / "lakefile.toml").is_file() else "lakefile.lean"
    search_paths = detect_lake_search_paths(lake_root, lean_info=lean_info, use_lake_env=use_lake_env)
    return {
        "detected": True,
        "lake_root": str(lake_root),
        "config_file": cfg,
        "src_dirs": [str(p) for p in detect_lake_src_dirs(project_root)],
        "search_paths": search_paths,
        "use_lake_env": use_lake_env,
    }


def strip_lean_comments(source_text: str) -> str:
    """Remove Lean `--` line comments and nested `/- ... -/` block comments while preserving strings."""
    out: list[str] = []
    i = 0
    n = len(source_text)
    block_depth = 0
    in_string = False
    while i < n:
        ch = source_text[i]
        nxt = source_text[i + 1] if i + 1 < n else ""
        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1
                i += 2
            else:
                if ch == "\n":
                    out.append("\n")
                i += 1
        elif in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
            elif ch == '"':
                in_string = False
                i += 1
            else:
                i += 1
        else:
            if ch == '"':
                in_string = True
                out.append(ch)
                i += 1
            elif ch == "/" and nxt == "-":
                block_depth = 1
                i += 2
            elif ch == "-" and nxt == "-":
                i += 2
                while i < n and source_text[i] != "\n":
                    i += 1
            else:
                out.append(ch)
                i += 1
    lines = [line.rstrip() for line in "".join(out).splitlines() if line.strip()]
    return ("\n".join(lines) + "\n") if lines else ""


def count_docstrings(source_text: str) -> int:
    """Count declaration docstrings (`/-- ... -/`) outside strings and nested comments."""
    count = 0
    i = 0
    n = len(source_text)
    block_depth = 0
    in_string = False
    while i < n:
        ch = source_text[i]
        nxt = source_text[i + 1] if i + 1 < n else ""
        nxt2 = source_text[i + 2] if i + 2 < n else ""
        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1
                i += 2
            else:
                i += 1
        elif in_string:
            if ch == "\\" and i + 1 < n:
                i += 2
            elif ch == '"':
                in_string = False
                i += 1
            else:
                i += 1
        else:
            if ch == '"':
                in_string = True
                i += 1
            elif ch == "/" and nxt == "-":
                if nxt2 == "-":
                    count += 1
                    block_depth = 1
                    i += 3
                else:
                    block_depth = 1
                    i += 2
            elif ch == "-" and nxt == "-":
                i += 2
                while i < n and source_text[i] != "\n":
                    i += 1
            else:
                i += 1
    return count


def measure_code_only(sources: dict[str, bytes]) -> dict:
    """Measure comment-stripped source bytes, joint zlib-9/bzip2-9 bytes, and docstring count."""
    stripped: dict[str, str] = {}
    docstrings = 0
    for name, blob in sources.items():
        text = blob.decode("utf-8", errors="replace")
        stripped[name] = strip_lean_comments(text)
        docstrings += count_docstrings(text)
    payload = canonical_json(stripped)
    z_bytes = zlib.compress(payload, level=9, wbits=15)
    b_bytes = bz2.compress(payload, compresslevel=9)
    return {
        "code_only_utf8_bytes": sum(len(v.encode("utf-8")) for v in stripped.values()),
        "code_only_zlib_9_bytes": len(z_bytes),
        "code_only_bzip2_9_bytes": len(b_bytes),
        "docstring_count": docstrings,
    }


_HEADER_MODIFIERS = frozenset({"public", "private", "meta"})
_MULTI_CHAR_TOKENS = (
    "...",
    "<->",
    ":=",
    "=>",
    "->",
    "<-",
    "<=",
    ">=",
    "==",
    "!=",
    "&&",
    "||",
    "::",
    "++",
    "|>",
    "<|",
    "..",
    "#[",
    "@[",
    "|]",
    "![",
)


def _is_ident_start(ch: str) -> bool:
    if ch == "_" or ch == "«":
        return True
    if ch == "λ":
        return False
    return unicodedata.category(ch) in ("Lu", "Ll", "Lt", "Lm", "Lo")


def _is_ident_part(ch: str) -> bool:
    if ch in ("_", "'", "?", "!"):
        return True
    if ch == "λ":
        return False
    return unicodedata.category(ch) in ("Lu", "Ll", "Lt", "Lm", "Lo", "Nd", "Nl", "No", "Mn", "Mc")


def tokenize_lean_source(text: str) -> list[str]:
    """Tokenize Lean 4 source into syntax tokens, stripping comments, docstrings, and whitespace."""
    tokens: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "-" and i + 1 < n and text[i + 1] == "-":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "-":
            depth = 1
            i += 2
            while i < n and depth > 0:
                if text[i] == "/" and i + 1 < n and text[i + 1] == "-":
                    depth += 1
                    i += 2
                elif text[i] == "-" and i + 1 < n and text[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            continue
        if ch in ("s", "m", "f") and i + 2 < n and text[i + 1] == "!" and text[i + 2] == '"':
            tokens.append(text[i : i + 2])
            i += 3
            seg_start = i - 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                elif text[i] == '"':
                    i += 1
                    tokens.append(text[seg_start:i])
                    break
                elif text[i] == "{":
                    tokens.append(text[seg_start : i + 1])
                    i += 1
                    brace_depth = 1
                    expr_start = i
                    while i < n and brace_depth > 0:
                        if text[i] == '"':
                            i += 1
                            while i < n:
                                if text[i] == "\\" and i + 1 < n:
                                    i += 2
                                elif text[i] == '"':
                                    i += 1
                                    break
                                else:
                                    i += 1
                        elif text[i] == "{":
                            brace_depth += 1
                            i += 1
                        elif text[i] == "}":
                            brace_depth -= 1
                            if brace_depth == 0:
                                tokens.extend(tokenize_lean_source(text[expr_start:i]))
                                i += 1
                                seg_start = i - 1
                                break
                            i += 1
                        else:
                            i += 1
                else:
                    i += 1
            else:
                tokens.append(text[seg_start:i])
            continue
        if ch == "r" and i + 1 < n and text[i + 1] == "#":
            j = i + 1
            while j < n and text[j] == "#":
                j += 1
            if j < n and text[j] == '"':
                hashes = j - (i + 1)
                start = i
                i = j + 1
                end_marker = '"' + ("#" * hashes)
                end_pos = text.find(end_marker, i)
                i = n if end_pos == -1 else end_pos + len(end_marker)
                tokens.append(text[start:i])
                continue
        if ch == '"':
            start = i
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    i += 2
                elif text[i] == '"':
                    i += 1
                    break
                else:
                    i += 1
            tokens.append(text[start:i])
            continue
        if ch == "'" and i + 2 < n:
            if text[i + 1] == "\\" and i + 3 < n and text[i + 3] == "'":
                tokens.append(text[i : i + 4])
                i += 4
                continue
            if text[i + 1] != "'" and text[i + 1] != "\n" and text[i + 2] == "'":
                tokens.append(text[i : i + 3])
                i += 3
                continue
        if ch.isdigit():
            start = i
            if ch == "0" and i + 1 < n and text[i + 1] in ("x", "X", "b", "B", "o", "O"):
                i += 2
                while i < n and (text[i].isalnum() or text[i] == "_"):
                    i += 1
            else:
                i += 1
                while i < n and (text[i].isdigit() or text[i] == "_"):
                    i += 1
                if i + 1 < n and text[i] == "." and text[i + 1].isdigit():
                    i += 2
                    while i < n and (text[i].isdigit() or text[i] == "_"):
                        i += 1
            tokens.append(text[start:i])
            continue
        if _is_ident_start(ch):
            start = i
            while i < n:
                if text[i] == "«":
                    close = text.find("»", i + 1)
                    i = n if close == -1 else close + 1
                elif _is_ident_start(text[i]):
                    i += 1
                    while i < n and _is_ident_part(text[i]):
                        i += 1
                else:
                    break
                if i + 1 < n and text[i] == "." and _is_ident_start(text[i + 1]):
                    i += 1
                    continue
                break
            tokens.append(text[start:i])
            continue
        matched_multi = None
        for op in _MULTI_CHAR_TOKENS:
            if text.startswith(op, i):
                matched_multi = op
                break
        if matched_multi is not None:
            tokens.append(matched_multi)
            i += len(matched_multi)
            continue
        tokens.append(ch)
        i += 1
    return tokens


def split_header_and_code_tokens(tokens: list[str]) -> tuple[list[str], list[str]]:
    """Split Lean 4 module header tokens (`module`, `prelude`, `import ...`) from code tokens."""
    idx = 0
    n = len(tokens)
    if idx < n and tokens[idx] == "module":
        idx += 1
    if idx < n and tokens[idx] == "prelude":
        idx += 1
    while idx < n:
        scan = idx
        while scan < n and tokens[scan] in _HEADER_MODIFIERS:
            scan += 1
        if scan < n and tokens[scan] == "import":
            scan += 1
            if scan < n and tokens[scan] == "all":
                scan += 1
            if scan < n:
                scan += 1
            idx = scan
            continue
        break
    return tokens[:idx], tokens[idx:]


def count_lean_module_tokens(text: str) -> dict:
    """Count header tokens and non-header Lean syntax code tokens for a single module."""
    all_tokens = tokenize_lean_source(text)
    header, code = split_header_and_code_tokens(all_tokens)
    return {
        "backend": "lean4",
        "measurement_basis": "lean4-syntax-v1",
        "module_syntax_tokens": len(code),
        "header_tokens": len(header),
        "total_source_tokens": len(all_tokens),
    }


def measure_payload(sources: dict[str, bytes]) -> dict:
    """Informational joint byte size and structural syntax-token metrics."""
    decoded = {name: blob.decode("utf-8") for name, blob in sources.items()}
    payload = canonical_json(decoded)
    z_bytes = zlib.compress(payload, level=9, wbits=15)
    b_bytes = bz2.compress(payload, compresslevel=9)
    if zlib.decompress(z_bytes) != payload or bz2.decompress(b_bytes) != payload:
        raise CompressionError("joint compression roundtrip failed")
    code_only = measure_code_only(sources)
    by_mod_tok: dict[str, dict] = {}
    mod_code_tok = 0
    mod_hdr_tok = 0
    for name in sorted(decoded):
        c = count_lean_module_tokens(decoded[name])
        by_mod_tok[name] = c
        mod_code_tok += c["module_syntax_tokens"]
        mod_hdr_tok += c["header_tokens"]
    return {
        "backend": "lean4",
        "measurement_basis": "lean4-syntax-v1",
        "modules": sorted(sources),
        "module_syntax_tokens": mod_code_tok,
        "header_tokens": mod_hdr_tok,
        "by_module_syntax_tokens": by_mod_tok,
        "source_utf8_bytes": sum(len(v) for v in sources.values()),
        "zlib_9_bytes": len(z_bytes),
        "bzip2_9_bytes": len(b_bytes),
        "code_only_utf8_bytes": code_only["code_only_utf8_bytes"],
        "code_only_zlib_9_bytes": code_only["code_only_zlib_9_bytes"],
        "code_only_bzip2_9_bytes": code_only["code_only_bzip2_9_bytes"],
        "docstring_count": code_only["docstring_count"],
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
