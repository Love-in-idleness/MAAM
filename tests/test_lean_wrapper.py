import gzip
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from maam import Calculator, Corpus, CorpusError
from maam.backends.lean.exporter import export

ROOT = Path(__file__).resolve().parents[1]


class LeanWrapperTests(unittest.TestCase):
    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out.jsonl"
            out.write_text("keep me")
            with patch("maam.backends.lean.exporter.shutil.which", return_value="lean"), self.assertRaisesRegex(CorpusError, "already exists"):
                export(temp, "Demo", str(out), targets=[], expand_prefixes=[], runner="lean")
            self.assertEqual(out.read_text(), "keep me")

    def test_failed_export_is_not_success(self):
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.CompletedProcess([], 1, "compile failure", "error")
            with patch("maam.backends.lean.exporter.shutil.which", return_value="lean"), patch("maam.backends.lean.exporter.subprocess.run", return_value=result):
                with self.assertRaisesRegex(CorpusError, "Lean export failed"):
                    export(temp, "Demo", str(Path(temp) / "out.jsonl"), targets=[], expand_prefixes=[], runner="lean")

    def test_module_names_are_validated(self):
        with tempfile.TemporaryDirectory() as temp, patch("maam.backends.lean.exporter.shutil.which", return_value="lean"):
            with self.assertRaisesRegex(CorpusError, "module must"):
                export(temp, "Demo;bad", str(Path(temp) / "out.jsonl"), targets=[], expand_prefixes=[], runner="lean")

    def test_corpus_loads_streaming_jsonl_and_gzipped_jsonl(self):
        lines = [
            json.dumps({
                "record": "metadata",
                "schema_version": 1,
                "corpus_id": "lean:Demo",
                "length_basis": "references",
                "module": "Demo",
                "scope": "Demo",
            }),
            json.dumps({
                "record": "node",
                "name": "@Sort",
                "kind": "primitive",
                "module": "",
                "unsafe": False,
                "admitted": False,
                "signature": {},
                "body": None,
                "source": {"status": "primitive"},
            }),
            json.dumps({
                "record": "node",
                "name": "Demo.thm",
                "kind": "theorem",
                "module": "Demo",
                "unsafe": False,
                "admitted": False,
                "signature": {"@Sort": 3},
                "body": {"@Sort": 4},
                "source": {"status": "named_source", "tokens": 7},
            }),
        ]
        payload = "\n".join(lines) + "\n"
        with tempfile.TemporaryDirectory() as temp:
            raw_path = Path(temp) / "stream.jsonl"
            gz_path = Path(temp) / "stream.jsonl.gz"
            raw_path.write_text(payload, encoding="utf-8")
            with gzip.open(gz_path, "wt", encoding="utf-8") as fh:
                fh.write(payload)
            for p in (raw_path, gz_path):
                corpus = Corpus.load(p)
                self.assertEqual(corpus.corpus_id, "lean:Demo")
                self.assertEqual(corpus.nodes["Demo.thm"].domain, "Demo")
                report = Calculator(corpus).evaluate("Demo.thm")
                self.assertEqual(report["assessment"]["T0"]["value"], 1)
                self.assertAlmostEqual(report["assessment"]["I0"]["value"], 4 / 3)

    def test_shared_lean_syntax_is_in_sync(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts/sync_lean_shared.py"), "--check"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_live_export_v2_safe_filter_partial_def_and_multisplit(self):
        lean = shutil.which("lean")
        if not lean:
            self.skipTest("lean binary not on PATH")
        sample_lean = (
            "import Init\n"
            "variable (x : Nat)\n"
            "def recDouble : Nat → Nat\n"
            "  | 0 => 0\n"
            "  | n + 1 => recDouble n + 2\n"
            "partial def loopStub (n : Nat) : Nat :=\n"
            "  if n == 0 then 0 else loopStub (n - 1)\n"
            "def pairWhere : Prod Nat Nat where\n"
            "  fst := 1\n"
            "  snd := 2\n"
            "private theorem priv_refl : x = x := rfl\n"
            "theorem pub_refl : x = x := priv_refl x\n"
        )
        with tempfile.TemporaryDirectory(prefix="maam-v2-live-") as td:
            work = Path(td)
            src = work / "DemoV2.lean"
            olean = work / "DemoV2.olean"
            src.write_text(sample_lean, encoding="utf-8")
            env = os.environ.copy()
            env["LEAN_PATH"] = str(work)
            comp = subprocess.run([lean, "-o", str(olean), str(src)], cwd=work, env=env, capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stdout + comp.stderr)

            out_jsonl = work / "out.jsonl"
            exp = subprocess.run(
                [lean, "--run", str(ROOT / "maam/backends/lean/Export.lean"),
                 "--module", "DemoV2", "--source-root", str(work), "--output", str(out_jsonl), "--self-check"],
                cwd=work, env=env, capture_output=True, text=True,
            )
            self.assertEqual(exp.returncode, 0, exp.stdout + exp.stderr)
            corpus = Corpus.load(out_jsonl)  # strict default: zero cycles!
            self.assertEqual(corpus.schema_version, 2)
            # Both recDouble._unsafe_rec and loopStub._unsafe_rec must be skipped.
            skipped = corpus.provenance["skipped_non_safe"]
            self.assertGreaterEqual(skipped["compiler_unsafe_rec"], 1)
            self.assertNotIn("loopStub._unsafe_rec", corpus.nodes)
            # User partial def must be flagged as opaque + partial_def=True.
            self.assertEqual(corpus.nodes["loopStub"].kind, "opaque")
            self.assertTrue(corpus.nodes["loopStub"].partial_def)
            # Multi-form split statuses must be present.
            self.assertEqual(corpus.nodes["recDouble"].split_status, "parsed_eqns_declaration")
            self.assertEqual(corpus.nodes["pairWhere"].split_status, "parsed_where_struct_declaration")
            self.assertEqual(corpus.nodes["pub_refl"].split_status, "parsed_simple_declaration")
            # User private theorem must NOT be flagged compiler_internal.
            priv_nodes = [n for name, n in corpus.nodes.items() if name.endswith("priv_refl")]
            self.assertEqual(len(priv_nodes), 1)
            self.assertFalse(priv_nodes[0].compiler_internal)
            # Module summary must account for `variable (x : Nat)` in unattributed_module_tokens.
            mod_rows = corpus.provenance["export_summary"]["modules"]
            demo_mod = next(m for m in mod_rows if m["module"] == "DemoV2")
            self.assertGreater(demo_mod["unattributed_module_tokens"], 0)
            self.assertEqual(
                demo_mod["covered_declaration_tokens"] + demo_mod["unattributed_module_tokens"],
                demo_mod["module_code_tokens"],
            )
            # Explicit --target on non-safe declaration must fail hard.
            bad_out = work / "bad.jsonl"
            bad = subprocess.run(
                [lean, "--run", str(ROOT / "maam/backends/lean/Export.lean"),
                 "--module", "DemoV2", "--target", "loopStub._unsafe_rec", "--output", str(bad_out)],
                cwd=work, env=env, capture_output=True, text=True,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("non-safe", bad.stderr + bad.stdout)


if __name__ == "__main__":
    unittest.main()
