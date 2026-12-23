"""Thin, zero-dependency agent integration layer (MCP + CLI + setup) for MAAM.

This package sits strictly above ``maam/`` and ``skills/`` with one-way delegation:
``maam/`` and standalone skills must never import ``maam_agents``.
"""
from __future__ import annotations

import os
from pathlib import Path
import sys

__version__ = "0.3.0"

ENVELOPE_SCHEMA_VERSION = "maam-agents-envelope-v1"
SUPPORTED_CLIENTS: tuple[str, ...] = ("dsh", "codex", "antigravity")
SUPPORTED_ROLES: tuple[str, ...] = (
    "full",
    "auditor",
    "compressor",
    "discover-author",
    "blind-reviewer",
)
SUPPORTED_MCP_VERSIONS: tuple[str, ...] = ("2025-03-26", "2024-11-05")
DEFAULT_TIMEOUT_SECONDS = 300
MAX_TIMEOUT_SECONDS = 900
DEFAULT_ENVELOPE_MAX_BYTES = 8192


def locate_skills_root() -> Path | None:
    """Locate the canonical MAAM ``skills/`` directory across repo and wheel installs."""
    env_override = os.environ.get("MAAM_SKILLS_DIR")
    if env_override:
        cand = Path(env_override).expanduser().resolve()
        if cand.is_dir():
            return cand

    repo_cand = Path(__file__).resolve().parents[1] / "skills"
    if repo_cand.is_dir():
        return repo_cand

    for base in (Path(sys.prefix), Path(sys.base_prefix)):
        installed_cand = base / "share" / "maam_agents" / "skills"
        if installed_cand.is_dir():
            return installed_cand

    return None


def resolve_skill_script(skill_name: str, rel_path: str) -> Path:
    """Resolve a standalone skill script path, raising FileNotFoundError if absent."""
    skills_root = locate_skills_root()
    if skills_root is None:
        raise FileNotFoundError(
            "MAAM skills directory could not be located. "
            "Install MAAM with bundled skills data or set MAAM_SKILLS_DIR."
        )
    target = (skills_root / skill_name / rel_path).resolve()
    try:
        target.relative_to(skills_root.resolve())
    except ValueError as exc:
        raise ValueError(f"skill script path escapes skills root: {rel_path}") from exc
    if not target.is_file():
        raise FileNotFoundError(f"missing skill script: {target}")
    return target
