"""User-level read-only-safe artifact storage and append-only run history ledger.

Artifacts and ``.maam-runs.jsonl`` are stored exclusively under the user state directory
(``$MAAM_AGENTS_STATE_DIR`` or ``$XDG_STATE_HOME/maam-agents`` or
``~/.local/state/maam-agents``), never polluting audited project directories.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
from typing import Any


def get_state_root() -> Path:
    """Return the user-level state directory for maam_agents artifacts and run logs."""
    explicit = os.environ.get("MAAM_AGENTS_STATE_DIR")
    if explicit:
        return Path(explicit).expanduser().resolve()
    xdg = os.environ.get("XDG_STATE_HOME")
    if xdg:
        return (Path(xdg).expanduser() / "maam-agents").resolve()
    return (Path.home() / ".local" / "state" / "maam-agents").resolve()


def make_run_id() -> str:
    """Generate a unique UTC-sortable run identifier."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(3)}"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def project_bucket_id(project_path: str | Path | None) -> str:
    if project_path is None:
        return "global"
    resolved = str(Path(project_path).expanduser().resolve())
    return hashlib.sha256(resolved.encode("utf-8")).hexdigest()[:16]


def project_bucket_dir(project_path: str | Path | None) -> Path:
    bucket = get_state_root() / "projects" / project_bucket_id(project_path)
    bucket.mkdir(parents=True, exist_ok=True)
    return bucket


def allocate_artifact_path(
    project_path: str | Path | None,
    run_id: str,
    tool_name: str,
    suffix: str = ".json",
) -> Path:
    """Allocate a fresh non-existing artifact path inside the user state bucket."""
    bucket = project_bucket_dir(project_path)
    safe_tool = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in tool_name)
    artifacts_dir = bucket / "artifacts"
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    return artifacts_dir / f"{run_id}-{safe_tool}{suffix}"


def allocate_workdir(
    project_path: str | Path | None,
    run_id: str,
    label: str,
) -> Path:
    """Allocate a fresh non-existing working directory inside the user state bucket."""
    bucket = project_bucket_dir(project_path)
    safe_label = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in label)
    work_root = bucket / "workdirs"
    work_root.mkdir(parents=True, exist_ok=True)
    return work_root / f"{run_id}-{safe_label}"


def write_json_artifact(path: Path, payload: Any) -> str:
    """Atomically write UTF-8 JSON artifact without overwriting existing files."""
    if path.exists() or path.is_symlink():
        raise FileExistsError(f"artifact already exists: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_bytes(encoded)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return sha256_bytes(encoded)


def append_run_record(project_path: str | Path | None, record: dict[str, Any]) -> Path:
    """Append a single JSONL record into the bucket's ``.maam-runs.jsonl``."""
    bucket = project_bucket_dir(project_path)
    log_path = bucket / ".maam-runs.jsonl"
    entry = dict(record)
    entry.setdefault("timestamp_utc", datetime.now(timezone.utc).isoformat())
    if project_path is not None:
        entry.setdefault("project_resolved", str(Path(project_path).expanduser().resolve()))
    line = json.dumps(entry, ensure_ascii=False, allow_nan=False) + "\n"
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write(line)
    return log_path


def read_history(
    project_path: str | Path | None = None,
    *,
    limit: int = 20,
) -> dict[str, Any]:
    """Read append-only run history without mutating any project directory."""
    if limit < 1:
        limit = 1
    if limit > 200:
        limit = 200

    state_root = get_state_root()
    projects_dir = state_root / "projects"
    log_files: list[Path] = []

    if project_path is not None:
        cand = projects_dir / project_bucket_id(project_path) / ".maam-runs.jsonl"
        if cand.is_file():
            log_files.append(cand)
    elif projects_dir.is_dir():
        for bucket in sorted(projects_dir.iterdir()):
            cand = bucket / ".maam-runs.jsonl"
            if cand.is_file():
                log_files.append(cand)

    records: list[dict[str, Any]] = []
    malformed_lines = 0
    for lf in log_files:
        for raw in lf.read_text(encoding="utf-8", errors="replace").splitlines():
            raw = raw.strip()
            if not raw:
                continue
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    records.append(parsed)
                else:
                    malformed_lines += 1
            except json.JSONDecodeError:
                malformed_lines += 1

    records.sort(key=lambda r: str(r.get("timestamp_utc", "")), reverse=True)
    sliced = records[:limit]
    status_counts: dict[str, int] = {}
    for rec in records:
        st = str(rec.get("status", "unknown"))
        status_counts[st] = status_counts.get(st, 0) + 1

    return {
        "state_root": str(state_root),
        "project_filter": str(Path(project_path).expanduser().resolve()) if project_path is not None else None,
        "total_runs_recorded": len(records),
        "returned_runs": len(sliced),
        "status_counts": status_counts,
        "malformed_lines_skipped": malformed_lines,
        "runs": sliced,
    }
