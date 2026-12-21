"""Phase 4 Falsification Tests for MAAM v2.1 structural metrics, kernel audits, and macro mining.

Permanent regression suite for the 4 killer falsification criteria in MAAM v2.1:
1. Monoid A_n planted macro recovery & multi-order Jaccard stability.
2. Strict alpha-renaming / comment / whitespace invariance and anti-gaming for
   `variable` / `notation` / `macro` offloading (verified on live Lean 4 KernelAudit).
3. Black-box tactic (`grind`, `decide`) and axiom (`native_decide` -> `Lean.ofReduceBool`)
   exposure on live Lean 4.
4. Compression before/after ordering and concise-direct-proof non-penalization on live Lean 4.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

from maam import Calculator, Corpus
from maam.backends.lean import FOUNDATION_AXIOMS, KERNEL_AUDITOR
from maam.macro_mining import build_monoid_planted_macro_corpus, mine_macros
from maam.structural_cost import count_module_tokens

CORE_AXIOMS = list(FOUNDATION_AXIOMS)

ROOT = Path(__file__).resolve().parents[1]
LEAN_BIN = shutil.which("lean")


def _compile_and_audit(work: Path, mod_name: str, src_text: str, *, target: tuple[str, str] | None = None) -> tuple[dict, float]:
    src = work / f"{mod_name}.lean"
    olean = work / f"{mod_name}.olean"
    src.write_text(src_text, encoding="utf-8")
    env = os.environ.copy()
    env["LEAN_PATH"] = str(work)
    t0 = time.perf_counter()
    cproc = subprocess.run([LEAN_BIN, "-o", str(olean), str(src)], cwd=work, env=env, capture_output=True, text=True)
    compile_s = time.perf_counter() - t0
    if cproc.returncode != 0:
        raise AssertionError(f"Lean compile failed for {mod_name}:\n{cproc.stdout}\n{cproc.stderr}")

    cfg_path = work / f"{mod_name}.audit.in.json"
    out_path = work / f"{mod_name}.audit.out.json"
    cfg: dict = {
        "moduleNames": [mod_name],
        "auditedModules": [mod_name],
        "paperPrefixes": [mod_name],
        "allowedCoreAxioms": list(CORE_AXIOMS),
        "strictAxioms": False,
        "sources": [{"moduleName": mod_name, "path": str(src)}],
    }
    if target is not None:
        cfg["targets"] = [{"name": target[0], "expected": target[1]}]
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    aproc = subprocess.run(
        [LEAN_BIN, "--run", str(KERNEL_AUDITOR.resolve()), str(cfg_path), str(out_path)],
        cwd=work, env=env, capture_output=True, text=True,
    )
    if aproc.returncode != 0:
        raise AssertionError(f"KernelAudit.lean failed for {mod_name}:\n{aproc.stdout}\n{aproc.stderr}")
    return json.loads(out_path.read_text(encoding="utf-8")), compile_s


class V2FalsificationTests(unittest.TestCase):
    def test_falsification_1_monoid_large_radius_recovery(self):
        corpus, planted, wrappers = build_monoid_planted_macro_corpus(
            radius=63,
            planted_values=[2, 4, 8, 16, 32],
            single_use_wrappers=20,
        )
        res = mine_macros(corpus, cost_unit="source_tokens")
        cm = res["candidate_macro_set"]
        recovered = set(cm["all_explicit_macro_names"])
        self.assertEqual(recovered, planted)
        self.assertTrue(recovered.isdisjoint(wrappers))
        self.assertEqual(cm["order_stability"]["min_jaccard"], 1.0)

    @unittest.skipUnless(LEAN_BIN is not None, "Lean toolchain not installed")
    def test_falsification_2_live_lean_invariance_and_anti_gaming(self):
        base_src = (
            "import Init\n"
            "theorem add_id (x y : Nat) : x + y = x + y := by\n"
            "  have h : x + y = x + y := rfl\n"
            "  exact h\n"
        )
        alpha_src = (
            "import Init\n"
            "theorem add_id (veryLongFirstBinderName veryLongSecondBinderName : Nat) : "
            "veryLongFirstBinderName + veryLongSecondBinderName = veryLongFirstBinderName + veryLongSecondBinderName := by\n"
            "  have veryLongLocalHypothesisName : veryLongFirstBinderName + veryLongSecondBinderName = veryLongFirstBinderName + veryLongSecondBinderName := rfl\n"
            "  exact veryLongLocalHypothesisName\n"
        )
        comment_src = (
            "/- outer /- nested -/ before import -/\n"
            "import Init\n"
            "/-! Module documentation header -/\n"
            "-- Single line comment before docstring\n"
            "/-- Nested /- block comment -/ inside docstring -/\n"
            "theorem   add_id\n"
            "    (x y : Nat)\n"
            "    : x + y = x + y := by\n"
            "  -- inline comment\n"
            "  have h : x + y = x + y := rfl\n"
            "  exact h\n"
        )
        var_block_src = (
            "import Init\n"
            "variable (x y : Nat)\n"
            "theorem add_id : x + y = x + y := by\n"
            "  have h : x + y = x + y := rfl\n"
            "  exact h\n"
        )
        notation_src = (
            "import Init\n"
            "local infix:50 \" ≋ \" => fun (a b : Nat) => a + b = a + b\n"
            "theorem add_id (x y : Nat) : x ≋ y := by\n"
            "  have h : x ≋ y := rfl\n"
            "  exact h\n"
        )

        results = {}
        for label, src in (
            ("base", base_src),
            ("alpha", alpha_src),
            ("comment", comment_src),
            ("var_block", var_block_src),
            ("notation", notation_src),
        ):
            with tempfile.TemporaryDirectory(prefix=f"maam-f2-{label}-") as td:
                audit, _ = _compile_and_audit(Path(td), "InvMod", src)
                py_tok = count_module_tokens(src)["module_syntax_tokens"]
                lean_src = audit["sources"][0]
                results[label] = {
                    "py_tokens": py_tok,
                    "lean_code_tokens": lean_src["module_code_tokens"],
                    "unattributed_tokens": lean_src["unattributed_module_tokens"],
                    "alpha_dag": audit["module_alpha_dag_nodes"]["InvMod"],
                }

        base = results["base"]
        # (1) Alpha-renaming: strictly invariant across Python tokens, Lean parser tokens, and kernel alpha-DAG!
        self.assertEqual(results["alpha"]["py_tokens"], base["py_tokens"])
        self.assertEqual(results["alpha"]["lean_code_tokens"], base["lean_code_tokens"])
        self.assertEqual(results["alpha"]["alpha_dag"], base["alpha_dag"])
        # (2) Comments/docstrings/whitespace: strictly invariant!
        self.assertEqual(results["comment"]["py_tokens"], base["py_tokens"])
        self.assertEqual(results["comment"]["lean_code_tokens"], base["lean_code_tokens"])
        self.assertEqual(results["comment"]["alpha_dag"], base["alpha_dag"])
        # (3) Moving binders to `variable`: module tokens must NOT decrease and unattributed_tokens > 0!
        self.assertGreaterEqual(results["var_block"]["py_tokens"], base["py_tokens"])
        self.assertGreaterEqual(results["var_block"]["lean_code_tokens"], base["lean_code_tokens"])
        self.assertGreater(results["var_block"]["unattributed_tokens"], 0)
        # (4) Extracting local `notation`: module tokens must NOT decrease and unattributed_tokens > 0!
        self.assertGreaterEqual(results["notation"]["py_tokens"], base["py_tokens"])
        self.assertGreaterEqual(results["notation"]["lean_code_tokens"], base["lean_code_tokens"])
        self.assertGreater(results["notation"]["unattributed_tokens"], 0)

    @unittest.skipUnless(LEAN_BIN is not None, "Lean toolchain not installed")
    def test_falsification_3_blackbox_tactics_and_native_decide_exposure(self):
        # 1. `native_decide` must be caught as non-core axiom (`Lean.ofReduceBool`).
        native_src = (
            "import Init\n"
            "theorem check_native : (10 + 20 = 30) := by native_decide\n"
        )
        # 2. `decide` compiles cleanly with core axioms only, exposing kernel reduction timing alongside small term.
        decide_src = (
            "import Init\n"
            "theorem check_decide : (10 + 20 = 30) := by decide\n"
        )
        # 3. `omega` (tactic automation) vs explicit `Nat.add_assoc` on the SAME goal exposes kernel DAG expansion!
        explicit_src = (
            "import Init\n"
            "theorem arith_goal (a b c : Nat) : (a + b) + c = a + (b + c) := Nat.add_assoc a b c\n"
        )
        tactic_src = (
            "import Init\n"
            "theorem arith_goal (a b c : Nat) : (a + b) + c = a + (b + c) := by omega\n"
        )
        with tempfile.TemporaryDirectory(prefix="maam-f3-native-") as td:
            aud_native, _ = _compile_and_audit(Path(td), "F3Native", native_src)
        self.assertFalse(aud_native["axioms"]["clean_kernel_axioms"])
        self.assertTrue(
            any(
                key in ax
                for ax in aud_native["axioms"]["untracked_or_sorry_axioms"]
                for key in ("native_decide", "ofReduceBool", "trustCompiler")
            ),
            f"Expected native_decide/ofReduceBool/trustCompiler axiom in untracked axioms, got: {aud_native['axioms']}",
        )

        with tempfile.TemporaryDirectory(prefix="maam-f3-decide-") as td:
            aud_decide, dec_time = _compile_and_audit(Path(td), "F3Decide", decide_src)
        self.assertTrue(aud_decide["axioms"]["clean_kernel_axioms"])
        self.assertGreater(dec_time, 0.0)

        with tempfile.TemporaryDirectory(prefix="maam-f3-exp-") as td:
            aud_exp, _ = _compile_and_audit(Path(td), "F3Exp", explicit_src)
        with tempfile.TemporaryDirectory(prefix="maam-f3-tac-") as td:
            aud_tac, _ = _compile_and_audit(Path(td), "F3Tac", tactic_src)
        self.assertTrue(aud_tac["axioms"]["clean_kernel_axioms"])
        # Tactic proof (`by omega`) produces a much larger kernel alpha-DAG than 1-token `rfl`!
        exp_val = aud_exp["declarations"][0]["value_expr_nodes"]
        tac_val = aud_tac["declarations"][0]["value_expr_nodes"]
        self.assertGreater(tac_val, exp_val * 3)

    @unittest.skipUnless(LEAN_BIN is not None, "Lean toolchain not installed")
    def test_falsification_4_compression_ordering_and_concise_direct_proof_control(self):
        # Three kernel-verified proofs of the exact same target theorem `GoalThm`:
        # (A) bloated_verbose: dead helper + single-use wrapper + redundant repeated `have` steps
        # (B) compressed_refactored: cleaned proof with zero dead code or single-use wrappers
        # (C) concise_direct: minimal direct proof term (`Nat.add_assoc`) — MUST NOT be penalized!
        bloated_src = (
            "import Init\n"
            "theorem dead_unused_helper (a b : Nat) : a + b = a + b := rfl\n"
            "theorem single_use_wrapper (a b c : Nat) : (a + b) + c = a + (b + c) := by\n"
            "  have h1 : (a + b) + c = a + (b + c) := Nat.add_assoc a b c\n"
            "  have h2 : (a + b) + c = a + (b + c) := h1\n"
            "  have h3 : (a + b) + c = a + (b + c) := h2\n"
            "  exact h3\n"
            "theorem GoalThm (a b c : Nat) : (a + b) + c = a + (b + c) := by\n"
            "  exact single_use_wrapper a b c\n"
        )
        compressed_src = (
            "import Init\n"
            "theorem GoalThm (a b c : Nat) : (a + b) + c = a + (b + c) := by\n"
            "  exact Nat.add_assoc a b c\n"
        )
        direct_src = (
            "import Init\n"
            "theorem GoalThm (a b c : Nat) : (a + b) + c = a + (b + c) := Nat.add_assoc a b c\n"
        )

        metrics = {}
        for label, src in (("bloated", bloated_src), ("compressed", compressed_src), ("direct", direct_src)):
            with tempfile.TemporaryDirectory(prefix=f"maam-f4-{label}-") as td:
                work = Path(td)
                audit, _ = _compile_and_audit(work, "CtrlMod", src)
                out_jsonl = work / "exp.jsonl"
                env = os.environ.copy()
                env["LEAN_PATH"] = str(work)
                eproc = subprocess.run(
                    [LEAN_BIN, "--run", str(ROOT / "maam/backends/lean/Export.lean"),
                     "--module", "CtrlMod", "--source-root", str(work), "--output", str(out_jsonl)],
                    cwd=work, env=env, capture_output=True, text=True,
                )
                self.assertEqual(eproc.returncode, 0, eproc.stdout + eproc.stderr)
                corpus = Corpus.load(out_jsonl)
                mm = mine_macros(corpus, root_targets=["GoalThm"], source_texts={"CtrlMod": src})
                metrics[label] = {
                    "tokens": audit["sources"][0]["module_code_tokens"],
                    "dag": audit["module_alpha_dag_nodes"]["CtrlMod"],
                    "dead_ratio": mm["compression_debt_profile"]["dead_and_redundant_code"]["dead_declaration_ratio"],
                    "rep_ratio": mm["compression_debt_profile"]["source_local_repetition"]["overall_repeated_ngram_ratio"],
                    "dissolve_count": mm["candidate_macro_set"]["dissolve_or_inline_candidates_count"],
                }

        # Both compressed and concise direct proofs strictly beat bloated on syntax tokens and alpha-DAG!
        self.assertLess(metrics["compressed"]["tokens"], metrics["bloated"]["tokens"])
        self.assertLess(metrics["direct"]["tokens"], metrics["bloated"]["tokens"])
        self.assertLess(metrics["compressed"]["dag"], metrics["bloated"]["dag"])
        self.assertLess(metrics["direct"]["dag"], metrics["bloated"]["dag"])
        # Bloated has dead code, local repetition, and a single-use wrapper; concise direct has ZERO debt!
        self.assertGreater(metrics["bloated"]["dead_ratio"], 0.0)
        self.assertGreater(metrics["bloated"]["rep_ratio"], 0.0)
        self.assertEqual(metrics["bloated"]["dissolve_count"], 1)
        self.assertEqual(metrics["direct"]["dead_ratio"], 0.0)
        self.assertEqual(metrics["direct"]["rep_ratio"], 0.0)
        self.assertEqual(metrics["direct"]["dissolve_count"], 0)

    @unittest.skipUnless(LEAN_BIN is not None, "Lean toolchain not installed")
    def test_kernel_audit_still_catches_unsafe_decl_in_paper_prefix(self):
        unsafe_src = (
            "import Init\n"
            "unsafe def cheat (n : Nat) : Nat := cheat n\n"
            "theorem benign : True := trivial\n"
        )
        with tempfile.TemporaryDirectory(prefix="maam-unsafe-check-") as td:
            work = Path(td)
            src = work / "UnsafePaper.lean"
            olean = work / "UnsafePaper.olean"
            src.write_text(unsafe_src, encoding="utf-8")
            env = os.environ.copy()
            env["LEAN_PATH"] = str(work)
            cproc = subprocess.run([LEAN_BIN, "-o", str(olean), str(src)], cwd=work, env=env, capture_output=True, text=True)
            self.assertEqual(cproc.returncode, 0, cproc.stdout + cproc.stderr)
            cfg_path = work / "audit.in.json"
            out_path = work / "audit.out.json"
            # Intentionally pass paperPrefixes WITHOUT auditedModules to verify paperPrefixes catches `unsafe`.
            cfg_path.write_text(json.dumps({
                "moduleNames": ["UnsafePaper"],
                "paperPrefixes": ["UnsafePaper"],
                "allowedCoreAxioms": list(CORE_AXIOMS),
                "strictAxioms": False,
                "sources": [{"moduleName": "UnsafePaper", "path": str(src)}],
            }), encoding="utf-8")
            aproc = subprocess.run(
                [LEAN_BIN, "--run", str(KERNEL_AUDITOR.resolve()), str(cfg_path), str(out_path)],
                cwd=work, env=env, capture_output=True, text=True,
            )
            self.assertEqual(aproc.returncode, 0, aproc.stdout + aproc.stderr)
            aud = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertFalse(aud["axioms"]["clean_kernel_axioms"])
            self.assertIn("cheat", aud["axioms"]["unsafe_dependencies"])


if __name__ == "__main__":
    unittest.main()
