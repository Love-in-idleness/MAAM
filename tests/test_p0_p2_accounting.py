"""Tests for P0 deterministic (L,T) Pareto & TCB guards, P1 contract-encapsulation macro mining,
and P2 AnTT CohortReuseBackend + multi-instance algorithm amortization.
"""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from maam.accounting import evaluate_algorithm_amortization, evaluate_cohort
from maam.backend import (
    CohortReuseBackend,
    assert_compatible_measurements,
    pareto_compare_static_kernel,
    require_matching_native_extensions,
)
from maam.backends.antt.audit import audit_project_antt, resolve_antt_binary
from maam.backends.registry import get_backend
from maam.common import digest
from maam.corpus import Corpus, CorpusError
from maam.macro_mining import mine_macros
from maam.precompression import compare_study
from maam.structural_cost import measure_structural_sources


def _has_live_antt_binaries() -> bool:
    try:
        resolve_antt_binary("antt")
        resolve_antt_binary("antt-export")
        return True
    except CorpusError:
        return False


class P0ParetoAndTCBGuardTests(unittest.TestCase):
    def test_native_extensions_and_compute_basis_guards_fail_closed(self):
        with self.assertRaisesRegex(CorpusError, "incompatible native_extensions"):
            require_matching_native_extensions([], ["nat"], context="tcb")
        with self.assertRaisesRegex(CorpusError, "incompatible native_extensions"):
            require_matching_native_extensions(["nat"], ["char", "nat"], context="tcb")
        with self.assertRaisesRegex(CorpusError, "incompatible native_extensions"):
            require_matching_native_extensions(None, ["nat"], context="tcb")
        # Untagged None vs empty [] remains compatible for Lean / legacy payloads.
        require_matching_native_extensions(None, [], context="compat")
        require_matching_native_extensions(["nat", "char"], ["char", "nat"], context="order-invariant")

        a = measure_structural_sources(
            {"M": b"pub a : Type 0\na = Type 0\n"},
            backend="antt",
            kernel_steps_by_module={"M": 10},
            compute_measurement_basis="antt-steps-v1",
            compute_deterministic=True,
            native_extensions=[],
        )
        b = measure_structural_sources(
            {"M": b"pub a : Type 0\na = Type 0\n"},
            backend="antt",
            kernel_steps_by_module={"M": 10},
            compute_measurement_basis="other-steps-v1",
            compute_deterministic=True,
            native_extensions=[],
        )
        with self.assertRaisesRegex(CorpusError, "incompatible measurement_basis"):
            assert_compatible_measurements(a, b, context="compute-basis")

    def test_two_tier_pareto_classifies_outcomes_and_catches_compute_smuggling(self):
        def payload(tok: int, dag: int, ksteps: int, esteps: int) -> dict:
            return {
                "backend": "antt",
                "measurement_basis": "antt-syntax-v1",
                "dag_measurement_basis": "antt-stored-items-2-dag-v1",
                "compute_measurement_basis": "antt-steps-v1",
                "compute_deterministic": True,
                "kernel_build": "src-abc",
                "native_extensions": [],
                "module_syntax_tokens": tok,
                "alpha_kernel_dag_nodes": dag,
                "kernel_steps": ksteps,
                "elaboration_steps": esteps,
            }

        base = payload(100, 200, 500, 1000)

        # Strictly improved on (L, T_kernel), even when front-end elaboration_steps rose by 10%!
        imp = pareto_compare_static_kernel(base, payload(80, 170, 420, 1100))
        self.assertEqual(imp["mode"], "static_vs_kernel_steps")
        self.assertEqual(imp["pareto_status"], "strictly_improved")
        self.assertIsNone(imp["tradeoff_direction"])
        self.assertFalse(imp["elaboration_diagnostic"]["gates_pareto_verdict"])
        self.assertEqual(imp["elaboration_diagnostic"]["saved_elaboration_steps"], -100)

        # Tied on (L, T_kernel).
        tied = pareto_compare_static_kernel(base, payload(100, 200, 500, 950))
        self.assertEqual(tied["pareto_status"], "tied")

        # Reduction-cost smuggling: shorter syntax (60 < 100) but exploded kernel steps (5000 > 500).
        smuggled = pareto_compare_static_kernel(base, payload(60, 110, 5000, 5500))
        self.assertEqual(smuggled["pareto_status"], "space_time_tradeoff")
        self.assertEqual(smuggled["tradeoff_direction"], "compressed_static_inflated_kernel")

        # Expanded static proof that cuts kernel reduction work.
        expanded = pareto_compare_static_kernel(base, payload(140, 260, 120, 400))
        self.assertEqual(expanded["pareto_status"], "space_time_tradeoff")
        self.assertEqual(expanded["tradeoff_direction"], "expanded_static_reduced_kernel")

        # Strictly worse on both axes.
        worse = pareto_compare_static_kernel(base, payload(120, 240, 700, 1200))
        self.assertEqual(worse["pareto_status"], "strictly_worse")

    def test_nondeterministic_lean_payload_degrades_honestly_to_static_only(self):
        base = {
            "backend": "lean4",
            "measurement_basis": "lean4-syntax-v1",
            "module_syntax_tokens": 100,
            "compute_deterministic": False,
            "kernel_steps": None,
        }
        cand = {
            "backend": "lean4",
            "measurement_basis": "lean4-syntax-v1",
            "module_syntax_tokens": 75,
            "compute_deterministic": False,
            "kernel_steps": None,
        }
        res = pareto_compare_static_kernel(base, cand)
        self.assertEqual(res["mode"], "static_only")
        self.assertEqual(res["pareto_status"], "static_only_improved")
        self.assertFalse(res["compute_deterministic"])
        self.assertIsNone(res["kernel_steps_delta"])

    def test_antt_audit_cached_or_reused_declarations_leave_compute_steps_null(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "demo"
            (proj / "src").mkdir(parents=True)
            (proj / "antt-project.json").write_text('{"name":"demo"}\n', encoding="utf-8")
            (proj / "src" / "Lib.antt").write_text("pub x : Type 0\nx = Type 0\n", encoding="utf-8")
            cached_report = {
                "verdict": "accepted",
                "sums": {"modules_over_axioms_not_accepted": 0},
                "trust": {"assumed": [], "on_trust_by_module": [], "native_extensions": []},
                "antt": {"kernel_build": "src-mock"},
                "modules": [
                    {
                        "name": "demo",
                        "elaborated_this_run": False,
                        "reused_declarations": 1,
                        "holes": {"declarations": 0},
                        "steps": {"kernel": 42, "elaboration": 100},
                    }
                ],
            }
            with patch("maam.backends.antt.audit.run_antt_report", return_value=(cached_report, 0.01, "/bin/antt")), \
                 patch("maam.backends.antt.audit.run_fresh_antt_export", side_effect=CorpusError("skip export")):
                res = audit_project_antt(proj)
            self.assertFalse(res["compute_deterministic"])
            self.assertIsNone(res["compute_measurement_basis"])
            self.assertIsNone(res["kernel_steps"])
            self.assertIsNone(res["elaboration_steps"])
            self.assertIsNone(res["by_module"]["demo"]["kernel_steps"])

    def test_precompression_study_emits_pareto_and_rejects_route_native_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            files = {
                "Base": "pub b : Type 0\nb = Type 0\n",
                "Cand": "pub c : Type 0\nc = Type 0\n",
                "Ctrl": "pub r1 : Type 0\nr1 = Type 0\npub r2 : Type 0\nr2 = r1\npub r3 : Type 0\nr3 = r2\n",
                "Treat": "pub t : Type 0\nt = c\n",
            }
            sources = {}
            for name, content in files.items():
                p = root / f"{name}.antt"
                raw = content.encode("utf-8")
                p.write_bytes(raw)
                sources[name] = {"path": p.name, "sha256": digest(raw)}
            study = {
                "schema_version": 2,
                "phase": "precompression_source_portfolios",
                "study_id": "antt-pareto-demo",
                "backend": "antt",
                "targets": ["G"],
                "background_modules": ["Base"],
                "candidate": {"id": "cand-v1", "modules": ["Cand"]},
                "sources": sources,
                "routes": [
                    {"id": "hist", "stage": "historical", "modules": ["Ctrl"], "targets": ["G"]},
                    {"id": "ctrl", "stage": "control", "modules": ["Ctrl"], "targets": ["G"]},
                    {"id": "treat", "stage": "treatment", "modules": ["Cand", "Treat"], "targets": ["G"]},
                ],
            }
            study_path = root / "study.json"
            study_path.write_text(json.dumps(study), encoding="utf-8")

            # Treatment saves tokens, but explodes kernel steps -> caught as compute smuggling!
            rep = compare_study(
                study_path,
                kernel_steps_by_module={"Base": 5, "Cand": 200, "Ctrl": 50, "Treat": 300},
                elaboration_steps_by_module={"Base": 10, "Cand": 400, "Ctrl": 120, "Treat": 600},
                compute_measurement_basis="antt-steps-v1",
                compute_deterministic=True,
                native_extensions=[],
                kernel_build="src-fixed",
            )
            self.assertTrue(rep["compute_deterministic"])
            opt_pareto = rep["pareto_vs_control"]["optional_adoption"]
            self.assertEqual(opt_pareto["pareto_status"], "space_time_tradeoff")
            self.assertEqual(opt_pareto["tradeoff_direction"], "compressed_static_inflated_kernel")

            # Mismatched native_extensions across routes must fail closed!
            with self.assertRaisesRegex(CorpusError, "incompatible native_extensions"):
                compare_study(
                    study_path,
                    route_native_extensions={"hist": [], "ctrl": [], "treat": ["nat"]},
                )


class P1ContractEncapsulationMacroMiningTests(unittest.TestCase):
    def test_contract_encapsulation_unlocks_opaque_sealed_and_protects_unfolded_helpers(self):
        corpus = Corpus({
            "schema_version": 3,
            "corpus_id": "antt:p1-encap",
            "backend": "antt",
            "measurement_basis": "antt-stored-items-2-dag-v1",
            "length_basis": "references",
            "nodes": [
                {"name": "Prim.Type", "kind": "primitive"},
                {
                    "name": "demo.transparent_abbrev",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo",
                    "signature": {"Prim.Type": 1},
                    "body": {"Prim.Type": 2},
                    "signature_dag_nodes": 3,
                    "body_dag_nodes": 5,
                    "unfolded_dependencies": [],
                    "backend_telemetry": {"backend_kind": "def:body", "is_sealed": False},
                },
                {
                    "name": "demo.opaque_macro",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo",
                    "signature": {"Prim.Type": 1},
                    "body": {"Prim.Type": 5},
                    "signature_dag_nodes": 4,
                    "body_dag_nodes": 20,
                    "unfolded_dependencies": [],
                    "backend_telemetry": {"backend_kind": "def:sealed", "is_sealed": True},
                },
                {
                    "name": "demo.unfolded_helper",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo",
                    "signature": {"Prim.Type": 1},
                    "body": {"Prim.Type": 4},
                    "signature_dag_nodes": 4,
                    "body_dag_nodes": 20,
                    "unfolded_dependencies": [],
                    "backend_telemetry": {"backend_kind": "def:sealed", "is_sealed": True},
                },
                {
                    "name": "demo.body_of_contract_unfolded",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo",
                    "signature": {"Prim.Type": 1},
                    "body": {"Prim.Type": 3},
                    "signature_dag_nodes": 3,
                    "body_dag_nodes": 10,
                    "unfolded_dependencies": [],
                    "backend_telemetry": {"backend_kind": "def:sealed", "is_sealed": True},
                },
                {
                    # Appears in root.signature AND is unfolded by root -> its body dependency IS pinned!
                    "name": "demo.pinned_unfolded_def",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo",
                    "signature": {"Prim.Type": 1},
                    "body": {"demo.body_of_contract_unfolded": 1},
                    "signature_dag_nodes": 3,
                    "body_dag_nodes": 6,
                    "unfolded_dependencies": [],
                    "backend_telemetry": {"backend_kind": "def:sealed", "is_sealed": True},
                },
                {
                    # Appears in root.signature opaquely (NOT unfolded) -> its internal body calls opaque_macro,
                    # which must remain open_intermediate and NOT be swallowed into statement_pinned!
                    "name": "demo.pinned_opaque_def",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo",
                    "signature": {"Prim.Type": 1},
                    "body": {"demo.opaque_macro": 2},
                    "signature_dag_nodes": 3,
                    "body_dag_nodes": 6,
                    "unfolded_dependencies": [],
                    "backend_telemetry": {"backend_kind": "def:sealed", "is_sealed": True},
                },
                {
                    # Multiplicity 50 on opaque_macro to prove unique-edge counting!
                    "name": "demo.caller_a",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo",
                    "signature": {"Prim.Type": 1},
                    "body": {"demo.opaque_macro": 50, "demo.unfolded_helper": 3, "demo.transparent_abbrev": 4},
                    "signature_dag_nodes": 4,
                    "body_dag_nodes": 15,
                    "unfolded_dependencies": ["demo.unfolded_helper"],
                    "backend_telemetry": {"backend_kind": "def:sealed", "is_sealed": True},
                },
                {
                    "name": "demo.root",
                    "kind": "definition",
                    "proposition": None,
                    "domain": "demo",
                    "signature": {"demo.pinned_opaque_def": 1, "demo.pinned_unfolded_def": 1},
                    "body": {"demo.caller_a": 1, "demo.opaque_macro": 2, "demo.unfolded_helper": 2},
                    "signature_dag_nodes": 5,
                    "body_dag_nodes": 12,
                    "unfolded_dependencies": ["demo.pinned_unfolded_def", "demo.unfolded_helper"],
                    "backend_telemetry": {"backend_kind": "def:sealed", "is_sealed": True},
                },
            ],
        })

        rep = mine_macros(corpus, root_targets=["demo.root"], cost_unit="dag_nodes")
        elig = rep["eligibility_summary"]
        # opaque_macro and caller_a are eligible_opaque_sealed; unfolded_helper is open_unfolded_helper.
        self.assertGreaterEqual(elig.get("eligible_opaque_sealed", 0), 1)
        self.assertEqual(elig.get("open_unfolded_helper"), 1)
        self.assertEqual(rep["open_unfolded_helpers"]["top_helpers"][0]["name"], "demo.unfolded_helper")
        # body_of_contract_unfolded was pinned because pinned_unfolded_def was unfolded by root.
        self.assertEqual(rep["role_summary"]["statement_pinned"], 3)  # pinned_opaque, pinned_unfolded, body_of_contract_unfolded
        # opaque_macro is discovered as an explicit opaque_sealed_macro!
        macro_names = set(rep["candidate_macro_set"]["all_explicit_macro_names"])
        self.assertIn("demo.opaque_macro", macro_names)
        self.assertNotIn("demo.unfolded_helper", macro_names)
        macro_row = next(
            r for r in rep["candidate_macro_set"]["explicit_proof_macros"] if r["name"] == "demo.opaque_macro"
        )
        self.assertEqual(macro_row["macro_class"], "opaque_sealed_macro")

        # Unique cross-declaration edge counting for sealed targets:
        # Sealed targets: opaque_macro, unfolded_helper, body_of_contract_unfolded,
        # pinned_unfolded_def, pinned_opaque_def, caller_a, root (7).
        # Unique edges to sealed targets:
        #   pinned_unfolded_def -> body_of_contract_unfolded (opaque)
        #   pinned_opaque_def -> opaque_macro (opaque)
        #   caller_a -> opaque_macro (opaque, even though mult=50!), caller_a -> unfolded_helper (unfolded)
        #   root -> pinned_opaque_def (opaque), pinned_unfolded_def (unfolded), caller_a (opaque),
        #           opaque_macro (opaque), unfolded_helper (unfolded)
        # Total = 9 unique sealed edges: 6 opaque, 3 unfolded -> retention = 6/9 = 0.666667!
        eh = rep["encapsulation_health"]
        self.assertTrue(eh["available"])
        self.assertEqual(eh["edge_counting_basis"], "unique_cross_declaration_edges")
        self.assertEqual(eh["total_sealed_edges"], 9)
        self.assertEqual(eh["opaque_sealed_edges"], 6)
        self.assertEqual(eh["unfolded_sealed_edges"], 3)
        self.assertEqual(eh["transparent_abbrev_edges"], 1)
        self.assertAlmostEqual(eh["sealed_encapsulation_retention_ratio"], 6 / 9, places=6)


class P2AnTTCohortAndAlgorithmAmortizationTests(unittest.TestCase):
    def _m(self, tok: int, ksteps: int, esteps: int = 100, *, natives: list[str] | None = None) -> dict:
        return {
            "backend": "antt",
            "measurement_basis": "antt-syntax-v1",
            "compute_measurement_basis": "antt-steps-v1",
            "compute_deterministic": True,
            "kernel_build": "src-v1",
            "native_extensions": list(natives) if natives is not None else [],
            "module_syntax_tokens": tok,
            "kernel_steps": ksteps,
            "elaboration_steps": esteps,
        }

    def test_algorithm_amortization_distinguishes_true_gain_smuggling_and_dev_overfitting(self):
        pkg = self._m(100, 120, 300)

        # Case 1: Genuine fast decision procedure that generalizes to held-out instances.
        fast_instances = [
            {"instance_id": "d1", "split": "development", "baseline": self._m(80, 200), "candidate": self._m(15, 40)},
            {"instance_id": "d2", "split": "development", "baseline": self._m(90, 220), "candidate": self._m(15, 40)},
            {"instance_id": "h1", "split": "held_out", "baseline": self._m(85, 210), "candidate": self._m(15, 45)},
            {"instance_id": "h2", "split": "held_out", "baseline": self._m(95, 240), "candidate": self._m(15, 45)},
        ]
        res_fast = evaluate_algorithm_amortization(
            algorithm_id="fast-alg", package_cost=pkg, instances=fast_instances
        )
        self.assertEqual(res_fast["overall_whole_package_pareto"]["pareto_status"], "strictly_improved")
        self.assertEqual(res_fast["break_even_instance_static"], 2)
        self.assertEqual(res_fast["break_even_instance_kernel_steps"], 1)
        self.assertFalse(res_fast["generalization_warning_dev_only_gain"])

        # Case 2: Brute-force reflection compresses static code but explodes kernel steps.
        brute_instances = [
            {"instance_id": "d1", "split": "development", "baseline": self._m(120, 100), "candidate": self._m(10, 4000)},
            {"instance_id": "h1", "split": "held_out", "baseline": self._m(130, 110), "candidate": self._m(10, 4500)},
        ]
        res_brute = evaluate_algorithm_amortization(
            algorithm_id="brute-reflect", package_cost=pkg, instances=brute_instances
        )
        self.assertEqual(res_brute["overall_whole_package_pareto"]["pareto_status"], "space_time_tradeoff")
        self.assertEqual(
            res_brute["overall_whole_package_pareto"]["tradeoff_direction"],
            "compressed_static_inflated_kernel",
        )
        self.assertIsNone(res_brute["break_even_instance_kernel_steps"])

        # Case 3: Lookup-table overfitting helps development split, hurts held-out split.
        overfit_instances = [
            {"instance_id": "d1", "split": "development", "baseline": self._m(100, 100), "candidate": self._m(10, 10)},
            {"instance_id": "h1", "split": "held_out", "baseline": self._m(100, 100), "candidate": self._m(130, 150)},
        ]
        res_overfit = evaluate_algorithm_amortization(
            algorithm_id="lookup-table", package_cost=pkg, instances=overfit_instances
        )
        self.assertTrue(res_overfit["generalization_warning_dev_only_gain"])
        self.assertLess(res_overfit["split_marginal_summaries"]["held_out"]["mean_static_saved_per_instance"], 0)

        # Case 4: Native-extension TCB mismatch fails closed.
        cheat_instances = [
            {
                "instance_id": "d1",
                "split": "development",
                "baseline": self._m(100, 500, natives=[]),
                "candidate": self._m(10, 5, natives=["nat"]),
            },
        ]
        with self.assertRaisesRegex(CorpusError, "incompatible native_extensions"):
            evaluate_algorithm_amortization(
                algorithm_id="tcb-cheat", package_cost=pkg, instances=cheat_instances
            )

    def test_antt_cohort_protocol_anti_leak_and_controlled_native_guard(self):
        antt = get_backend("antt")
        self.assertIsInstance(antt, CohortReuseBackend)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "pkg"
            (pkg / "src").mkdir(parents=True)
            (pkg / "antt-project.json").write_text('{"name":"pkg"}\n', encoding="utf-8")
            (pkg / "src" / "Lib.antt").write_text("pub id-t : Type 0 → Type 0\nid-t x = x\n", encoding="utf-8")

            paper = root / "app"
            (paper / "src").mkdir(parents=True)
            (paper / "antt-project.json").write_text(
                json.dumps({"name": "app", "mounts": {"pkg": "../pkg"}, "native-extensions": ["nat"]}),
                encoding="utf-8",
            )
            (paper / "src" / "Lib.antt").write_text("use pkg\npub y : Type 0\ny = pkg.id-t (Type 0)\n", encoding="utf-8")

            # Baseline leaking mount to pkg must be rejected at discovery time.
            bad_base = root / "base_leak"
            (bad_base / "src").mkdir(parents=True)
            (bad_base / "antt-project.json").write_text(
                json.dumps({"name": "base_leak", "mounts": {"my_pkg": "../pkg"}}),
                encoding="utf-8",
            )
            (bad_base / "src" / "Lib.antt").write_text("pub y : Type 0\ny = Type 0\n", encoding="utf-8")
            with self.assertRaisesRegex(CorpusError, "mounts candidate package root"):
                antt.discover_reuse_cohort(pkg, [paper], baseline_roots={"app": bad_base})

            # Clean baseline with mismatched native_extensions must fail closed in controlled comparison.
            mismatch_base = root / "base_no_nat"
            (mismatch_base / "src").mkdir(parents=True)
            (mismatch_base / "antt-project.json").write_text('{"name":"base_no_nat"}\n', encoding="utf-8")
            (mismatch_base / "src" / "Lib.antt").write_text("pub y : Type 0\ny = Type 0\n", encoding="utf-8")
            manifest = antt.discover_reuse_cohort(pkg, [paper], baseline_roots={"app": mismatch_base})
            with self.assertRaisesRegex(CorpusError, "incompatible native_extensions"):
                evaluate_cohort(manifest, verify_kernel=False)

            # Transitive mount leak (base -> mid -> pkg) must also be rejected!
            mid = root / "mid"
            (mid / "src").mkdir(parents=True)
            (mid / "antt-project.json").write_text(
                json.dumps({"name": "mid", "mounts": {"pkg": "../pkg"}}), encoding="utf-8"
            )
            (mid / "src" / "Lib.antt").write_text("pub z : Type 0\nz = Type 0\n", encoding="utf-8")
            trans_base = root / "base_trans"
            (trans_base / "src").mkdir(parents=True)
            (trans_base / "antt-project.json").write_text(
                json.dumps({"name": "base_trans", "mounts": {"mid": "../mid"}}), encoding="utf-8"
            )
            (trans_base / "src" / "Lib.antt").write_text("pub y : Type 0\ny = Type 0\n", encoding="utf-8")
            with self.assertRaisesRegex(CorpusError, "transitively mounts candidate package root"):
                antt.discover_reuse_cohort(pkg, [paper], baseline_roots={"app": trans_base})

    def test_incomplete_package_audit_prevents_false_clean_axiom_ledger_and_negative_values_rejected(self):
        antt = get_backend("antt")
        ledger = antt.aggregate_axiom_ledger(
            verify_kernel=True,
            kernel_audits={
                "app1": {
                    "complete": True,
                    "axioms": {
                        "foundation_axioms": [],
                        "declared_assumptions": [],
                        "untracked_or_incomplete": [],
                        "native_extensions": [],
                    },
                }
            },
            per_paper_reports=[],
            package_kernel_audit={
                "complete": False,
                "axioms": {
                    "foundation_axioms": [],
                    "declared_assumptions": [],
                    "untracked_or_incomplete": ["holes:1"],
                    "native_extensions": [],
                },
            },
        )
        self.assertFalse(ledger["package_complete"])
        self.assertFalse(ledger["clean_kernel_axioms"])
        self.assertIn("holes:1", ledger["untracked_or_incomplete"])

        # Negative static/kernel values fail closed.
        with self.assertRaisesRegex(CorpusError, "non-negative"):
            pareto_compare_static_kernel(
                {"module_syntax_tokens": -1},
                {"module_syntax_tokens": 5},
            )
        with self.assertRaisesRegex(CorpusError, "non-negative"):
            pareto_compare_static_kernel(
                {"module_syntax_tokens": 10, "compute_deterministic": True, "kernel_steps": -2},
                {"module_syntax_tokens": 5, "compute_deterministic": True, "kernel_steps": 1},
            )

        # Algorithm amortization works directly over alpha_kernel_dag_nodes without module_syntax_tokens.
        def dag_payload(dag: int, ksteps: int) -> dict:
            return {
                "backend": "antt",
                "dag_measurement_basis": "antt-stored-items-2-dag-v1",
                "compute_measurement_basis": "antt-steps-v1",
                "compute_deterministic": True,
                "native_extensions": [],
                "alpha_kernel_dag_nodes": dag,
                "kernel_steps": ksteps,
            }

        res = evaluate_algorithm_amortization(
            algorithm_id="dag-only-alg",
            package_cost=dag_payload(50, 50),
            instances=[
                {"instance_id": "i1", "split": "development", "baseline": dag_payload(80, 120), "candidate": dag_payload(10, 20)},
                {"instance_id": "i2", "split": "held_out", "baseline": dag_payload(90, 130), "candidate": dag_payload(10, 20)},
            ],
            primary_static_key="alpha_kernel_dag_nodes",
        )
        self.assertEqual(res["overall_whole_package_pareto"]["pareto_status"], "strictly_improved")
        self.assertEqual(res["break_even_instance_static"], 1)

    @unittest.skipUnless(_has_live_antt_binaries(), "live AnTT binaries (antt, antt-export) not available")
    def test_live_antt_mounted_cohort_unpruned_dag_steps_and_cross_encapsulation(self):
        antt = get_backend("antt")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pkg = root / "shared"
            (pkg / "src").mkdir(parents=True)
            (pkg / "antt-project.json").write_text('{"name":"shared"}\n', encoding="utf-8")
            (pkg / "src" / "Lib.antt").write_text(
                """pub mod Core
pub mod Unused
""",
                encoding="utf-8",
            )
            (pkg / "src" / "Core.antt").write_text(
                """pub data Bit : Type 0 where
  b0 : Bit
  b1 : Bit

unfoldable pub flip : Bit → Bit
flip b0 = b1
flip b1 = b0
""",
                encoding="utf-8",
            )
            (pkg / "src" / "Unused.antt").write_text(
                """pub data Extra : Type 0 where
  e0 : Extra
  e1 : Extra
  e2 : Extra
""",
                encoding="utf-8",
            )

            # App 1 uses shared.Core.flip opaquely (100% cross-library encapsulation retention).
            app1 = root / "apps" / "app1"
            (app1 / "src").mkdir(parents=True)
            (app1 / "antt-project.json").write_text(
                json.dumps({"name": "app1", "mounts": {"shared": "../../shared"}}),
                encoding="utf-8",
            )
            (app1 / "src" / "Lib.antt").write_text(
                """use shared.Core
pub wrap : Core.Bit → Core.Bit
wrap b = Core.flip b
""",
                encoding="utf-8",
            )

            # App 2 explicitly unfolds shared.Core.flip (0% cross-library encapsulation retention).
            app2 = root / "apps" / "app2"
            (app2 / "src").mkdir(parents=True)
            (app2 / "antt-project.json").write_text(
                json.dumps({"name": "app2", "mounts": {"shared": "../../shared"}}),
                encoding="utf-8",
            )
            (app2 / "src" / "Lib.antt").write_text(
                """from shared.Core use Bit, b0, b1
unfoldable from shared.Core use flip
pub flip-twice : (b : Bit) → (i : 𝕀) → Bit [ i = 0 ↦ flip (flip b) | i = 1 ↦ b ]
unfolding flip
flip-twice = elim [ b0 ↦ λ i. b0 | b1 ↦ λ i. b1 ]
""",
                encoding="utf-8",
            )

            standalone_pkg = audit_project_antt(pkg)
            manifest = antt.discover_reuse_cohort(pkg, [root / "apps"], study_id="live-mini-cohort")
            self.assertEqual(manifest["backend"], "antt")
            self.assertEqual([p["paper_id"] for p in manifest["papers"]], ["app1", "app2"])

            report = evaluate_cohort(manifest, verify_kernel=True, timeout=120)
            self.assertEqual(report["status"], "kernel_verified_cross_paper_reuse")
            self.assertTrue(report["compute_deterministic"])
            self.assertEqual(report["compute_measurement_basis"], "antt-steps-v1")
            self.assertTrue(report["kernel_builds"]["uniform_kernel_build"])
            self.assertTrue(report["axiom_ledger"]["clean_kernel_axioms"])

            # Authoritative package audit guarantees unpruned DAG & steps match standalone package!
            comp = report["compression"]
            self.assertEqual(
                comp["whole_declared_package"]["alpha_kernel_dag_nodes"],
                standalone_pkg["alpha_kernel_dag_nodes"],
            )
            self.assertEqual(
                comp["whole_declared_package"]["kernel_steps"],
                standalone_pkg["kernel_steps"],
            )
            # Used closure excludes `shared.Unused`, so strictly smaller than whole package!
            self.assertLess(
                comp["used_package_closure"]["alpha_kernel_dag_nodes"],
                comp["whole_declared_package"]["alpha_kernel_dag_nodes"],
            )
            # Deduplicating shared.Core across 2 apps saves positive tokens, DAG nodes, and kernel steps.
            self.assertGreater(comp["shared_distribution_savings"]["module_syntax_tokens"], 0)
            self.assertGreater(comp["shared_distribution_savings"]["alpha_kernel_dag_nodes"], 0)
            self.assertGreater(comp["shared_distribution_savings"]["kernel_steps"], 0)

            # Cross-library encapsulation health: app1 is 100% opaque, app2 unfolds Core.flip (0%).
            by_pid = {p["paper_id"]: p["kernel_audit"]["cross_library_encapsulation"] for p in report["papers"]}
            self.assertEqual(by_pid["app1"]["sealed_encapsulation_retention_ratio"], 1.0)
            self.assertEqual(by_pid["app2"]["unfolded_cross_library_sealed_edges"], 1)
            self.assertEqual(by_pid["app2"]["sealed_encapsulation_retention_ratio"], 0.0)


if __name__ == "__main__":
    unittest.main()
