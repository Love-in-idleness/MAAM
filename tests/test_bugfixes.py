"""Regression tests covering confirmed engineering bugfixes across MAAM."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import ast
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
import unittest
from unittest.mock import patch

from maam import (
    Calculator,
    Corpus,
    CorpusError,
    ProofSystem,
    accounting,
    attribution,
    cli,
    common,
    compression,
    precompression,
)
from maam.backends.lean import exporter as maam_lean, project as lake_project
from maam.common import canonical, data_fingerprints_match, digest, save_new, seal, unseal
from maam.legacy import ablation, index as maam_index, migration, theory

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
                 "import maam.common, maam.cohort, maam.backend, maam.compression, maam.structural_cost, "
                 "maam.precompression, maam.accounting, maam.macro_mining, "
                 "maam.backends.registry, maam.backends.lean.backend, maam.backends.lean.project, "
                 "maam.backends.lean.discovery, maam.backends.lean.audit, maam.backends.lean.palomar, "
                 "maam.backends.antt.backend, maam.backends.antt.tokenizer, maam.backends.antt.project, "
                 "maam.backends.antt.export_reader, maam.backends.antt.audit, maam.backends.antt.exporter, "
                 "maam.legacy.ablation",
                 temp],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_modern_evaluation_layer_has_no_reverse_dependency_on_legacy_modules(self):
        forbidden = {"migration", "theory", "baseline", "reuse", "legacy", "ablation", "index"}
        modern_paths = [
            "common.py",
            "cohort.py",
            "backend.py",
            "compression.py",
            "structural_cost.py",
            "precompression.py",
            "accounting.py",
            "macro_mining.py",
            "backends/lean/project.py",
            "backends/lean/tokenizer.py",
            "backends/lean/discovery.py",
            "backends/lean/audit.py",
            "backends/lean/palomar.py",
            "backends/lean/backend.py",
        ]
        for rel in modern_paths:
            tree = ast.parse((ROOT / "maam" / rel).read_text(encoding="utf-8"), filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.level >= 1 and node.module:
                    top = node.module.split(".")[0]
                    self.assertNotIn(top, forbidden, f"maam/{rel} should not import {node.module}")

    def test_language_neutral_core_has_no_direct_lean_imports(self):
        for rel in (
            "common.py",
            "cohort.py",
            "corpus.py",
            "calculator.py",
            "backend.py",
            "structural_cost.py",
            "precompression.py",
            "accounting.py",
            "macro_mining.py",
        ):
            src = (ROOT / "maam" / rel).read_text(encoding="utf-8")
            tree = ast.parse(src, filename=rel)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    parts = set(node.module.split("."))
                    self.assertNotIn("lean", parts, f"language-neutral maam/{rel} must not import Lean backend directly")
                    self.assertNotIn("antt", parts, f"language-neutral maam/{rel} must not import AnTT backend directly")

    def test_data_fingerprints_match_enforces_data_and_allows_code_evolution(self):
        rec = {"suite_sha256": "a" * 64, "source_sha256": {"M": "b" * 64}, "checker_sha256": "1" * 64}
        cur = {"suite_sha256": "a" * 64, "source_sha256": {"M": "b" * 64}, "checker_sha256": "2" * 64}
        self.assertTrue(data_fingerprints_match(rec, cur, ("suite_sha256", "source_sha256"), code_keys=("checker_sha256",)))
        tampered = {**cur, "suite_sha256": "c" * 64}
        self.assertFalse(data_fingerprints_match(rec, tampered, ("suite_sha256", "source_sha256"), code_keys=("checker_sha256",)))
        bad_code_fmt = {**rec, "checker_sha256": "not-a-sha"}
        self.assertFalse(data_fingerprints_match(bad_code_fmt, cur, ("suite_sha256", "source_sha256"), code_keys=("checker_sha256",)))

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
            with patch("maam.backends.lean.exporter.shutil.which", return_value="/opt/bin/lake"), \
                 patch("maam.backends.lean.exporter.subprocess.run", side_effect=fake_run):
                with self.assertRaises(CorpusError):
                    maam_lean.export(str(proj), "Demo", str(out), targets=[], expand_prefixes=[], runner="/opt/bin/lake")
            self.assertFalse(out.exists())
            self.assertEqual(list(out_dir.iterdir()), [])

            # Dangling symlink must be rejected before creating target parent or writing target.
            target = Path(temp) / "uncreated_dir" / "target.json"
            dangling = Path(temp) / "dangling.json"
            dangling.symlink_to(target)
            with patch("maam.backends.lean.exporter.shutil.which", return_value="/opt/bin/lake"), \
                 patch("maam.backends.lean.exporter.subprocess.run", side_effect=AssertionError("must not invoke lean")):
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

    def test_website_embedded_cff_matches_root_citation_cff(self):
        root_cff = (ROOT / "CITATION.cff").read_text(encoding="utf-8").strip()
        js_text = (ROOT / "website/main.js").read_text(encoding="utf-8")
        self.assertIn(root_cff, js_text)


if __name__ == "__main__":
    unittest.main()
