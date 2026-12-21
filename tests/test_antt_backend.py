"""Unit, falsification, isolation, and optional live-binary tests for the AnTT backend and multi-backend guards."""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from maam.backend import assert_compatible_measurements
from maam.backends.antt.audit import audit_project_antt, project_export_session, resolve_antt_binary
from maam.backends.antt.export_reader import read_antt_export_bytes, source_declaration_owner
from maam.backends.antt.exporter import export_antt_corpus
from maam.backends.antt.project import read_antt_project, scan_antt_library_modules
from maam.backends.antt.tokenizer import (
    SYNTAX_MEASUREMENT_BASIS,
    detect_antt_implicit_macros,
    extract_antt_imports,
    scan_antt_static_holes_and_axioms,
    tokenize_antt_module,
)
from maam.backends.registry import detect_backend, get_backend, list_backends
from maam.calculator import Calculator
from maam.corpus import Corpus, CorpusError
from maam.macro_mining import mine_macros
from maam.structural_cost import count_module_tokens, measure_structural_sources

ROOT = Path(__file__).resolve().parents[1]
VECTORS_FILE = ROOT / "tests" / "fixtures" / "antt" / "vectors.file.txt"
VECTORS_MSGS = ROOT / "tests" / "fixtures" / "antt" / "vectors.txt"


def _has_live_antt_binaries() -> bool:
    try:
        resolve_antt_binary("antt")
        resolve_antt_binary("antt-export")
        return True
    except CorpusError:
        return False


class AnTTExportReaderTests(unittest.TestCase):
    def test_decodes_official_vectors_file_and_verifies_all_digests(self):
        hex_text = "".join(VECTORS_FILE.read_text(encoding="utf-8").split())
        raw = bytes.fromhex(hex_text)
        session = read_antt_export_bytes(raw)
        self.assertEqual(session.kernel_build, "a build")
        self.assertTrue(session.trust_clean)
        self.assertEqual(len(session.items), 16)

        by_name = {it.name: it for it in session.items}
        # Data declarations separate user signature (formation_ty + ctor_ty + HIT faces)
        # from kernel-derived eliminator / iota computation rules.
        self.assertEqual(by_name["ℕ"].kind, "data")
        self.assertGreater(by_name["ℕ"].sig_stats.unique_nodes, 0)
        self.assertGreater(by_name["ℕ"].derived_stats.unique_nodes, by_name["ℕ"].sig_stats.unique_nodes)
        self.assertEqual(by_name["Vec"].kind, "data")
        self.assertGreater(by_name["Vec"].sig_stats.tree_nodes, by_name["Vec"].sig_stats.unique_nodes)
        self.assertEqual(by_name["S¹"].kind, "data")
        self.assertEqual(by_name["D"].kind, "data")
        self.assertEqual(by_name["R"].kind, "record")

        # Univalence reachability accurately flags V-using prelude items and leaves pure data false.
        self.assertTrue(by_name["hcom:V"].reaches_univalence)
        self.assertTrue(by_name["coe:V/along"].reaches_univalence)
        self.assertTrue(by_name["coe:V/across"].reaches_univalence)
        self.assertFalse(by_name["ℕ"].reaches_univalence)
        self.assertFalse(by_name["Vec"].reaches_univalence)
        self.assertFalse(by_name["S¹"].reaches_univalence)

    def test_verifies_every_message_digest_in_official_vectors_txt(self):
        lines = [ln.strip() for ln in VECTORS_MSGS.read_text(encoding="utf-8").splitlines() if ln.strip()]
        self.assertGreater(len(lines), 10)
        for line in lines:
            _name, _msg_no, expected_hex, msg_hex = line.split()
            actual_hex = hashlib.sha256(bytes.fromhex(msg_hex)).hexdigest()
            self.assertEqual(actual_hex, expected_hex)

    def test_rejects_corrupted_message_digest_and_wrong_magic(self):
        hex_text = "".join(VECTORS_FILE.read_text(encoding="utf-8").split())
        raw = bytearray(bytes.fromhex(hex_text))
        # Flip one byte inside the first item's hashed message.
        raw[160] ^= 0x01
        with self.assertRaisesRegex(CorpusError, "SHA-256 digest mismatch"):
            read_antt_export_bytes(bytes(raw))

        bad_magic = b"\x04\x00\x00\x00\x00\x00\x00\x00nope"
        with self.assertRaisesRegex(CorpusError, "unsupported antt-export header"):
            read_antt_export_bytes(bad_magic)

    def test_source_declaration_owner_folding_rules(self):
        self.assertEqual(source_declaration_owner("std.Nat.add.@unfolding"), ("std.Nat.add", "@unfolding"))
        self.assertEqual(source_declaration_owner("std.Mu.ind.@unfolding.@clauses"), ("std.Mu.ind", "@clauses"))
        self.assertEqual(source_declaration_owner("std.Mu.of_row.@clauses"), ("std.Mu.of_row", "@clauses"))
        self.assertEqual(source_declaration_owner("std.Nat.@{add}"), ("std.Nat.add", "@symbol"))
        self.assertEqual(source_declaration_owner("std.Nat.@{even,odd}"), ("std.Nat.@{even,odd}", "@mutual_symbol"))
        self.assertEqual(source_declaration_owner("std.Nat.f.@where.go"), ("std.Nat.f", "@where"))
        self.assertEqual(source_declaration_owner("std.Nat.add"), ("std.Nat.add", None))


class AnTTTokenizerAndFalsificationTests(unittest.TestCase):
    def test_alpha_renaming_and_comment_invariance_vs_hole_preservation(self):
        base = """
from std.Path use refl, ◌≡◌
use std.Nat

pub id-fn {ℓ} : {A : Type ℓ} → A → A
id-fn x = x
"""
        renamed = """
from std.Path use refl, ◌≡◌
use std.Nat

pub very_long_identity_function {level_param} : {CarrierType : Type level_param} → CarrierType → CarrierType
very_long_identity_function very_long_argument_name = very_long_argument_name
"""
        commented = """
-- leading line comment
{- nested {- inner -} comment -}
{-# pragma-like comment #-}
from std.Path use refl, ◌≡◌
use std.Nat

pub id-fn {ℓ} : {A : Type ℓ} → A → A -- inline comment
id-fn x = x {- trailing comment -}
"""
        with_hole = """
from std.Path use refl, ◌≡◌
use std.Nat

pub id-fn {ℓ} : {A : Type ℓ} → A → A
id-fn x = {! unfinished_goal !}
"""
        c_base = tokenize_antt_module(base)
        c_ren = tokenize_antt_module(renamed)
        c_com = tokenize_antt_module(commented)
        c_hole = tokenize_antt_module(with_hole)

        self.assertEqual(c_base.measurement_basis, SYNTAX_MEASUREMENT_BASIS)
        self.assertEqual(c_ren.module_syntax_tokens, c_base.module_syntax_tokens)
        self.assertEqual(c_com.module_syntax_tokens, c_base.module_syntax_tokens)
        # Holes `{! ... !}` must NEVER be stripped like comments.
        self.assertGreater(c_hole.module_syntax_tokens, c_base.module_syntax_tokens)
        self.assertEqual(scan_antt_static_holes_and_axioms(with_hole)["hole_tokens"], 1)
        self.assertEqual(scan_antt_static_holes_and_axioms("f x = ?todo")["hole_tokens"], 1)

    def test_header_stripping_excludes_bare_imports_but_charges_parameterized_mods_and_open(self):
        bare = """
pub mod Child
use std.Nat as N
from std.Path use
  refl,
  sym,

pub f : N.ℕ → N.ℕ
f x = x
"""
        param_mod = """
pub mod Child
use std.Nat as N
mod _ (A : Type 0) where
  pub f : A → A
  f x = x
"""
        applied_use = """
from std.Algebra (A : Type 0) use op
pub f : A → A
f x = x
"""
        record_open = """
use std.Nat
pub f : R → ℕ
f r =
  open r use val
  val
"""
        c_bare = tokenize_antt_module(bare)
        self.assertGreater(c_bare.header_tokens, 0)
        self.assertEqual(extract_antt_imports(bare), ["std.Nat", "std.Path"])
        # Parameterized `mod _ (...) where` must stay in module_syntax_tokens (anti-gaming).
        c_param = tokenize_antt_module(param_mod)
        self.assertIn("mod", c_param.code_tokens)
        self.assertIn("where", c_param.code_tokens)
        # Applied `from ... (...) use ...` creates kernel terms -> must stay in code tokens.
        c_app = tokenize_antt_module(applied_use)
        self.assertIn("from", c_app.code_tokens)
        # Record `open r use val` is NOT a module header -> must stay in code tokens.
        c_open = tokenize_antt_module(record_open)
        self.assertIn("open", c_open.code_tokens)

    def test_detects_antt_implicit_automation_macros(self):
        src = """
instance pub nat-eq : Discrete ℕ
abbrev pub one : ℕ
pattern abbrev zero-pat = zero
ruleset arith-rules where
  zero-add
instances pub std-insts where
  nat-eq
"""
        found = detect_antt_implicit_macros({"Demo.Nat": src})
        mod_map = found["Demo.Nat"]
        self.assertIn("instance", mod_map["nat-eq"])
        self.assertIn("abbrev", mod_map["one"])
        self.assertIn("pattern_abbrev", mod_map["zero-pat"])
        self.assertIn("ruleset", mod_map["arith-rules"])
        self.assertIn("instances", mod_map["std-insts"])

    def test_leading_block_comment_before_header_and_byte_quote_literal(self):
        # Leading block comment at column 1 must NOT prevent splitting bare header from code.
        with_lead_comment = """{- header note -} use std.Nat
{- decl note -} pub f : ℕ → ℕ
f x = x
"""
        plain = """use std.Nat
pub f : ℕ → ℕ
f x = x
"""
        c1 = tokenize_antt_module(with_lead_comment)
        c2 = tokenize_antt_module(plain)
        self.assertEqual(c1.header_tokens, c2.header_tokens)
        self.assertEqual(c1.module_syntax_tokens, c2.module_syntax_tokens)

        # Byte literal `b'"'` must NOT start a double-quoted string in strip_antt_comments_and_strings.
        with_byte_quote = """pub q = b'"'
instance pub after-quote : Discrete ℕ
"""
        found = detect_antt_implicit_macros({"Demo.Q": with_byte_quote})
        self.assertIn("instance", found["Demo.Q"]["after-quote"])


class MultiBackendGuardsAndRolesTests(unittest.TestCase):
    def test_measurement_basis_and_kernel_build_mismatch_rejected(self):
        lean_m = measure_structural_sources({"M": b"theorem t : True := trivial\n"}, backend="lean4")
        antt_m = measure_structural_sources({"M": b"pub t : Unit\nt = tt\n"}, backend="antt")
        self.assertEqual(lean_m["measurement_basis"], "lean4-syntax-v1")
        self.assertEqual(antt_m["measurement_basis"], "antt-syntax-v1")
        with self.assertRaisesRegex(CorpusError, "incompatible measurement_basis"):
            assert_compatible_measurements(lean_m, antt_m, context="cross-backend")

        a1 = measure_structural_sources({"M": b"pub t : Unit\nt = tt\n"}, backend="antt", kernel_build="src-111")
        a2 = measure_structural_sources({"M": b"pub t : Unit\nt = tt\n"}, backend="antt", kernel_build="src-222")
        with self.assertRaisesRegex(CorpusError, "incompatible kernel_build"):
            assert_compatible_measurements(a1, a2, context="build-drift")

    def test_calculator_and_macro_mining_handle_proposition_none_corpora(self):
        # AnTT-style corpus: zero native `theorem` kinds, all definitions have `proposition: None`.
        corpus = Corpus({
            "schema_version": 3,
            "corpus_id": "antt:demo",
            "backend": "antt",
            "measurement_basis": "antt-stored-items-2-dag-v1",
            "kernel_build": "src-test",
            "length_basis": "references",
            "nodes": [
                {"name": "Prim.Type", "kind": "primitive"},
                {
                    "name": "demo.Core.helper",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo.Core",
                    "signature": {"Prim.Type": 1},
                    "body": {"Prim.Type": 2},
                    "signature_dag_nodes": 3,
                    "body_dag_nodes": 8,
                },
                {
                    "name": "demo.Core.main",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo.Core",
                    "signature": {"Prim.Type": 1},
                    "body": {"demo.Core.helper": 2},
                    "signature_dag_nodes": 4,
                    "body_dag_nodes": 10,
                },
            ],
        })
        calc_auto = Calculator(corpus)
        meta_auto = calc_auto.metadata()
        self.assertEqual(meta_auto["backend"], "antt")
        self.assertEqual(meta_auto["comparison_basis"], "all_bodied_declarations_no_proposition_kind")
        self.assertEqual(meta_auto["comparison_theorems"], 2)

        calc_explicit = Calculator(corpus, comparison_targets=["demo.Core.main"])
        self.assertEqual(calc_explicit.metadata()["comparison_basis"], "caller_supplied_targets")
        self.assertEqual(calc_explicit.metadata()["comparison_theorems"], 1)
        self.assertIsNotNone(calc_explicit.evaluate("demo.Core.main")["assessment"]["score"])
        self.assertIsNone(calc_explicit.evaluate("demo.Core.helper")["assessment"]["score"])

        # Macro mining must protect `proposition=None` definitions from automatic inlining.
        mined = mine_macros(corpus, root_targets=["demo.Core.main"])
        self.assertEqual(mined["backend"], "antt")
        self.assertEqual(mined["eligibility_summary"].get("protected_non_theorem"), 1)

    def test_antt_backend_has_zero_imports_from_lean_or_legacy(self):
        antt_dir = ROOT / "maam" / "backends" / "antt"
        for py in sorted(antt_dir.glob("*.py")):
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=py.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    parts = set(node.module.split("."))
                    self.assertNotIn("lean", parts, f"{py.name} must not import Lean backend")
                    self.assertNotIn("legacy", parts, f"{py.name} must not import legacy modules")

    def test_backend_registry_and_detection(self):
        self.assertEqual(list_backends(), ["antt", "lean4"])
        self.assertEqual(get_backend("antt").backend_id, "antt")
        self.assertEqual(get_backend("lean4").backend_id, "lean4")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            antt_proj = root / "my_antt"
            (antt_proj / "src").mkdir(parents=True)
            (antt_proj / "antt-project.json").write_text('{"name":"demo"}\n', encoding="utf-8")
            (antt_proj / "src" / "Lib.antt").write_text("pub mod A\n", encoding="utf-8")
            (antt_proj / "src" / "A.antt").write_text("pub x : Type 0\nx = Type 0\n", encoding="utf-8")
            self.assertEqual(detect_backend(antt_proj), "antt")
            mods = scan_antt_library_modules(antt_proj)
            self.assertEqual(sorted(mods), ["demo", "demo.A"])

            lean_proj = root / "my_lean"
            lean_proj.mkdir()
            (lean_proj / "lean-toolchain").write_text("leanprover/lean4:v4.24.0\n", encoding="utf-8")
            self.assertEqual(detect_backend(lean_proj), "lean4")


class AnTTAuditMockedNegativeTests(unittest.TestCase):
    def _make_dummy_project(self, root: Path) -> Path:
        (root / "src").mkdir(parents=True)
        (root / "antt-project.json").write_text('{"name":"demo","axioms":[]}\n', encoding="utf-8")
        (root / "src" / "Lib.antt").write_text("pub f : Type 0 → Type 0\nf x = ?\n", encoding="utf-8")
        return root

    def test_hole_report_marks_incomplete_and_leaves_dag_null(self):
        with tempfile.TemporaryDirectory() as td:
            proj = self._make_dummy_project(Path(td))
            fake_report = {
                "verdict": "accepted:with-holes",
                "holes": {"declarations": 1},
                "axioms": [],
                "axioms_not_accepted": [],
                "axioms_reached": [],
                "trust": {"on_trust": [], "native_extensions": []},
                "antt": {"kernel_build": "src-mock"},
            }
            with patch("maam.backends.antt.audit.run_antt_report", return_value=(fake_report, 0.05, "/bin/antt")), \
                 patch("maam.backends.antt.audit.run_fresh_antt_export", side_effect=AssertionError("must not export with holes")):
                res = audit_project_antt(proj)
            self.assertEqual(res["verdict"], "incomplete")
            self.assertFalse(res["complete"])
            self.assertIsNone(res["alpha_kernel_dag_nodes"])
            self.assertIn("holes:1", res["axioms"]["untracked_or_incomplete"])

    def test_unaccepted_axiom_marks_rejected_and_leaves_dag_null(self):
        with tempfile.TemporaryDirectory() as td:
            proj = self._make_dummy_project(Path(td))
            (proj / "src" / "Lib.antt").write_text("axiom pub secret : Type 0\n", encoding="utf-8")
            fake_report = {
                "verdict": "rejected:user",
                "holes": {"declarations": 0},
                "axioms": ["demo.secret"],
                "axioms_not_accepted": ["demo.secret"],
                "axioms_reached": ["demo.secret"],
                "trust": {"on_trust": [], "native_extensions": []},
                "antt": {"kernel_build": "src-mock"},
            }
            with patch("maam.backends.antt.audit.run_antt_report", return_value=(fake_report, 0.05, "/bin/antt")), \
                 patch("maam.backends.antt.audit.run_fresh_antt_export", side_effect=AssertionError("must not export rejected")):
                res = audit_project_antt(proj)
            self.assertEqual(res["verdict"], "rejected")
            self.assertFalse(res["complete"])
            self.assertIsNone(res["alpha_kernel_dag_nodes"])
            self.assertIn("demo.secret", res["axioms"]["untracked_or_incomplete"])


@unittest.skipUnless(_has_live_antt_binaries(), "live AnTT binaries (antt, antt-export) not available")
class AnTTLiveBinaryEndToEndTests(unittest.TestCase):
    def test_live_mini_library_audit_export_unfolding_and_hole_rejection(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "mini"
            (root / "src").mkdir(parents=True)
            (root / "antt-project.json").write_text('{"name":"mini"}\n', encoding="utf-8")
            (root / "src" / "Lib.antt").write_text(
                """pub data Bit : Type 0 where
  b0 : Bit
  b1 : Bit

unfoldable pub flip : Bit → Bit
flip b0 = b1
flip b1 = b0

pub flip-opaque : Bit → Bit
flip-opaque b = flip b

pub flip-twice : (b : Bit) → (i : 𝕀) → Bit [ i = 0 ↦ flip (flip b) | i = 1 ↦ b ]
unfolding flip
flip-twice = elim [ b0 ↦ λ i. b0 | b1 ↦ λ i. b1 ]
""",
                encoding="utf-8",
            )
            audit = audit_project_antt(root)
            self.assertTrue(audit["complete"], audit)
            self.assertEqual(audit["verdict"], "verified_clean")
            self.assertEqual(audit["measurement_basis"], "antt-syntax-v1")
            self.assertEqual(audit["dag_measurement_basis"], "antt-stored-items-2-dag-v1")
            self.assertGreater(audit["module_syntax_tokens"], 0)
            self.assertGreater(audit["alpha_kernel_dag_nodes"], 0)
            self.assertGreater(audit["derived_dag_nodes"], 0)
            self.assertIsNotNone(audit["kernel_build"])

            out_jsonl = Path(td) / "mini.jsonl"
            exp = export_antt_corpus(root, out_jsonl, propositions=["mini.flip-twice"])
            self.assertEqual(exp["status"], "exported")
            corpus = Corpus.load(out_jsonl)
            self.assertEqual(corpus.backend, "antt")
            self.assertIn("mini.Bit", corpus.nodes)
            self.assertIn("mini.flip", corpus.nodes)
            self.assertIn("mini.flip-twice", corpus.nodes)
            self.assertTrue(corpus.nodes["mini.flip-twice"].is_proposition)
            self.assertIsNone(corpus.nodes["mini.flip"].proposition)
            # Controlled unfolding telemetry: flip-twice unfolds flip; flip-opaque does not.
            self.assertIn("mini.flip", corpus.nodes["mini.flip-twice"].unfolded_dependencies or ())
            self.assertNotIn("mini.flip", corpus.nodes["mini.flip-opaque"].unfolded_dependencies or ())

            calc = Calculator(corpus)
            ranked = calc.rank()
            self.assertEqual(ranked["metadata"]["backend"], "antt")
            self.assertEqual(len(ranked["ranking"]), 1)
            self.assertEqual(ranked["ranking"][0]["name"], "mini.flip-twice")

            # Negative case: introducing a hole `?` causes audit to fail closed with null DAG.
            (root / "src" / "Lib.antt").write_text(
                "pub bad : Type 0 → Type 0\nbad x = ?\n",
                encoding="utf-8",
            )
            bad_audit = audit_project_antt(root)
            self.assertFalse(bad_audit["complete"])
            self.assertIsNone(bad_audit["alpha_kernel_dag_nodes"])

            # Declared axiom case: listed in antt-project.json -> verified_with_assumptions.
            (root / "antt-project.json").write_text(
                '{"name":"mini","axioms":["mini.my_ax"]}\n',
                encoding="utf-8",
            )
            (root / "src" / "Lib.antt").write_text(
                "axiom pub my_ax : Type 0\npub use_ax : Type 0\nuse_ax = my_ax\n",
                encoding="utf-8",
            )
            ax_audit = audit_project_antt(root)
            self.assertTrue(ax_audit["complete"])
            self.assertEqual(ax_audit["verdict"], "verified_with_assumptions")
            self.assertEqual(ax_audit["axioms"]["declared_assumptions"], ["mini.my_ax"])
            self.assertGreater(ax_audit["alpha_kernel_dag_nodes"], 0)


if __name__ == "__main__":
    unittest.main()
