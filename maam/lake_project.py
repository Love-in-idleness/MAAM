"""Generic Lean 4 / Lake repository discovery and metadata adapters.

Supports standalone Lake repositories (e.g., PaperLib, formal-quantum-computation,
formal-conjectures) as well as multi-project period repositories (e.g.,
google-deepmind/formal-papers-*) without hardcoding Mathlib or Lean 4.24.0.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import pwd
import re
import subprocess
import tomllib

from .common import digest
from .corpus import CorpusError

IGNORED_DIRS = frozenset({".git", ".lake", "build", ".elan", "__pycache__", "node_modules"})
IMPORT_RE = re.compile(
    r"^\s*(?:(?:public|private|meta)\s+)*import(?:\s+all)?\s+([A-Za-z_][A-Za-z0-9_'.]*)",
    re.MULTILINE,
)
AXIOM_DECL_RE = re.compile(
    r"^\s*(?:@\[[^\]]*\]\s*)*(?:(?:private|protected|local|noncomputable|unsafe)\s+)*axiom\s+([A-Za-z_][A-Za-z0-9_'.]*)",
    re.MULTILINE,
)
MEGATHEOREM_ATTR_RE = re.compile(r"@\[[^\]]*\bmegatheorem\b[^\]]*\]")
MEGATHEOREM_COROLLARY_ATTR_RE = re.compile(r"@\[[^\]]*\bmegatheorem_corollary\b[^\]]*\]")
SORRY_TOKEN_RE = re.compile(r"\b(?:sorry|admit)\b")


def parse_toolchain_spec(raw: str) -> dict:
    """Parse a lean-toolchain string into normalized version and elan directory name."""
    spec = raw.strip()
    if not spec:
        raise CorpusError("lean-toolchain file is empty")
    match = re.search(r"v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$", spec)
    version = match.group(1) if match else spec
    elan_dir = spec.replace("/", "--").replace(":", "---")
    return {
        "raw": spec,
        "version": version,
        "elan_dir": elan_dir,
    }


def toolchain_sysroot(toolchain_spec: str) -> Path:
    """Resolve the local elan sysroot directory for a pinned Lean toolchain."""
    parsed = parse_toolchain_spec(toolchain_spec)
    elan_home = os.environ.get("ELAN_HOME")
    base = Path(elan_home) if elan_home else Path(pwd.getpwuid(os.getuid()).pw_dir) / ".elan"
    return base / "toolchains" / parsed["elan_dir"]


def read_toolchain(project_root: str | Path) -> dict | None:
    """Read lean-toolchain from a project root if present."""
    root = Path(project_root).resolve()
    path = root / "lean-toolchain"
    if not path.is_file():
        return None
    raw_bytes = path.read_bytes()
    info = parse_toolchain_spec(raw_bytes.decode("utf-8"))
    info["path"] = str(path)
    info["sha256"] = digest(raw_bytes)
    return info


def git_head_commit(root: str | Path) -> str | None:
    """Return the Git HEAD commit SHA if root is inside a Git repository."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=Path(root).resolve(),
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        commit = proc.stdout.strip()
        if proc.returncode == 0 and re.fullmatch(r"[0-9a-f]{40}", commit):
            return commit
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def read_lake_config(project_root: str | Path) -> dict:
    """Inspect lakefile.toml / lakefile.lean and lake-manifest.json for a Lean 4 project."""
    root = Path(project_root).resolve()
    toml_path = root / "lakefile.toml"
    lean_path = root / "lakefile.lean"
    manifest_path = root / "lake-manifest.json"
    result: dict = {
        "project_root": str(root),
        "config_format": None,
        "config_sha256": None,
        "package_name": root.name,
        "lean_libs": [],
        "requires": [],
        "manifest": None,
        "manifest_sha256": None,
    }
    if toml_path.is_file():
        raw = toml_path.read_bytes()
        try:
            data = tomllib.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
            raise CorpusError(f"invalid lakefile.toml in {root}: {exc}") from exc
        result["config_format"] = "toml"
        result["config_sha256"] = digest(raw)
        if isinstance(data.get("name"), str) and data["name"].strip():
            result["package_name"] = data["name"].strip()
        libs = []
        for lib in data.get("lean_lib", []):
            if isinstance(lib, dict) and isinstance(lib.get("name"), str):
                libs.append({
                    "name": lib["name"],
                    "srcDir": lib.get("srcDir", "."),
                    "roots": lib.get("roots"),
                    "globs": lib.get("globs"),
                })
        result["lean_libs"] = libs
        reqs = []
        for req in data.get("require", []):
            if isinstance(req, dict) and isinstance(req.get("name"), str):
                reqs.append({
                    "name": req["name"],
                    "git": req.get("git"),
                    "path": req.get("path"),
                    "rev": req.get("rev"),
                    "scope": req.get("scope"),
                })
        result["requires"] = reqs
    elif lean_path.is_file():
        raw = lean_path.read_bytes()
        text = raw.decode("utf-8", errors="replace")
        result["config_format"] = "lean"
        result["config_sha256"] = digest(raw)
        pkg_match = re.search(r"^\s*package\s+«?([A-Za-z0-9_.-]+)»?", text, re.MULTILINE)
        if pkg_match:
            result["package_name"] = pkg_match.group(1)
        result["lean_libs"] = [
            {"name": m.group(1), "srcDir": "."}
            for m in re.finditer(r"^\s*lean_lib\s+«?([A-Za-z0-9_.-]+)»?", text, re.MULTILINE)
        ]
    if manifest_path.is_file():
        raw = manifest_path.read_bytes()
        try:
            manifest = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise CorpusError(f"invalid lake-manifest.json in {root}: {exc}") from exc
        result["manifest_sha256"] = digest(raw)
        packages = []
        if isinstance(manifest, dict) and isinstance(manifest.get("packages"), list):
            for pkg in manifest["packages"]:
                if isinstance(pkg, dict):
                    packages.append({
                        "name": pkg.get("name"),
                        "type": pkg.get("type"),
                        "url": pkg.get("url"),
                        "rev": pkg.get("rev"),
                        "dir": pkg.get("dir"),
                        "inputRev": pkg.get("inputRev"),
                    })
        result["manifest"] = {
            "version": manifest.get("version") if isinstance(manifest, dict) else None,
            "packagesDir": manifest.get("packagesDir") if isinstance(manifest, dict) else None,
            "packages": packages,
        }
    return result


def _parse_yaml_scalar(value: str):
    v = value.strip()
    if not v or v in {"null", "~", "Null", "NULL"}:
        return None
    if v in {"true", "True", "TRUE"}:
        return True
    if v in {"false", "False", "FALSE"}:
        return False
    if (v.startswith('"') and v.endswith('"') and len(v) >= 2) or (
        v.startswith("'") and v.endswith("'") and len(v) >= 2
    ):
        return v[1:-1]
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_parse_yaml_scalar(item) for item in inner.split(",")]
    return v


def read_formalization_metadata(project_root: str | Path) -> dict | None:
    """Read optional formalization.yaml (e.g., google-deepmind/formal-papers metadata)."""
    root = Path(project_root).resolve()
    path = root / "formalization.yaml"
    if not path.is_file():
        return None
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    # Clean two-pass minimal YAML parser handling both nested maps and lists under a key.
    parsed: dict = {}
    lines = [
        (len(line) - len(line.lstrip(" ")), line.strip())
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    def parse_block(start: int, min_indent: int):
        if start >= len(lines) or lines[start][0] < min_indent:
            return None, start
        first_indent = lines[start][0]
        if lines[start][1].startswith("- "):
            items = []
            idx = start
            while idx < len(lines) and lines[idx][0] == first_indent and lines[idx][1].startswith("- "):
                body = lines[idx][1][2:].strip()
                idx += 1
                if not body:
                    child, idx = parse_block(idx, first_indent + 1)
                    items.append(child)
                elif ":" in body and not body.startswith(('"', "'", "http://", "https://")):
                    k, _, v = body.partition(":")
                    entry = {k.strip(): _parse_yaml_scalar(v) if v.strip() else None}
                    if idx < len(lines) and lines[idx][0] > first_indent:
                        extra, idx = parse_block(idx, first_indent + 1)
                        if isinstance(extra, dict):
                            if not v.strip() and len(entry) == 1:
                                entry[k.strip()] = extra
                            else:
                                entry.update(extra)
                        elif not v.strip():
                            entry[k.strip()] = extra
                    items.append(entry)
                else:
                    items.append(_parse_yaml_scalar(body))
            return items, idx
        mapping = {}
        idx = start
        while idx < len(lines) and lines[idx][0] == first_indent and not lines[idx][1].startswith("- "):
            line_text = lines[idx][1]
            if ":" not in line_text:
                idx += 1
                continue
            k, _, v = line_text.partition(":")
            k = k.strip()
            v = v.strip()
            idx += 1
            if v in {"|", ">", "|-", ">-"}:
                block_lines = []
                while idx < len(lines) and lines[idx][0] > first_indent:
                    block_lines.append(lines[idx][1])
                    idx += 1
                mapping[k] = "\n".join(block_lines)
            elif not v:
                if idx < len(lines) and lines[idx][0] > first_indent:
                    child, idx = parse_block(idx, first_indent + 1)
                    mapping[k] = child
                else:
                    mapping[k] = None
            else:
                mapping[k] = _parse_yaml_scalar(v)
        return mapping, idx

    if lines:
        obj, _ = parse_block(0, 0)
        if isinstance(obj, dict):
            parsed = obj
    return {
        "path": str(path),
        "sha256": digest(raw),
        "parsed": parsed,
        "parser_scope": "zero_dependency_yaml_subset",
    }


def strip_lean_comments_and_strings(text: str) -> str:
    """Strip Lean 4 line comments (--), nested block comments (/- ... -/), and string literals."""
    out = []
    i = 0
    n = len(text)
    block_depth = 0
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if block_depth > 0:
            if ch == "/" and nxt == "-":
                block_depth += 1
                out.append("  ")
                i += 2
            elif ch == "-" and nxt == "/":
                block_depth -= 1
                out.append("  ")
                i += 2
            else:
                out.append("\n" if ch == "\n" else " ")
                i += 1
            continue
        if ch == "/" and nxt == "-":
            block_depth = 1
            out.append("  ")
            i += 2
            continue
        if ch == "-" and nxt == "-":
            while i < n and text[i] != "\n":
                out.append(" ")
                i += 1
            continue
        if ch == "'" and (i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "_'")):
            # Skip Lean char literals such as '"' or '\'' without touching identifier primes (x').
            if i + 3 < n and text[i + 1] == "\\" and text[i + 3] == "'":
                out.append("    ")
                i += 4
                continue
            if i + 2 < n and text[i + 1] not in ("'", "\n") and text[i + 2] == "'":
                out.append("   ")
                i += 3
                continue
        if ch == '"':
            out.append(" ")
            i += 1
            while i < n:
                if text[i] == "\\" and i + 1 < n:
                    out.append("  ")
                    i += 2
                elif text[i] == '"':
                    out.append(" ")
                    i += 1
                    break
                else:
                    out.append("\n" if text[i] == "\n" else " ")
                    i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def extract_imports(text: str) -> list[str]:
    """Extract ordered, deduplicated Lean module imports ignoring comments and strings."""
    cleaned = strip_lean_comments_and_strings(text)
    seen = set()
    imports = []
    for match in IMPORT_RE.finditer(cleaned):
        mod = match.group(1)
        if mod not in seen:
            seen.add(mod)
            imports.append(mod)
    return imports


def scan_source_axioms(text: str) -> dict:
    """Static source-level scan for axiom declarations, megatheorem tags, and sorry/admit."""
    cleaned = strip_lean_comments_and_strings(text)
    axioms = list(dict.fromkeys(m.group(1) for m in AXIOM_DECL_RE.finditer(cleaned)))
    return {
        "axiom_declarations": axioms,
        "megatheorem_tags": len(MEGATHEOREM_ATTR_RE.findall(cleaned)),
        "megatheorem_corollary_tags": len(MEGATHEOREM_COROLLARY_ATTR_RE.findall(cleaned)),
        "sorry_or_admit_tokens": len(SORRY_TOKEN_RE.findall(cleaned)),
    }


def _module_name_for(root: Path, file_path: Path) -> str:
    rel = file_path.relative_to(root).with_suffix("")
    return ".".join(rel.parts)


def _matches_any_prefix(module: str, prefixes: tuple[str, ...] | list[str]) -> bool:
    return any(module == p or module.startswith(p + ".") for p in prefixes)


def scan_lean_modules(root: str | Path, *, prefixes: list[str] | tuple[str, ...] | None = None,
                      src_dir: str | Path | None = None) -> dict[str, dict]:
    """Scan all .lean modules under root (optionally filtered by module prefixes)."""
    base = (Path(root).resolve() / src_dir).resolve() if src_dir else Path(root).resolve()
    if not base.is_dir():
        raise CorpusError(f"Lean source directory does not exist: {base}")
    modules: dict[str, dict] = {}
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not d.startswith("."))
        for fname in sorted(files):
            if not fname.endswith(".lean") or fname == "lakefile.lean":
                continue
            fpath = Path(current) / fname
            if fpath.is_symlink():
                raise CorpusError(f"refusing symlinked Lean source file: {fpath}")
            mod_name = _module_name_for(base, fpath)
            if prefixes and not _matches_any_prefix(mod_name, prefixes):
                continue
            raw = fpath.read_bytes()
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise CorpusError(f"Lean source must be valid UTF-8: {fpath}") from exc
            modules[mod_name] = {
                "module": mod_name,
                "path": str(fpath),
                "relative_path": fpath.relative_to(base).as_posix(),
                "sha256": digest(raw),
                "utf8_bytes": len(raw),
                "imports": extract_imports(text),
                "static_axioms": scan_source_axioms(text),
                "source_bytes": raw,
            }
    return modules


def discover_lake_projects(root: str | Path) -> list[Path]:
    """Discover either a single root Lake project or multiple sub-projects (e.g., formal-papers-*)."""
    base = Path(root).resolve()
    if not base.is_dir():
        raise CorpusError(f"project root does not exist: {base}")
    if (base / "lakefile.toml").is_file() or (base / "lakefile.lean").is_file():
        return [base]
    found: list[Path] = []
    for current, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS and not d.startswith("."))
        if "lakefile.toml" in files or "lakefile.lean" in files:
            found.append(Path(current))
            # Standalone sub-projects do not nest other independent paper projects inside them.
            dirs[:] = []
    return found


def resolve_lean_search_paths(project_root: str | Path, *, extra_roots: list[str | Path] | tuple[str | Path, ...] = ()) -> list[Path]:
    """Collect existing LEAN_PATH directories for a Lake project and its local package builds."""
    candidates: list[Path] = []
    for base in (Path(project_root).resolve(), *(Path(p).resolve() for p in extra_roots)):
        for rel in (
            Path(".lake/build/lib/lean"),
            Path("build/lib/lean"),
            Path("."),
        ):
            p = (base / rel).resolve()
            if p.is_dir() and p not in candidates:
                candidates.append(p)
        packages_dir = base / ".lake" / "packages"
        if packages_dir.is_dir():
            for pkg in sorted(packages_dir.iterdir()):
                for rel in (Path(".lake/build/lib/lean"), Path("build/lib/lean")):
                    p = (pkg / rel).resolve()
                    if p.is_dir() and p not in candidates:
                        candidates.append(p)
    return candidates
