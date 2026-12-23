"""Unified CLI for ``maam-agents`` (doctor, setup, uninstall, MCP serve, and CLI fallback)."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import SUPPORTED_CLIENTS, SUPPORTED_ROLES, __version__
from .config_editors import ConfigEditError
from .doctor import run_doctor
from .mcp_stdio import MCPStdioServer
from .setup import run_setup, run_uninstall
from .tools import TOOL_SPECS, invoke_tool, list_tools_for_role


def build_parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="maam-agents",
        description="Unified zero-dependency MCP server, setup manager, and CLI fallback for MAAM (DSH / Codex / Antigravity).",
    )
    root.add_argument("--version", action="version", version=__version__)
    sub = root.add_subparsers(dest="command", required=True)

    # doctor
    p_doc = sub.add_parser("doctor", help="scoped read-only readiness diagnostic for Lean 4, AnTT, and supported clients")
    p_doc.add_argument("--scope", choices=("all", "lean4", "antt", "clients"), default="all")
    p_doc.add_argument("--client", choices=("all", *SUPPORTED_CLIENTS), default="all")
    p_doc.add_argument("--dsh-profile", help="optional DSH profile name (e.g. web, desktop, default, global)")
    p_doc.add_argument("--json", action="store_true", help="emit JSON (default; kept for REA CLI compatibility)")

    # setup
    p_set = sub.add_parser("setup", help="preview (--dry-run) or apply (--yes) lossless MCP & skill registration")
    p_set.add_argument("--client", choices=SUPPORTED_CLIENTS, required=True)
    p_set.add_argument("--dry-run", action="store_true", help="preview exact changes without writing files (default)")
    p_set.add_argument("--yes", action="store_true", help="apply the planned changes with automatic .bak backups")
    p_set.add_argument("--role", choices=SUPPORTED_ROLES, default="full")
    p_set.add_argument("--python", dest="python_exe", help="explicit Python executable path to register")
    p_set.add_argument("--dsh-profile", help="DSH profile name (e.g. web, desktop, default, global)")
    p_set.add_argument("--antigravity-mode", choices=("plugin", "standalone"), default="plugin")
    p_set.add_argument("--json", action="store_true", help="emit JSON (default)")

    # uninstall
    p_un = sub.add_parser("uninstall", help="preview (--dry-run) or remove (--yes) managed MAAM MCP & skill entries")
    p_un.add_argument("--client", choices=SUPPORTED_CLIENTS, required=True)
    p_un.add_argument("--dry-run", action="store_true", help="preview removals without modifying files (default)")
    p_un.add_argument("--yes", action="store_true", help="apply removal with automatic .bak backups")
    p_un.add_argument("--dsh-profile", help="DSH profile name (e.g. web, desktop, default, global)")
    p_un.add_argument("--antigravity-mode", choices=("plugin", "standalone"), default="plugin")
    p_un.add_argument("--json", action="store_true", help="emit JSON (default)")

    # serve
    p_srv = sub.add_parser("serve", help="run the stdio MCP JSON-RPC 2.0 server")
    p_srv.add_argument("--role", choices=SUPPORTED_ROLES, default="full")

    # list-tools
    p_lt = sub.add_parser("list-tools", help="list available MCP/CLI tools for a given role")
    p_lt.add_argument("--role", choices=SUPPORTED_ROLES, default="full")

    # call (generic CLI fallback for any tool using identical JSON schema)
    p_call = sub.add_parser("call", help="invoke any MAAM MCP tool directly from the CLI (identical JSON envelope)")
    p_call.add_argument("tool", choices=[spec.name for spec in TOOL_SPECS])
    p_call.add_argument("--args", dest="json_args", default="{}", help="JSON object of tool arguments")
    p_call.add_argument("--role", choices=SUPPORTED_ROLES, default="full")

    # Direct shorthand CLI fallback subcommands for every tool
    for spec in TOOL_SPECS:
        p_t = sub.add_parser(spec.name, help=f"CLI fallback for MCP tool `{spec.name}`")
        p_t.add_argument("--args", dest="json_args", default=None, help="JSON object of tool arguments")
        p_t.add_argument("--role", choices=SUPPORTED_ROLES, default="full")
        _add_schema_flags(p_t, spec.input_schema)

    return root


def _add_schema_flags(p: argparse.ArgumentParser, schema: dict[str, Any]) -> None:
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    for key, prop in props.items():
        flag = "--" + key.replace("_", "-")
        ptype = prop.get("type")
        if ptype == "boolean":
            p.add_argument(flag, dest=key, action="store_true", default=None)
        elif ptype == "integer":
            p.add_argument(flag, dest=key, type=int, default=None)
        elif ptype == "array":
            p.add_argument(flag, dest=key, action="append", default=None)
        else:
            kwargs: dict[str, Any] = {"dest": key, "default": None}
            if isinstance(prop.get("enum"), list):
                kwargs["choices"] = prop["enum"]
            p.add_argument(flag, **kwargs)


def _extract_tool_args_from_ns(ns: argparse.Namespace, schema: dict[str, Any]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    if getattr(ns, "json_args", None):
        parsed = json.loads(ns.json_args)
        if not isinstance(parsed, dict):
            raise ValueError("--args must decode to a JSON object")
        merged.update(parsed)
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    for key in props:
        val = getattr(ns, key, None)
        if val is not None:
            merged[key] = val
    return merged


def _emit(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "serve":
            return MCPStdioServer(role=args.role).serve()

        if args.command == "doctor":
            report = run_doctor(scope=args.scope, client=args.client, dsh_profile=args.dsh_profile)
            _emit(report)
            return 0 if report.get("overall_status") in ("ready", "partial") else 1

        if args.command == "setup":
            if args.dry_run and args.yes:
                raise ValueError("specify either --dry-run or --yes, not both")
            res = run_setup(
                client=args.client,
                apply=bool(args.yes),
                role=args.role,
                python_exe=args.python_exe,
                dsh_profile=args.dsh_profile,
                antigravity_mode=args.antigravity_mode,
            )
            _emit(res)
            return 0

        if args.command == "uninstall":
            if args.dry_run and args.yes:
                raise ValueError("specify either --dry-run or --yes, not both")
            res = run_uninstall(
                client=args.client,
                apply=bool(args.yes),
                dsh_profile=args.dsh_profile,
                antigravity_mode=args.antigravity_mode,
            )
            _emit(res)
            return 0

        if args.command == "list-tools":
            specs = list_tools_for_role(args.role)
            _emit(
                {
                    "role": args.role,
                    "count": len(specs),
                    "tools": [{"name": s.name, "group": s.group, "description": s.description} for s in specs],
                }
            )
            return 0

        if args.command == "call":
            parsed = json.loads(args.json_args)
            if not isinstance(parsed, dict):
                raise ValueError("--args must decode to a JSON object")
            envelope, is_error = invoke_tool(args.tool, parsed, role=args.role)
            _emit(envelope)
            return 1 if is_error else 0

        # Direct tool CLI fallback
        for spec in TOOL_SPECS:
            if args.command == spec.name:
                tool_args = _extract_tool_args_from_ns(args, spec.input_schema)
                envelope, is_error = invoke_tool(spec.name, tool_args, role=args.role)
                _emit(envelope)
                return 1 if is_error else 0

        raise ValueError(f"unknown command: {args.command}")
    except ConfigEditError as exc:
        err_doc: dict[str, Any] = {
            "status": "error",
            "error_code": exc.error_code,
            "message": exc.message,
        }
        if exc.manual_snippet:
            err_doc["manual_snippet"] = exc.manual_snippet
        print(json.dumps(err_doc, ensure_ascii=False, indent=2), file=sys.stderr)
        return 2
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print(
            json.dumps({"status": "error", "error_code": "ERR_CLI_ERROR", "message": str(exc)}, ensure_ascii=False),
            file=sys.stderr,
        )
        return 1
