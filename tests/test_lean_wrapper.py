import gzip
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from maam import Calculator, Corpus, CorpusError
from maam.lean import export


class LeanWrapperTests(unittest.TestCase):
    def test_no_overwrite(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "out.jsonl"
            out.write_text("keep me")
            with patch("maam.lean.shutil.which", return_value="lean"), self.assertRaisesRegex(CorpusError, "already exists"):
                export(temp, "Demo", str(out), targets=[], expand_prefixes=[], runner="lean")
            self.assertEqual(out.read_text(), "keep me")

    def test_failed_export_is_not_success(self):
        with tempfile.TemporaryDirectory() as temp:
            result = subprocess.CompletedProcess([], 1, "compile failure", "error")
            with patch("maam.lean.shutil.which", return_value="lean"), patch("maam.lean.subprocess.run", return_value=result):
                with self.assertRaisesRegex(CorpusError, "Lean export failed"):
                    export(temp, "Demo", str(Path(temp) / "out.jsonl"), targets=[], expand_prefixes=[], runner="lean")

    def test_module_names_are_validated(self):
        with tempfile.TemporaryDirectory() as temp, patch("maam.lean.shutil.which", return_value="lean"):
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


if __name__ == "__main__":
    unittest.main()
