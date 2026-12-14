"""Regression tests covering confirmed engineering bugfixes across MAAM."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import http.client
import http.server
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.request import Request, build_opener

from maam import (
    Calculator,
    Corpus,
    CorpusError,
    ProofSystem,
    ablation,
    attribution,
    baseline_execution,
    baseline_methods,
    baseline_search,
    cli,
    deepseek,
    evolution,
    generation,
    grouped_methods,
    grouped_search,
    independent,
    index as maam_index,
    lean as maam_lean,
    live_calibration,
    method_use,
    migration,
    precompression,
    proof_refactor,
    theory,
    transfer,
)
from maam.baseline import inventory_baseline
from maam.migration import canonical, save_new, seal, start_session, submit_attempt, task_request, unseal
from maam.theory import digest

ROOT = Path(__file__).resolve().parents[1]
_SCI_AVAILABLE = all(importlib.util.find_spec(pkg) for pkg in ("numpy", "scipy", "matplotlib"))


class CoreAndIndexRegressionTests(unittest.TestCase):
    def test_maam_modules_import_without_scripts_package(self):
        with tempfile.TemporaryDirectory() as temp:
            # Copy only the installed maam/ package into an isolated sys.path directory.
            shutil.copytree(ROOT / "maam", Path(temp) / "maam")
            proc = subprocess.run(
                [sys.executable, "-I", "-c",
                 "import sys; sys.path.insert(0, sys.argv[1]); "
                 "import maam.compression, maam.method_use, maam.construct_use, maam.closure_transport",
                 temp],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_corpus_rejects_nan_in_provenance(self):
        data = {
            "schema_version": 1,
            "corpus_id": "nan-prov",
            "provenance": {"metric": float("nan")},
            "nodes": [{"name": "p", "kind": "primitive"}],
        }
        with self.assertRaises(CorpusError):
            Corpus(data)

    def test_calculator_query_validates_statement_type(self):
        corpus = Corpus({"schema_version": 1, "corpus_id": "q", "nodes": [{"name": "p", "kind": "primitive"}]})
        calc = Calculator(corpus)
        for bad in (None, 123, "", ["p"]):
            with self.subTest(bad=bad), self.assertRaises(CorpusError):
                calc.query(bad)

    def test_proof_system_reuse_gain_handles_huge_integers_json_safely(self):
        # Build a doubling DAG whose shortest proof length exceeds 4300 decimal digits (> 14300 bits).
        nodes = {"x0": 1}
        rules = []
        depth = 15000
        # Use a shorter branching factor 10^1 per layer: 4500 layers with 10 premises each => 10^4500.
        # Keep rule list compact: 2300 layers with 100 premises? Better: 1500 layers with 1000 premises?
        # 2^15000 takes 15000 layers with 2 premises each - super fast in Python!
        for i in range(1, depth + 1):
            nodes[f"x{i}"] = 1
            rules.append({"id": f"r{i}", "conclusion": f"x{i}", "premises": [f"x{i - 1}", f"x{i - 1}"]})
        system = ProofSystem({
            "schema_version": 1, "system_id": "huge",
            "statement_lengths": nodes, "axioms": ["x0"], "rules": rules,
        })
        gain = system.reuse_gain("x1", [f"x{depth}"])
        encoded = json.dumps(gain, allow_nan=False)
        parsed = json.loads(encoded)
        self.assertIsInstance(parsed["net_savings"], dict)
        self.assertIn("bits", parsed["net_savings"])
        self.assertIn("sign", parsed["net_savings"])

    def test_cli_checks_existing_output_before_running_and_creates_parents(self):
        with tempfile.TemporaryDirectory() as temp:
            existing = Path(temp) / "exists.json"
            existing.write_text("keep")
            with patch("maam.cli.Corpus.load", side_effect=AssertionError("should not run")), \
                 redirect_stderr(io.StringIO()):
                code = cli.main(["rank", "--corpus", "unused.json", "--output", str(existing)])
            self.assertNotEqual(code, 0)
            self.assertEqual(existing.read_text(), "keep")

            nested = Path(temp) / "sub/dir/out.json"
            with redirect_stdout(io.StringIO()):
                code = cli.main(["score", "--corpus", str(ROOT / "examples/paper_simple_lemma.json"),
                                 "--name", "simple_lemma", "--output", str(nested)])
            self.assertEqual(code, 0)
            self.assertTrue(nested.exists())

    def test_lean_export_cleans_temp_file_on_validation_failure_and_supports_lake_path(self):
        with tempfile.TemporaryDirectory() as temp:
            proj = Path(temp) / "proj"
            out_dir = Path(temp) / "out"
            proj.mkdir()
            out = out_dir / "corpus.json"
            def fake_run(cmd, **kwargs):
                self.assertEqual(cmd[:3], ["/opt/bin/lake", "env", "lean"])
                # Write invalid JSON to the temp output path given after --output.
                tmp_path = Path(cmd[cmd.index("--output") + 1])
                tmp_path.write_text("{not valid json", encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")
            with patch("maam.lean.shutil.which", return_value="/opt/bin/lake"), \
                 patch("maam.lean.subprocess.run", side_effect=fake_run):
                with self.assertRaises(CorpusError):
                    maam_lean.export(str(proj), "Demo", str(out), targets=[], expand_prefixes=[], runner="/opt/bin/lake")
            self.assertFalse(out.exists())
            self.assertEqual(list(out_dir.iterdir()), [])

            # Dangling symlink must be rejected before creating target parent or writing target.
            target = Path(temp) / "uncreated_dir" / "target.json"
            dangling = Path(temp) / "dangling.json"
            dangling.symlink_to(target)
            with patch("maam.lean.shutil.which", return_value="/opt/bin/lake"), \
                 patch("maam.lean.subprocess.run", side_effect=AssertionError("must not invoke lean")):
                with self.assertRaisesRegex(CorpusError, "output already exists"):
                    maam_lean.export(str(proj), "Demo", str(dangling), targets=[], expand_prefixes=[], runner="lake")
            self.assertFalse(target.exists())
            self.assertFalse(target.parent.exists())

    def test_score_index_handles_singleton_self_loop_and_corrupt_metadata(self):
        with tempfile.TemporaryDirectory() as temp:
            db_path = Path(temp) / "selfloop.sqlite"
            conn = sqlite3.connect(db_path)
            conn.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO metadata VALUES ('summary', ?)", (json.dumps({"export": {}}),))
            conn.execute(
                "CREATE TABLE metrics (name TEXT PRIMARY KEY, module TEXT, kind TEXT, component_size INTEGER, "
                "is_cyclic INTEGER, depth INTEGER, unwrapped_exact TEXT, unwrapped_log2 REAL, wrapped_source INTEGER, "
                "source_status TEXT, signature_references INTEGER, body_references INTEGER, I1_reference REAL, "
                "score_reference REAL, admitted_dependency INTEGER)"
            )
            # Singleton self-loop: component_size=1, is_cyclic=1, unwrapped=1 (log2=0), w=1+1=2.
            conn.execute("INSERT INTO metrics VALUES ('Loop','M','definition',1,1,0,'1',0.0,10,'named_source',1,1,0.1,NULL,0)")
            conn.commit()
            conn.close()
            res = maam_index.score_index(str(db_path), "Loop")["assessment"]
            self.assertIsNone(res["T0_reference_log2"])
            self.assertIsNone(res["T0_source_log2"])

            bad_db = Path(temp) / "bad.sqlite"
            conn = sqlite3.connect(bad_db)
            conn.execute("CREATE TABLE metadata (key TEXT PRIMARY KEY, value TEXT)")
            conn.execute("INSERT INTO metadata VALUES ('summary', '{bad json')")
            conn.commit()
            conn.close()
            with self.assertRaises(CorpusError):
                maam_index.score_index(str(bad_db), "Loop")


class TheoryAblationArchiveRegressionTests(unittest.TestCase):
    def test_theory_inside_accepts_relative_root(self):
        with tempfile.TemporaryDirectory() as temp:
            old_cwd = Path.cwd()
            try:
                os.chdir(temp)
                Path("exp/sub").mkdir(parents=True)
                target = Path("exp/sub/A.lean")
                target.write_text("-- ok\n")
                resolved = theory.inside(Path("exp"), "sub/A.lean", "source")
                self.assertEqual(resolved, target.resolve())
                with self.assertRaises(CorpusError):
                    theory.inside(Path("exp"), "../outside.lean", "source")
            finally:
                os.chdir(old_cwd)

    def test_migration_and_ablation_schema_type_guards(self):
        with tempfile.TemporaryDirectory() as temp:
            bad_suite = Path(temp) / "suite.json"
            bad_suite.write_text(json.dumps({
                "schema_version": 1, "phase": "migration_calibration", "suite_id": "s",
                "lean_version": "4.24.0", "base": "not-a-dict",
            }))
            with self.assertRaises(CorpusError):
                migration.load_suite(bad_suite)

            bad_study = Path(temp) / "study.json"
            bad_study.write_text(json.dumps({
                "schema_version": 1, "phase": "package_ablation_calibration",
                "study_id": "s", "max_frontier_states": 10, "measurement_budget": "bad",
            }))
            with self.assertRaises(CorpusError):
                ablation.load_study(bad_study)

    def test_ablation_measure_attempt_recovers_incomplete_dir_and_validates_package_cost(self):
        study = ablation.load_study(ROOT / "experiments/hom_kernel_ablation/study.json")
        # Duplicate variant ID rejected.
        with self.assertRaises(CorpusError):
            ablation.analyse_variants(study, [{"id": "baseline"}, {"id": "baseline"}])
        # Nonempty package_inventory with 0 source_tokens rejected.
        treatment = next(v for v in study["loaded"] if v["variant"]["id"] == "full")
        bad_ev = {
            "id": "full", "condition": "treatment",
            "suite_fingerprints": treatment["frozen"]["fingerprints"],
            "tasks": [{"id": t["id"], **t, "attempts": []} for t in treatment["frozen"]["manifest"]["tasks"]],
            "package_inventory": [{"module": "Candidate", "declaration_count": 1, "expr_nodes": 5,
                                   "declarations": [{"name": "Theory.x", "signature_expr_nodes": 2,
                                                     "value_expr_nodes": 3, "direct_dependencies": []}]}],
            "package_cost": {"source_tokens": 0, "expr_nodes": 5},
        }
        with self.assertRaisesRegex(CorpusError, "positive source token cost"):
            ablation.validate_variant(treatment, bad_ev)

        # Incomplete measurement dir without result.json is cleaned up and retried; completed dir raises FileExistsError.
        with tempfile.TemporaryDirectory() as temp:
            attempt = Path(temp) / "001"
            attempt.mkdir()
            source = b"import Base\n"
            (attempt / "Proof.lean").write_bytes(source)
            save_new(attempt / "result.json", seal({"status": "verified", "proof_sha256": digest(source)}))
            (attempt / "measurement").mkdir()
            (attempt / "measurement/partial.log").write_text("stale")
            with patch("shutil.which", return_value=None):
                res = ablation.measure_attempt(treatment["frozen"], {"sources": [], "condition": "baseline"},
                                               attempt, {"total_timeout_seconds": 10, "per_command_timeout_seconds": 5,
                                                         "max_heartbeats": 1000})
            self.assertEqual(res["status"], "inconclusive")
            self.assertTrue((attempt / "measurement/result.json").exists())
            with self.assertRaises(FileExistsError):
                ablation.measure_attempt(treatment["frozen"], {"sources": [], "condition": "baseline"},
                                         attempt, {"total_timeout_seconds": 10, "per_command_timeout_seconds": 5,
                                                   "max_heartbeats": 1000})

    def test_attribution_enforces_transitive_monotonicity_when_prepared_unknown(self):
        with self.assertRaises(CorpusError):
            attribution.portfolio_attribution(historical=50, prepared=None, control=60, treatment=40, unit="tok")
        with self.assertRaises(CorpusError):
            attribution.portfolio_attribution(historical=50, prepared=None, control=40, treatment=60, unit="tok", retain_prepared=True)
        # Mandatory adoption allows treatment > historical.
        res = attribution.portfolio_attribution(historical=50, prepared=None, control=40, treatment=60, unit="tok", retain_prepared=False)
        self.assertEqual(res["historical_net_saving"], -10)
        with self.assertRaises(CorpusError):
            attribution.source_attribution(historical=50, prepared=None, control=60, treatment=40, package=10)
        with self.assertRaises(CorpusError):
            attribution.source_attribution(historical=50, prepared=None, control=40, treatment=60, package=10)

    def test_precompression_missing_file_raises_corpus_error(self):
        with tempfile.TemporaryDirectory() as temp:
            study = Path(temp) / "study.json"
            study.write_text(json.dumps({
                "schema_version": 1, "phase": "precompression_source_portfolios", "study_id": "s",
                "targets": ["G"], "background_modules": ["Base"],
                "candidate": {"id": "c", "modules": ["Cand"]},
                "sources": {"Base": {"path": "missing.lean", "sha256": "0" * 64}},
                "routes": [{"id": "h", "stage": "historical", "modules": ["Base"], "targets": ["G"]}],
            }))
            with self.assertRaises(CorpusError):
                precompression.load_study(study)

    def test_bundle_preserves_crlf_and_rejects_directory_symlinks(self):
        with tempfile.TemporaryDirectory() as temp:
            src = Path(temp) / "src"
            src.mkdir()
            raw_crlf = b"line1\r\nline2\rline3\n"
            (src / "crlf.lean").write_bytes(raw_crlf)
            packed = independent.bundle(src)
            dst = Path(temp) / "dst"
            independent.restore_bundle(packed, dst)
            self.assertEqual((dst / "crlf.lean").read_bytes(), raw_crlf)

            target_dir = Path(temp) / "outside"
            target_dir.mkdir()
            (src / "linkdir").symlink_to(target_dir)
            with self.assertRaisesRegex(CorpusError, "symlinks"):
                independent.bundle(src)

    def test_independent_unknown_worker_and_oversized_submission_leaves_no_orphans(self):
        with tempfile.TemporaryDirectory() as temp:
            run, workers = Path(temp) / "run", Path(temp) / "workers"
            independent.prepare_run(
                ROOT / "experiments/hom_kernel_independent/protocol.json",
                run, workers, ROOT / "skills/evaluate-theory-package", freeze_commit="a" * 40,
            )
            self.assertTrue((run / "protocol.json").exists())
            with self.assertRaisesRegex(CorpusError, "unknown worker"):
                independent.register_launch(run, "w99", "agent-99")
            independent.register_launch(run, "w01", "agent-1")
            wdir = workers / "w01"
            req = json.loads((wdir / "request.json").read_text())
            huge_proof = "x" * (req["budget"]["max_proof_bytes"] + 10)
            (wdir / "proof-01.lean").write_text(huge_proof)
            (wdir / "bridge-01.txt").write_text("bridge")
            save_new(wdir / "submission-01.json", {
                "task_id": req["task"]["id"], "request_sha256": req["request_sha256"],
                "proof": huge_proof, "bridge": "bridge",
            })
            with patch("maam.independent.shutil.which", return_value="/fake/lean"):
                with self.assertRaisesRegex(CorpusError, "response-size"):
                    independent.verify_return(run, "w01", 1)
            self.assertEqual(list((run / "raw-submissions").iterdir()), [])
            self.assertEqual(list((run / "returns").iterdir()), [])

    def test_evolution_rejects_duplicate_version_across_variants_and_clean_verify_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            exp = Path(temp) / "exp"
            shutil.copytree(ROOT / "experiments/hom_kernel_evolution", exp, ignore=shutil.ignore_patterns("*.olean"))
            study_path = exp / "study.json"
            data = json.loads(study_path.read_text())
            # Add duplicate variant pointing to v1.
            dup = dict(data["variants"][1], id="v1_dup")
            data["variants"].append(dup)
            study_path.write_text(json.dumps(data))
            with self.assertRaisesRegex(CorpusError, "exactly one evaluated condition"):
                evolution.load_study(study_path)


class NetworkGenerationAndMethodRegressionTests(unittest.TestCase):
    def test_deepseek_empty_key_header_echo_and_incomplete_read(self):
        with self.assertRaisesRegex(OSError, "missing_credential"):
            deepseek.response("", {}, 5)

        key = "sk-synthetic-deepseek-" + "Z" * 32
        handle = MagicMock()
        handle.code = 200
        handle.headers.get.return_value = "req-" + key[:20]
        handle.read.return_value = b"{}"
        handle.__enter__.return_value = handle
        opener = Mock()
        opener.open.return_value = handle
        with patch("maam.deepseek.build_opener", return_value=opener):
            with self.assertRaisesRegex(OSError, "credential_echo_blocked"):
                deepseek.response(key, {}, 5)

        handle2 = MagicMock()
        handle2.code = 200
        handle2.headers.get.return_value = "ok-id"
        handle2.read.side_effect = http.client.IncompleteRead(b"partial")
        handle2.__enter__.return_value = handle2
        opener.open.return_value = handle2
        with patch("maam.deepseek.build_opener", return_value=opener):
            with self.assertRaisesRegex(OSError, "provider_http_protocol_error"):
                deepseek.response(key, {}, 5)

    def test_generation_oversized_response_and_submit_attempt_error_not_swallowed(self):
        resp = MagicMock()
        resp.code = 200
        resp.headers.get.return_value = "id"
        resp.read.return_value = b"a" * (4 * 1024 * 1024 + 1)
        resp.__enter__.return_value = resp
        opener = Mock()
        opener.open.return_value = resp
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-1234567890123456"}), \
             patch("maam.generation.build_opener", return_value=opener):
            with self.assertRaisesRegex(OSError, "provider_response_too_large"):
                generation.openai_response({}, 5)

        # Infrastructure CorpusError from submit_attempt must propagate, not turn into invalid_response.
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "run"
            config = {"model": "m", "sampling": {}, "budget": {
                "max_calls_per_task": 1, "max_output_tokens_per_call": 64,
                "max_output_tokens_per_task": 64, "request_timeout_seconds": 10,
            }}
            generation.prepare(ROOT / "experiments/hom_kernel_migration/suite.json", root, config, ["d01"])
            payload = {
                "id": "r1", "model": "m", "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text",
                           "text": json.dumps({"proof": "by trivial", "bridge": "ok"})}]}],
                "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20},
            }
            with patch("maam.generation.check_lean"), \
                 patch("maam.generation.submit_attempt", side_effect=CorpusError("session locked")):
                with self.assertRaisesRegex(CorpusError, "session locked"):
                    generation.run(root, transport=Mock(return_value=(200, "req", json.dumps(payload).encode())))

    def test_live_calibration_validates_key_before_mkdir_and_checks_post_call_model_and_limits(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "never-created"
            sandbox = Path(temp) / "lean_sandbox.py"
            sandbox.write_text("#!/usr/bin/env python3\n")
            bad_key = Path(temp) / "bad.key"
            bad_key.write_text("not-a-valid-key\n")
            bad_key.chmod(0o600)
            with patch("maam.generation.check_lean"):
                with self.assertRaises(CorpusError):
                    live_calibration.execute(root, bad_key, sandbox)
            self.assertFalse(root.exists())

            # Post-call model mismatch stops second call and never returns verified.
            good_key = Path(temp) / "good.key"
            good_key.write_text("sk-synthetic-fixture-" + "K" * 32 + "\n")
            good_key.chmod(0o600)
            calls = []
            def fake_http(key, endpoint, payload, timeout):
                calls.append(endpoint)
                if endpoint == live_calibration.COUNT_ENDPOINT:
                    return 200, "r", json.dumps({"input_tokens": 100}).encode()
                return 200, "r", json.dumps({
                    "id": "resp", "model": "wrong-expensive-model", "status": "completed",
                    "output": [{"type": "message", "content": [{"type": "output_text",
                               "text": json.dumps({"proof": "by trivial", "bridge": "ok"})}]}],
                    "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120},
                }).encode()
            fake_verify = {"status": "verified", "trace": [], "audit": {
                "targets": [{"name": "Submission.solve", "expected": "Tasks.d01", "goal_preserved": True,
                             "proof_expr_nodes": 10, "source": {"body_tokens": 5, "signature_tokens": 4, "declaration_tokens": 10}}],
                "sources": [{"module": "Proof", "source_tokens": 12}],
            }}
            with patch("maam.generation.check_lean"), \
                 patch("maam.migration.verify_attempt", return_value=fake_verify):
                summary = live_calibration.execute(Path(temp) / "live-run", good_key, sandbox, http=fake_http)
            self.assertEqual(summary["status"], "stopped")
            self.assertEqual(summary["guard_violation"], "provider_model_mismatch")
            self.assertEqual(summary["generation_calls"], 1)
            self.assertEqual(summary["result"]["calls"], 1)
            self.assertTrue(summary["result"]["usage_complete"])
            self.assertEqual(summary["result"]["stop"]["reason"], "provider_model_mismatch")
            self.assertEqual([p.name for p in (Path(temp) / "live-run/reservations").iterdir()], ["0001.json"])

    def test_deepseek_read_bounded_real_http_content_length_and_chunked(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *args):
                pass
            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                _ = self.rfile.read(length)
                if self.path == "/chunked":
                    self.send_response(200)
                    self.send_header("Transfer-Encoding", "chunked")
                    self.end_headers()
                    for part in (b'{"a":', b'"ok"}'):
                        self.wfile.write(f"{len(part):x}\r\n".encode() + part + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                    self.wfile.flush()
                else:
                    body = b'{"x":"' + b"a" * (100000 if self.path == "/large" else 4) + b'"}'
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for path, expected_len in (("/small", 12), ("/large", 100008), ("/chunked", 10)):
                req = Request(f"http://127.0.0.1:{port}{path}", data=b"{}", method="POST")
                with build_opener(generation.NoRedirect()).open(req, timeout=5) as handle:
                    raw = deepseek._read_bounded(handle, time.monotonic() + 5.0)
                self.assertEqual(len(raw), expected_len)
        finally:
            server.shutdown()
            thread.join(timeout=2)
            server.server_close()

    def test_method_use_repair_none_failure_and_bounded_response_completed_child(self):
        # _repair with failure=None must not raise AttributeError.
        repaired = method_use._repair({"kind": "rejected", "candidate_output": "x"}, {"status": "rejected", "failure": None})
        self.assertEqual(repaired["checker_error"], "rejected")

        # Completed child right on the edge of deadline must not be discarded if already exited cleanly.
        def fast_transport(key, payload, timeout):
            return 200, "req-1", b'{"ok":true}'
        status, req_id, raw = method_use.bounded_response("k", {}, 0.5, transport=fast_transport)
        self.assertEqual((status, req_id, raw), (200, "req-1", b'{"ok":true}'))

    def test_method_use_inconclusive_halts_and_crlf_and_missing_proof_handled(self):
        from contextlib import nullcontext
        with tempfile.TemporaryDirectory() as temp:
            run = Path(temp) / "run"
            method_use.prepare(method_use.FIXTURE, run, verify_commit=False)
            # Construct minimal synthetic verified preflight so this test runs offline in milliseconds.
            refs = json.loads((run / "inputs/reference_proofs.json").read_text())["tasks"]
            preflight_dir = run / "preflight"
            preflight_dir.mkdir()
            evidence = {"sandbox": {"ok": True}, "references": {}, "status": "verified", "elapsed_seconds": 0.1}
            for task in ("u01", "u02", "u03", "u04", "u05", "u06"):
                req = task_request(run / "math", task)
                src = migration.proof_source(req, refs[task]["proof"])
                art = preflight_dir / task
                art.mkdir()
                (art / "Proof.lean").write_bytes(src.encode("utf-8"))
                ver = {"status": "verified", "trace": [], "audit": {
                    "targets": [{"name": "Submission.solve", "direct_proof_dependencies": []}],
                    "sources": [{"module": "Proof", "source_tokens": 10}],
                }}
                save_new(art / "verification.json", ver)
                evidence["references"][task] = {
                    "source_sha256": digest(src.encode()),
                    "result_sha256": digest(canonical(ver)),
                    "status": "verified",
                }
            save_new(run / "preflight.json", seal(evidence))

            crlf_source = "import Base\r\n-- crlf proof\r\n"
            body = {
                "id": "r1", "model": "deepseek-flash", "status": "completed",
                "output": [{"type": "message", "content": [{"type": "output_text",
                           "text": json.dumps({"proof": crlf_source})}]}],
                "usage": {"input_tokens": 50, "output_tokens": 10, "total_tokens": 60},
            }
            fake_inconclusive = {"status": "inconclusive", "trace": [], "audit": None,
                                 "failure": {"kind": "budget_exhausted", "stage": "compile", "message": "timeout"}}
            with patch.object(method_use, "bounded_response", return_value=(200, "req", canonical(body))), \
                 patch.object(method_use, "lean_sandbox", return_value=nullcontext("lean")), \
                 patch.object(migration, "verify_attempt", return_value=fake_inconclusive):
                state = method_use.execute_next(run, None, transport=lambda *a: None)
            # Inconclusive verification halts immediately without retrying, and CRLF Proof.lean replays cleanly.
            self.assertEqual(state["status"], "stopped")
            self.assertEqual(state["halt_reason"], "inconclusive")
            self.assertEqual(state["sessions"][0]["status"], "stopped")
            self.assertEqual((run / "events/001/Proof.lean").read_bytes(), crlf_source.encode("utf-8"))
            self.assertEqual(method_use.report(run), state)

            # Removing Proof.lean before verification turns report into interrupted halt instead of FileNotFoundError.
            (run / "events/001/Proof.lean").unlink()
            # When verification.json/outcome.json still exist, missing Proof.lean must raise tampering CorpusError.
            with self.assertRaisesRegex(CorpusError, "missing Proof.lean"):
                method_use.report(run)
            (run / "events/001/verification.json").unlink()
            (run / "events/001/outcome.json").unlink()
            interrupted = method_use.report(run)
            self.assertEqual(interrupted["status"], "stopped")
            self.assertEqual(interrupted["halt_reason"], "incomplete_event_do_not_resend")

            # Child timeout error code must survive _child_call whitelist.
            with self.assertRaisesRegex(OSError, "provider_deadline_exceeded"):
                method_use.bounded_response(
                    "k", {}, 2.0,
                    transport=lambda *a: (_ for _ in ()).throw(TimeoutError("provider_deadline_exceeded")),
                )


class SearchAndRefactorRegressionTests(unittest.TestCase):
    def test_baseline_search_oversized_proof_does_not_write_issued_and_locked_source_does_not_corrupt_exec(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            seed = root / "seed"
            start_session(ROOT / "experiments/metered_transfer_v1/suite.json", seed,
                          condition="baseline", solver_id="fixture")
            req = task_request(seed, "d01")
            fake_verify = {"status": "verified", "trace": [], "audit": {
                "targets": [{"name": "Submission.solve", "expected": req["task"]["goal"],
                             "goal_preserved": True, "proof_expr_nodes": 50}],
                "sources": [{"module": "Proof", "source_tokens": 100}],
            }}
            with patch("maam.migration.verify_attempt", return_value=fake_verify):
                submit_attempt(seed, {"task_id": "d01", "request_sha256": req["request_sha256"],
                                      "proof": "by trivial", "bridge": "fixture"})
            inv = root / "inv.json"
            inv.write_text(json.dumps(inventory_baseline([seed], ["d01"])))
            policy = {"schema_version": 1, "evidence_mode": "supplied_local", "max_sweeps": 1, "stable_sweeps": 1,
                      "methods": [{"name": k, "instructions": v} for k, v in baseline_methods.METHODS.items()]}
            search_dir = root / "search"
            baseline_search.prepare_search(inv, policy, search_dir)

            # Oversize proof rejected before touching issued.jsonl.
            next_req = baseline_search.next_request(search_dir)
            before_journal = (search_dir / "issued.jsonl").read_bytes()
            with self.assertRaisesRegex(CorpusError, "response-size"):
                baseline_search.submit(search_dir, {
                    "action": "candidate", "request_sha256": next_req["request_sha256"],
                    "proof": "x" * 40000, "bridge": "too big",
                })
            self.assertEqual((search_dir / "issued.jsonl").read_bytes(), before_journal)

            # Locked search directory rejects baseline_execution before touching outer issued.jsonl.
            exec_dir = root / "exec"
            baseline_execution.prepare_execution(search_dir, exec_dir)
            exec_journal_before = (exec_dir / "issued.jsonl").read_bytes()
            (search_dir / "controller.lock").write_text("99999")
            try:
                with self.assertRaisesRegex(CorpusError, "locked"):
                    baseline_execution.execute_next(exec_dir)
                self.assertEqual((exec_dir / "issued.jsonl").read_bytes(), exec_journal_before)
            finally:
                (search_dir / "controller.lock").unlink()

    def test_grouped_search_rejects_unauthorized_inner_attempts_and_invalid_phase(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "group"
            fake_verify = {"status": "verified", "trace": [], "audit": {
                "targets": [{"name": "Submission.solve", "expected": "GroupGoal.goal",
                             "goal_preserved": True, "proof_expr_nodes": 10}],
                "sources": [{"module": "Proof", "source_tokens": 50}],
            }}
            with patch("maam.migration.verify_attempt", return_value=fake_verify):
                grouped_search.start(ROOT / "experiments/grouped_search_v1/plan.json", root, solver_id="fixture")
                with self.assertRaisesRegex(CorpusError, "invalid grouped search phase"):
                    grouped_search.submit(root, "historical", {"action": "retain", "request_sha256": "0", "reason": "x"})
                with self.assertRaisesRegex(CorpusError, "invalid grouped search phase"):
                    grouped_methods.run(root, "bogus")
                # Directly inject an unauthorized attempt into control before freeze.
                inner_req = task_request(root / "control", "group")
                submit_attempt(root / "control", {
                    "task_id": "group", "request_sha256": inner_req["request_sha256"],
                    "proof": "by trivial", "bridge": "bypass",
                })
            with self.assertRaisesRegex(CorpusError, "preceded preparation freeze|no outer grouped submission"):
                grouped_search.report(root)

    def test_grouped_search_retry_same_candidate_after_pre_reservation_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "group"
            fake_verify = {"status": "verified", "trace": [], "audit": {
                "targets": [{"name": "Submission.solve", "expected": "GroupGoal.goal",
                             "goal_preserved": True, "proof_expr_nodes": 10}],
                "sources": [{"module": "Proof", "source_tokens": 50}],
            }}
            with patch("maam.migration.verify_attempt", return_value=fake_verify):
                grouped_search.start(ROOT / "experiments/grouped_search_v1/plan.json", root, solver_id="fixture")
                req1 = grouped_search.request(root, "preparation")
                cand1 = {"action": "candidate", "request_sha256": req1["request_sha256"],
                         "helpers": "", "proofs": {"one": "by trivial", "two": "by trivial"}, "bridge": "retry"}
                with patch("maam.grouped_search.submit_attempt", side_effect=OSError("transient error")):
                    with self.assertRaises(OSError):
                        grouped_search.submit(root, "preparation", cand1)
                req2 = grouped_search.request(root, "preparation")
                cand2 = {**cand1, "request_sha256": req2["request_sha256"]}
                res2 = grouped_search.submit(root, "preparation", cand2)
                self.assertEqual(res2["status"], "verified")
                rep = grouped_search.report(root)
                self.assertEqual([o["status"] for o in rep["stages"]["preparation"]["outcomes"]],
                                 ["interrupted", "verified"])

    def test_independent_live_summarize_enforces_evaluator_fingerprints_and_evolution_noncanonical_suite(self):
        with tempfile.TemporaryDirectory() as temp:
            run, workers = Path(temp) / "run", Path(temp) / "workers"
            independent.prepare_run(
                ROOT / "experiments/hom_kernel_independent/protocol.json",
                run, workers, ROOT / "skills/evaluate-theory-package", freeze_commit="a" * 40,
            )
            # Missing submission file must raise CorpusError, not FileNotFoundError.
            independent.register_launch(run, "w01", "agent-1")
            with patch("maam.independent.shutil.which", return_value="/fake/lean"):
                with self.assertRaises(CorpusError):
                    independent.verify_return(run, "w01", 1)
            # Evaluator drift on a live independent run must be rejected by summarize().
            orig_load_suite = migration.load_suite
            def drifted_suite(p):
                data = orig_load_suite(p)
                data["fingerprints"] = {**data["fingerprints"], "checker_sha256": "0" * 64}
                return data
            with patch("maam.migration.load_suite", side_effect=drifted_suite):
                with self.assertRaisesRegex(CorpusError, "evaluator changed"):
                    independent.summarize(run)

            # evolution.prepare must handle non-canonical variant suite paths like dummy/../suite-v1.json.
            exp = Path(temp) / "exp"
            shutil.copytree(ROOT / "experiments/hom_kernel_evolution", exp, ignore=shutil.ignore_patterns("*.olean"))
            (exp / "dummy").mkdir()
            sp = exp / "study.json"
            data = json.loads(sp.read_text())
            data["variants"][1]["suite"]["path"] = "dummy/../" + data["variants"][1]["suite"]["path"]
            sp.write_text(json.dumps(data))
            erun, eworkers = Path(temp) / "erun", Path(temp) / "eworkers"
            evolution.prepare(sp, erun, eworkers, ROOT / "skills/evaluate-theory-package", "b" * 40)
            evolution.run_record(erun)

    def test_proof_refactor_preserves_deep_indentation(self):
        term = "by\n  ·\n    have h : True := by\n      exact True.intro\n    exact h"
        raw = term.encode()
        site = {
            "name": "h", "type": "True", "term": "by\nexact True.intro", "live": True,
            "start": raw.index(b"have h"), "stop": raw.index(b"\n    exact h"),
            "in_body": True, "users": [],
        }
        compacted = proof_refactor.compact_local(term, [site])
        self.assertIn("    have h : True := by\n      exact True.intro", compacted)


class ScriptAndWebsiteRegressionTests(unittest.TestCase):
    @unittest.skipUnless(_SCI_AVAILABLE, "optional scientific dependencies are not installed")
    def test_analyze_mathlib_large_weights_constant_medians_and_atomic_sqlite_rerun(self):
        import scripts.analyze_mathlib as am
        big = 1 << 80
        huge = 1 << 1025
        rows = [
            {"record": "metadata", "revision": "big-test"},
            {"record": "node", "name": "p", "kind": "primitive", "signature": {}, "body": None},
            {"record": "node", "name": "A", "module": "Mathlib.Big", "kind": "definition",
             "signature": {"p": big}, "body": {"p": 1}, "source": {"status": "named_source", "tokens": 10}},
            {"record": "node", "name": "Huge", "module": "Mathlib.Big", "kind": "theorem",
             "signature": {"p": huge}, "body": {"p": 1}, "source": {"status": "named_source", "tokens": 12}},
            {"record": "node", "name": "Loop", "module": "Mathlib.Big", "kind": "definition",
             "signature": {"Loop": 1, "p": 1}, "body": {"p": 1}, "source": {"status": "absent"}},
            {"record": "node", "name": "T", "module": "Mathlib.Big", "kind": "theorem",
             "signature": {"p": 1}, "body": {"A": 2}, "source": {"status": "absent"}},
        ]
        # Add a 20-node SCC where each edge < 2^60 but merged SCC weight exceeds int64.
        for i in range(20):
            rows.append({
                "record": "node", "name": f"C{i}", "module": "Mathlib.Big", "kind": "definition",
                "signature": {"p": 1 << 59}, "body": {f"C{(i + 1) % 20}": 1},
                "source": {"status": "named_source", "tokens": 10},
            })
        # Constant medians must return degenerate_bins instead of NaN.
        fit_res = am.fit([{"x": 10, "median": 5.0, "count": 30}, {"x": 20, "median": 5.0, "count": 30}], 10, 200)
        self.assertEqual(fit_res["status"], "degenerate_bins")
        with tempfile.TemporaryDirectory() as temp:
            raw = Path(temp) / "raw.jsonl"
            raw.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
            db = Path(temp) / "idx.sqlite"
            out = Path(temp) / "out"
            summary1 = am.analyse(raw, out, db, ROOT / "scripts/paper_config.json")
            # Re-running against the same sqlite path must atomically replace without error.
            summary2 = am.analyse(raw, out, db, ROOT / "scripts/paper_config.json")
            self.assertEqual(summary1["vertices_after_scc"], summary2["vertices_after_scc"])
            # Top theorems CSV must not leak -1 for missing source_tokens.
            top_csv = (out / "top_theorems_reference_basis.csv").read_text()
            self.assertNotIn(",-1,", top_csv)
            # Singleton self-loop gets T0_reference_log2=None in index query.
            loop_res = maam_index.score_index(str(db), "Loop")["assessment"]
            self.assertIsNone(loop_res["T0_reference_log2"])
            # Nodes whose reference counts overflow int64 (stored as SQLite NULL) must not crash score_index.
            big_res = maam_index.score_index(str(db), "A")["assessment"]
            self.assertIsNone(big_res["signature_references"])
            self.assertIsNone(big_res["I0_reference"])
            self.assertIsNone(big_res["T0_reference_log2"])

            # Non-dict falsy signature (e.g. []) must raise ValueError rather than silently coercing to {}.
            bad_raw = Path(temp) / "bad.jsonl"
            bad_raw.write_text("\n".join(json.dumps(r) for r in [
                {"record": "metadata", "revision": "bad"},
                {"record": "node", "name": "p", "kind": "primitive", "signature": [], "body": None},
            ]) + "\n")
            with self.assertRaisesRegex(ValueError, "invalid signature/body"):
                am.analyse(bad_raw, Path(temp) / "bad_out", None, ROOT / "scripts/paper_config.json")

    def test_verify_results_symmetric_compare_and_optimized_flag_enforcement(self):
        from scripts import verify_results
        verify_results.compare(1, 1.0)
        verify_results.compare(1.0, 1)
        with self.assertRaises(AssertionError):
            verify_results.compare(True, 1.0)
        # Running verify_results.require under python -O must still raise AssertionError.
        proc = subprocess.run(
            [sys.executable, "-O", "-c",
             "import sys; sys.path.insert(0, sys.argv[1]); "
             "from scripts.verify_results import require; require(False, 'boom')",
             str(ROOT)],
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("AssertionError: boom", proc.stderr)

    def test_checkpoint_evolution_avoids_collision_after_deletion(self):
        from scripts import checkpoint_evolution
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "run"
            workers = Path(temp) / "workers"
            ckpts = Path(temp) / "ckpts"
            evolution.prepare(ROOT / "experiments/hom_kernel_evolution/study.json", root, workers,
                              ROOT / "skills/evaluate-theory-package", "b" * 40)
            p1 = checkpoint_evolution.checkpoint(root, ckpts, "one")
            p2 = checkpoint_evolution.checkpoint(root, ckpts, "two")
            p1.unlink()
            p3 = checkpoint_evolution.checkpoint(root, ckpts, "three")
            self.assertEqual(p2.name, "checkpoint-0002.json")
            self.assertEqual(p3.name, "checkpoint-0003.json")

    def test_control_model_baseline_rejects_oversized_candidate(self):
        from scripts import control_model_baseline as cmb
        raw = json.dumps({
            "id": "r", "model": cmb.MODEL, "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text",
                       "text": json.dumps({"action": "candidate", "proof": "x" * 50000, "reason": "r"})}]}],
            "usage": {"input_tokens": 10, "output_tokens": 10, "total_tokens": 20},
        }).encode()
        req = {"request_sha256": "abc", "inner_request": {"budget": {"max_proof_bytes": 1024}}}
        sub, err = cmb._decision(raw, req)
        self.assertIsNone(sub)
        self.assertEqual(err, "proof_byte_limit")

    def test_check_closure_transport_returns_nonzero_on_stopped_status(self):
        from scripts import check_closure_transport
        with patch("maam.closure_transport.report", return_value={"status": "stopped"}), \
             patch.object(sys, "argv", ["check_closure_transport.py", "report", "/tmp/unused"]), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(check_closure_transport.main(), 1)

    def test_website_embedded_cff_matches_root_citation_cff(self):
        root_cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8").strip()
        js_text = (ROOT / "website/main.js").read_text(encoding="utf-8")
        self.assertIn(root_cff, js_text)


if __name__ == "__main__":
    unittest.main()
