"""Scoped, read-only environment and client readiness diagnostics (DSH, Codex, Antigravity)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib
from typing import Any

from . import SUPPORTED_CLIENTS, __version__, locate_skills_root
from .config_editors import CODEX_BEGIN, DSH_BEGIN
from .state import sha256_file

_ANTT_FALLBACK_DIR = Path.home() / "Source" / "rattle" / "antt" / "target" / "release"
_EPHEMERAL_HINTS = ("/tmp/", "/var/tmp/", "uv/archive-v0", "pip-build-env", "/.cache/uv/")
_EXPECTED_CLIENT_SKILLS: tuple[str, ...] = (
    "maam-workbench",
    "compress-lean-proofs",
    "discover-math-theory",
)


def _inspect_installed_skills(skills_dir: Path) -> tuple[list[str], list[str]]:
    installed = [name for name in _EXPECTED_CLIENT_SKILLS if (skills_dir / name / "SKILL.md").is_file()]
    missing = [name for name in _EXPECTED_CLIENT_SKILLS if name not in installed]
    return installed, missing


def detect_ephemeral_python(python_exe: str | Path | None = None) -> dict[str, Any]:
    raw = str(python_exe or sys.executable)
    resolved = str(Path(raw).expanduser())
    lowered = resolved.replace("\\", "/").lower()
    is_ephemeral = any(hint in lowered for hint in _EPHEMERAL_HINTS)
    return {
        "executable": raw,
        "version": sys.version.split()[0],
        "is_ephemeral": is_ephemeral,
        "warning_code": "WARN_EPHEMERAL_PYTHON" if is_ephemeral else None,
        "advice": (
            "Current Python executable appears inside a temporary cache; install persistently "
            "(`pip install -e .`, `uv tool install`, or `pipx install`) or pass `--python`."
            if is_ephemeral
            else None
        ),
    }


def _probe_version(exe: str, flag: str = "--version", timeout: int = 8) -> str | None:
    try:
        proc = subprocess.run(
            [exe, flag],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        return out.splitlines()[0] if out else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _check_skills() -> dict[str, Any]:
    root = locate_skills_root()
    expected = {
        "maam-workbench": "SKILL.md",
        "discover-math-theory": "scripts/discovery_harness.py",
        "compress-lean-proofs": "scripts/compress_pipeline.py",
    }
    found: dict[str, Any] = {}
    all_ok = root is not None
    for name, rel in expected.items():
        if root is None:
            found[name] = {"present": False, "path": None}
            all_ok = False
        else:
            p = root / name / rel
            ok = p.is_file()
            found[name] = {"present": ok, "path": str(p) if ok else None}
            if not ok:
                all_ok = False
    return {
        "status": "ready" if all_ok else "missing_assets",
        "skills_root": str(root) if root is not None else None,
        "components": found,
    }


def _find_lean_exe(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    elan_home = Path(os.environ.get("ELAN_HOME", "~/.elan")).expanduser()
    cand = elan_home / "bin" / name
    if cand.is_file() and os.access(cand, os.X_OK):
        return str(cand)
    return None


def _check_lean4() -> dict[str, Any]:
    lean_bin = _find_lean_exe("lean")
    lake_bin = _find_lean_exe("lake")
    elan_bin = _find_lean_exe("elan")
    ready = bool(lean_bin)
    return {
        "status": "ready" if ready else "unavailable",
        "lean": {"path": lean_bin, "version": _probe_version(lean_bin) if lean_bin else None},
        "lake": {"path": lake_bin, "version": _probe_version(lake_bin) if lake_bin else None},
        "elan": {"path": elan_bin, "version": _probe_version(elan_bin) if elan_bin else None},
    }


def _find_antt_exe(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    cand = _ANTT_FALLBACK_DIR / name
    if cand.is_file() and os.access(cand, os.X_OK):
        return str(cand)
    return None


def _check_antt() -> dict[str, Any]:
    antt_bin = _find_antt_exe("antt")
    export_bin = _find_antt_exe("antt-export")
    ready = bool(antt_bin and export_bin)
    return {
        "status": "ready" if ready else "unavailable",
        "antt": {"path": antt_bin, "version": _probe_version(antt_bin) if antt_bin else None},
        "antt_export": {"path": export_bin, "version": _probe_version(export_bin) if export_bin else None},
    }


def resolve_dsh_home() -> Path:
    return Path(os.environ.get("DSH_HOME", "~/.dsh")).expanduser().resolve()


def list_dsh_profiles(dsh_home: Path | None = None) -> list[str]:
    home = dsh_home or resolve_dsh_home()
    profiles_dir = home / "profiles"
    if not profiles_dir.is_dir():
        return []
    return sorted(p.name for p in profiles_dir.iterdir() if p.is_dir())


def resolve_dsh_patch_path(profile: str | None = None, *, dsh_home: Path | None = None) -> tuple[Path, str]:
    home = dsh_home or resolve_dsh_home()
    if profile == "global":
        return home / "cordis.patch.yml", "global"
    if profile:
        return home / "profiles" / profile / "cordis.patch.yml", profile
    existing = list_dsh_profiles(home)
    for preferred in ("web", "default", "desktop"):
        if preferred in existing:
            return home / "profiles" / preferred / "cordis.patch.yml", preferred
    if existing:
        return home / "profiles" / existing[0] / "cordis.patch.yml", existing[0]
    return home / "profiles" / "default" / "cordis.patch.yml", "default"


def _check_dsh(profile: str | None = None) -> dict[str, Any]:
    home = resolve_dsh_home()
    profiles = list_dsh_profiles(home)
    patch_path, chosen_profile = resolve_dsh_patch_path(profile, dsh_home=home)
    skills_dir = home / "skills"
    installed_skills, missing_skills = _inspect_installed_skills(skills_dir)
    dsh_bin = shutil.which("dsh")

    mcp_state = "not_configured"
    if patch_path.is_file():
        txt = patch_path.read_text(encoding="utf-8", errors="replace")
        if DSH_BEGIN in txt:
            mcp_state = "configured_managed"
        elif re.search(r"id:\s*['\"]?mcp-maam['\"]?|serverName:\s*['\"]?maam['\"]?", txt):
            mcp_state = "configured_unmanaged"

    all_skills_installed = not missing_skills
    if mcp_state.startswith("configured") and all_skills_installed:
        status = "ready"
    elif mcp_state.startswith("configured") or installed_skills:
        status = "partial"
    else:
        status = "needs_setup"

    return {
        "client": "dsh",
        "status": status,
        "dsh_home": str(home),
        "dsh_home_exists": home.is_dir(),
        "dsh_cli": dsh_bin,
        "discovered_profiles": profiles,
        "selected_profile": chosen_profile,
        "mcp_config_path": str(patch_path),
        "mcp_registration": mcp_state,
        "skills_dir": str(skills_dir),
        "installed_skills": installed_skills,
        "missing_skills": missing_skills,
        "skill_installed": all_skills_installed,
        "verify_hint": f"dsh --profile {chosen_profile} --dump-config" if chosen_profile != "global" else "dsh --dump-config",
    }


def resolve_codex_home() -> Path:
    return Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser().resolve()


def _check_codex() -> dict[str, Any]:
    codex_home = resolve_codex_home()
    cfg_path = codex_home / "config.toml"
    skills_dir = Path.home() / ".agents" / "skills"
    installed_skills, missing_skills = _inspect_installed_skills(skills_dir)
    codex_bin = shutil.which("codex")

    mcp_state = "not_configured"
    toml_error: str | None = None
    if cfg_path.is_file():
        txt = cfg_path.read_text(encoding="utf-8", errors="replace")
        try:
            parsed = tomllib.loads(txt)
            servers = parsed.get("mcp_servers")
            if isinstance(servers, dict) and "maam" in servers:
                mcp_state = "configured_managed" if CODEX_BEGIN in txt else "configured_unmanaged"
        except tomllib.TOMLDecodeError as exc:
            mcp_state = "invalid_toml"
            toml_error = str(exc)

    all_skills_installed = not missing_skills
    if mcp_state.startswith("configured") and all_skills_installed:
        status = "ready"
    elif mcp_state == "invalid_toml":
        status = "config_error"
    elif mcp_state.startswith("configured") or installed_skills:
        status = "partial"
    else:
        status = "needs_setup"

    return {
        "client": "codex",
        "status": status,
        "codex_home": str(codex_home),
        "codex_cli": codex_bin,
        "mcp_config_path": str(cfg_path),
        "mcp_registration": mcp_state,
        "toml_error": toml_error,
        "skills_dir": str(skills_dir),
        "installed_skills": installed_skills,
        "missing_skills": missing_skills,
        "skill_installed": all_skills_installed,
    }


def resolve_antigravity_config_dir() -> Path:
    return Path(os.environ.get("ANTIGRAVITY_CONFIG_DIR", "~/.gemini/config")).expanduser().resolve()


def _check_plugin_skill_drift(plugin_dir: Path) -> tuple[bool, list[str]]:
    sync_file = plugin_dir / ".maam-sync.json"
    skills_root = locate_skills_root()
    if not sync_file.is_file() or skills_root is None:
        return False, []
    try:
        meta = json.loads(sync_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return True, ["unreadable .maam-sync.json"]
    drifted: list[str] = []
    files_map = meta.get("files") if isinstance(meta.get("files"), dict) else {}
    for rel, recorded_sha in files_map.items():
        src = skills_root / rel
        dst = plugin_dir / "skills" / rel
        if not dst.is_file():
            drifted.append(f"missing_in_plugin:{rel}")
        elif sha256_file(dst) != recorded_sha:
            drifted.append(f"modified_in_plugin:{rel}")
        elif src.is_file() and sha256_file(src) != recorded_sha:
            drifted.append(f"source_updated:{rel}")
    return bool(drifted), drifted


def _check_antigravity() -> dict[str, Any]:
    cfg_root = resolve_antigravity_config_dir()
    plugin_dir = cfg_root / "plugins" / "maam-workbench"
    plugin_json = plugin_dir / "plugin.json"
    plugin_mcp = plugin_dir / "mcp_config.json"
    standalone_mcp = cfg_root / "mcp_config.json"
    standalone_installed_skills, standalone_missing_skills = _inspect_installed_skills(cfg_root / "skills")
    standalone_all_skills = not standalone_missing_skills

    plugin_installed = plugin_json.is_file() and plugin_mcp.is_file()
    stale_skills, drift_details = _check_plugin_skill_drift(plugin_dir) if plugin_installed else (False, [])

    standalone_registered = False
    if standalone_mcp.is_file():
        try:
            doc = json.loads(standalone_mcp.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("mcpServers"), dict) and "maam" in doc["mcpServers"]:
                standalone_registered = True
        except (OSError, json.JSONDecodeError):
            pass

    cwd_skills_json = Path.cwd() / ".agents" / "skills.json"
    workspace_shadow_note = None
    if cwd_skills_json.is_file() and plugin_installed:
        workspace_shadow_note = (
            "Workspace `.agents/skills.json` is present; workspace skills take precedence over the global plugin in this repo."
        )

    if plugin_installed and not stale_skills:
        status = "ready"
        active_mode = "plugin"
    elif plugin_installed and stale_skills:
        status = "stale"
        active_mode = "plugin"
    elif standalone_registered and standalone_all_skills:
        status = "ready"
        active_mode = "standalone"
    elif standalone_registered or standalone_installed_skills or plugin_json.is_file():
        status = "partial"
        active_mode = "mixed"
    else:
        status = "needs_setup"
        active_mode = "none"

    return {
        "client": "antigravity",
        "status": status,
        "active_mode": active_mode,
        "config_root": str(cfg_root),
        "plugin_dir": str(plugin_dir),
        "plugin_installed": plugin_installed,
        "stale_plugin_skills": stale_skills,
        "plugin_drift_details": drift_details[:10],
        "standalone_mcp_path": str(standalone_mcp),
        "standalone_mcp_registered": standalone_registered,
        "standalone_installed_skills": standalone_installed_skills,
        "standalone_missing_skills": standalone_missing_skills,
        "standalone_skill_installed": standalone_all_skills,
        "workspace_precedence_note": workspace_shadow_note,
    }


def run_doctor(
    *,
    scope: str = "all",
    client: str = "all",
    dsh_profile: str | None = None,
) -> dict[str, Any]:
    if scope not in ("all", "lean4", "antt", "clients"):
        raise ValueError("scope must be one of: all, lean4, antt, clients")
    if client != "all" and client not in SUPPORTED_CLIENTS:
        raise ValueError(f"unsupported client {client!r}; supported clients: {SUPPORTED_CLIENTS}")

    report: dict[str, Any] = {
        "maam_agents_version": __version__,
        "scope": scope,
        "client_filter": client,
        "python": detect_ephemeral_python(),
        "skills": _check_skills(),
    }
    recommendations: list[str] = []

    if report["python"]["is_ephemeral"]:
        recommendations.append("Use a persistent Python environment (`pip install -e .` or `pipx install`) before running `setup --yes`.")

    if scope in ("all", "lean4"):
        report["lean4"] = _check_lean4()
    if scope in ("all", "antt"):
        report["antt"] = _check_antt()
    if scope in ("all", "clients"):
        clients_out: dict[str, Any] = {}
        targets = SUPPORTED_CLIENTS if client == "all" else (client,)
        for cid in targets:
            if cid == "dsh":
                info = _check_dsh(dsh_profile)
            elif cid == "codex":
                info = _check_codex()
            else:
                info = _check_antigravity()
            clients_out[cid] = info
            if info["status"] in ("needs_setup", "partial", "stale"):
                recommendations.append(f"maam-agents setup --client {cid} --dry-run")
        report["clients"] = clients_out

    # Scoped overall status: never fail a Lean-only check because AnTT is absent (and vice versa).
    if report["skills"]["status"] != "ready":
        overall = "missing_assets"
    elif scope == "lean4":
        overall = report["lean4"]["status"]
    elif scope == "antt":
        overall = report["antt"]["status"]
    elif scope == "clients":
        statuses = [c["status"] for c in report["clients"].values()]
        overall = "ready" if statuses and all(s == "ready" for s in statuses) else "partial"
    else:
        any_backend = (report["lean4"]["status"] == "ready") or (report["antt"]["status"] == "ready")
        overall = "ready" if any_backend else "partial"

    report["overall_status"] = overall
    report["recommended_next_steps"] = recommendations
    return report
