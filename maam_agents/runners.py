"""Isolated subprocess execution helpers with process-group timeout cleanup.

All delegations to ``maam`` and standalone ``skills/*`` scripts run in child
processes with captured stdout/stderr so the MCP stdio channel can never be
polluted and child process trees (lean/lake/antt) are cleanly reaped on timeout.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from typing import Any

from . import DEFAULT_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS


@dataclass(frozen=True)
class SubprocessOutcome:
    command: list[str]
    returncode: int | None
    stdout: str
    stderr: str
    timed_out: bool
    duration_seconds: float


def clamp_timeout(timeout: int | float | None, default: int = DEFAULT_TIMEOUT_SECONDS) -> int:
    if timeout is None:
        return default
    val = int(timeout)
    if val < 1:
        raise ValueError("timeout must be >= 1 second")
    if val > MAX_TIMEOUT_SECONDS:
        raise ValueError(f"timeout exceeds maximum allowed {MAX_TIMEOUT_SECONDS}s")
    return val


def run_isolated_subprocess(
    cmd: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: int | float | None = None,
    env_extra: dict[str, str] | None = None,
) -> SubprocessOutcome:
    """Execute a command in a dedicated process group with strict stdio isolation."""
    effective_timeout = clamp_timeout(timeout)
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    # Ensure child Python processes resolve the active repo if editable-installed or source-run.
    repo_root = str(Path(__file__).resolve().parents[1])
    existing_py = env.get("PYTHONPATH", "")
    if repo_root not in existing_py.split(os.pathsep) and (Path(repo_root) / "maam").is_dir():
        env["PYTHONPATH"] = f"{repo_root}{os.pathsep}{existing_py}" if existing_py else repo_root

    start = time.monotonic()
    popen_kwargs: dict[str, Any] = {
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "stdin": subprocess.DEVNULL,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "cwd": str(cwd) if cwd is not None else None,
        "env": env,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=effective_timeout)
        elapsed = round(time.monotonic() - start, 3)
        return SubprocessOutcome(
            command=list(cmd),
            returncode=proc.returncode,
            stdout=stdout,
            stderr=stderr,
            timed_out=False,
            duration_seconds=elapsed,
        )
    except subprocess.TimeoutExpired:
        _terminate_process_group(proc)
        try:
            stdout, stderr = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            _kill_process_group(proc)
            stdout, stderr = proc.communicate()
        elapsed = round(time.monotonic() - start, 3)
        return SubprocessOutcome(
            command=list(cmd),
            returncode=None,
            stdout=stdout or "",
            stderr=stderr or "",
            timed_out=True,
            duration_seconds=elapsed,
        )


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGTERM)
            return
        except ProcessLookupError:
            return
        except OSError:
            pass
    try:
        proc.terminate()
    except OSError:
        pass


def _kill_process_group(proc: subprocess.Popen[str]) -> None:
    if os.name == "posix":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except ProcessLookupError:
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def run_maam_cli(
    maam_args: list[str],
    *,
    timeout: int | float | None = None,
    cwd: str | Path | None = None,
) -> SubprocessOutcome:
    """Invoke ``python3 -m maam ...`` via isolated subprocess."""
    return run_isolated_subprocess(
        [sys.executable, "-m", "maam", *maam_args],
        cwd=cwd,
        timeout=timeout,
    )


def run_python_script(
    script_path: Path,
    script_args: list[str],
    *,
    timeout: int | float | None = None,
    cwd: str | Path | None = None,
) -> SubprocessOutcome:
    """Invoke a standalone Python script via isolated subprocess."""
    return run_isolated_subprocess(
        [sys.executable, str(script_path), *script_args],
        cwd=cwd,
        timeout=timeout,
    )


def parse_json_payload(text: str) -> Any | None:
    """Parse JSON from stdout/file text, tolerating leading diagnostic lines if needed."""
    stripped = text.strip()
    if not stripped:
        return None
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        pass
    # Fallback: locate last top-level JSON object block if warnings preceded stdout JSON.
    for idx in range(len(stripped)):
        if stripped[idx] in ("{", "["):
            try:
                return json.loads(stripped[idx:])
            except json.JSONDecodeError:
                continue
    return None


def truncate_text(text: str, max_chars: int = 1200) -> str:
    if len(text) <= max_chars:
        return text
    head = text[: max_chars // 2]
    tail = text[-(max_chars // 2) :]
    return f"{head}\n... [truncated {len(text) - max_chars} chars] ...\n{tail}"
