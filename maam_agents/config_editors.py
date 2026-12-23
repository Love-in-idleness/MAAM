"""Lossless, sentinel-scoped configuration editors for DSH, Codex, and Antigravity.

Design invariants:
- Never deserialize/re-serialize DSH ``cordis.patch.yml`` (which often uses
  non-standard ``!!js`` YAML tags); edit strictly inside managed sentinel lines.
- Never corrupt Codex ``config.toml``: validate before and after with ``tomllib``
  and confirm all unrelated keys remain byte-equivalent in parsed structure.
- Always fail closed on unmanaged conflicting entries; always create a timestamped
  backup before atomic replacement.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tomllib
from typing import Any


class ConfigEditError(Exception):
    """Structured fail-closed configuration editing error."""

    def __init__(self, error_code: str, message: str, *, manual_snippet: str | None = None) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message
        self.manual_snippet = manual_snippet


@dataclass(frozen=True)
class EditPlan:
    changed: bool
    action: str  # "create" | "update" | "remove" | "noop"
    new_content: str
    managed_block: str


DSH_BEGIN = "# >>> maam-agents:begin id=mcp-maam >>>"
DSH_END = "# <<< maam-agents:end id=mcp-maam <<<"

CODEX_BEGIN = "# >>> maam-agents:begin id=maam >>>"
CODEX_END = "# <<< maam-agents:end id=maam <<<"


def _yaml_single_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _toml_basic_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def build_serve_args(role: str = "full") -> list[str]:
    if role == "full":
        return ["-m", "maam_agents", "serve"]
    return ["-m", "maam_agents", "serve", "--role", role]


def render_dsh_block(*, python_exe: str, role: str = "full", timeout_ms: int = 600000) -> str:
    args = build_serve_args(role)
    args_yaml = "[" + ", ".join(_yaml_single_quote(a) for a in args) + "]"
    lines = [
        DSH_BEGIN,
        "- insert:",
        "  - id: mcp-maam",
        "    name: '@deepseek-ai/dsh-mcp-client'",
        "    config:",
        "      serverName: maam",
        "      transport: stdio",
        f"      command: {_yaml_single_quote(python_exe)}",
        f"      args: {args_yaml}",
        f"      toolCallTimeoutMs: {int(timeout_ms)}",
        DSH_END,
    ]
    return "\n".join(lines)


def render_codex_block(
    *,
    python_exe: str,
    role: str = "full",
    startup_timeout_sec: int = 20,
    tool_timeout_sec: int = 600,
) -> str:
    args = build_serve_args(role)
    args_toml = "[" + ", ".join(_toml_basic_string(a) for a in args) + "]"
    lines = [
        CODEX_BEGIN,
        "[mcp_servers.maam]",
        f"command = {_toml_basic_string(python_exe)}",
        f"args = {args_toml}",
        f"startup_timeout_sec = {int(startup_timeout_sec)}",
        f"tool_timeout_sec = {int(tool_timeout_sec)}",
        CODEX_END,
    ]
    return "\n".join(lines)


def _find_sentinel_span(text: str, begin_marker: str, end_marker: str) -> tuple[int, int] | None:
    b_idx = text.find(begin_marker)
    e_idx = text.find(end_marker)
    if b_idx == -1 and e_idx == -1:
        return None
    if b_idx == -1 or e_idx == -1 or e_idx < b_idx:
        raise ConfigEditError(
            "ERR_MALFORMED_SENTINEL",
            f"Found incomplete or inverted managed sentinel markers ({begin_marker!r} / {end_marker!r}); refuse to auto-edit.",
        )
    if text.find(begin_marker, b_idx + len(begin_marker)) != -1 or text.find(end_marker, e_idx + len(end_marker)) != -1:
        raise ConfigEditError(
            "ERR_MALFORMED_SENTINEL",
            "Found duplicate managed sentinel markers; resolve manually before retrying.",
        )
    end_pos = e_idx + len(end_marker)
    return b_idx, end_pos


def _first_meaningful_line(text: str) -> str | None:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        return stripped
    return None


def plan_dsh_upsert(
    existing_text: str | None,
    *,
    python_exe: str,
    role: str = "full",
    timeout_ms: int = 600000,
) -> EditPlan:
    block = render_dsh_block(python_exe=python_exe, role=role, timeout_ms=timeout_ms)
    if existing_text is None or not existing_text.strip():
        return EditPlan(changed=True, action="create" if existing_text is None else "update", new_content=block + "\n", managed_block=block)

    span = _find_sentinel_span(existing_text, DSH_BEGIN, DSH_END)
    if span is not None:
        start, end = span
        updated = existing_text[:start] + block + existing_text[end:]
        if not updated.endswith("\n"):
            updated += "\n"
        changed = updated != existing_text
        return EditPlan(changed=changed, action="update" if changed else "noop", new_content=updated, managed_block=block)

    # Check for unmanaged conflict before appending.
    if re.search(r"^\s*-?\s*id:\s*['\"]?mcp-maam['\"]?\s*$", existing_text, re.M) or re.search(
        r"^\s*serverName:\s*['\"]?maam['\"]?\s*$", existing_text, re.M
    ):
        raise ConfigEditError(
            "ERR_UNMANAGED_CONFIG_CONFLICT",
            "Existing DSH cordis.patch.yml already defines `id: mcp-maam` or `serverName: maam` outside a maam-agents managed block.",
            manual_snippet=block,
        )

    first_line = _first_meaningful_line(existing_text)
    if first_line is not None and not first_line.startswith("- "):
        raise ConfigEditError(
            "ERR_DSH_YAML_SHAPE_UNSUPPORTED",
            f"Existing DSH cordis.patch.yml does not start with a YAML sequence entry (`- ...`); first meaningful line is {first_line!r}. Refuse to append blindly.",
            manual_snippet=block,
        )

    sep = "\n\n" if existing_text.endswith("\n") else "\n\n"
    base = existing_text.rstrip("\n")
    updated = base + sep + block + "\n"
    return EditPlan(changed=True, action="update", new_content=updated, managed_block=block)


def plan_dsh_remove(existing_text: str | None) -> EditPlan:
    if existing_text is None:
        return EditPlan(changed=False, action="noop", new_content="", managed_block="")
    span = _find_sentinel_span(existing_text, DSH_BEGIN, DSH_END)
    if span is None:
        return EditPlan(changed=False, action="noop", new_content=existing_text, managed_block="")
    start, end = span
    before = existing_text[:start].rstrip("\n")
    after = existing_text[end:].lstrip("\n")
    if before and after:
        updated = before + "\n\n" + after
    elif before:
        updated = before + "\n"
    elif after:
        updated = after
    else:
        updated = ""
    return EditPlan(changed=True, action="remove", new_content=updated, managed_block="")


def _strip_maam_from_codex_dict(parsed: dict[str, Any]) -> dict[str, Any]:
    copied = json.loads(json.dumps(parsed, default=str))
    servers = copied.get("mcp_servers")
    if isinstance(servers, dict):
        servers.pop("maam", None)
        if not servers:
            copied.pop("mcp_servers", None)
    return copied


def plan_codex_upsert(
    existing_text: str | None,
    *,
    python_exe: str,
    role: str = "full",
    startup_timeout_sec: int = 20,
    tool_timeout_sec: int = 600,
) -> EditPlan:
    block = render_codex_block(
        python_exe=python_exe,
        role=role,
        startup_timeout_sec=startup_timeout_sec,
        tool_timeout_sec=tool_timeout_sec,
    )
    if existing_text is None or not existing_text.strip():
        candidate = block + "\n"
        tomllib.loads(candidate)
        return EditPlan(changed=True, action="create" if existing_text is None else "update", new_content=candidate, managed_block=block)

    try:
        before_parsed = tomllib.loads(existing_text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditError(
            "ERR_INVALID_EXISTING_TOML",
            f"Existing Codex config.toml is not valid TOML: {exc}",
            manual_snippet=block,
        ) from exc

    span = _find_sentinel_span(existing_text, CODEX_BEGIN, CODEX_END)
    if span is not None:
        start, end = span
        updated = existing_text[:start] + block + existing_text[end:]
        if not updated.endswith("\n"):
            updated += "\n"
    else:
        servers = before_parsed.get("mcp_servers")
        if isinstance(servers, dict) and "maam" in servers:
            raise ConfigEditError(
                "ERR_UNMANAGED_CONFIG_CONFLICT",
                "Existing Codex config.toml already defines `[mcp_servers.maam]` outside a maam-agents managed block.",
                manual_snippet=block,
            )
        updated = existing_text.rstrip("\n") + "\n\n" + block + "\n"

    try:
        after_parsed = tomllib.loads(updated)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigEditError(
            "ERR_GENERATED_TOML_INVALID",
            f"Post-edit Codex TOML verification failed: {exc}",
            manual_snippet=block,
        ) from exc

    if _strip_maam_from_codex_dict(before_parsed) != _strip_maam_from_codex_dict(after_parsed):
        raise ConfigEditError(
            "ERR_TOML_UNRELATED_MUTATION",
            "Refusing to write Codex config.toml because unrelated keys changed during verification.",
            manual_snippet=block,
        )

    changed = updated != existing_text
    return EditPlan(changed=changed, action="update" if changed else "noop", new_content=updated, managed_block=block)


def plan_codex_remove(existing_text: str | None) -> EditPlan:
    if existing_text is None:
        return EditPlan(changed=False, action="noop", new_content="", managed_block="")
    span = _find_sentinel_span(existing_text, CODEX_BEGIN, CODEX_END)
    if span is None:
        return EditPlan(changed=False, action="noop", new_content=existing_text, managed_block="")
    start, end = span
    before = existing_text[:start].rstrip("\n")
    after = existing_text[end:].lstrip("\n")
    if before and after:
        updated = before + "\n\n" + after
    elif before:
        updated = before + "\n"
    elif after:
        updated = after
    else:
        updated = ""
    if updated.strip():
        try:
            tomllib.loads(updated)
        except tomllib.TOMLDecodeError as exc:
            raise ConfigEditError(
                "ERR_GENERATED_TOML_INVALID",
                f"Removing managed block would leave invalid TOML: {exc}",
            ) from exc
    return EditPlan(changed=True, action="remove", new_content=updated, managed_block="")


def _is_maam_mcp_entry(entry: Any) -> bool:
    if not isinstance(entry, dict):
        return False
    args = entry.get("args")
    cmd = str(entry.get("command", ""))
    if "maam-agents" in cmd:
        return True
    if isinstance(args, list) and any(str(a) == "maam_agents" for a in args):
        return True
    return False


def build_antigravity_mcp_entry(*, python_exe: str, role: str = "full") -> dict[str, Any]:
    return {
        "command": python_exe,
        "args": build_serve_args(role),
    }


def plan_antigravity_mcp_upsert(
    existing_text: str | None,
    *,
    python_exe: str,
    role: str = "full",
) -> EditPlan:
    entry = build_antigravity_mcp_entry(python_exe=python_exe, role=role)
    block = json.dumps({"mcpServers": {"maam": entry}}, ensure_ascii=False, indent=2)
    if existing_text is None or not existing_text.strip():
        return EditPlan(
            changed=True,
            action="create" if existing_text is None else "update",
            new_content=block + "\n",
            managed_block=block,
        )

    try:
        doc = json.loads(existing_text)
    except json.JSONDecodeError as exc:
        raise ConfigEditError(
            "ERR_INVALID_EXISTING_JSON",
            f"Existing Antigravity mcp_config.json is not valid JSON: {exc}",
            manual_snippet=block,
        ) from exc

    if not isinstance(doc, dict):
        raise ConfigEditError(
            "ERR_INVALID_EXISTING_JSON",
            "Existing Antigravity mcp_config.json root must be a JSON object.",
            manual_snippet=block,
        )
    servers = doc.get("mcpServers")
    if servers is None:
        servers = {}
        doc["mcpServers"] = servers
    elif not isinstance(servers, dict):
        raise ConfigEditError(
            "ERR_INVALID_EXISTING_JSON",
            "Existing Antigravity mcp_config.json `mcpServers` field must be a JSON object.",
            manual_snippet=block,
        )

    if "maam" in servers and not _is_maam_mcp_entry(servers["maam"]):
        raise ConfigEditError(
            "ERR_UNMANAGED_CONFIG_CONFLICT",
            "Existing Antigravity mcp_config.json already defines `mcpServers.maam` pointing to a different server.",
            manual_snippet=block,
        )

    prev = servers.get("maam")
    servers["maam"] = entry
    updated = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    changed = prev != entry
    return EditPlan(changed=changed, action="update" if changed else "noop", new_content=updated, managed_block=block)


def plan_antigravity_mcp_remove(existing_text: str | None) -> EditPlan:
    if existing_text is None or not existing_text.strip():
        return EditPlan(changed=False, action="noop", new_content=existing_text or "", managed_block="")
    try:
        doc = json.loads(existing_text)
    except json.JSONDecodeError as exc:
        raise ConfigEditError(
            "ERR_INVALID_EXISTING_JSON",
            f"Existing Antigravity mcp_config.json is not valid JSON: {exc}",
        ) from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("mcpServers"), dict):
        return EditPlan(changed=False, action="noop", new_content=existing_text, managed_block="")
    servers = doc["mcpServers"]
    if "maam" not in servers:
        return EditPlan(changed=False, action="noop", new_content=existing_text, managed_block="")
    if not _is_maam_mcp_entry(servers["maam"]):
        raise ConfigEditError(
            "ERR_UNMANAGED_CONFIG_CONFLICT",
            "Refusing to remove `mcpServers.maam` because it does not appear to be managed by maam-agents.",
        )
    del servers["maam"]
    updated = json.dumps(doc, ensure_ascii=False, indent=2) + "\n"
    return EditPlan(changed=True, action="remove", new_content=updated, managed_block="")


def atomic_write_with_backup(path: Path, content: str) -> Path | None:
    """Create a timestamped backup if ``path`` exists, then atomically replace it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    backup_path: Path | None = None
    if path.exists():
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = path.with_name(f"{path.name}.bak.{stamp}")
        idx = 1
        while backup_path.exists():
            backup_path = path.with_name(f"{path.name}.bak.{stamp}.{idx}")
            idx += 1
        shutil.copy2(path, backup_path)

    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    try:
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)
    return backup_path
