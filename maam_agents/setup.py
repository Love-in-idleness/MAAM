"""REA-style dry-run/plan/backup/apply setup and clean uninstall for DSH, Codex, and Antigravity.

Never modifies ``~/.gemini/config/config.json`` and never installs external
toolchains (Lean, Lake, AnTT, Node.js, or Python).
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import sys
from typing import Any

from . import SUPPORTED_CLIENTS, __version__, locate_skills_root
from .config_editors import (
    ConfigEditError,
    atomic_write_with_backup,
    build_antigravity_mcp_entry,
    plan_antigravity_mcp_remove,
    plan_antigravity_mcp_upsert,
    plan_codex_remove,
    plan_codex_upsert,
    plan_dsh_remove,
    plan_dsh_upsert,
)
from .doctor import (
    detect_ephemeral_python,
    resolve_antigravity_config_dir,
    resolve_codex_home,
    resolve_dsh_home,
    resolve_dsh_patch_path,
)
from .state import sha256_file
from .tools import validate_role

PLUGIN_BUNDLED_SKILLS: tuple[str, ...] = (
    "maam-workbench",
    "compress-lean-proofs",
    "discover-math-theory",
)
SYNCED_SKILLS: tuple[str, ...] = PLUGIN_BUNDLED_SKILLS


def _iter_skill_files(skills_root: Path, skill_name: str) -> list[Path]:
    base = skills_root / skill_name
    if not base.is_dir():
        return []
    out: list[Path] = []
    for path in sorted(base.rglob("*")):
        if not path.is_file():
            continue
        if "__pycache__" in path.parts or path.suffix == ".pyc":
            continue
        out.append(path)
    return out


def _sync_skill_dir(skills_root: Path, skill_name: str, dest_dir: Path) -> dict[str, str]:
    """Copy a single canonical skill tree cleanly and return relative-path SHA-256 map."""
    src_dir = skills_root / skill_name
    if not src_dir.is_dir():
        raise FileNotFoundError(f"canonical skill directory not found: {src_dir}")
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.parent.mkdir(parents=True, exist_ok=True)
    hashes: dict[str, str] = {}
    for src_file in _iter_skill_files(skills_root, skill_name):
        rel_inside = src_file.relative_to(src_dir)
        dst_file = dest_dir / rel_inside
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        rel_key = src_file.relative_to(skills_root).as_posix()
        hashes[rel_key] = sha256_file(dst_file)
    return hashes


def _build_antigravity_plugin_json() -> dict[str, Any]:
    return {
        "name": "maam-workbench",
        "displayName": "MAAM Workbench",
        "description": (
            "Unified MAAM MCP server and skills for Lean 4 & AnTT kernel auditing, "
            "proof compression, macro mining, and Dual-Stroke math theory discovery."
        ),
        "repository": "https://github.com/Love-in-idleness/MAAM",
        "suggestedPrompts": [
            "Run a read-only MAAM kernel audit and macro mining report on this Lean 4 or AnTT project",
            "Analyze and compress the target Lean 4 theorem in this module while preserving its kernel contract",
            "Start a Dual-Stroke Lean 4 theory discovery audit and prepare an isolated blind fertility kit",
        ],
    }


def _resolve_python_exe(explicit: str | None) -> str:
    return str(Path(explicit).expanduser().resolve()) if explicit else str(Path(sys.executable).resolve())


def run_setup(
    *,
    client: str,
    apply: bool = False,
    role: str = "full",
    python_exe: str | None = None,
    dsh_profile: str | None = None,
    antigravity_mode: str = "plugin",
) -> dict[str, Any]:
    if client not in SUPPORTED_CLIENTS:
        raise ValueError(f"unsupported client {client!r}; supported clients: {SUPPORTED_CLIENTS}")
    valid_role = validate_role(role)
    if antigravity_mode not in ("plugin", "standalone"):
        raise ValueError("antigravity_mode must be `plugin` or `standalone`")

    skills_root = locate_skills_root()
    if skills_root is None or not (skills_root / "maam-workbench" / "SKILL.md").is_file():
        raise FileNotFoundError("canonical `skills/maam-workbench/SKILL.md` not found")

    py_exe = _resolve_python_exe(python_exe)
    py_info = detect_ephemeral_python(py_exe)
    warnings: list[str] = []
    if py_info["is_ephemeral"] and py_info["advice"]:
        warnings.append(f"{py_info['warning_code']}: {py_info['advice']}")

    planned_ops: list[dict[str, Any]] = []
    backups: list[str] = []
    post_notes: list[str] = []

    if client == "dsh":
        dsh_home = resolve_dsh_home()
        patch_path, chosen_profile = resolve_dsh_patch_path(dsh_profile, dsh_home=dsh_home)
        existing = patch_path.read_text(encoding="utf-8") if patch_path.is_file() else None
        edit = plan_dsh_upsert(existing, python_exe=py_exe, role=valid_role)
        skills_base = dsh_home / "skills"
        planned_ops.append(
            {
                "kind": "config_managed_block",
                "target": str(patch_path),
                "profile": chosen_profile,
                "action": edit.action,
                "changed": edit.changed,
                "backup_if_exists": patch_path.is_file(),
                "managed_block_preview": edit.managed_block,
            }
        )
        for sk in SYNCED_SKILLS:
            planned_ops.append(
                {
                    "kind": "skill_sync",
                    "skill": sk,
                    "source": str(skills_root / sk),
                    "target": str(skills_base / sk),
                    "files_count": len(_iter_skill_files(skills_root, sk)),
                }
            )
        if apply:
            if edit.changed:
                bak = atomic_write_with_backup(patch_path, edit.new_content)
                if bak is not None:
                    backups.append(str(bak))
            for sk in SYNCED_SKILLS:
                _sync_skill_dir(skills_root, sk, skills_base / sk)
        post_notes.append(
            f"Verify DSH merged config with `dsh --profile {chosen_profile} --dump-config` (or restart your DSH session)."
            if chosen_profile != "global"
            else "Verify DSH merged config with `dsh --dump-config` (or restart your DSH session)."
        )

    elif client == "codex":
        codex_home = resolve_codex_home()
        cfg_path = codex_home / "config.toml"
        existing = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else None
        edit = plan_codex_upsert(existing, python_exe=py_exe, role=valid_role)
        skills_base = Path.home() / ".agents" / "skills"
        planned_ops.append(
            {
                "kind": "config_managed_block",
                "target": str(cfg_path),
                "action": edit.action,
                "changed": edit.changed,
                "backup_if_exists": cfg_path.is_file(),
                "managed_block_preview": edit.managed_block,
            }
        )
        for sk in SYNCED_SKILLS:
            planned_ops.append(
                {
                    "kind": "skill_sync",
                    "skill": sk,
                    "source": str(skills_root / sk),
                    "target": str(skills_base / sk),
                    "files_count": len(_iter_skill_files(skills_root, sk)),
                }
            )
        if apply:
            if edit.changed:
                bak = atomic_write_with_backup(cfg_path, edit.new_content)
                if bak is not None:
                    backups.append(str(bak))
            for sk in SYNCED_SKILLS:
                _sync_skill_dir(skills_root, sk, skills_base / sk)
        post_notes.append("Restart Codex or run `codex mcp list` to verify the `maam` MCP server is connected.")

    else:  # antigravity
        cfg_root = resolve_antigravity_config_dir()
        if antigravity_mode == "plugin":
            plugin_dir = cfg_root / "plugins" / "maam-workbench"
            plugin_json_path = plugin_dir / "plugin.json"
            mcp_json_path = plugin_dir / "mcp_config.json"
            plugin_doc = _build_antigravity_plugin_json()
            mcp_doc = {"mcpServers": {"maam": build_antigravity_mcp_entry(python_exe=py_exe, role=valid_role)}}
            planned_ops.append(
                {
                    "kind": "antigravity_plugin_manifest",
                    "target": str(plugin_json_path),
                    "action": "update" if plugin_json_path.is_file() else "create",
                    "backup_if_exists": plugin_json_path.is_file(),
                }
            )
            planned_ops.append(
                {
                    "kind": "antigravity_plugin_mcp",
                    "target": str(mcp_json_path),
                    "action": "update" if mcp_json_path.is_file() else "create",
                    "backup_if_exists": mcp_json_path.is_file(),
                    "managed_block_preview": json.dumps(mcp_doc, ensure_ascii=False, indent=2),
                }
            )
            for sk in PLUGIN_BUNDLED_SKILLS:
                planned_ops.append(
                    {
                        "kind": "plugin_skill_sync",
                        "skill": sk,
                        "source": str(skills_root / sk),
                        "target": str(plugin_dir / "skills" / sk),
                        "files_count": len(_iter_skill_files(skills_root, sk)),
                    }
                )
            if apply:
                bak1 = atomic_write_with_backup(
                    plugin_json_path,
                    json.dumps(plugin_doc, ensure_ascii=False, indent=2) + "\n",
                )
                if bak1 is not None:
                    backups.append(str(bak1))
                bak2 = atomic_write_with_backup(
                    mcp_json_path,
                    json.dumps(mcp_doc, ensure_ascii=False, indent=2) + "\n",
                )
                if bak2 is not None:
                    backups.append(str(bak2))
                synced_hashes: dict[str, str] = {}
                for sk in PLUGIN_BUNDLED_SKILLS:
                    synced_hashes.update(_sync_skill_dir(skills_root, sk, plugin_dir / "skills" / sk))
                sync_meta = {
                    "maam_agents_version": __version__,
                    "synced_at_utc": datetime.now(timezone.utc).isoformat(),
                    "skills_root": str(skills_root),
                    "files": synced_hashes,
                }
                atomic_write_with_backup(
                    plugin_dir / ".maam-sync.json",
                    json.dumps(sync_meta, ensure_ascii=False, indent=2) + "\n",
                )
            post_notes.append(
                "Antigravity plugin written to `~/.gemini/config/plugins/maam-workbench/` without touching `config.json`. "
                "Restart or reload Antigravity Customizations to activate."
            )
        else:
            mcp_path = cfg_root / "mcp_config.json"
            existing = mcp_path.read_text(encoding="utf-8") if mcp_path.is_file() else None
            edit = plan_antigravity_mcp_upsert(existing, python_exe=py_exe, role=valid_role)
            skills_base = cfg_root / "skills"
            planned_ops.append(
                {
                    "kind": "config_json_merge",
                    "target": str(mcp_path),
                    "action": edit.action,
                    "changed": edit.changed,
                    "backup_if_exists": mcp_path.is_file(),
                    "managed_block_preview": edit.managed_block,
                }
            )
            for sk in SYNCED_SKILLS:
                planned_ops.append(
                    {
                        "kind": "skill_sync",
                        "skill": sk,
                        "source": str(skills_root / sk),
                        "target": str(skills_base / sk),
                        "files_count": len(_iter_skill_files(skills_root, sk)),
                    }
                )
            if apply:
                if edit.changed:
                    bak = atomic_write_with_backup(mcp_path, edit.new_content)
                    if bak is not None:
                        backups.append(str(bak))
                for sk in SYNCED_SKILLS:
                    _sync_skill_dir(skills_root, sk, skills_base / sk)
            post_notes.append("Restart or reconnect Antigravity MCP servers to load the `maam` server.")

    return {
        "status": "applied" if apply else "dry_run_plan",
        "client": client,
        "role": valid_role,
        "python_executable": py_exe,
        "antigravity_mode": antigravity_mode if client == "antigravity" else None,
        "operations": planned_ops,
        "backups_created": backups,
        "warnings": warnings,
        "next_steps": post_notes if apply else [f"Review the plan above and re-run with `--yes` to apply."],
    }


def run_uninstall(
    *,
    client: str,
    apply: bool = False,
    dsh_profile: str | None = None,
    antigravity_mode: str = "plugin",
) -> dict[str, Any]:
    if client not in SUPPORTED_CLIENTS:
        raise ValueError(f"unsupported client {client!r}; supported clients: {SUPPORTED_CLIENTS}")
    if antigravity_mode not in ("plugin", "standalone"):
        raise ValueError("antigravity_mode must be `plugin` or `standalone`")

    planned_ops: list[dict[str, Any]] = []
    backups: list[str] = []

    if client == "dsh":
        dsh_home = resolve_dsh_home()
        patch_path, chosen_profile = resolve_dsh_patch_path(dsh_profile, dsh_home=dsh_home)
        existing = patch_path.read_text(encoding="utf-8") if patch_path.is_file() else None
        edit = plan_dsh_remove(existing)
        skills_base = dsh_home / "skills"
        planned_ops.append({"kind": "remove_managed_block", "target": str(patch_path), "profile": chosen_profile, "changed": edit.changed})
        for sk in SYNCED_SKILLS:
            sd = skills_base / sk
            planned_ops.append({"kind": "remove_skill_dir", "skill": sk, "target": str(sd), "exists": sd.is_dir()})
        if apply:
            if edit.changed:
                bak = atomic_write_with_backup(patch_path, edit.new_content)
                if bak is not None:
                    backups.append(str(bak))
            for sk in SYNCED_SKILLS:
                sd = skills_base / sk
                if sd.is_dir():
                    shutil.rmtree(sd)

    elif client == "codex":
        codex_home = resolve_codex_home()
        cfg_path = codex_home / "config.toml"
        existing = cfg_path.read_text(encoding="utf-8") if cfg_path.is_file() else None
        edit = plan_codex_remove(existing)
        skills_base = Path.home() / ".agents" / "skills"
        planned_ops.append({"kind": "remove_managed_block", "target": str(cfg_path), "changed": edit.changed})
        for sk in SYNCED_SKILLS:
            sd = skills_base / sk
            planned_ops.append({"kind": "remove_skill_dir", "skill": sk, "target": str(sd), "exists": sd.is_dir()})
        if apply:
            if edit.changed:
                bak = atomic_write_with_backup(cfg_path, edit.new_content)
                if bak is not None:
                    backups.append(str(bak))
            for sk in SYNCED_SKILLS:
                sd = skills_base / sk
                if sd.is_dir():
                    shutil.rmtree(sd)

    else:  # antigravity
        cfg_root = resolve_antigravity_config_dir()
        if antigravity_mode == "plugin":
            plugin_dir = cfg_root / "plugins" / "maam-workbench"
            planned_ops.append({"kind": "remove_plugin_dir", "target": str(plugin_dir), "exists": plugin_dir.is_dir()})
            if apply and plugin_dir.is_dir():
                shutil.rmtree(plugin_dir)
        else:
            mcp_path = cfg_root / "mcp_config.json"
            existing = mcp_path.read_text(encoding="utf-8") if mcp_path.is_file() else None
            edit = plan_antigravity_mcp_remove(existing)
            skills_base = cfg_root / "skills"
            planned_ops.append({"kind": "remove_json_entry", "target": str(mcp_path), "changed": edit.changed})
            for sk in SYNCED_SKILLS:
                sd = skills_base / sk
                planned_ops.append({"kind": "remove_skill_dir", "skill": sk, "target": str(sd), "exists": sd.is_dir()})
            if apply:
                if edit.changed:
                    bak = atomic_write_with_backup(mcp_path, edit.new_content)
                    if bak is not None:
                        backups.append(str(bak))
                for sk in SYNCED_SKILLS:
                    sd = skills_base / sk
                    if sd.is_dir():
                        shutil.rmtree(sd)

    return {
        "status": "uninstalled" if apply else "dry_run_uninstall_plan",
        "client": client,
        "antigravity_mode": antigravity_mode if client == "antigravity" else None,
        "operations": planned_ops,
        "backups_created": backups,
    }


__all__ = ["ConfigEditError", "PLUGIN_BUNDLED_SKILLS", "SYNCED_SKILLS", "run_setup", "run_uninstall"]
