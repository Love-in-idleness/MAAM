"""Tier 0 / Gate: isolated Lean compilation and Challenge-Solution kernel verification.

Compiles a candidate set of Lean modules in a clean directory, captures compiler
diagnostics (including unusedVariables / unusedTactic warnings), audits goal
preservation and stratified axioms via VerifyEquiv.lean, and optionally inspects
outer `have` sites via RefactorSites.lean.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time

from _common import (
    CORE_AXIOMS,
    REFACTOR_SITES,
    STRICT_MATHLIB_LEAN_OPTS,
    VERIFY_EQUIV,
    CompressionError,
    detect_lake_lean_options,
    detect_lake_search_paths,
    format_imports,
    measure_payload,
    module_to_relpath,
    read_json,
    resolve_lean,
    scan_imports,
    sha256_bytes,
    topological_order,
    write_json,
)
from local_rewrites import parse_lean_diagnostics

ENTRY_MODULE = "CompressVerifyEntry"


def _symlink_prebuilt_siblings(
    artifact: Path,
    lake_paths: list[str],
    source_modules: set[str],
) -> None:
    """Expose prebuilt sibling `.olean`s sharing a root package namespace with `source_modules`.

    Lean 4 resolves module `Pkg.Foo` by finding the first `LEAN_PATH` entry containing
    directory `Pkg/` (or `Pkg.olean`). When `artifact` holds `Pkg/Bar.lean`, it shadows
    `Pkg/Foo.olean` in `.lake/build/lib/lean`. Symlinking prebuilt non-source `.olean`
    files under shared root namespaces avoids recompiling unchanged Lake modules while
    still forcing every module in `source_modules` to compile freshly.
    """
    source_roots = {m.split(".")[0] for m in source_modules}
    source_rel_oleans = {module_to_relpath(m).with_suffix(".olean") for m in source_modules}
    for lp in lake_paths:
        base = Path(lp)
        if not base.is_dir():
            continue
        for pkg_root in source_roots:
            # Handle root module `Pkg.olean` if not being freshly compiled.
            root_olean = base / f"{pkg_root}.olean"
            rel_root = Path(f"{pkg_root}.olean")
            if root_olean.is_file() and rel_root not in source_rel_oleans:
                dest_root = artifact / rel_root
                if not dest_root.exists():
                    dest_root.symlink_to(root_olean)
            # Handle sibling modules inside `Pkg/**/*.olean`.
            pkg_dir = base / pkg_root
            if not pkg_dir.is_dir():
                continue
            for olean in pkg_dir.rglob("*.olean"):
                rel = olean.relative_to(base)
                if rel in source_rel_oleans:
                    continue
                dest = artifact / rel
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.symlink_to(olean)


def verify_modules(
    sources: dict[str, bytes],
    *,
    audited_modules: list[str],
    targets: list[dict],
    artifact_dir: str | Path,
    lean: str | None = None,
    project_root: Path | None = None,
    allowed_module_prefixes: list[str] | None = None,
    allowed_core_axioms: list[str] | None = None,
    declared_assumption_axioms: list[str] | None = None,
    declared_assumption_prefixes: list[str] | None = None,
    inspect_sites: bool = False,
    site_targets: list[dict] | None = None,
    enable_linters: bool = True,
    max_heartbeats: int = 200000,
    per_command_timeout: float = 120.0,
    total_timeout: float = 300.0,
    extra_lean_paths: list[str] | None = None,
    use_lake_env: bool = True,
    auto_discover_targets: bool = False,
    strict_mathlib_linters: bool = False,
) -> dict:
    """Compile `sources` in isolation and run VerifyEquiv.lean (+ optional RefactorSites.lean)."""
    artifact = Path(artifact_dir).resolve()
    artifact.mkdir(parents=True, exist_ok=False)

    if ENTRY_MODULE in sources:
        raise CompressionError(f"source module name collides with generated entry: {ENTRY_MODULE}")
    if not audited_modules:
        raise CompressionError("audited_modules must be nonempty")
    if not targets and not auto_discover_targets:
        raise CompressionError("targets must be nonempty unless auto_discover_targets is enabled")
    missing_audited = [m for m in audited_modules if m not in sources]
    if missing_audited:
        raise CompressionError(f"audited modules missing from sources: {missing_audited}")

    executable, lean_info = resolve_lean(lean, project_root=project_root)

    # Order all supplied source modules topologically by their internal imports.
    deps_map = {mod: scan_imports(blob.decode("utf-8")) for mod, blob in sources.items()}
    compile_order = topological_order(list(sources), deps_map)

    all_sources = dict(sources)
    all_sources[ENTRY_MODULE] = format_imports(compile_order).encode("utf-8")
    compile_order_with_entry = [*compile_order, ENTRY_MODULE]

    for mod_name, blob in all_sources.items():
        dest = artifact / module_to_relpath(mod_name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)

    search_paths = [str(artifact)]
    lake_paths: list[str] = []
    if extra_lean_paths:
        search_paths.extend(extra_lean_paths)
        lake_paths.extend(extra_lean_paths)
    if project_root is not None:
        detected = detect_lake_search_paths(project_root, lean_info=lean_info, use_lake_env=use_lake_env)
        search_paths.extend(detected)
        lake_paths.extend(detected)
    if lake_paths:
        _symlink_prebuilt_siblings(artifact, lake_paths, set(all_sources))

    env = dict(os.environ)
    env.update(lean_info["env_override"])
    existing_lp = env.get("LEAN_PATH", "")
    if existing_lp:
        search_paths.append(existing_lp)
    env["LEAN_PATH"] = os.pathsep.join(dict.fromkeys(p for p in search_paths if p))

    commands: list[dict] = []
    combined_compiler_output: list[str] = []
    deadline = time.monotonic() + total_timeout

    def run_cmd(args: list[str], stage: str) -> str:
        remaining = min(deadline - time.monotonic(), per_command_timeout)
        if remaining <= 0:
            raise TimeoutError(f"verification timeout budget exhausted before {stage}")
        started = time.monotonic()
        try:
            proc = subprocess.run(
                [executable, *args],
                cwd=artifact,
                env=env,
                capture_output=True,
                timeout=remaining,
                check=False,
            )
            stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
        except subprocess.TimeoutExpired as exc:
            stdout, stderr, code = exc.stdout or b"", exc.stderr or b"", None
        elapsed = round(time.monotonic() - started, 6)
        idx = len(commands)
        logs = {}
        for stream_name, blob in (("stdout", stdout), ("stderr", stderr)):
            rel = f"cmd-{idx:02d}.{stream_name}"
            (artifact / rel).write_bytes(blob)
            logs[stream_name] = {"path": rel, "sha256": sha256_bytes(blob)}
        commands.append({"stage": stage, "returncode": code, "seconds": elapsed, "logs": logs})
        decoded = (stdout + stderr).decode("utf-8", errors="replace")
        if stage.startswith("compile:"):
            combined_compiler_output.append(decoded)
        if code is None:
            raise TimeoutError(f"Lean timed out during {stage}")
        if code != 0:
            raise CompressionError(f"{stage} failed:\n{decoded[-3000:]}")
        return stdout.decode("utf-8", errors="replace")

    result: dict = {
        "status": "incomplete",
        "lean_version": lean_info["version"],
        "lean_banner": lean_info["banner"],
        "audited_modules": list(audited_modules),
        "source_sha256": {m: sha256_bytes(sources[m]) for m in sorted(sources)},
        "commands": commands,
    }
    sites_data: dict[str, list[dict]] = {}

    try:
        extra_opts = list(STRICT_MATHLIB_LEAN_OPTS) if strict_mathlib_linters else []
        for mod_name in compile_order_with_entry:
            rel = module_to_relpath(mod_name)
            args = [f"-DmaxHeartbeats={max_heartbeats}"]
            if enable_linters and mod_name in audited_modules:
                args.append("-Dlinter.unusedVariables=true")
            if extra_opts and mod_name in audited_modules:
                args.extend(extra_opts)
            args.extend(["-o", str(rel.with_suffix(".olean")), str(rel)])
            run_cmd(args, f"compile:{mod_name}")

        effective_allowed_prefixes = (
            list(dict.fromkeys([*allowed_module_prefixes, ENTRY_MODULE]))
            if allowed_module_prefixes
            else []
        )
        verify_cfg = {
            "entryModules": [ENTRY_MODULE],
            "auditedModules": list(audited_modules),
            "targets": targets,
            "autoDiscoverTargets": bool(auto_discover_targets and not targets),
            "sources": [
                {"moduleName": m, "path": str(module_to_relpath(m))} for m in audited_modules
            ],
            "allowedModulePrefixes": effective_allowed_prefixes,
            "allowedCoreAxioms": list(allowed_core_axioms or CORE_AXIOMS),
            "declaredAssumptionAxioms": list(declared_assumption_axioms or []),
            "declaredAssumptionPrefixes": list(declared_assumption_prefixes or []),
        }
        write_json(artifact / "verify-input.json", verify_cfg)
        run_cmd(["--run", str(VERIFY_EQUIV.resolve()), "verify-input.json", "verify-output.json"], "audit")
        audit = read_json(artifact / "verify-output.json")

        if not audit.get("all_goals_preserved"):
            reasons = [
                f"{t['name']}: {t.get('failure_reasons', [])}"
                for t in audit.get("targets", [])
                if not t.get("goal_preserved")
            ]
            raise CompressionError("target equivalence check failed: " + "; ".join(reasons))
        if not audit.get("axioms", {}).get("clean_kernel_axioms"):
            ax = audit.get("axioms", {})
            raise CompressionError(
                f"axiom policy rejected: untracked={ax.get('untracked_or_sorry_axioms')}, "
                f"unsafe={ax.get('unsafe_dependencies')}"
            )

        audited_blobs = {m: sources[m] for m in audited_modules}
        payload_metrics = measure_payload(audited_blobs)
        per_mod_tokens = {row["module"]: row["source_tokens"] for row in audit["sources"]}
        per_mod_code_tokens = {
            row["module"]: row.get("module_code_tokens", row["source_tokens"]) for row in audit["sources"]
        }
        per_mod_nodes = {
            row["module"]: row.get("alpha_kernel_dag_nodes", row["expr_nodes"]) for row in audit["sources"]
        }
        per_mod_bytes = {row["module"]: row["source_utf8_bytes"] for row in audit["sources"]}
        by_mod_syntax = payload_metrics["by_module_syntax_tokens"]

        result.update(
            status="verified",
            audit=audit,
            diagnostics=parse_lean_diagnostics("\n".join(combined_compiler_output)),
            metrics={
                "backend": "lean4",
                "measurement_basis": "lean4-syntax-v1",
                "dag_measurement_basis": "lean4-expr-alpha-dag-v1",
                "module_syntax_tokens": payload_metrics["module_syntax_tokens"],
                "header_tokens": payload_metrics["header_tokens"],
                "alpha_kernel_dag_nodes": sum(per_mod_nodes.values()),
                "kernel_code_tokens": sum(per_mod_code_tokens.values()),
                "source_tokens": sum(per_mod_tokens.values()),
                "source_utf8_bytes": payload_metrics["source_utf8_bytes"],
                "zlib_9_bytes": payload_metrics["zlib_9_bytes"],
                "bzip2_9_bytes": payload_metrics["bzip2_9_bytes"],
                "code_only_utf8_bytes": payload_metrics["code_only_utf8_bytes"],
                "code_only_zlib_9_bytes": payload_metrics["code_only_zlib_9_bytes"],
                "code_only_bzip2_9_bytes": payload_metrics["code_only_bzip2_9_bytes"],
                "docstring_count": payload_metrics["docstring_count"],
                "expr_nodes": sum(per_mod_nodes.values()),
                "compile_seconds": round(sum(c["seconds"] for c in commands if c["stage"].startswith("compile:")), 6),
                "by_module": {
                    m: {
                        "module_syntax_tokens": by_mod_syntax.get(m, {}).get("module_syntax_tokens", 0),
                        "header_tokens": by_mod_syntax.get(m, {}).get("header_tokens", 0),
                        "alpha_kernel_dag_nodes": per_mod_nodes.get(m, 0),
                        "kernel_code_tokens": per_mod_code_tokens.get(m, 0),
                        "source_tokens": per_mod_tokens.get(m, 0),
                        "source_utf8_bytes": per_mod_bytes.get(m, 0),
                        "expr_nodes": per_mod_nodes.get(m, 0),
                    }
                    for m in audited_modules
                },
            },
            dead_declarations=[d for d in audit.get("declarations", []) if d.get("is_dead")],
        )
    except (CompressionError, OSError, TimeoutError) as exc:
        result.update(
            status="rejected" if isinstance(exc, CompressionError) else "inconclusive",
            failure=str(exc),
            diagnostics=parse_lean_diagnostics("\n".join(combined_compiler_output)),
        )

    if result["status"] == "verified" and inspect_sites:
        proof_specs = site_targets
        if proof_specs is None:
            proof_specs = []
            for t in result["audit"]["targets"]:
                mod = t["module"]
                if mod in audited_modules:
                    proof_specs.append(
                        {"id": t["name"], "theoremName": t["name"], "sourcePath": str(module_to_relpath(mod))}
                    )
        try:
            lean_proofs = [
                {k: v for k, v in spec.items() if k in {"theoremName", "termPath", "sourcePath"}}
                for spec in proof_specs
            ]
            write_json(artifact / "sites-input.json", {"entry": ENTRY_MODULE, "proofs": lean_proofs})
            run_cmd(["--run", str(REFACTOR_SITES.resolve()), "sites-input.json", "sites-output.json"], "inspect")
            raw_rows = json.loads((artifact / "sites-output.json").read_text(encoding="utf-8"))
            sites_data = {
                spec.get("id", spec["theoremName"]): rows
                for spec, rows in zip(proof_specs, raw_rows, strict=True)
            }
        except (CompressionError, OSError, TimeoutError, ValueError, TypeError) as exc:
            result["inspect_failure"] = str(exc)
            sites_data = {}

    result["sites"] = sites_data
    write_json(artifact / "verify-result.json", result, overwrite=True)
    return result


def check_modules(
    sources: dict[str, bytes],
    *,
    audited_modules: list[str],
    lean: str | None = None,
    project_root: Path | None = None,
    enable_linters: bool = True,
    max_heartbeats: int = 200000,
    per_command_timeout: float = 120.0,
    extra_lean_paths: list[str] | None = None,
    use_lake_env: bool = True,
    workdir: str | Path | None = None,
    strict_mathlib_linters: bool = False,
    inherit_lake_options: bool = True,
) -> dict:
    """Fast edit-loop Lean typecheck (skips VerifyEquiv & RefactorSites for ~1-2s iteration)."""
    if not audited_modules:
        raise CompressionError("audited_modules must be nonempty")
    missing_audited = [m for m in audited_modules if m not in sources]
    if missing_audited:
        raise CompressionError(f"audited modules missing from sources: {missing_audited}")

    executable, lean_info = resolve_lean(lean, project_root=project_root)
    deps_map = {mod: scan_imports(blob.decode("utf-8")) for mod, blob in sources.items()}
    compile_order = topological_order(list(sources), deps_map)

    tmp_ctx = None
    if workdir is not None:
        artifact = Path(workdir).resolve()
        artifact.mkdir(parents=True, exist_ok=True)
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="compress-lean-check-")
        artifact = Path(tmp_ctx.name).resolve()

    try:
        for mod_name, blob in sources.items():
            dest = artifact / module_to_relpath(mod_name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(blob)

        search_paths = [str(artifact)]
        lake_paths: list[str] = []
        if extra_lean_paths:
            search_paths.extend(extra_lean_paths)
            lake_paths.extend(extra_lean_paths)
        if project_root is not None:
            detected = detect_lake_search_paths(project_root, lean_info=lean_info, use_lake_env=use_lake_env)
            search_paths.extend(detected)
            lake_paths.extend(detected)
        if lake_paths:
            _symlink_prebuilt_siblings(artifact, lake_paths, set(sources))

        env = dict(os.environ)
        env.update(lean_info["env_override"])
        existing_lp = env.get("LEAN_PATH", "")
        if existing_lp:
            search_paths.append(existing_lp)
        env["LEAN_PATH"] = os.pathsep.join(dict.fromkeys(p for p in search_paths if p))

        commands: list[dict] = []
        combined_output: list[str] = []
        error_msg: str | None = None
        status = "ok"
        extra_opts: list[str] = []
        if inherit_lake_options and project_root is not None:
            extra_opts.extend(detect_lake_lean_options(project_root))
        if strict_mathlib_linters:
            for opt in STRICT_MATHLIB_LEAN_OPTS:
                if opt not in extra_opts:
                    extra_opts.append(opt)
        for mod_name in compile_order:
            rel = module_to_relpath(mod_name)
            args = [f"-DmaxHeartbeats={max_heartbeats}"]
            if enable_linters and mod_name in audited_modules:
                args.append("-Dlinter.unusedVariables=true")
            if extra_opts and mod_name in audited_modules:
                args.extend(extra_opts)
            if len(compile_order) > 1:
                args.extend(["-o", str(rel.with_suffix(".olean"))])
            args.append(str(rel))
            started = time.monotonic()
            try:
                proc = subprocess.run(
                    [executable, *args],
                    cwd=artifact,
                    env=env,
                    capture_output=True,
                    timeout=per_command_timeout,
                    check=False,
                )
                stdout, stderr, code = proc.stdout, proc.stderr, proc.returncode
            except subprocess.TimeoutExpired as exc:
                stdout, stderr, code = exc.stdout or b"", exc.stderr or b"", None
            elapsed = round(time.monotonic() - started, 6)
            decoded = (stdout + stderr).decode("utf-8", errors="replace")
            combined_output.append(decoded)
            commands.append({"stage": f"compile:{mod_name}", "returncode": code, "seconds": elapsed})
            if code is None:
                status = "timeout"
                error_msg = f"Lean timed out during compile:{mod_name}"
                break
            if code != 0:
                status = "failed"
                error_msg = decoded[-3000:]
                break

        audited_blobs = {m: sources[m] for m in audited_modules}
        payload = measure_payload(audited_blobs)
        total_lines = sum(len(b.decode("utf-8", errors="replace").splitlines()) for b in audited_blobs.values())
        out = {
            "status": status,
            "lean_version": lean_info["version"],
            "audited_modules": list(audited_modules),
            "compile_seconds": round(sum(c["seconds"] for c in commands), 6),
            "commands": commands,
            "diagnostics": parse_lean_diagnostics("\n".join(combined_output)),
            "metrics": {
                "backend": "lean4",
                "measurement_basis": "lean4-syntax-v1",
                "lines": total_lines,
                "module_syntax_tokens": payload["module_syntax_tokens"],
                "header_tokens": payload["header_tokens"],
                "source_utf8_bytes": payload["source_utf8_bytes"],
                "zlib_9_bytes": payload["zlib_9_bytes"],
                "code_only_utf8_bytes": payload["code_only_utf8_bytes"],
                "code_only_zlib_9_bytes": payload["code_only_zlib_9_bytes"],
                "docstring_count": payload["docstring_count"],
            },
        }
        if error_msg is not None:
            out["error"] = error_msg
        return out
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
