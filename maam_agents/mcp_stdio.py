"""Zero-dependency MCP JSON-RPC 2.0 stdio server (newline-delimited framing).

Implements MCP 2025-03-26 and 2024-11-05 stdio transport strictly using
newline-delimited JSON messages, redirecting ``sys.stdout`` to ``sys.stderr``
while serving so accidental prints can never corrupt the protocol stream.
"""
from __future__ import annotations

import json
import sys
from typing import Any, TextIO

from . import SUPPORTED_MCP_VERSIONS, __version__
from .tools import invoke_tool, list_tools_for_role, validate_role


class MCPStdioServer:
    """Stateless-friendly, role-gated MCP stdio server."""

    def __init__(self, *, role: str = "full") -> None:
        self.role = validate_role(role)
        self.initialized = False
        self.negotiated_version = SUPPORTED_MCP_VERSIONS[0]

    def _tool_descriptors(self) -> list[dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "inputSchema": spec.input_schema,
            }
            for spec in list_tools_for_role(self.role)
        ]

    def handle_message(self, message: Any) -> dict[str, Any] | None:
        """Process one decoded JSON-RPC message. Returns response dict or None for notifications."""
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return self._error(None, -32600, "Invalid Request: expected JSON-RPC 2.0 object")

        msg_id = message.get("id")
        is_notification = "id" not in message
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return None if is_notification else self._error(msg_id, -32600, "Invalid Request: missing method")

        params = message.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            return None if is_notification else self._error(msg_id, -32602, "Invalid params: expected JSON object")

        if method == "initialize":
            req_ver = params.get("protocolVersion")
            if isinstance(req_ver, str) and req_ver in SUPPORTED_MCP_VERSIONS:
                self.negotiated_version = req_ver
            else:
                self.negotiated_version = SUPPORTED_MCP_VERSIONS[0]
            self.initialized = True
            return self._result(
                msg_id,
                {
                    "protocolVersion": self.negotiated_version,
                    "capabilities": {
                        "tools": {"listChanged": False},
                    },
                    "serverInfo": {
                        "name": "maam-agents",
                        "version": __version__,
                    },
                    "instructions": (
                        f"MAAM unified MCP server (role={self.role}). "
                        "Covers Lean 4 & AnTT auditing, Lean 4 proof compression, and Dual-Stroke math theory discovery."
                    ),
                },
            )

        if method in ("notifications/initialized", "notifications/cancelled"):
            return None

        if method == "ping":
            return None if is_notification else self._result(msg_id, {})

        if method == "tools/list":
            if is_notification:
                return None
            return self._result(msg_id, {"tools": self._tool_descriptors()})

        if method == "tools/call":
            if is_notification:
                return None
            tool_name = params.get("name")
            if not isinstance(tool_name, str) or not tool_name:
                return self._error(msg_id, -32602, "Invalid params: tools/call requires string `name`")
            arguments = params.get("arguments")
            if arguments is not None and not isinstance(arguments, dict):
                return self._error(msg_id, -32602, "Invalid params: `arguments` must be an object")
            envelope, is_error = invoke_tool(tool_name, arguments, role=self.role)
            text_payload = json.dumps(envelope, ensure_ascii=False, allow_nan=False)
            return self._result(
                msg_id,
                {
                    "content": [{"type": "text", "text": text_payload}],
                    "structuredContent": envelope,
                    "isError": is_error,
                },
            )

        if is_notification:
            return None
        return self._error(msg_id, -32601, f"Method not found: {method}")

    @staticmethod
    def _result(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    @staticmethod
    def _error(msg_id: Any, code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}

    def serve(
        self,
        in_stream: TextIO | None = None,
        out_stream: TextIO | None = None,
    ) -> int:
        """Run the stdio loop until EOF, isolating stdout from stray prints."""
        reader = in_stream if in_stream is not None else sys.stdin
        writer = out_stream if out_stream is not None else sys.stdout
        saved_stdout = sys.stdout
        if out_stream is None:
            sys.stdout = sys.stderr
        try:
            for raw_line in reader:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    decoded = json.loads(line)
                except json.JSONDecodeError as exc:
                    self._write_frame(writer, self._error(None, -32700, f"Parse error: {exc.msg}"))
                    continue
                response = self.handle_message(decoded)
                if response is not None:
                    self._write_frame(writer, response)
            return 0
        finally:
            if out_stream is None:
                sys.stdout = saved_stdout

    @staticmethod
    def _write_frame(writer: TextIO, frame: dict[str, Any]) -> None:
        # Strict single-line JSON without embedded newlines per MCP stdio spec.
        encoded = json.dumps(frame, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        writer.write(encoded + "\n")
        writer.flush()
