"""Unified 12-tool registry, role gating, compact envelopes, and one-way delegation."""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any, Callable

from . import (
    DEFAULT_ENVELOPE_MAX_BYTES,
    ENVELOPE_SCHEMA_VERSION,
    SUPPORTED_ROLES,
    resolve_skill_script,
)
from .runners import (
    SubprocessOutcome,
    clamp_timeout,
    parse_json_payload,
    run_maam_cli,
    run_python_script,
    truncate_text,
)
from .state import (
    allocate_artifact_path,
    allocate_workdir,
    append_run_record,
    make_run_id,
    read_history,
    sha256_file,
    write_json_artifact,
)


class ToolExecutionError(Exception):
    """Structured error carrying a stable machine-readable error code."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    group: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any], str], dict[str, Any]]


ROLE_ALLOWED_TOOLS: dict[str, frozenset[str]] = {
    "full": frozenset(
        {
            "maam_doctor",
            "maam_history",
            "maam_audit_project",
            "maam_export_corpus",
            "maam_mine_macros",
            "maam_evaluate_reuse",
            "compress_analyze",
            "compress_unroll_or_check",
            "compress_verify_and_export",
            "discover_audit",
            "discover_freeze_flagships",
            "discover_blind_cycle",
        }
    ),
    "auditor": frozenset(
        {
            "maam_doctor",
            "maam_history",
            "maam_audit_project",
            "maam_export_corpus",
            "maam_mine_macros",
            "maam_evaluate_reuse",
        }
    ),
    "compressor": frozenset(
        {
            "maam_doctor",
            "maam_history",
            "compress_analyze",
            "compress_unroll_or_check",
            "compress_verify_and_export",
            "maam_evaluate_reuse",
        }
    ),
    "discover-author": frozenset(
        {
            "maam_doctor",
            "maam_history",
            "discover_audit",
            "discover_freeze_flagships",
            "discover_blind_cycle",
            "maam_audit_project",
        }
    ),
    "blind-reviewer": frozenset(
        {
            "maam_doctor",
            "discover_blind_cycle",
        }
    ),
}


def validate_role(role: str) -> str:
    if role not in SUPPORTED_ROLES:
        raise ValueError(f"unsupported role {role!r}; expected one of {SUPPORTED_ROLES}")
    return role


def _require_str(args: dict[str, Any], key: str) -> str:
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ToolExecutionError("ERR_INVALID_PARAMS", f"parameter `{key}` must be a non-empty string")
    return val.strip()


def _optional_str(args: dict[str, Any], key: str) -> str | None:
    val = args.get(key)
    if val is None or val == "":
        return None
    if not isinstance(val, str):
        raise ToolExecutionError("ERR_INVALID_PARAMS", f"parameter `{key}` must be a string")
    return val.strip()


def _optional_bool(args: dict[str, Any], key: str, default: bool = False) -> bool:
    val = args.get(key)
    if val is None:
        return default
    if not isinstance(val, bool):
        raise ToolExecutionError("ERR_INVALID_PARAMS", f"parameter `{key}` must be a boolean")
    return val


def _optional_int(args: dict[str, Any], key: str, default: int | None = None) -> int | None:
    val = args.get(key)
    if val is None:
        return default
    if isinstance(val, bool) or not isinstance(val, int):
        raise ToolExecutionError("ERR_INVALID_PARAMS", f"parameter `{key}` must be an integer")
    return val


def _optional_str_list(args: dict[str, Any], key: str) -> list[str]:
    val = args.get(key)
    if val is None:
        return []
    if not isinstance(val, list) or any(not isinstance(item, str) or not item.strip() for item in val):
        raise ToolExecutionError("ERR_INVALID_PARAMS", f"parameter `{key}` must be a list of non-empty strings")
    return [item.strip() for item in val]


def _collect_null_fields(payload: dict[str, Any], keys: tuple[str, ...]) -> list[str]:
    return [k for k in keys if k in payload and payload[k] is None]


def _extract_measurement_meta(payload: dict[str, Any]) -> tuple[str | None, list[str], str | None, list[str]]:
    backend = payload.get("backend") if isinstance(payload.get("backend"), str) else None
    bases: list[str] = []
    for k in ("measurement_basis", "dag_measurement_basis", "compute_measurement_basis"):
        v = payload.get(k)
        if isinstance(v, str) and v not in bases:
            bases.append(v)
        elif isinstance(v, list):
            for item in v:
                if isinstance(item, str) and item not in bases:
                    bases.append(item)
    kb = payload.get("kernel_build") if isinstance(payload.get("kernel_build"), str) else None
    raw_exts = payload.get("native_extensions")
    native_exts = [str(x) for x in raw_exts] if isinstance(raw_exts, list) else []
    return backend, bases, kb, native_exts


def _fit_envelope_budget(envelope: dict[str, Any], max_bytes: int = DEFAULT_ENVELOPE_MAX_BYTES) -> dict[str, Any]:
    """Ensure MCP envelope remains compact without losing provenance pointers."""
    encoded = json.dumps(envelope, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(encoded) <= max_bytes:
        return envelope

    trimmed = dict(envelope)
    summary = dict(trimmed.get("summary") or {})
    # Pass 1: cap lists inside summary to top 5 items and strings to 300 chars.
    for key, val in list(summary.items()):
        if isinstance(val, list) and len(val) > 5:
            summary[key] = val[:5]
            summary[f"{key}_total_count"] = len(val)
        elif isinstance(val, str) and len(val) > 300:
            summary[key] = truncate_text(val, 300)
    summary["summary_truncated"] = True
    trimmed["summary"] = summary

    encoded = json.dumps(trimmed, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if len(encoded) <= max_bytes:
        return trimmed

    # Pass 2: retain only scalar fields in summary plus truncation marker.
    scalar_summary = {
        k: v
        for k, v in summary.items()
        if isinstance(v, (str, int, float, bool)) or v is None
    }
    for k, v in list(scalar_summary.items()):
        if isinstance(v, str) and len(v) > 160:
            scalar_summary[k] = truncate_text(v, 160)
    scalar_summary["summary_truncated"] = True
    trimmed["summary"] = scalar_summary
    return trimmed


def _build_envelope(
    *,
    run_id: str,
    tool: str,
    status: str,
    error_code: str | None = None,
    backend: str | None = None,
    measurement_basis: list[str] | None = None,
    kernel_build: str | None = None,
    native_extensions: list[str] | None = None,
    summary: dict[str, Any] | None = None,
    unknown_or_null_fields: list[str] | None = None,
    artifact_path: Path | None = None,
    artifact_sha256: str | None = None,
    duration_seconds: float | None = None,
    next_actions: list[str] | None = None,
    raw_payload: Any | None = None,
    include_raw: bool = False,
) -> dict[str, Any]:
    env: dict[str, Any] = {
        "schema_version": ENVELOPE_SCHEMA_VERSION,
        "run_id": run_id,
        "tool": tool,
        "status": status,
        "error_code": error_code,
        "backend": backend,
        "measurement_basis": measurement_basis or [],
        "kernel_build": kernel_build,
        "native_extensions": native_extensions or [],
        "summary": summary or {},
        "unknown_or_null_fields": unknown_or_null_fields or [],
        "artifact_path": str(artifact_path) if artifact_path is not None else None,
        "artifact_sha256": artifact_sha256,
        "duration_seconds": duration_seconds,
        "next_actions": next_actions or [],
    }
    if include_raw:
        env["raw"] = raw_payload
        return env
    return _fit_envelope_budget(env)


def _record_and_return(
    *,
    project_path: str | Path | None,
    envelope: dict[str, Any],
    record_history: bool = True,
) -> dict[str, Any]:
    if record_history:
        append_run_record(
            project_path,
            {
                "run_id": envelope["run_id"],
                "tool": envelope["tool"],
                "status": envelope["status"],
                "error_code": envelope["error_code"],
                "backend": envelope["backend"],
                "measurement_basis": envelope["measurement_basis"],
                "kernel_build": envelope["kernel_build"],
                "artifact_path": envelope["artifact_path"],
                "artifact_sha256": envelope["artifact_sha256"],
                "duration_seconds": envelope["duration_seconds"],
                "summary": envelope["summary"],
            },
        )
    return envelope


def _handle_subprocess_failure(
    *,
    run_id: str,
    tool: str,
    project_path: str | Path | None,
    outcome: SubprocessOutcome,
    artifact_path: Path,
    parsed_payload: Any | None = None,
) -> dict[str, Any]:
    err_code = "ERR_EXECUTION_TIMEOUT" if outcome.timed_out else "ERR_SUBPROCESS_FAILED"
    status = "timeout" if outcome.timed_out else "error"
    if isinstance(parsed_payload, dict):
        if parsed_payload.get("verdict") == "rejected" or parsed_payload.get("status") in {"rejected", "failed"}:
            err_code = "ERR_VERIFICATION_REJECTED"
            status = "rejected"
    record_doc = {
        "status": status,
        "error_code": err_code,
        "returncode": outcome.returncode,
        "timed_out": outcome.timed_out,
        "duration_seconds": outcome.duration_seconds,
        "stdout": outcome.stdout,
        "stderr": outcome.stderr,
        "parsed_payload": parsed_payload,
    }
    if artifact_path.exists():
        art_sha = sha256_file(artifact_path)
    else:
        art_sha = write_json_artifact(artifact_path, record_doc)

    summary: dict[str, Any] = {
        "returncode": outcome.returncode,
        "timed_out": outcome.timed_out,
        "stderr_excerpt": truncate_text(outcome.stderr.strip(), 500) if outcome.stderr.strip() else None,
    }
    if isinstance(parsed_payload, dict):
        for k in ("status", "verdict", "message", "error"):
            if k in parsed_payload:
                summary[k] = parsed_payload[k]
    env = _build_envelope(
        run_id=run_id,
        tool=tool,
        status=status,
        error_code=err_code,
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["maam_doctor", "maam_history"],
    )
    return _record_and_return(project_path=project_path, envelope=env)


# ---------------------------------------------------------------------------
# Tool handlers
# ---------------------------------------------------------------------------


def _tool_doctor(args: dict[str, Any], _role: str) -> dict[str, Any]:
    from .doctor import run_doctor

    scope = _optional_str(args, "scope") or "all"
    client = _optional_str(args, "client") or "all"
    dsh_profile = _optional_str(args, "dsh_profile")
    report = run_doctor(scope=scope, client=client, dsh_profile=dsh_profile)
    run_id = make_run_id()
    return _build_envelope(
        run_id=run_id,
        tool="maam_doctor",
        status=report.get("overall_status", "ok"),
        summary=report,
        next_actions=report.get("recommended_next_steps", []),
    )


def _tool_history(args: dict[str, Any], _role: str) -> dict[str, Any]:
    project = _optional_str(args, "project")
    limit = _optional_int(args, "limit", 20) or 20
    hist = read_history(project, limit=limit)
    run_id = make_run_id()
    return _build_envelope(
        run_id=run_id,
        tool="maam_history",
        status="ok",
        summary=hist,
        next_actions=[],
    )


def _tool_audit_project(args: dict[str, Any], _role: str) -> dict[str, Any]:
    project = _require_str(args, "project")
    backend = _optional_str(args, "backend") or "auto"
    if backend not in ("auto", "lean4", "antt"):
        raise ToolExecutionError("ERR_INVALID_PARAMS", "backend must be auto, lean4, or antt")
    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()
    artifact_path = allocate_artifact_path(project, run_id, "maam_audit_project")

    cmd = ["audit-project", "--backend", backend, "--project", project, "--timeout", str(timeout), "--output", str(artifact_path)]
    if _optional_str(args, "lean"):
        cmd.extend(["--lean", _require_str(args, "lean")])
    if _optional_bool(args, "no_compile_in_temp"):
        cmd.append("--no-compile-in-temp")
    if _optional_str(args, "antt_bin"):
        cmd.extend(["--antt-bin", _require_str(args, "antt_bin")])
    if _optional_str(args, "antt_export_bin"):
        cmd.extend(["--antt-export-bin", _require_str(args, "antt_export_bin")])
    if _optional_int(args, "step_limit") is not None:
        cmd.extend(["--step-limit", str(_optional_int(args, "step_limit"))])

    outcome = run_maam_cli(cmd, timeout=timeout + 30)
    payload = parse_json_payload(artifact_path.read_text(encoding="utf-8")) if artifact_path.is_file() else parse_json_payload(outcome.stdout)
    if outcome.timed_out or (outcome.returncode not in (0, 2, 3)) or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="maam_audit_project",
            project_path=project,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )

    art_sha = sha256_file(artifact_path) if artifact_path.is_file() else write_json_artifact(artifact_path, payload)
    b_id, bases, kb, native_exts = _extract_measurement_meta(payload)
    null_fields = _collect_null_fields(
        payload,
        ("alpha_kernel_dag_nodes", "kernel_steps", "elaboration_steps", "dag_measurement_basis", "compute_measurement_basis"),
    )
    axioms = payload.get("axioms") if isinstance(payload.get("axioms"), dict) else {}
    by_mod = payload.get("by_module") if isinstance(payload.get("by_module"), dict) else {}
    summary = {
        "project": payload.get("project", project),
        "verdict": payload.get("verdict"),
        "complete": payload.get("complete"),
        "kernel_maturity": payload.get("kernel_maturity"),
        "compute_deterministic": payload.get("compute_deterministic"),
        "modules_count": len(by_mod),
        "module_syntax_tokens": payload.get("module_syntax_tokens"),
        "alpha_kernel_dag_nodes": payload.get("alpha_kernel_dag_nodes"),
        "derived_dag_nodes": payload.get("derived_dag_nodes"),
        "kernel_steps": payload.get("kernel_steps"),
        "elaboration_steps": payload.get("elaboration_steps"),
        "foundation_axioms": axioms.get("foundation_axioms", []),
        "declared_assumptions": axioms.get("declared_assumptions", []),
        "untracked_or_incomplete": axioms.get("untracked_or_incomplete", []),
        "export_error": payload.get("export_error"),
    }
    status = "ok" if outcome.returncode == 0 else ("rejected" if outcome.returncode == 3 else "inconclusive")
    err_code = "ERR_VERIFICATION_REJECTED" if status == "rejected" else None
    env = _build_envelope(
        run_id=run_id,
        tool="maam_audit_project",
        status=status,
        error_code=err_code,
        backend=b_id,
        measurement_basis=bases,
        kernel_build=kb,
        native_extensions=native_exts,
        summary=summary,
        unknown_or_null_fields=null_fields,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["maam_export_corpus", "maam_mine_macros"],
    )
    return _record_and_return(project_path=project, envelope=env)


def _tool_export_corpus(args: dict[str, Any], _role: str) -> dict[str, Any]:
    project = _require_str(args, "project")
    backend = _optional_str(args, "backend") or "auto"
    if backend not in ("auto", "lean4", "antt"):
        raise ToolExecutionError("ERR_INVALID_PARAMS", "backend must be auto, lean4, or antt")
    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()
    corpus_out_arg = _optional_str(args, "output")
    corpus_path = Path(corpus_out_arg).expanduser().resolve() if corpus_out_arg else allocate_artifact_path(project, run_id, "corpus", suffix=".jsonl")
    summary_art = allocate_artifact_path(project, run_id, "maam_export_corpus")

    cmd = ["export-corpus", "--backend", backend, "--project", project, "--output", str(corpus_path), "--timeout", str(timeout)]
    if _optional_str(args, "module"):
        cmd.extend(["--module", _require_str(args, "module")])
    for t in _optional_str_list(args, "targets"):
        cmd.extend(["--target", t])
    for ep in _optional_str_list(args, "expand_prefixes"):
        cmd.extend(["--expand-prefix", ep])
    if _optional_str(args, "source_root"):
        cmd.extend(["--source-root", _require_str(args, "source_root")])
    if _optional_str(args, "revision"):
        cmd.extend(["--revision", _require_str(args, "revision")])
    if _optional_bool(args, "include_non_safe"):
        cmd.append("--include-non-safe")
    if _optional_bool(args, "condense_cycles"):
        cmd.append("--condense-cycles")
    if _optional_bool(args, "self_check"):
        cmd.append("--self-check")
    if _optional_str(args, "runner"):
        cmd.extend(["--runner", _require_str(args, "runner")])
    if _optional_str(args, "antt_bin"):
        cmd.extend(["--antt-bin", _require_str(args, "antt_bin")])
    if _optional_str(args, "antt_export_bin"):
        cmd.extend(["--antt-export-bin", _require_str(args, "antt_export_bin")])
    for prop in _optional_str_list(args, "propositions"):
        cmd.extend(["--proposition", prop])
    if _optional_int(args, "step_limit") is not None:
        cmd.extend(["--step-limit", str(_optional_int(args, "step_limit"))])

    outcome = run_maam_cli(cmd, timeout=timeout + 30)
    payload = parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="maam_export_corpus",
            project_path=project,
            outcome=outcome,
            artifact_path=summary_art,
            parsed_payload=payload,
        )

    art_sha = write_json_artifact(summary_art, payload)
    b_id, bases, kb, native_exts = _extract_measurement_meta(payload)
    summary = {
        "corpus_output": str(corpus_path),
        "corpus_sha256": sha256_file(corpus_path) if corpus_path.is_file() else None,
        "nodes": payload.get("nodes", payload.get("exported_nodes")),
        "status": payload.get("status", "exported"),
        "verdict": payload.get("verdict"),
    }
    env = _build_envelope(
        run_id=run_id,
        tool="maam_export_corpus",
        status="ok",
        backend=b_id,
        measurement_basis=bases,
        kernel_build=kb,
        native_extensions=native_exts,
        summary=summary,
        artifact_path=summary_art,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["maam_mine_macros"],
    )
    return _record_and_return(project_path=project, envelope=env)


def _tool_mine_macros(args: dict[str, Any], _role: str) -> dict[str, Any]:
    corpus = _require_str(args, "corpus")
    backend = _optional_str(args, "backend") or "auto"
    cost_unit = _optional_str(args, "cost_unit") or "auto"
    top_k = _optional_int(args, "top_k", 30) or 30
    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()
    source_root = _optional_str(args, "source_root")
    anchor = source_root or corpus
    artifact_path = allocate_artifact_path(anchor, run_id, "maam_mine_macros")

    cmd = [
        "mine-macros",
        "--corpus",
        corpus,
        "--backend",
        backend,
        "--cost-unit",
        cost_unit,
        "--top-k",
        str(top_k),
        "--output",
        str(artifact_path),
    ]
    for rt in _optional_str_list(args, "root_targets"):
        cmd.extend(["--root-target", rt])
    for im in _optional_str_list(args, "implicit_macros"):
        cmd.extend(["--implicit-macro", im])
    if source_root:
        cmd.extend(["--source-root", source_root])
    if _optional_bool(args, "condense_cycles"):
        cmd.append("--condense-cycles")

    outcome = run_maam_cli(cmd, timeout=timeout)
    payload = parse_json_payload(artifact_path.read_text(encoding="utf-8")) if artifact_path.is_file() else parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="maam_mine_macros",
            project_path=anchor,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )

    art_sha = sha256_file(artifact_path) if artifact_path.is_file() else write_json_artifact(artifact_path, payload)
    b_id, bases, kb, native_exts = _extract_measurement_meta(payload)
    macros = payload.get("explicit_macros") if isinstance(payload.get("explicit_macros"), list) else []
    top_macros = [
        {
            "name": m.get("name"),
            "role": m.get("macro_role", m.get("role")),
            "marginal_savings": m.get("marginal_savings", m.get("delta_inline")),
        }
        for m in macros[:10]
        if isinstance(m, dict)
    ]
    summary = {
        "cost_unit": payload.get("cost_unit", cost_unit),
        "explicit_macros_count": len(macros),
        "top_macros": top_macros,
        "encapsulation_health": payload.get("encapsulation_health"),
        "order_stability": payload.get("order_stability"),
        "compression_debt": payload.get("compression_debt"),
    }
    env = _build_envelope(
        run_id=run_id,
        tool="maam_mine_macros",
        status="ok",
        backend=b_id,
        measurement_basis=bases,
        kernel_build=kb,
        native_extensions=native_exts,
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["compress_analyze", "maam_evaluate_reuse"],
    )
    return _record_and_return(project_path=anchor, envelope=env)


def _tool_evaluate_reuse(args: dict[str, Any], _role: str) -> dict[str, Any]:
    mode = _optional_str(args, "mode") or "precompression"
    if mode not in ("precompression", "external_reuse"):
        raise ToolExecutionError("ERR_INVALID_PARAMS", "mode must be precompression or external_reuse")
    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()

    if mode == "precompression":
        study = _require_str(args, "study")
        anchor: str | None = study
        artifact_path = allocate_artifact_path(anchor, run_id, "maam_precompression")
        cmd = ["precompression", "--study", study, "--output", str(artifact_path)]
        backend = _optional_str(args, "backend") or "auto"
        cmd.extend(["--backend", backend])
        if _optional_bool(args, "legacy_byte_metrics"):
            cmd.append("--legacy-byte-metrics")
    else:
        manifest = _optional_str(args, "manifest")
        package_root = _optional_str(args, "package_root")
        papers_roots = _optional_str_list(args, "papers_roots")
        if bool(manifest) == bool(package_root or papers_roots):
            raise ToolExecutionError(
                "ERR_INVALID_PARAMS",
                "external_reuse requires either `manifest` OR (`package_root` + `papers_roots`), not both",
            )
        anchor = manifest or package_root
        artifact_path = allocate_artifact_path(anchor, run_id, "maam_external_reuse")
        cmd = ["external-reuse", "--timeout", str(timeout), "--output", str(artifact_path)]
        if manifest:
            cmd.extend(["--manifest", manifest])
        else:
            if not package_root or not papers_roots:
                raise ToolExecutionError("ERR_INVALID_PARAMS", "external_reuse requires both package_root and papers_roots")
            cmd.extend(["--package-root", package_root])
            for pr in papers_roots:
                cmd.extend(["--papers-root", pr])
        if _optional_str(args, "study_id"):
            cmd.extend(["--study-id", _require_str(args, "study_id")])
        for p in _optional_str_list(args, "package_prefixes"):
            cmd.extend(["--package-prefix", p])
        for p in _optional_str_list(args, "candidate_subset_prefixes"):
            cmd.extend(["--candidate-subset-prefix", p])
        for p in _optional_str_list(args, "assumption_prefixes"):
            cmd.extend(["--assumption-prefix", p])
        for b in _optional_str_list(args, "baselines"):
            cmd.extend(["--baseline", b])
        if _optional_bool(args, "include_non_reusing"):
            cmd.append("--include-non-reusing")
        if _optional_bool(args, "verify_kernel"):
            cmd.append("--verify-kernel")
        if _optional_bool(args, "legacy_byte_metrics"):
            cmd.append("--legacy-byte-metrics")
        if _optional_str(args, "lean"):
            cmd.extend(["--lean", _require_str(args, "lean")])
        if _optional_bool(args, "no_compile_in_temp"):
            cmd.append("--no-compile-in-temp")
        if _optional_str(args, "antt_bin"):
            cmd.extend(["--antt-bin", _require_str(args, "antt_bin")])
        if _optional_str(args, "antt_export_bin"):
            cmd.extend(["--antt-export-bin", _require_str(args, "antt_export_bin")])
        if _optional_int(args, "step_limit") is not None:
            cmd.extend(["--step-limit", str(_optional_int(args, "step_limit"))])

    outcome = run_maam_cli(cmd, timeout=timeout + 30)
    payload = parse_json_payload(artifact_path.read_text(encoding="utf-8")) if artifact_path.is_file() else parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode not in (0, 2, 3) or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="maam_evaluate_reuse",
            project_path=anchor,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )

    art_sha = sha256_file(artifact_path) if artifact_path.is_file() else write_json_artifact(artifact_path, payload)
    b_id, bases, kb, native_exts = _extract_measurement_meta(payload)
    summary = {
        "mode": mode,
        "status": payload.get("status", "ok"),
        "verdict": payload.get("verdict"),
        "study_id": payload.get("study_id"),
        "pareto_comparison": payload.get("pareto_comparison"),
        "accounting": payload.get("accounting", payload.get("summary")),
        "axiom_ledger": payload.get("axiom_ledger"),
        "causal_effect_established": payload.get("causal_effect_established"),
    }
    status = "ok" if outcome.returncode == 0 else ("rejected" if outcome.returncode == 3 else "inconclusive")
    err_code = "ERR_VERIFICATION_REJECTED" if status == "rejected" else None
    env = _build_envelope(
        run_id=run_id,
        tool="maam_evaluate_reuse",
        status=status,
        error_code=err_code,
        backend=b_id,
        measurement_basis=bases,
        kernel_build=kb,
        native_extensions=native_exts,
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["maam_history"],
    )
    return _record_and_return(project_path=anchor, envelope=env)


def _tool_compress_analyze(args: dict[str, Any], _role: str) -> dict[str, Any]:
    action = _optional_str(args, "action") or "analyze"
    if action not in ("analyze", "scan"):
        raise ToolExecutionError("ERR_INVALID_PARAMS", "action must be analyze or scan")
    project_dir = _optional_str(args, "project_dir")
    maam_suite = _optional_str(args, "maam_suite")
    anchor = project_dir or maam_suite
    if not anchor:
        raise ToolExecutionError("ERR_INVALID_PARAMS", "provide project_dir (with modules) or maam_suite")

    try:
        script = resolve_skill_script("compress-lean-proofs", "scripts/compress_pipeline.py")
    except (FileNotFoundError, ValueError) as exc:
        raise ToolExecutionError("ERR_MISSING_SKILL_SCRIPT", str(exc)) from exc

    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()
    workdir_arg = _optional_str(args, "workdir")
    workdir = Path(workdir_arg).expanduser().resolve() if workdir_arg else allocate_workdir(anchor, run_id, f"compress-{action}")
    artifact_path = allocate_artifact_path(anchor, run_id, f"compress_{action}")

    cmd = [action, "--workdir", str(workdir), "--output", str(artifact_path)]
    if project_dir:
        cmd.extend(["--project-dir", project_dir])
    for m in _optional_str_list(args, "modules"):
        cmd.extend(["--module", m])
    for bm in _optional_str_list(args, "background_modules"):
        cmd.extend(["--background-module", bm])
    for t in _optional_str_list(args, "targets"):
        cmd.extend(["--target", t])
    if _optional_bool(args, "auto_targets"):
        cmd.append("--auto-targets")
    if maam_suite:
        cmd.extend(["--maam-suite", maam_suite])
    if _optional_str(args, "archive_bundle"):
        cmd.extend(["--archive-bundle", _require_str(args, "archive_bundle")])
    if _optional_str(args, "lean"):
        cmd.extend(["--lean", _require_str(args, "lean")])
    if _optional_bool(args, "no_lake_env"):
        cmd.append("--no-lake-env")
    if _optional_str(args, "study_id"):
        cmd.extend(["--study-id", _require_str(args, "study_id")])

    outcome = run_python_script(script, cmd, timeout=timeout)
    payload = parse_json_payload(artifact_path.read_text(encoding="utf-8")) if artifact_path.is_file() else parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="compress_analyze",
            project_path=anchor,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )

    art_sha = sha256_file(artifact_path) if artifact_path.is_file() else write_json_artifact(artifact_path, payload)
    summary = {
        "action": action,
        "workdir": str(workdir),
        "challenge_path": str(workdir / "challenge.json") if (workdir / "challenge.json").is_file() else None,
        "slice_md_path": str(workdir / "slice.md") if (workdir / "slice.md").is_file() else None,
        "cone_analysis_path": str(workdir / "cone-analysis.json") if (workdir / "cone-analysis.json").is_file() else None,
        "status": payload.get("status", "ok"),
        "baseline_tokens": payload.get("baseline_module_syntax_tokens", payload.get("module_syntax_tokens")),
        "dissolvable_clusters_count": len(payload.get("dissolvable_abstraction_clusters", []))
        if isinstance(payload.get("dissolvable_abstraction_clusters"), list)
        else None,
    }
    env = _build_envelope(
        run_id=run_id,
        tool="compress_analyze",
        status="ok",
        backend="lean4",
        measurement_basis=["lean4-syntax-v1", "lean4-expr-alpha-dag-v1"],
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["compress_unroll_or_check", "compress_verify_and_export"],
    )
    return _record_and_return(project_path=anchor, envelope=env)


def _tool_compress_unroll_or_check(args: dict[str, Any], _role: str) -> dict[str, Any]:
    action = _require_str(args, "action")
    if action not in ("unroll", "check"):
        raise ToolExecutionError("ERR_INVALID_PARAMS", "action must be unroll or check")
    try:
        script = resolve_skill_script("compress-lean-proofs", "scripts/compress_pipeline.py")
    except (FileNotFoundError, ValueError) as exc:
        raise ToolExecutionError("ERR_MISSING_SKILL_SCRIPT", str(exc)) from exc

    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()
    project_dir = _optional_str(args, "project_dir")
    analyze_dir = _optional_str(args, "analyze_dir")
    anchor = project_dir or analyze_dir or _optional_str(args, "source_dir")
    artifact_path = allocate_artifact_path(anchor, run_id, f"compress_{action}")

    if action == "check":
        proj = _require_str(args, "project_dir")
        modules = _optional_str_list(args, "modules")
        if not modules:
            raise ToolExecutionError("ERR_INVALID_PARAMS", "check action requires non-empty `modules`")
        cmd = ["check", "--project-dir", proj, "--output", str(artifact_path)]
        for m in modules:
            cmd.extend(["--module", m])
        for bm in _optional_str_list(args, "background_modules"):
            cmd.extend(["--background-module", bm])
        if _optional_str(args, "lean"):
            cmd.extend(["--lean", _require_str(args, "lean")])
        if _optional_bool(args, "no_lake_env"):
            cmd.append("--no-lake-env")
        if _optional_bool(args, "no_linters"):
            cmd.append("--no-linters")
        if _optional_bool(args, "strict_mathlib_linters"):
            cmd.append("--strict-mathlib-linters")
        if _optional_str(args, "workdir"):
            cmd.extend(["--workdir", _require_str(args, "workdir")])
        used_workdir = _optional_str(args, "workdir")
    else:
        mode = _optional_str(args, "mode") or "inline"
        if mode not in ("inline", "cluster", "clean-room", "splice"):
            raise ToolExecutionError("ERR_INVALID_PARAMS", "unroll mode must be inline, cluster, clean-room, or splice")
        workdir_arg = _optional_str(args, "workdir")
        workdir = Path(workdir_arg).expanduser().resolve() if workdir_arg else allocate_workdir(anchor, run_id, f"unroll-{mode}")
        used_workdir = str(workdir)
        cmd = ["unroll", "--mode", mode, "--workdir", str(workdir), "--output", str(artifact_path)]
        if analyze_dir:
            cmd.extend(["--analyze-dir", analyze_dir])
        if _optional_str(args, "cluster"):
            cmd.extend(["--cluster", _require_str(args, "cluster")])
        for td in _optional_str_list(args, "target_decls"):
            cmd.extend(["--target-decl", td])
        if _optional_str(args, "manifest"):
            cmd.extend(["--manifest", _require_str(args, "manifest")])
        if _optional_str(args, "solution_dir"):
            cmd.extend(["--solution-dir", _require_str(args, "solution_dir")])
        if _optional_str(args, "source_dir"):
            cmd.extend(["--source-dir", _require_str(args, "source_dir")])
        if project_dir:
            cmd.extend(["--project-dir", project_dir])
        if _optional_str(args, "lean"):
            cmd.extend(["--lean", _require_str(args, "lean")])
        if _optional_bool(args, "no_lake_env"):
            cmd.append("--no-lake-env")
        if _optional_bool(args, "strict_mathlib_linters"):
            cmd.append("--strict-mathlib-linters")
        if _optional_int(args, "max_inline_lines") is not None:
            cmd.extend(["--max-inline-lines", str(_optional_int(args, "max_inline_lines"))])
        if _optional_int(args, "max_inlines") is not None:
            cmd.extend(["--max-inlines", str(_optional_int(args, "max_inlines"))])
        if _optional_bool(args, "no_prune_dead"):
            cmd.append("--no-prune-dead")
        if _optional_bool(args, "no_prune_imports"):
            cmd.append("--no-prune-imports")

    outcome = run_python_script(script, cmd, timeout=timeout)
    payload = parse_json_payload(artifact_path.read_text(encoding="utf-8")) if artifact_path.is_file() else parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="compress_unroll_or_check",
            project_path=anchor,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )

    art_sha = sha256_file(artifact_path) if artifact_path.is_file() else write_json_artifact(artifact_path, payload)
    summary = {
        "action": action,
        "workdir": used_workdir,
        "status": payload.get("status", "ok"),
        "compile_seconds": payload.get("compile_seconds"),
        "warnings": payload.get("warnings"),
    }
    env = _build_envelope(
        run_id=run_id,
        tool="compress_unroll_or_check",
        status="ok",
        backend="lean4",
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["compress_verify_and_export"],
    )
    return _record_and_return(project_path=anchor, envelope=env)


def _tool_compress_verify_and_export(args: dict[str, Any], _role: str) -> dict[str, Any]:
    challenge = _require_str(args, "challenge")
    source_dir = _require_str(args, "source_dir")
    project_dir = _optional_str(args, "project_dir")
    anchor = project_dir or source_dir
    try:
        script = resolve_skill_script("compress-lean-proofs", "scripts/compress_pipeline.py")
    except (FileNotFoundError, ValueError) as exc:
        raise ToolExecutionError("ERR_MISSING_SKILL_SCRIPT", str(exc)) from exc

    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()
    workdir_arg = _optional_str(args, "workdir")
    workdir = Path(workdir_arg).expanduser().resolve() if workdir_arg else allocate_workdir(anchor, run_id, "compress-verify")
    artifact_path = allocate_artifact_path(anchor, run_id, "compress_verify")

    cmd = ["verify", "--challenge", challenge, "--source-dir", source_dir, "--workdir", str(workdir), "--output", str(artifact_path)]
    if project_dir:
        cmd.extend(["--project-dir", project_dir])
    for m in _optional_str_list(args, "modules"):
        cmd.extend(["--module", m])
    if _optional_str(args, "baseline_audit"):
        cmd.extend(["--baseline-audit", _require_str(args, "baseline_audit")])
    if _optional_str(args, "lean"):
        cmd.extend(["--lean", _require_str(args, "lean")])
    if _optional_bool(args, "no_lake_env"):
        cmd.append("--no-lake-env")
    if _optional_bool(args, "inspect_sites"):
        cmd.append("--inspect-sites")
    if _optional_bool(args, "overwrite"):
        cmd.append("--overwrite")
    if _optional_bool(args, "strict_mathlib_linters"):
        cmd.append("--strict-mathlib-linters")

    outcome = run_python_script(script, cmd, timeout=timeout)
    payload = parse_json_payload(artifact_path.read_text(encoding="utf-8")) if artifact_path.is_file() else parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="compress_verify_and_export",
            project_path=anchor,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )

    art_sha = sha256_file(artifact_path) if artifact_path.is_file() else write_json_artifact(artifact_path, payload)
    export_summary: dict[str, Any] | None = None
    export_dir = _optional_str(args, "export_study_dir")
    if export_dir:
        receipt_path = workdir / "compression-receipt.json"
        if not receipt_path.is_file():
            receipt_path = artifact_path
        ecmd = ["export-study", "--receipt", str(receipt_path), "--output-dir", export_dir]
        if _optional_str(args, "candidate_id"):
            ecmd.extend(["--candidate-id", _require_str(args, "candidate_id")])
        for cm in _optional_str_list(args, "candidate_modules"):
            ecmd.extend(["--candidate-module", cm])
        if _optional_str(args, "candidate_dir"):
            ecmd.extend(["--candidate-dir", _require_str(args, "candidate_dir")])
        if _optional_str(args, "treatment_dir"):
            ecmd.extend(["--treatment-dir", _require_str(args, "treatment_dir")])
        for tm in _optional_str_list(args, "treatment_modules"):
            ecmd.extend(["--treatment-module", tm])
        e_out = run_python_script(script, ecmd, timeout=min(timeout, 120))
        export_summary = {
            "returncode": e_out.returncode,
            "export_dir": export_dir,
            "study_json": str(Path(export_dir).expanduser().resolve() / "study.json"),
            "parsed": parse_json_payload(e_out.stdout),
        }

    summary = {
        "workdir": str(workdir),
        "status": payload.get("status", "verified"),
        "verdict": payload.get("verdict"),
        "clean_kernel_axioms": payload.get("clean_kernel_axioms"),
        "module_syntax_tokens": payload.get("module_syntax_tokens"),
        "alpha_kernel_dag_nodes": payload.get("alpha_kernel_dag_nodes"),
        "export_study": export_summary,
    }
    env = _build_envelope(
        run_id=run_id,
        tool="compress_verify_and_export",
        status="ok",
        backend="lean4",
        measurement_basis=["lean4-syntax-v1", "lean4-expr-alpha-dag-v1"],
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["maam_evaluate_reuse"],
    )
    return _record_and_return(project_path=anchor, envelope=env)


def _tool_discover_audit(args: dict[str, Any], _role: str) -> dict[str, Any]:
    workspace = _require_str(args, "workspace")
    mode = _optional_str(args, "mode") or "converge"
    if mode not in ("diverge", "converge"):
        raise ToolExecutionError("ERR_INVALID_PARAMS", "mode must be diverge or converge")
    try:
        script = resolve_skill_script("discover-math-theory", "scripts/discovery_harness.py")
    except (FileNotFoundError, ValueError) as exc:
        raise ToolExecutionError("ERR_MISSING_SKILL_SCRIPT", str(exc)) from exc

    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()
    artifact_path = allocate_artifact_path(workspace, run_id, f"discover_audit_{mode}")

    cmd = ["audit", "--workspace", workspace, "--mode", mode, "--timeout", str(timeout), "--output", str(artifact_path)]
    if _optional_str(args, "flagships"):
        cmd.extend(["--flagships", _require_str(args, "flagships")])
    if _optional_str(args, "prior_art_axioms"):
        cmd.extend(["--prior-art-axioms", _require_str(args, "prior_art_axioms")])
    if _optional_str(args, "classical_bypass"):
        cmd.extend(["--classical-bypass", _require_str(args, "classical_bypass")])
    if _optional_str(args, "lean"):
        cmd.extend(["--lean", _require_str(args, "lean")])

    outcome = run_python_script(script, cmd, timeout=timeout + 30)
    payload = parse_json_payload(artifact_path.read_text(encoding="utf-8")) if artifact_path.is_file() else parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="discover_audit",
            project_path=workspace,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )

    art_sha = sha256_file(artifact_path) if artifact_path.is_file() else write_json_artifact(artifact_path, payload)
    rebrand = payload.get("rebrand_risk_diagnostics") if isinstance(payload.get("rebrand_risk_diagnostics"), dict) else {}
    acct = payload.get("structural_accounting") if isinstance(payload.get("structural_accounting"), dict) else {}
    ax = payload.get("axioms") if isinstance(payload.get("axioms"), dict) else {}
    summary = {
        "mode": mode,
        "status": payload.get("status"),
        "workspace_mode": payload.get("workspace_mode"),
        "lean_version": payload.get("lean_version"),
        "flagship_preservation": payload.get("flagship_preservation"),
        "clean_axioms_checked": ax.get("clean_axioms_checked"),
        "allowed_prior_art_axioms_used": ax.get("allowed_prior_art_axioms_used", []),
        "forbidden_axioms": ax.get("forbidden_axioms", {}),
        "theory_syntax_tokens": acct.get("theory_syntax_tokens"),
        "models_syntax_tokens": acct.get("models_syntax_tokens"),
        "unused_theory_decls_in_models": acct.get("unused_theory_decls_in_models"),
        "rebrand_risk_level": rebrand.get("risk_level"),
        "rebrand_flags": rebrand.get("flags", []),
    }
    next_steps = ["discover_freeze_flagships"] if mode == "diverge" else ["discover_blind_cycle", "maam_audit_project"]
    env = _build_envelope(
        run_id=run_id,
        tool="discover_audit",
        status="ok" if payload.get("status") == "verified" else "rejected",
        error_code=None if payload.get("status") == "verified" else "ERR_VERIFICATION_REJECTED",
        backend="lean4",
        measurement_basis=["lean4-syntax-v1"],
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=next_steps,
    )
    return _record_and_return(project_path=workspace, envelope=env)


def _tool_discover_freeze_flagships(args: dict[str, Any], _role: str) -> dict[str, Any]:
    workspace = _require_str(args, "workspace")
    flagships = _optional_str_list(args, "flagships")
    if not flagships:
        raise ToolExecutionError("ERR_INVALID_PARAMS", "flagships must be a non-empty list of fully qualified theorem names")
    try:
        script = resolve_skill_script("discover-math-theory", "scripts/discovery_harness.py")
    except (FileNotFoundError, ValueError) as exc:
        raise ToolExecutionError("ERR_MISSING_SKILL_SCRIPT", str(exc)) from exc

    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()
    output_arg = _optional_str(args, "output")
    output_path = Path(output_arg).expanduser().resolve() if output_arg else (Path(workspace).expanduser().resolve() / "flagships.json")
    artifact_path = allocate_artifact_path(workspace, run_id, "discover_freeze_flagships")

    cmd = ["freeze-flagships", "--workspace", workspace, "--output", str(output_path), "--timeout", str(timeout)]
    for f in flagships:
        cmd.extend(["--flagship", f])
    if _optional_str(args, "prior_art_axioms"):
        cmd.extend(["--prior-art-axioms", _require_str(args, "prior_art_axioms")])
    if _optional_str(args, "lean"):
        cmd.extend(["--lean", _require_str(args, "lean")])

    outcome = run_python_script(script, cmd, timeout=timeout + 30)
    payload = parse_json_payload(output_path.read_text(encoding="utf-8")) if output_path.is_file() else parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="discover_freeze_flagships",
            project_path=workspace,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )

    art_sha = write_json_artifact(artifact_path, payload)
    frozen_list = payload.get("flagships") if isinstance(payload.get("flagships"), list) else []
    summary = {
        "flagships_file": str(output_path),
        "flagships_sha256": sha256_file(output_path) if output_path.is_file() else None,
        "frozen_count": len(frozen_list),
        "flagship_names": [f.get("name") for f in frozen_list if isinstance(f, dict)],
        "workspace_mode": payload.get("workspace_mode"),
    }
    env = _build_envelope(
        run_id=run_id,
        tool="discover_freeze_flagships",
        status="ok",
        backend="lean4",
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["discover_audit"],
    )
    return _record_and_return(project_path=workspace, envelope=env)


def _is_path_inside(candidate: Path, parent: Path) -> bool:
    try:
        candidate.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _tool_discover_blind_cycle(args: dict[str, Any], role: str) -> dict[str, Any]:
    action = _require_str(args, "action")
    if action not in ("pack", "verify"):
        raise ToolExecutionError("ERR_INVALID_PARAMS", "action must be pack or verify")
    if role == "blind-reviewer" and action != "verify":
        raise ToolExecutionError(
            "ERR_ROLE_FORBIDDEN",
            "role `blind-reviewer` may only invoke discover_blind_cycle with action=`verify`",
        )

    timeout = clamp_timeout(_optional_int(args, "timeout"))
    run_id = make_run_id()

    if action == "pack":
        workspace = Path(_require_str(args, "workspace")).expanduser().resolve()
        out_dir_arg = _optional_str(args, "output_dir")
        out_dir = Path(out_dir_arg).expanduser().resolve() if out_dir_arg else allocate_workdir(workspace, run_id, "blind-kit")
        if _is_path_inside(out_dir, workspace):
            raise ToolExecutionError(
                "ERR_BLIND_ISOLATION_VIOLATION",
                f"blind-kit output_dir ({out_dir}) must lie outside the author workspace ({workspace})",
            )
        try:
            script = resolve_skill_script("discover-math-theory", "scripts/discovery_harness.py")
        except (FileNotFoundError, ValueError) as exc:
            raise ToolExecutionError("ERR_MISSING_SKILL_SCRIPT", str(exc)) from exc

        artifact_path = allocate_artifact_path(workspace, run_id, "discover_pack_blind")
        cmd = ["pack-blind", "--workspace", str(workspace), "--output-dir", str(out_dir)]
        if _optional_bool(args, "overwrite"):
            cmd.append("--overwrite")
        outcome = run_python_script(script, cmd, timeout=timeout)
        payload = parse_json_payload(outcome.stdout)
        if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
            return _handle_subprocess_failure(
                run_id=run_id,
                tool="discover_blind_cycle",
                project_path=workspace,
                outcome=outcome,
                artifact_path=artifact_path,
                parsed_payload=payload,
            )
        art_sha = write_json_artifact(artifact_path, payload)
        summary = {
            "action": "pack",
            "blind_kit_dir": str(out_dir),
            "status": payload.get("status", "packed"),
            "manifest": payload.get("manifest"),
            "isolation_note": "Launch a fresh zero-history reviewer session rooted at blind_kit_dir; ModelsAndApplications.lean and novelty-audit.md were omitted.",
        }
        env = _build_envelope(
            run_id=run_id,
            tool="discover_blind_cycle",
            status="ok",
            backend="lean4",
            summary=summary,
            artifact_path=artifact_path,
            artifact_sha256=art_sha,
            duration_seconds=outcome.duration_seconds,
            next_actions=["discover_blind_cycle"],
        )
        return _record_and_return(project_path=workspace, envelope=env)

    # action == "verify"
    blind_kit_dir = Path(_require_str(args, "blind_kit_dir")).expanduser().resolve()
    verify_script = blind_kit_dir / "verify_blind.py"
    if not verify_script.is_file():
        raise ToolExecutionError(
            "ERR_INVALID_PARAMS",
            f"blind_kit_dir does not contain verify_blind.py: {blind_kit_dir}",
        )
    artifact_path = allocate_artifact_path(blind_kit_dir, run_id, "discover_verify_blind")
    outcome = run_python_script(verify_script, [], cwd=blind_kit_dir, timeout=timeout)
    payload = parse_json_payload(outcome.stdout)
    if outcome.timed_out or outcome.returncode != 0 or not isinstance(payload, dict):
        return _handle_subprocess_failure(
            run_id=run_id,
            tool="discover_blind_cycle",
            project_path=blind_kit_dir,
            outcome=outcome,
            artifact_path=artifact_path,
            parsed_payload=payload,
        )
    art_sha = write_json_artifact(artifact_path, payload)
    summary = {
        "action": "verify",
        "blind_kit_dir": str(blind_kit_dir),
        "status": payload.get("status"),
        "extension_tokens": payload.get("extension_tokens"),
        "extension_theorems": payload.get("extension_theorems"),
        "theory_decl_direct_reuse_count": payload.get("theory_decl_direct_reuse_count"),
        "theory_decl_transitive_reuse_count": payload.get("theory_decl_transitive_reuse_count"),
        "theory_decl_transitive_reuse_ratio": payload.get("theory_decl_transitive_reuse_ratio"),
        "theory_total_decls": payload.get("theory_total_decls"),
        "clean_axioms_checked": payload.get("clean_axioms_checked"),
        "allowed_prior_art_axioms_used": payload.get("allowed_prior_art_axioms_used", []),
    }
    env = _build_envelope(
        run_id=run_id,
        tool="discover_blind_cycle",
        status="ok" if payload.get("status") == "verified" else "rejected",
        error_code=None if payload.get("status") == "verified" else "ERR_VERIFICATION_REJECTED",
        backend="lean4",
        summary=summary,
        artifact_path=artifact_path,
        artifact_sha256=art_sha,
        duration_seconds=outcome.duration_seconds,
        next_actions=["maam_audit_project"],
    )
    return _record_and_return(project_path=blind_kit_dir, envelope=env)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

TOOL_SPECS: tuple[ToolSpec, ...] = (
    ToolSpec(
        name="maam_doctor",
        group="env",
        description="Scoped read-only environment & client readiness diagnostic (Lean 4/Lake, AnTT, DSH, Codex, Antigravity).",
        input_schema={
            "type": "object",
            "properties": {
                "scope": {"type": "string", "enum": ["all", "lean4", "antt", "clients"], "default": "all"},
                "client": {"type": "string", "enum": ["all", "dsh", "codex", "antigravity"], "default": "all"},
                "dsh_profile": {"type": "string", "description": "Optional DSH profile name (e.g. web, desktop, default, global)."},
            },
            "additionalProperties": False,
        },
        handler=_tool_doctor,
    ),
    ToolSpec(
        name="maam_history",
        group="env",
        description="Read-only query over append-only `.maam-runs.jsonl` history stored in the user state directory.",
        input_schema={
            "type": "object",
            "properties": {
                "project": {"type": "string", "description": "Optional project path filter."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 20},
            },
            "additionalProperties": False,
        },
        handler=_tool_history,
    ),
    ToolSpec(
        name="maam_audit_project",
        group="audit",
        description="Run a fresh read-only kernel audit and structural accounting for a Lean 4 or AnTT project via `maam audit-project`.",
        input_schema={
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "backend": {"type": "string", "enum": ["auto", "lean4", "antt"], "default": "auto"},
                "lean": {"type": "string"},
                "no_compile_in_temp": {"type": "boolean", "default": False},
                "antt_bin": {"type": "string"},
                "antt_export_bin": {"type": "string"},
                "step_limit": {"type": "integer"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_audit_project,
    ),
    ToolSpec(
        name="maam_export_corpus",
        group="audit",
        description="Export declarations and dependency DAG from a Lean 4 or AnTT project to JSONL via `maam export-corpus`.",
        input_schema={
            "type": "object",
            "required": ["project"],
            "properties": {
                "project": {"type": "string"},
                "backend": {"type": "string", "enum": ["auto", "lean4", "antt"], "default": "auto"},
                "output": {"type": "string", "description": "Optional target JSONL path; defaults to user state bucket."},
                "module": {"type": "string"},
                "targets": {"type": "array", "items": {"type": "string"}},
                "expand_prefixes": {"type": "array", "items": {"type": "string"}},
                "source_root": {"type": "string"},
                "revision": {"type": "string"},
                "include_non_safe": {"type": "boolean", "default": False},
                "condense_cycles": {"type": "boolean", "default": False},
                "self_check": {"type": "boolean", "default": False},
                "runner": {"type": "string", "enum": ["lake", "lean"]},
                "antt_bin": {"type": "string"},
                "antt_export_bin": {"type": "string"},
                "propositions": {"type": "array", "items": {"type": "string"}},
                "step_limit": {"type": "integer"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_export_corpus,
    ),
    ToolSpec(
        name="maam_mine_macros",
        group="audit",
        description="Run greedy macro mining, encapsulation retention health, and compression-debt analysis on an exported corpus.",
        input_schema={
            "type": "object",
            "required": ["corpus"],
            "properties": {
                "corpus": {"type": "string"},
                "backend": {"type": "string", "enum": ["auto", "lean4", "antt"], "default": "auto"},
                "root_targets": {"type": "array", "items": {"type": "string"}},
                "cost_unit": {"type": "string", "enum": ["auto", "source_tokens", "dag_nodes", "references"], "default": "auto"},
                "implicit_macros": {"type": "array", "items": {"type": "string"}},
                "source_root": {"type": "string"},
                "top_k": {"type": "integer", "minimum": 1, "maximum": 200, "default": 30},
                "condense_cycles": {"type": "boolean", "default": False},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_mine_macros,
    ),
    ToolSpec(
        name="maam_evaluate_reuse",
        group="audit",
        description="Evaluate whole-package reuse via `maam precompression` (study JSON) or `maam external-reuse` (Lean 4 / AnTT cohort).",
        input_schema={
            "type": "object",
            "properties": {
                "mode": {"type": "string", "enum": ["precompression", "external_reuse"], "default": "precompression"},
                "study": {"type": "string"},
                "backend": {"type": "string", "enum": ["auto", "lean4", "antt"], "default": "auto"},
                "manifest": {"type": "string"},
                "package_root": {"type": "string"},
                "papers_roots": {"type": "array", "items": {"type": "string"}},
                "study_id": {"type": "string"},
                "package_prefixes": {"type": "array", "items": {"type": "string"}},
                "candidate_subset_prefixes": {"type": "array", "items": {"type": "string"}},
                "assumption_prefixes": {"type": "array", "items": {"type": "string"}},
                "baselines": {"type": "array", "items": {"type": "string"}},
                "include_non_reusing": {"type": "boolean", "default": False},
                "verify_kernel": {"type": "boolean", "default": False},
                "legacy_byte_metrics": {"type": "boolean", "default": False},
                "lean": {"type": "string"},
                "no_compile_in_temp": {"type": "boolean", "default": False},
                "antt_bin": {"type": "string"},
                "antt_export_bin": {"type": "string"},
                "step_limit": {"type": "integer"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_evaluate_reuse,
    ),
    ToolSpec(
        name="compress_analyze",
        group="compress",
        description="Freeze root target contract `challenge.json` and diagnose local compression cone hotspots via `compress_pipeline.py`.",
        input_schema={
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["analyze", "scan"], "default": "analyze"},
                "project_dir": {"type": "string"},
                "modules": {"type": "array", "items": {"type": "string"}},
                "background_modules": {"type": "array", "items": {"type": "string"}},
                "targets": {"type": "array", "items": {"type": "string"}},
                "auto_targets": {"type": "boolean", "default": False},
                "maam_suite": {"type": "string"},
                "archive_bundle": {"type": "string"},
                "workdir": {"type": "string"},
                "lean": {"type": "string"},
                "no_lake_env": {"type": "boolean", "default": False},
                "study_id": {"type": "string"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_compress_analyze,
    ),
    ToolSpec(
        name="compress_unroll_or_check",
        group="compress",
        description="Run fast edit-loop Lean typecheck (`check`) or mechanical unroll/cluster/clean-room/splice (`unroll`).",
        input_schema={
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["unroll", "check"]},
                "mode": {"type": "string", "enum": ["inline", "cluster", "clean-room", "splice"], "default": "inline"},
                "project_dir": {"type": "string"},
                "modules": {"type": "array", "items": {"type": "string"}},
                "background_modules": {"type": "array", "items": {"type": "string"}},
                "analyze_dir": {"type": "string"},
                "cluster": {"type": "string"},
                "target_decls": {"type": "array", "items": {"type": "string"}},
                "manifest": {"type": "string"},
                "solution_dir": {"type": "string"},
                "source_dir": {"type": "string"},
                "workdir": {"type": "string"},
                "lean": {"type": "string"},
                "no_lake_env": {"type": "boolean", "default": False},
                "no_linters": {"type": "boolean", "default": False},
                "strict_mathlib_linters": {"type": "boolean", "default": False},
                "max_inline_lines": {"type": "integer"},
                "max_inlines": {"type": "integer"},
                "no_prune_dead": {"type": "boolean", "default": False},
                "no_prune_imports": {"type": "boolean", "default": False},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_compress_unroll_or_check,
    ),
    ToolSpec(
        name="compress_verify_and_export",
        group="compress",
        description="Verify compressed Lean sources against frozen `challenge.json` and optionally export read-only `study.json` for MAAM.",
        input_schema={
            "type": "object",
            "required": ["challenge", "source_dir"],
            "properties": {
                "challenge": {"type": "string"},
                "source_dir": {"type": "string"},
                "project_dir": {"type": "string"},
                "modules": {"type": "array", "items": {"type": "string"}},
                "baseline_audit": {"type": "string"},
                "workdir": {"type": "string"},
                "lean": {"type": "string"},
                "no_lake_env": {"type": "boolean", "default": False},
                "inspect_sites": {"type": "boolean", "default": False},
                "overwrite": {"type": "boolean", "default": False},
                "strict_mathlib_linters": {"type": "boolean", "default": False},
                "export_study_dir": {"type": "string"},
                "candidate_id": {"type": "string"},
                "candidate_modules": {"type": "array", "items": {"type": "string"}},
                "candidate_dir": {"type": "string"},
                "treatment_dir": {"type": "string"},
                "treatment_modules": {"type": "array", "items": {"type": "string"}},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_compress_verify_and_export,
    ),
    ToolSpec(
        name="discover_audit",
        group="discover",
        description="Run Dual-Stroke Lean 4 theory discovery audit (`diverge` or flagship-locked `converge`) with multi-line axiom stratification and anti-rebranding diagnostics.",
        input_schema={
            "type": "object",
            "required": ["workspace"],
            "properties": {
                "workspace": {"type": "string"},
                "mode": {"type": "string", "enum": ["diverge", "converge"], "default": "converge"},
                "flagships": {"type": "string"},
                "prior_art_axioms": {"type": "string"},
                "classical_bypass": {"type": "string"},
                "lean": {"type": "string"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_discover_audit,
    ),
    ToolSpec(
        name="discover_freeze_flagships",
        group="discover",
        description="Freeze exact Lean kernel types of Stroke-1 flagship theorems and separation witnesses into `flagships.json`.",
        input_schema={
            "type": "object",
            "required": ["workspace", "flagships"],
            "properties": {
                "workspace": {"type": "string"},
                "flagships": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "prior_art_axioms": {"type": "string"},
                "output": {"type": "string"},
                "lean": {"type": "string"},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_discover_freeze_flagships,
    ),
    ToolSpec(
        name="discover_blind_cycle",
        group="discover",
        description="Pack an anonymized read-only `blind-kit/` outside the author workspace (`action=pack`) or verify `BlindExtension.lean` inside a blind kit (`action=verify`).",
        input_schema={
            "type": "object",
            "required": ["action"],
            "properties": {
                "action": {"type": "string", "enum": ["pack", "verify"]},
                "workspace": {"type": "string", "description": "Required when action=pack."},
                "output_dir": {"type": "string", "description": "Optional target dir outside workspace when action=pack."},
                "overwrite": {"type": "boolean", "default": False},
                "blind_kit_dir": {"type": "string", "description": "Required when action=verify."},
                "timeout": {"type": "integer", "minimum": 1, "maximum": 900, "default": 300},
            },
            "additionalProperties": False,
        },
        handler=_tool_discover_blind_cycle,
    ),
)

TOOL_MAP: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}


def list_tools_for_role(role: str = "full") -> list[ToolSpec]:
    valid = validate_role(role)
    allowed = ROLE_ALLOWED_TOOLS[valid]
    return [spec for spec in TOOL_SPECS if spec.name in allowed]


def invoke_tool(name: str, arguments: dict[str, Any] | None = None, *, role: str = "full") -> tuple[dict[str, Any], bool]:
    """Execute a named tool under role gating. Returns ``(envelope, is_error)``."""
    valid_role = validate_role(role)
    spec = TOOL_MAP.get(name)
    if spec is None:
        env = _build_envelope(
            run_id=make_run_id(),
            tool=name,
            status="error",
            error_code="ERR_UNKNOWN_TOOL",
            summary={"message": f"unknown tool: {name}"},
        )
        return env, True
    if name not in ROLE_ALLOWED_TOOLS[valid_role]:
        env = _build_envelope(
            run_id=make_run_id(),
            tool=name,
            status="error",
            error_code="ERR_ROLE_FORBIDDEN",
            summary={"message": f"tool `{name}` is not permitted under role `{valid_role}`"},
        )
        return env, True
    raw_args = arguments if arguments is not None else {}
    if not isinstance(raw_args, dict):
        env = _build_envelope(
            run_id=make_run_id(),
            tool=name,
            status="error",
            error_code="ERR_INVALID_PARAMS",
            summary={"message": "tool arguments must be a JSON object"},
        )
        return env, True
    try:
        envelope = spec.handler(raw_args, valid_role)
        is_err = envelope.get("status") not in ("ok", "ready", "partial")
        return envelope, is_err
    except ToolExecutionError as exc:
        env = _build_envelope(
            run_id=make_run_id(),
            tool=name,
            status="error",
            error_code=exc.error_code,
            summary={"message": exc.message, **exc.details},
        )
        return env, True
    except (ValueError, OSError) as exc:
        env = _build_envelope(
            run_id=make_run_id(),
            tool=name,
            status="error",
            error_code="ERR_INVALID_PARAMS",
            summary={"message": str(exc)},
        )
        return env, True
