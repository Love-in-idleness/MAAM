"""Tests for the standalone dual-stroke `discover-math-theory` skill (zero maam dependency)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "discover-math-theory"
HARNESS = SKILL_DIR / "scripts" / "discovery_harness.py"
LEAN_BIN = shutil.which("lean")

FIXTURE_BASE = """\
namespace ToyBase

def double (n : Nat) : Nat := n + n

theorem double_zero : double 0 = 0 := rfl

end ToyBase
"""

FIXTURE_THEORY = """\
import Base

namespace OriginalTheory
open ToyBase

def stepRel (a b : Nat) : Prop := a + 1 = b

def reach2 (a b : Nat) : Prop := ∃ m, stepRel a m ∧ stepRel m b

theorem reach2_iff_add2 (a b : Nat) : reach2 a b ↔ a + 2 = b := by
  constructor
  · rintro ⟨m, h1, h2⟩
    unfold stepRel at h1 h2
    omega
  · intro h
    refine ⟨a + 1, rfl, ?_⟩
    unfold stepRel
    omega

theorem unused_ornament (n : Nat) : n = n := rfl

end OriginalTheory
"""

FIXTURE_MODELS = """\
import Base
import Theory

namespace ModelsAndApplications
open ToyBase OriginalTheory

theorem model_non_trans : ∃ a b c : Nat, stepRel a b ∧ stepRel b c ∧ ¬ stepRel a c := by
  refine ⟨0, 1, 2, rfl, rfl, ?_⟩
  unfold stepRel
  omega

theorem model_reach2_example : reach2 3 5 :=
  (reach2_iff_add2 3 5).mpr rfl

theorem model_reach2_double (n : Nat) : reach2 (double n) (double (n + 1)) := by
  apply (reach2_iff_add2 _ _).mpr
  unfold double
  omega

end ModelsAndApplications
"""


class DiscoverMathTheorySkillTests(unittest.TestCase):
    def test_skill_layout_and_zero_maam_dependency(self):
        self.assertTrue((SKILL_DIR / "SKILL.md").is_file())
        self.assertTrue((SKILL_DIR / "agents" / "openai.yaml").is_file())
        self.assertTrue((SKILL_DIR / "references" / "anti-rebranding-checklist.md").is_file())
        self.assertTrue((SKILL_DIR / "references" / "handoff-schema.md").is_file())
        self.assertTrue(HARNESS.is_file())

        skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("name: discover-math-theory", skill_md)
        self.assertIn("Stroke 1", skill_md)
        self.assertIn("Stroke 1.5", skill_md)
        self.assertIn("Stroke 2", skill_md)
        self.assertIn("Stroke 3", skill_md)
        self.assertIn("ClassicalPriorArt.lean", skill_md)
        self.assertIn("hollow_theory_models_heavy_imbalance", skill_md)
        self.assertIn("Pre-formalization multi-candidate ideation", skill_md)
        self.assertIn("Optional Multi-Round Author–Reviewer Evolution Loop", skill_md)

        # Strictly enforce zero `maam` imports across all skill Python files
        for py in SKILL_DIR.rglob("*.py"):
            src = py.read_text(encoding="utf-8")
            self.assertIsNone(
                re.search(r"^\s*(?:import|from)\s+maam\b", src, re.M),
                f"Skill file {py} must not import maam",
            )

    def test_deep_structure_diagnostics_catch_rfl_facade_and_hollow_imbalance(self):
        sys.path.insert(0, str(HARNESS.parent))
        import discovery_harness as dh

        # Synthetic pattern mirroring Round 2: 4 defs + 1 rfl theorem at top-5, low I0, thin Theory vs heavy Models
        theory_decls = [
            {"name": "C1", "kind": "structure", "stmt_tokens": 20, "body_tokens": 10},
            {"name": "op", "kind": "def", "stmt_tokens": 25, "body_tokens": 15},
            {"name": "propA", "kind": "def", "stmt_tokens": 25, "body_tokens": 10},
            {"name": "propB", "kind": "def", "stmt_tokens": 25, "body_tokens": 10},
            {"name": "op_succ", "kind": "theorem", "stmt_tokens": 40, "body_tokens": 1},
            {"name": "thm1", "kind": "theorem", "stmt_tokens": 40, "body_tokens": 20},
            {"name": "thm2", "kind": "theorem", "stmt_tokens": 40, "body_tokens": 25},
            {"name": "thm3", "kind": "theorem", "stmt_tokens": 40, "body_tokens": 30},
        ]
        theory_thms = [d for d in theory_decls if d["kind"] == "theorem"]
        shallow = [{"name": "op_succ", "stmt_tokens": 40, "body_tokens": 1, "body_to_stmt_ratio": 0.025}]
        hubs = [
            {"name": "C1", "kind": "structure", "depth": 1, "body_tokens": 10, "I0_ref_heuristic": 2.0, "T0_ref_heuristic": 1.0, "I1_pagerank": 0.07},
            {"name": "op", "kind": "def", "depth": 2, "body_tokens": 15, "I0_ref_heuristic": 1.0, "T0_ref_heuristic": 6.0, "I1_pagerank": 0.06},
            {"name": "propA", "kind": "def", "depth": 3, "body_tokens": 10, "I0_ref_heuristic": 2.0, "T0_ref_heuristic": 10.0, "I1_pagerank": 0.015},
            {"name": "propB", "kind": "def", "depth": 3, "body_tokens": 10, "I0_ref_heuristic": 2.0, "T0_ref_heuristic": 10.0, "I1_pagerank": 0.012},
            {"name": "op_succ", "kind": "theorem", "depth": 3, "body_tokens": 1, "I0_ref_heuristic": 0.33, "T0_ref_heuristic": 9.0, "I1_pagerank": 0.01},
            {"name": "thm1", "kind": "theorem", "depth": 4, "body_tokens": 20, "I0_ref_heuristic": 1.2, "T0_ref_heuristic": 15.0, "I1_pagerank": 0.005},
            {"name": "thm2", "kind": "theorem", "depth": 4, "body_tokens": 25, "I0_ref_heuristic": 1.5, "T0_ref_heuristic": 18.0, "I1_pagerank": 0.004},
            {"name": "thm3", "kind": "theorem", "depth": 5, "body_tokens": 30, "I0_ref_heuristic": 1.6, "T0_ref_heuristic": 20.0, "I1_pagerank": 0.003},
        ]
        diag = dh.compute_rebrand_risk_diagnostics(
            theory_decls=theory_decls,
            theory_thms=theory_thms,
            hubs=hubs,
            unused=[],
            single=[],
            shallow=shallow,
            models_tokens=2000,
            whole_package_tokens=3000,
            bypass_report=None,
            has_separation_flagship=True,
        )
        codes = {f["code"] for f in diag["flags"]}
        self.assertIn("vocabulary_facade_low_depth_hubs", codes)
        self.assertIn("hollow_theory_models_heavy_imbalance", codes)
        self.assertIn("low_average_theorem_depth", codes)
        self.assertEqual(diag["risk_level"], "moderate")
        self.assertEqual(diag["summary_signals"]["top5_substantive_theorem_hubs"], 0)

    def test_multiline_print_axioms_parser_catches_wrapped_forbidden_and_prior_axioms(self):
        sys.path.insert(0, str(HARNESS.parent))
        import discovery_harness as dh

        wrapped = (
            "'OriginalTheory.main_thm' depends on axioms: [propext,\n"
            " Classical.choice,\n"
            " ClassicalPriorArt.johnstone_nonspatial_locale_exists,\n"
            " Quot.sound]\n"
            "'OriginalTheory.bad_thm' depends on axioms: [propext,\n"
            " Classical.choice,\n"
            " sorryAx,\n"
            " Quot.sound]\n"
            "'OriginalTheory.pure_def' does not depend on any axioms\n"
        )
        all_ax, bad_ax, prior_used = dh.parse_print_axioms_output(
            wrapped,
            allowed_prior_axioms={"ClassicalPriorArt.johnstone_nonspatial_locale_exists"},
        )
        self.assertEqual(len(all_ax), 3)
        self.assertEqual(prior_used, ["ClassicalPriorArt.johnstone_nonspatial_locale_exists"])
        self.assertEqual(bad_ax, {"OriginalTheory.bad_thm": ["sorryAx"]})

    @unittest.skipUnless(LEAN_BIN is not None, "Lean toolchain not installed")
    def test_dual_stroke_freeze_converge_tamper_and_blind_kit(self):
        with tempfile.TemporaryDirectory(prefix="test-dmt-") as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            (ws / "lean-toolchain").write_text("leanprover/lean4:v4.24.0\n", encoding="utf-8")
            (ws / "Base.lean").write_text(FIXTURE_BASE, encoding="utf-8")
            (ws / "Theory.lean").write_text(FIXTURE_THEORY, encoding="utf-8")
            (ws / "ModelsAndApplications.lean").write_text(FIXTURE_MODELS, encoding="utf-8")

            # 1. Stroke 1 diverge audit
            p_div = subprocess.run(
                [sys.executable, str(HARNESS), "audit", "--workspace", str(ws), "--mode", "diverge"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_div.returncode, 0, p_div.stderr)
            div_json = json.loads(p_div.stdout)
            self.assertEqual(div_json["status"], "verified")
            self.assertEqual(div_json["mode"], "diverge")
            self.assertEqual(div_json["workspace_mode"], "standalone")
            self.assertNotIn("structural_accounting", div_json)

            # 2. Freeze flagship theorems
            flagships_path = Path(td) / "flagships.json"
            p_frz = subprocess.run(
                [
                    sys.executable, str(HARNESS), "freeze-flagships",
                    "--workspace", str(ws),
                    "--flagship", "OriginalTheory.reach2_iff_add2",
                    "--flagship", "ModelsAndApplications.model_non_trans",
                    "--output", str(flagships_path),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_frz.returncode, 0, p_frz.stderr)
            fdoc = json.loads(flagships_path.read_text(encoding="utf-8"))
            self.assertEqual(len(fdoc["flagships"]), 2)
            self.assertTrue(all(f["kernel_checkable"] for f in fdoc["flagships"]))

            # 3. Stroke 2 converge audit detects planted unused declaration & computes PageRank hubs
            receipt_path = Path(td) / "discovery-receipt.json"
            p_conv = subprocess.run(
                [
                    sys.executable, str(HARNESS), "audit",
                    "--workspace", str(ws),
                    "--mode", "converge",
                    "--flagships", str(flagships_path),
                    "--output", str(receipt_path),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_conv.returncode, 0, p_conv.stderr)
            conv_json = json.loads(receipt_path.read_text(encoding="utf-8"))
            self.assertTrue(conv_json["flagship_preservation"]["all_preserved"])
            sa = conv_json["structural_accounting"]
            self.assertIn("unused_ornament", sa["unused_theory_decls_in_models"])
            self.assertTrue(any(h["name"] == "reach2" and h["I1_pagerank"] > 0 for h in sa["top_theory_hubs"]))
            rrd = conv_json["rebrand_risk_diagnostics"]
            self.assertIn("risk_level", rrd)
            self.assertTrue(rrd["summary_signals"]["has_separation_flagship"])

            # 3b. Classical-bypass anti-rebranding test (short bypass + no separation flagship => high risk)
            bypass_file = Path(td) / "ClassicalBypass.lean"
            bypass_file.write_text(
                "import Base\nnamespace ClassicalBypass\nopen ToyBase\n"
                "theorem direct_double (n : Nat) : double n + 2 = double (n + 1) := by unfold double; omega\n"
                "end ClassicalBypass\n",
                encoding="utf-8",
            )
            fl_nosep = Path(td) / "flagships_nosep.json"
            p_f2 = subprocess.run(
                [
                    sys.executable, str(HARNESS), "freeze-flagships",
                    "--workspace", str(ws),
                    "--flagship", "OriginalTheory.reach2_iff_add2",
                    "--output", str(fl_nosep),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_f2.returncode, 0, p_f2.stderr)
            p_byp = subprocess.run(
                [
                    sys.executable, str(HARNESS), "audit",
                    "--workspace", str(ws),
                    "--mode", "converge",
                    "--flagships", str(fl_nosep),
                    "--classical-bypass", str(bypass_file),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_byp.returncode, 0, p_byp.stderr)
            byp_json = json.loads(p_byp.stdout)
            byp_rrd = byp_json["rebrand_risk_diagnostics"]
            self.assertEqual(byp_rrd["risk_level"], "high")
            flag_codes = {f["code"] for f in byp_rrd["flags"]}
            self.assertIn("negative_net_compression_vs_classical_bypass", flag_codes)

            # Reject bypass file that cheats by importing Theory
            bad_bypass = Path(td) / "BadBypass.lean"
            bad_bypass.write_text("import Base\nimport Theory\n", encoding="utf-8")
            p_bad_byp = subprocess.run(
                [
                    sys.executable, str(HARNESS), "audit",
                    "--workspace", str(ws), "--mode", "converge",
                    "--classical-bypass", str(bad_bypass),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_bad_byp.returncode, 0)

            # 4. Negative test: tampering/weakening a frozen flagship statement MUST fail
            weakened_theory = """\
import Base

namespace OriginalTheory
open ToyBase

def stepRel (a b : Nat) : Prop := a + 1 = b

def reach2 (a b : Nat) : Prop := ∃ m, stepRel a m ∧ stepRel m b

theorem reach2_iff_add2 (a b : Nat) : reach2 a b → a + 2 = b := by
  rintro ⟨m, h1, h2⟩
  unfold stepRel at h1 h2
  omega

end OriginalTheory
"""
            weakened_models = """\
import Base
import Theory

namespace ModelsAndApplications
open ToyBase OriginalTheory

theorem model_non_trans : ∃ a b c : Nat, stepRel a b ∧ stepRel b c ∧ ¬ stepRel a c := by
  refine ⟨0, 1, 2, rfl, rfl, ?_⟩
  unfold stepRel
  omega

end ModelsAndApplications
"""
            ws_bad = Path(td) / "ws_bad"
            ws_bad.mkdir()
            (ws_bad / "lean-toolchain").write_text("leanprover/lean4:v4.24.0\n", encoding="utf-8")
            (ws_bad / "Base.lean").write_text(FIXTURE_BASE, encoding="utf-8")
            (ws_bad / "Theory.lean").write_text(weakened_theory, encoding="utf-8")
            (ws_bad / "ModelsAndApplications.lean").write_text(weakened_models, encoding="utf-8")
            p_bad = subprocess.run(
                [
                    sys.executable, str(HARNESS), "audit",
                    "--workspace", str(ws_bad),
                    "--mode", "converge",
                    "--flagships", str(flagships_path),
                ],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_bad.returncode, 0, "Weakening a frozen flagship must fail!")
            self.assertIn("FLAGSHIP PRESERVATION FAILED", p_bad.stderr)

            # 5. Negative test: sorryAx rejected
            ws_sorry = Path(td) / "ws_sorry"
            shutil.copytree(ws, ws_sorry)
            (ws_sorry / "Theory.lean").write_text(
                FIXTURE_THEORY.replace("theorem unused_ornament (n : Nat) : n = n := rfl",
                                       "theorem unused_ornament (n : Nat) : n = n := by sorry"),
                encoding="utf-8",
            )
            p_sorry = subprocess.run(
                [sys.executable, str(HARNESS), "audit", "--workspace", str(ws_sorry), "--mode", "diverge"],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_sorry.returncode, 0)
            self.assertIn("sorryAx", p_sorry.stderr)

            # 6. Stroke 3 pack-blind & verify_blind.py end-to-end
            blind_dir = Path(td) / "blind_kit"
            p_pack = subprocess.run(
                [sys.executable, str(HARNESS), "pack-blind", "--workspace", str(ws), "--output-dir", str(blind_dir)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_pack.returncode, 0, p_pack.stderr)
            self.assertFalse(bool(os.stat(blind_dir / "Theory.lean").st_mode & stat.S_IWUSR))
            (blind_dir / "BlindExtension.lean").write_text(
                "import Base\nimport Theory\nnamespace BlindExtension\nopen OriginalTheory\n"
                "theorem ext_ex (k : Nat) : reach2 k (k + 2) := (reach2_iff_add2 k (k + 2)).mpr rfl\n"
                "end BlindExtension\n",
                encoding="utf-8",
            )
            p_vb = subprocess.run(
                [sys.executable, str(blind_dir / "verify_blind.py")],
                cwd=blind_dir, capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_vb.returncode, 0, p_vb.stderr)
            vb_json = json.loads(p_vb.stdout)
            self.assertEqual(vb_json["status"], "verified")
            self.assertIn("reach2_iff_add2", vb_json["theory_decls_reused_directly"])
            self.assertNotIn("stepRel", vb_json["theory_decls_reused_directly"])
            self.assertIn("stepRel", vb_json["theory_decls_reused_transitively"])
            self.assertNotIn("unused_ornament", vb_json["theory_decls_reused_transitively"])
            self.assertAlmostEqual(vb_json["theory_decl_transitive_reuse_ratio"], 0.75)

    @unittest.skipUnless(LEAN_BIN is not None, "Lean toolchain not installed")
    def test_audited_prior_art_axioms_allowlist_and_tamper_guard(self):
        with tempfile.TemporaryDirectory(prefix="test-dmt-prior-") as td:
            ws = Path(td) / "ws"
            ws.mkdir()
            (ws / "lean-toolchain").write_text("leanprover/lean4:v4.24.0\n", encoding="utf-8")
            prior_src = (
                "namespace ClassicalPriorArt\n"
                "axiom known_literature_lemma : ∀ n : Nat, n + 0 = n\n"
                "end ClassicalPriorArt\n"
            )
            (ws / "ClassicalPriorArt.lean").write_text(prior_src, encoding="utf-8")
            prior_sha = hashlib.sha256(prior_src.encode("utf-8")).hexdigest()
            (ws / "prior-art-axioms.json").write_text(
                json.dumps({
                    "schema_version": 1,
                    "module": "ClassicalPriorArt.lean",
                    "module_sha256": prior_sha,
                    "allowed_prior_art_axioms": [
                        {"name": "ClassicalPriorArt.known_literature_lemma", "citation": "Test (2026)"}
                    ],
                }, indent=2),
                encoding="utf-8",
            )
            (ws / "Base.lean").write_text("import ClassicalPriorArt\n" + FIXTURE_BASE, encoding="utf-8")
            (ws / "Theory.lean").write_text(
                "import Base\nnamespace OriginalTheory\nopen ToyBase ClassicalPriorArt\n"
                "theorem uses_prior (n : Nat) : n + 0 = n := known_literature_lemma n\n"
                "end OriginalTheory\n",
                encoding="utf-8",
            )
            (ws / "ModelsAndApplications.lean").write_text(
                "import Base\nimport Theory\nnamespace ModelsAndApplications\nopen OriginalTheory\n"
                "theorem app_prior : 3 + 0 = 3 := uses_prior 3\n"
                "end ModelsAndApplications\n",
                encoding="utf-8",
            )

            # 1. Valid allowlisted prior-art axiom passes and is transparently reported
            p_ok = subprocess.run(
                [sys.executable, str(HARNESS), "audit", "--workspace", str(ws), "--mode", "converge"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_ok.returncode, 0, p_ok.stderr)
            rec = json.loads(p_ok.stdout)
            self.assertEqual(
                rec["axioms"]["allowed_prior_art_axioms_used"],
                ["ClassicalPriorArt.known_literature_lemma"],
            )

            # 2. Packing blind kit carries ClassicalPriorArt.lean & verifies cleanly
            blind_dir = Path(td) / "blind_prior"
            p_pk = subprocess.run(
                [sys.executable, str(HARNESS), "pack-blind", "--workspace", str(ws), "--output-dir", str(blind_dir)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_pk.returncode, 0, p_pk.stderr)
            (blind_dir / "BlindExtension.lean").write_text(
                "import Base\nimport Theory\nnamespace BlindExtension\nopen OriginalTheory\n"
                "theorem ext_prior (k : Nat) : k + 0 = k := uses_prior k\n"
                "end BlindExtension\n",
                encoding="utf-8",
            )
            p_vb = subprocess.run(
                [sys.executable, str(blind_dir / "verify_blind.py")],
                cwd=blind_dir, capture_output=True, text=True, check=False,
            )
            self.assertEqual(p_vb.returncode, 0, p_vb.stderr)
            vb = json.loads(p_vb.stdout)
            self.assertEqual(vb["allowed_prior_art_axioms_used"], ["ClassicalPriorArt.known_literature_lemma"])

            # 3. Tampering with ClassicalPriorArt.lean MUST fail SHA-256 lock
            (ws / "ClassicalPriorArt.lean").write_text(prior_src + "\naxiom sneaked : False\n", encoding="utf-8")
            p_tamper = subprocess.run(
                [sys.executable, str(HARNESS), "audit", "--workspace", str(ws), "--mode", "diverge"],
                capture_output=True, text=True, check=False,
            )
            self.assertNotEqual(p_tamper.returncode, 0)
            self.assertIn("SHA-256 mismatch", p_tamper.stderr)


if __name__ == "__main__":
    unittest.main()
