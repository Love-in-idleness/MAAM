"""Comprehensive tests for the zero-dependency ``maam_agents`` integration layer."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import maam_agents
from maam_agents.config_editors import (
    CODEX_BEGIN,
    CODEX_END,
    ConfigEditError,
    DSH_BEGIN,
    DSH_END,
    plan_antigravity_mcp_remove,
    plan_antigravity_mcp_upsert,
    plan_codex_remove,
    plan_codex_upsert,
    plan_dsh_remove,
    plan_dsh_upsert,
)
from maam_agents.doctor import detect_ephemeral_python, run_doctor
from maam_agents.runners import run_isolated_subprocess
from maam_agents.setup import run_setup, run_uninstall
from maam_agents.tools import (
    ROLE_ALLOWED_TOOLS,
    TOOL_SPECS,
    _fit_envelope_budget,
    invoke_tool,
    list_tools_for_role,
)


class ArchitectureAndPackagingGuardTests(unittest.TestCase):
    def test_strict_one_way_decoupling_no_reverse_imports(self):
        # 1. `maam/` must never import `maam_agents`.
        for py in (ROOT / "maam").rglob("*.py"):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(alias.name.split(".")[0], "maam_agents", f"{py} imports maam_agents")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotEqual(node.module.split(".")[0], "maam_agents", f"{py} imports maam_agents")

        # 2. Standalone skills must never import `maam` or `maam_agents`.
        for skill in ("compress-lean-proofs", "discover-math-theory"):
            for py in (ROOT / "skills" / skill).rglob("*.py"):
                tree = ast.parse(py.read_text(encoding="utf-8"), filename=str(py))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            top = alias.name.split(".")[0]
                            self.assertNotIn(top, {"maam", "maam_agents"}, f"{py} imports {top}")
                    elif isinstance(node, ast.ImportFrom) and node.module:
                        top = node.module.split(".")[0]
                        self.assertNotIn(top, {"maam", "maam_agents"}, f"{py} imports {top}")

        # 3. Routing skill `maam-workbench` must contain documentation only (zero Python files).
        wb_dir = ROOT / "skills" / "maam-workbench"
        self.assertTrue((wb_dir / "SKILL.md").is_file())
        self.assertTrue((wb_dir / "references" / "connection-and-recovery.md").is_file())
        self.assertEqual(list(wb_dir.rglob("*.py")), [])

    def test_supported_clients_exclude_claude_code_and_packaging_bundles_skills(self):
        self.assertEqual(maam_agents.SUPPORTED_CLIENTS, ("dsh", "codex", "antigravity"))
        self.assertNotIn("claude_code", maam_agents.SUPPORTED_CLIENTS)
        self.assertNotIn("claude", maam_agents.SUPPORTED_CLIENTS)

        pyproj = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(pyproj["project"]["scripts"]["maam-agents"], "maam_agents.cli:main")
        self.assertIn("maam_agents", pyproj["tool"]["setuptools"]["packages"])
        data_files = pyproj["tool"]["setuptools"]["data-files"]
        self.assertIn("share/maam_agents/skills/maam-workbench", data_files)
        self.assertIn("share/maam_agents/skills/discover-math-theory/scripts", data_files)
        self.assertIn("share/maam_agents/skills/compress-lean-proofs/scripts", data_files)

    def test_skills_root_locator_and_script_resolution(self):
        self.assertEqual(maam_agents.locate_skills_root(), ROOT / "skills")
        self.assertTrue(maam_agents.resolve_skill_script("discover-math-theory", "scripts/discovery_harness.py").is_file())
        self.assertTrue(maam_agents.resolve_skill_script("compress-lean-proofs", "scripts/compress_pipeline.py").is_file())
        with self.assertRaises(ValueError):
            maam_agents.resolve_skill_script("discover-math-theory", "../../maam/cli.py")


class LosslessConfigEditorTests(unittest.TestCase):
    def test_dsh_preserves_js_tags_comments_and_roundtrips_cleanly(self):
        original = (
            "# Existing DSH plugins\n"
            "- insert:\n"
            "  - id: mcp-github\n"
            "    name: '@deepseek-ai/dsh-mcp-client'\n"
            "    config:\n"
            "      serverName: github\n"
            "      transport: stdio\n"
            "      env:\n"
            "        GITHUB_TOKEN: !!js process.env.GITHUB_TOKEN\n"
        )
        p1 = plan_dsh_upsert(original, python_exe="/opt/venv/bin/python3")
        self.assertTrue(p1.changed)
        self.assertIn("!!js process.env.GITHUB_TOKEN", p1.new_content)
        self.assertIn("# Existing DSH plugins", p1.new_content)
        self.assertIn("toolCallTimeoutMs: 600000", p1.new_content)
        self.assertIn(DSH_BEGIN, p1.new_content)
        self.assertIn(DSH_END, p1.new_content)

        # Idempotent re-apply
        p2 = plan_dsh_upsert(p1.new_content, python_exe="/opt/venv/bin/python3")
        self.assertFalse(p2.changed)
        self.assertEqual(p2.action, "noop")

        # Update executable inside managed block only
        p3 = plan_dsh_upsert(p1.new_content, python_exe="/usr/bin/python3", role="auditor")
        self.assertTrue(p3.changed)
        self.assertIn("'/usr/bin/python3'", p3.new_content)
        self.assertIn("'--role', 'auditor'", p3.new_content)
        self.assertIn("!!js process.env.GITHUB_TOKEN", p3.new_content)

        # Clean removal restores original byte-for-byte
        rem = plan_dsh_remove(p3.new_content)
        self.assertTrue(rem.changed)
        self.assertEqual(rem.new_content, original)

    def test_dsh_fail_closed_on_unmanaged_conflict_and_non_sequence_yaml(self):
        conflict = "- insert:\n  - id: mcp-maam\n    name: '@deepseek-ai/dsh-mcp-client'\n"
        with self.assertRaises(ConfigEditError) as cm:
            plan_dsh_upsert(conflict, python_exe="/usr/bin/python3")
        self.assertEqual(cm.exception.error_code, "ERR_UNMANAGED_CONFIG_CONFLICT")
        self.assertIsNotNone(cm.exception.manual_snippet)

        mapping_yaml = "plugins:\n  custom: true\n"
        with self.assertRaises(ConfigEditError) as cm2:
            plan_dsh_upsert(mapping_yaml, python_exe="/usr/bin/python3")
        self.assertEqual(cm2.exception.error_code, "ERR_DSH_YAML_SHAPE_UNSUPPORTED")

    def test_codex_toml_preserves_comments_other_keys_and_validates_with_tomllib(self):
        original = (
            "# User Codex config\n"
            'model = "o4-mini"\n\n'
            "[mcp_servers.other]\n"
            'command = "npx"\n'
            'args = ["-y", "other-server"]\n'
        )
        p1 = plan_codex_upsert(original, python_exe="/opt/venv/bin/python3")
        self.assertTrue(p1.changed)
        self.assertIn("# User Codex config", p1.new_content)
        self.assertIn(CODEX_BEGIN, p1.new_content)
        self.assertIn(CODEX_END, p1.new_content)
        parsed = tomllib.loads(p1.new_content)
        self.assertEqual(parsed["model"], "o4-mini")
        self.assertEqual(parsed["mcp_servers"]["other"]["command"], "npx")
        self.assertEqual(parsed["mcp_servers"]["maam"]["tool_timeout_sec"], 600)
        self.assertEqual(parsed["mcp_servers"]["maam"]["command"], "/opt/venv/bin/python3")

        # Idempotent
        p2 = plan_codex_upsert(p1.new_content, python_exe="/opt/venv/bin/python3")
        self.assertFalse(p2.changed)

        # Clean remove restores original
        rem = plan_codex_remove(p1.new_content)
        self.assertTrue(rem.changed)
        self.assertEqual(rem.new_content, original)
        self.assertEqual(tomllib.loads(rem.new_content), tomllib.loads(original))

    def test_codex_fail_closed_on_unmanaged_conflict(self):
        conflict = '[mcp_servers.maam]\ncommand = "custom"\n'
        with self.assertRaises(ConfigEditError) as cm:
            plan_codex_upsert(conflict, python_exe="/usr/bin/python3")
        self.assertEqual(cm.exception.error_code, "ERR_UNMANAGED_CONFIG_CONFLICT")

    def test_antigravity_standalone_json_merge_conflict_and_remove(self):
        existing = json.dumps({"mcpServers": {"sqlite": {"command": "sqlite-mcp"}}}, indent=2) + "\n"
        p1 = plan_antigravity_mcp_upsert(existing, python_exe="/usr/bin/python3")
        self.assertTrue(p1.changed)
        doc = json.loads(p1.new_content)
        self.assertIn("sqlite", doc["mcpServers"])
        self.assertEqual(doc["mcpServers"]["maam"]["args"], ["-m", "maam_agents", "serve"])

        rem = plan_antigravity_mcp_remove(p1.new_content)
        self.assertTrue(rem.changed)
        rem_doc = json.loads(rem.new_content)
        self.assertIn("sqlite", rem_doc["mcpServers"])
        self.assertNotIn("maam", rem_doc["mcpServers"])

        unmanaged = json.dumps({"mcpServers": {"maam": {"command": "other-tool", "args": []}}})
        with self.assertRaises(ConfigEditError) as cm:
            plan_antigravity_mcp_upsert(unmanaged, python_exe="/usr/bin/python3")
        self.assertEqual(cm.exception.error_code, "ERR_UNMANAGED_CONFIG_CONFLICT")


class SetupDoctorAndPluginLifecycleTests(unittest.TestCase):
    def test_dsh_codex_antigravity_setup_dry_run_apply_drift_and_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            dsh_home = home / ".dsh"
            (dsh_home / "profiles" / "web").mkdir(parents=True)
            codex_home = home / ".codex"
            agy_cfg = home / ".gemini" / "config"
            env_patch = {
                "HOME": str(home),
                "DSH_HOME": str(dsh_home),
                "CODEX_HOME": str(codex_home),
                "ANTIGRAVITY_CONFIG_DIR": str(agy_cfg),
            }
            with mock.patch.dict(os.environ, env_patch, clear=False):
                # 1. Dry-run creates zero files
                for cid in ("dsh", "codex", "antigravity"):
                    plan = run_setup(client=cid, apply=False, python_exe="/usr/bin/python3")
                    self.assertEqual(plan["status"], "dry_run_plan")
                self.assertFalse((dsh_home / "profiles" / "web" / "cordis.patch.yml").exists())
                self.assertFalse((codex_home / "config.toml").exists())
                self.assertFalse((agy_cfg / "plugins" / "maam-workbench").exists())

                # 2. Apply all three clients
                res_dsh = run_setup(client="dsh", apply=True, python_exe="/usr/bin/python3")
                self.assertEqual(res_dsh["status"], "applied")
                self.assertTrue((dsh_home / "profiles" / "web" / "cordis.patch.yml").is_file())
                for sk_name in ("maam-workbench", "compress-lean-proofs", "discover-math-theory"):
                    self.assertTrue((dsh_home / "skills" / sk_name / "SKILL.md").is_file())

                res_codex = run_setup(client="codex", apply=True, python_exe="/usr/bin/python3")
                self.assertEqual(res_codex["status"], "applied")
                self.assertTrue((codex_home / "config.toml").is_file())
                for sk_name in ("maam-workbench", "compress-lean-proofs", "discover-math-theory"):
                    self.assertTrue((home / ".agents" / "skills" / sk_name / "SKILL.md").is_file())

                res_agy = run_setup(client="antigravity", apply=True, python_exe="/usr/bin/python3", antigravity_mode="plugin")
                self.assertEqual(res_agy["status"], "applied")
                plugin_dir = agy_cfg / "plugins" / "maam-workbench"
                self.assertTrue((plugin_dir / "plugin.json").is_file())
                self.assertTrue((plugin_dir / "mcp_config.json").is_file())
                self.assertTrue((plugin_dir / ".maam-sync.json").is_file())
                self.assertTrue((plugin_dir / "skills" / "discover-math-theory" / "scripts" / "discovery_harness.py").is_file())
                # Crucial Antigravity guardrail: never touch config.json
                self.assertFalse((agy_cfg / "config.json").exists())

                # 3. Doctor reports all three clients ready with all 3 companion skills
                doc = run_doctor(scope="clients", client="all")
                self.assertEqual(doc["overall_status"], "ready")
                self.assertEqual(doc["clients"]["dsh"]["status"], "ready")
                self.assertEqual(doc["clients"]["dsh"]["missing_skills"], [])
                self.assertEqual(doc["clients"]["codex"]["status"], "ready")
                self.assertEqual(doc["clients"]["codex"]["missing_skills"], [])
                self.assertEqual(doc["clients"]["antigravity"]["status"], "ready")
                self.assertFalse(doc["clients"]["antigravity"]["stale_plugin_skills"])

                # 4. Deleting one companion skill degrades Codex to `partial`
                (home / ".agents" / "skills" / "compress-lean-proofs" / "SKILL.md").unlink()
                doc_partial = run_doctor(scope="clients", client="codex")
                self.assertEqual(doc_partial["clients"]["codex"]["status"], "partial")
                self.assertEqual(doc_partial["clients"]["codex"]["missing_skills"], ["compress-lean-proofs"])

                # 5. Mutating a plugin skill copy triggers stale drift detection
                sk = plugin_dir / "skills" / "maam-workbench" / "SKILL.md"
                sk.write_text(sk.read_text(encoding="utf-8") + "\n# drifted\n", encoding="utf-8")
                doc_stale = run_doctor(scope="clients", client="antigravity")
                self.assertEqual(doc_stale["clients"]["antigravity"]["status"], "stale")
                self.assertTrue(doc_stale["clients"]["antigravity"]["stale_plugin_skills"])

                # 6. Clean uninstall across all three clients removes all 3 companion skills
                for cid in ("dsh", "codex", "antigravity"):
                    u = run_uninstall(client=cid, apply=True)
                    self.assertEqual(u["status"], "uninstalled")
                self.assertFalse(plugin_dir.exists())
                for sk_name in ("maam-workbench", "compress-lean-proofs", "discover-math-theory"):
                    self.assertFalse((home / ".agents" / "skills" / sk_name).exists())
                    self.assertFalse((dsh_home / "skills" / sk_name).exists())

                # 7. Antigravity standalone mode also syncs & cleanly removes all 3 skills
                res_st = run_setup(client="antigravity", apply=True, python_exe="/usr/bin/python3", antigravity_mode="standalone")
                self.assertEqual(res_st["status"], "applied")
                doc_st = run_doctor(scope="clients", client="antigravity")
                self.assertEqual(doc_st["clients"]["antigravity"]["status"], "ready")
                self.assertEqual(doc_st["clients"]["antigravity"]["active_mode"], "standalone")
                self.assertEqual(doc_st["clients"]["antigravity"]["standalone_missing_skills"], [])
                u_st = run_uninstall(client="antigravity", apply=True, antigravity_mode="standalone")
                self.assertEqual(u_st["status"], "uninstalled")
                for sk_name in ("maam-workbench", "compress-lean-proofs", "discover-math-theory"):
                    self.assertFalse((agy_cfg / "skills" / sk_name).exists())

    def test_ephemeral_python_detection(self):
        eph = detect_ephemeral_python("/tmp/uv/archive-v0/abc/bin/python3")
        self.assertTrue(eph["is_ephemeral"])
        self.assertEqual(eph["warning_code"], "WARN_EPHEMERAL_PYTHON")
        stable = detect_ephemeral_python("/usr/bin/python3")
        self.assertFalse(stable["is_ephemeral"])
        self.assertIsNone(stable["warning_code"])


class MCPStdioAndIsolationTests(unittest.TestCase):
    def _send_mcp_session(self, messages: list[str], *, role: str = "full", env_extra: dict[str, str] | None = None) -> list[dict]:
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(
            [sys.executable, "-m", "maam_agents", "serve", "--role", role],
            input="\n".join(messages) + "\n",
            capture_output=True,
            text=True,
            timeout=30,
            cwd=str(ROOT),
            env=env,
        )
        self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        # Verify strict newline-delimited JSON without LSP Content-Length framing
        for ln in lines:
            self.assertFalse(ln.startswith("Content-Length:"))
        return [json.loads(ln) for ln in lines]

    def test_mcp_stdio_handshake_tools_list_call_and_error_codes(self):
        with tempfile.TemporaryDirectory() as td:
            msgs = [
                json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
                json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "maam_history", "arguments": {"limit": 5}}}),
                json.dumps({"jsonrpc": "2.0", "id": 5, "method": "unknown/method"}),
                "{not-valid-json",
            ]
            resps = self._send_mcp_session(msgs, env_extra={"MAAM_AGENTS_STATE_DIR": td})
            # 6 responses (notification produces no response)
            self.assertEqual(len(resps), 6)
            self.assertEqual(resps[0]["result"]["protocolVersion"], "2025-03-26")
            self.assertEqual(resps[0]["result"]["serverInfo"]["name"], "maam-agents")
            self.assertEqual(resps[1]["result"], {})
            tool_names = [t["name"] for t in resps[2]["result"]["tools"]]
            self.assertEqual(len(tool_names), len(TOOL_SPECS))
            self.assertIn("maam_audit_project", tool_names)
            self.assertIn("discover_blind_cycle", tool_names)
            self.assertFalse(resps[3]["result"]["isError"])
            self.assertEqual(resps[3]["result"]["structuredContent"]["tool"], "maam_history")
            self.assertEqual(resps[4]["error"]["code"], -32601)
            self.assertEqual(resps[5]["error"]["code"], -32700)

    def test_blind_reviewer_role_gating_and_physical_isolation(self):
        self.assertEqual(
            {s.name for s in list_tools_for_role("blind-reviewer")},
            ROLE_ALLOWED_TOOLS["blind-reviewer"],
        )
        env1, is_err1 = invoke_tool("maam_audit_project", {"project": "."}, role="blind-reviewer")
        self.assertTrue(is_err1)
        self.assertEqual(env1["error_code"], "ERR_ROLE_FORBIDDEN")

        env2, is_err2 = invoke_tool(
            "discover_blind_cycle",
            {"action": "pack", "workspace": str(ROOT)},
            role="blind-reviewer",
        )
        self.assertTrue(is_err2)
        self.assertEqual(env2["error_code"], "ERR_ROLE_FORBIDDEN")

        # Even under `full` role, packing blind-kit inside author workspace must fail closed.
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "author_ws"
            ws.mkdir()
            env3, is_err3 = invoke_tool(
                "discover_blind_cycle",
                {"action": "pack", "workspace": str(ws), "output_dir": str(ws / "nested_blind")},
                role="full",
            )
            self.assertTrue(is_err3)
            self.assertEqual(env3["error_code"], "ERR_BLIND_ISOLATION_VIOLATION")

    def test_compact_envelope_budget_truncates_large_summaries(self):
        huge = {
            "schema_version": maam_agents.ENVELOPE_SCHEMA_VERSION,
            "run_id": "test",
            "tool": "maam_mine_macros",
            "status": "ok",
            "error_code": None,
            "backend": "antt",
            "measurement_basis": ["antt-syntax-v1"],
            "kernel_build": "src-test",
            "native_extensions": [],
            "summary": {
                "big_list": [{"item": i, "blob": "x" * 200} for i in range(100)],
                "big_text": "y" * 10000,
                "verdict": "verified_clean",
            },
            "unknown_or_null_fields": [],
            "artifact_path": "/tmp/a.json",
            "artifact_sha256": "abc",
            "duration_seconds": 0.1,
            "next_actions": [],
        }
        fitted = _fit_envelope_budget(huge)
        self.assertTrue(fitted["summary"]["summary_truncated"])
        self.assertLessEqual(len(json.dumps(fitted, ensure_ascii=False).encode("utf-8")), 8192)
        self.assertEqual(fitted["artifact_path"], "/tmp/a.json")

    def test_cli_fallback_zero_mutation_on_readonly_dir_and_history_recording(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            ro_dir = tmp / "readonly_corpus_dir"
            ro_dir.mkdir()
            corpus_copy = ro_dir / "toy_corpus.json"
            corpus_copy.write_bytes((ROOT / "examples" / "toy_corpus.json").read_bytes())
            state_dir = tmp / "user_state"

            # Make corpus directory read-only to prove zero writes into audited dir
            os.chmod(ro_dir, stat.S_IRUSR | stat.S_IXUSR)
            try:
                env = os.environ.copy()
                env["MAAM_AGENTS_STATE_DIR"] = str(state_dir)
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "maam_agents",
                        "maam_mine_macros",
                        "--corpus",
                        str(corpus_copy),
                        "--top-k",
                        "5",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    cwd=str(ROOT),
                    env=env,
                )
                self.assertEqual(proc.returncode, 0, f"stderr={proc.stderr}")
                out = json.loads(proc.stdout)
                self.assertEqual(out["status"], "ok")
                self.assertEqual(out["tool"], "maam_mine_macros")
                self.assertTrue(Path(out["artifact_path"]).is_file())
                self.assertTrue(str(out["artifact_path"]).startswith(str(state_dir)))
                # Audited directory remains untouched
                self.assertEqual([p.name for p in ro_dir.iterdir()], ["toy_corpus.json"])

                # History tool retrieves recorded run
                hist_proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "maam_agents",
                        "maam_history",
                        "--project",
                        str(corpus_copy),
                        "--limit",
                        "5",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    cwd=str(ROOT),
                    env=env,
                )
                self.assertEqual(hist_proc.returncode, 0, f"stderr={hist_proc.stderr}")
                hist_out = json.loads(hist_proc.stdout)
                self.assertEqual(hist_out["summary"]["total_runs_recorded"], 1)
                self.assertEqual(hist_out["summary"]["runs"][0]["run_id"], out["run_id"])
            finally:
                os.chmod(ro_dir, stat.S_IRWXU)

    def test_subprocess_timeout_reaps_process_group(self):
        outcome = run_isolated_subprocess(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            timeout=1,
        )
        self.assertTrue(outcome.timed_out)
        self.assertIsNone(outcome.returncode)


if __name__ == "__main__":
    unittest.main()
