"""Tests for experimental greedy macro-set mining, dominator clustering, and compression debt."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from maam import Corpus, cli
from maam.macro_mining import build_monoid_planted_macro_corpus, mine_macros

ROOT = Path(__file__).resolve().parents[1]


class MacroMiningTests(unittest.TestCase):
    def test_falsification_1_monoid_planted_macro_recovery(self):
        """Falsification Test 1: recover planted A_n place-value macros and reject single-use wrapper noise."""
        corpus, planted, wrappers = build_monoid_planted_macro_corpus(
            radius=31,
            planted_values=[2, 4, 8, 16],
            single_use_wrappers=12,
        )
        report = mine_macros(corpus, cost_unit="source_tokens")
        cm = report["candidate_macro_set"]
        self.assertFalse(cm["global_optimum_claimed"])

        recovered = set(cm["all_explicit_macro_names"])
        # Exact recovery of all planted macros, zero false positives from wrapper noise or definitions.
        self.assertEqual(recovered, planted)
        self.assertTrue(recovered.isdisjoint(wrappers))
        # Multi-order Jaccard stability across all 4 greedy orders must be 1.0 on this planted corpus.
        self.assertEqual(cm["order_stability"]["min_jaccard"], 1.0)
        self.assertEqual(set(cm["order_stability"]["consensus_macros"]), planted)
        # All single-use wrappers must appear in dissolve/inline candidates.
        dissolved_names = {r["name"] for r in cm["dissolve_or_inline_candidates"]}
        self.assertEqual(dissolved_names, wrappers)
        # Definition `An.StepDef` must NEVER be in dissolve/inline candidates.
        self.assertNotIn("An.StepDef", dissolved_names)

    def test_strict_applicability_guards_protect_defs_contracts_and_implicit_macros(self):
        corpus = Corpus({
            "schema_version": 2,
            "corpus_id": "guards-test",
            "nodes": [
                {"name": "p", "kind": "primitive"},
                {
                    "name": "M.HelperDef",
                    "kind": "definition",
                    "domain": "M",
                    "signature": {"p": 1},
                    "body": {"p": 4},
                    "signature_tokens": 5,
                    "body_tokens": 8,
                },
                {
                    "name": "M.PinnedProp",
                    "kind": "definition",
                    "domain": "M",
                    "signature": {"p": 1},
                    "body": {"p": 2},
                    "signature_tokens": 4,
                    "body_tokens": 3,
                },
                {
                    "name": "M.my_simp_rule",
                    "kind": "theorem",
                    "domain": "M",
                    "signature": {"p": 1},
                    "body": {"p": 2},
                    "signature_tokens": 8,
                    "body_tokens": 3,
                },
                {
                    "name": "M.single_wrapper",
                    "kind": "theorem",
                    "domain": "M",
                    "signature": {"p": 1},
                    "body": {"M.HelperDef": 1, "M.my_simp_rule": 1},
                    "signature_tokens": 8,
                    "body_tokens": 3,
                },
                {
                    "name": "M.Goal",
                    "kind": "theorem",
                    "domain": "M",
                    "signature": {"M.PinnedProp": 1},
                    "body": {"M.single_wrapper": 1},
                    "signature_tokens": 5,
                    "body_tokens": 2,
                },
                {
                    "name": "M.dead_lemma",
                    "kind": "theorem",
                    "domain": "M",
                    "signature": {"p": 1},
                    "body": {"p": 2},
                    "signature_tokens": 4,
                    "body_tokens": 2,
                },
            ],
        })
        sources = {
            "M": (
                "import Init\n"
                "import Unused.Mod\n"
                "@[simp] theorem my_simp_rule : True := trivial\n"
                "theorem single_wrapper : True := trivial\n"
                "theorem Goal : True := single_wrapper\n"
            )
        }
        report = mine_macros(corpus, root_targets=["M.Goal"], source_texts=sources)
        cm = report["candidate_macro_set"]
        dissolve_names = {r["name"] for r in cm["dissolve_or_inline_candidates"]}
        implicit_names = {r["name"] for r in cm["implicit_automation_macros"]}

        # Only explicit open theorem `M.single_wrapper` is eligible to dissolve.
        self.assertEqual(dissolve_names, {"M.single_wrapper"})
        # `@[simp]` theorem is classified into implicit automation pool, never dissolved.
        self.assertEqual(implicit_names, {"M.my_simp_rule"})
        # Definitions and contract targets are protected.
        self.assertNotIn("M.HelperDef", dissolve_names)
        self.assertNotIn("M.PinnedProp", dissolve_names)
        self.assertNotIn("M.Goal", dissolve_names)
        # Dead code and redundant import surfaced in compression debt profile.
        debt = report["compression_debt_profile"]["dead_and_redundant_code"]
        self.assertEqual(debt["dead_declaration_names"], ["M.dead_lemma"])
        self.assertIn("Unused.Mod", debt["redundant_imports"]["modules"][0]["unreferenced_imports"])

    def test_implicit_macro_detection_is_module_scoped_no_cross_module_tail_collision(self):
        corpus = Corpus({
            "schema_version": 2,
            "corpus_id": "cross-mod-simp",
            "nodes": [
                {"name": "p", "kind": "primitive"},
                {"name": "A.helper", "kind": "theorem", "domain": "A", "signature": {"p": 1}, "body": {"p": 2}, "signature_tokens": 5, "body_tokens": 2},
                {"name": "B.helper", "kind": "theorem", "domain": "B", "signature": {"p": 1}, "body": {"p": 2}, "signature_tokens": 5, "body_tokens": 2},
                {"name": "B.Goal", "kind": "theorem", "domain": "B", "signature": {"p": 1}, "body": {"A.helper": 1, "B.helper": 1}, "signature_tokens": 4, "body_tokens": 4},
            ],
        })
        sources = {
            "A": "@[simp] theorem helper : True := trivial\n",
            "B": "theorem helper : True := trivial\ntheorem Goal : True := trivial\n",
        }
        report = mine_macros(corpus, root_targets=["B.Goal"], source_texts=sources)
        cm = report["candidate_macro_set"]
        self.assertEqual({r["name"] for r in cm["implicit_automation_macros"]}, {"A.helper"})
        self.assertEqual({r["name"] for r in cm["dissolve_or_inline_candidates"]}, {"B.helper"})

    def test_dual_strategy_have_copy_for_multi_occurrence_single_caller(self):
        # Lemma `M.RepeatedInOne` is called 4 times inside ONE caller `M.Goal`.
        # Direct inline = 4 * 20 = 80; local `have` copy = 1 * (6 + 20) + 4 = 30 == keep_cost (30) -> delta = 0!
        corpus = Corpus({
            "schema_version": 2,
            "corpus_id": "have-copy-test",
            "nodes": [
                {"name": "p", "kind": "primitive"},
                {
                    "name": "M.RepeatedInOne",
                    "kind": "theorem",
                    "domain": "M",
                    "signature": {"p": 1},
                    "body": {"p": 20},
                    "signature_tokens": 6,
                    "body_tokens": 20,
                },
                {
                    "name": "M.Goal",
                    "kind": "theorem",
                    "domain": "M",
                    "signature": {"p": 1},
                    "body": {"M.RepeatedInOne": 4},
                    "signature_tokens": 4,
                    "body_tokens": 10,
                },
            ],
        })
        report = mine_macros(corpus, root_targets=["M.Goal"], cost_unit="source_tokens")
        cm = report["candidate_macro_set"]
        # Under dual-strategy (local_have_copy), single-caller multi-use has delta_inline = 0 (NOT +50!).
        dissolved = {r["name"]: r for r in cm["dissolve_or_inline_candidates"]}
        self.assertIn("M.RepeatedInOne", dissolved)
        self.assertEqual(dissolved["M.RepeatedInOne"]["inline_strategy"], "local_have_copy")
        self.assertEqual(dissolved["M.RepeatedInOne"]["delta_inline"], 0)

    def test_compression_debt_does_not_penalize_clean_short_direct_proofs(self):
        corpus = Corpus({
            "schema_version": 2,
            "corpus_id": "debt-contrast",
            "nodes": [
                {"name": "p", "kind": "primitive"},
                {
                    "name": "M.CleanDirect",
                    "kind": "theorem",
                    "domain": "M.Clean",
                    "signature": {"p": 2},
                    "body": {"p": 6},
                    "signature_tokens": 5,
                    "body_tokens": 8,
                    "signature_dag_nodes": 5,
                    "body_dag_nodes": 10,
                    "body_compound_dag_nodes": 6,
                    "body_tree_to_dag_log2": 0.0,
                    "body_compound_tree_to_dag_log2": 0.0,
                },
                {
                    "name": "M.BloatedRepetitive",
                    "kind": "theorem",
                    "domain": "M.Bloated",
                    "signature": {"p": 2},
                    "body": {"p": 200},
                    "signature_tokens": 5,
                    "body_tokens": 150,
                    "signature_dag_nodes": 5,
                    "body_dag_nodes": 80,
                    "body_compound_dag_nodes": 50,
                    "body_tree_to_dag_log2": 6.5,
                    "body_compound_tree_to_dag_log2": 5.5,
                },
            ],
        })
        clean_only = mine_macros(corpus, root_targets=["M.CleanDirect"])
        clean_red = clean_only["compression_debt_profile"]["kernel_factorable_redundancy"]
        self.assertTrue(clean_red["available"])
        self.assertEqual(clean_red["max_log2_tree_to_dag"], 0.0)
        self.assertEqual(clean_red["high_redundancy_count"], 0)

        both = mine_macros(corpus, root_targets=["M.CleanDirect", "M.BloatedRepetitive"])
        both_red = both["compression_debt_profile"]["kernel_factorable_redundancy"]
        self.assertEqual(both_red["high_redundancy_count"], 1)
        self.assertEqual(both_red["top_factorable_redundancy_proofs"][0]["name"], "M.BloatedRepetitive")

    def test_dominator_clusters_and_cohesive_package_proposals(self):
        corpus = Corpus({
            "schema_version": 2,
            "corpus_id": "dom-pkg-test",
            "nodes": [
                {"name": "p", "kind": "primitive"},
                {
                    "name": "Core.Hub",
                    "kind": "theorem",
                    "domain": "Pkg.Core",
                    "signature": {"p": 1},
                    "body": {"p": 15},
                    "signature_tokens": 4,
                    "body_tokens": 15,
                },
                {
                    "name": "Bot.Internal1",
                    "kind": "theorem",
                    "domain": "App.Bot",
                    "signature": {"p": 1},
                    "body": {"p": 20},
                    "signature_tokens": 4,
                    "body_tokens": 20,
                },
                {
                    "name": "Bot.Gateway",
                    "kind": "theorem",
                    "domain": "App.Bot",
                    "signature": {"p": 1},
                    "body": {"Bot.Internal1": 1},
                    "signature_tokens": 3,
                    "body_tokens": 2,
                },
                {
                    "name": "App1.Goal",
                    "kind": "theorem",
                    "domain": "App1",
                    "signature": {"p": 1},
                    "body": {"Core.Hub": 1, "Bot.Gateway": 1},
                    "signature_tokens": 4,
                    "body_tokens": 4,
                },
                {
                    "name": "App2.Goal",
                    "kind": "theorem",
                    "domain": "App2",
                    "signature": {"p": 1},
                    "body": {"Core.Hub": 1},
                    "signature_tokens": 4,
                    "body_tokens": 2,
                },
            ],
        })
        report = mine_macros(corpus, root_targets=["App1.Goal", "App2.Goal"])
        # Bot.Gateway exclusively dominates Bot.Internal1.
        dom_by_name = {d["name"]: d for d in report["dominator_clusters"]}
        self.assertIn("Bot.Gateway", dom_by_name)
        self.assertEqual(dom_by_name["Bot.Gateway"]["exclusive_dominated_members"], ["Bot.Internal1"])
        # Pkg.Core is ranked #1 cohesive package (2 external consumer modules, 100% external utilization).
        props = report["cohesive_package_proposals"]
        self.assertEqual(props[0]["module"], "Pkg.Core")
        self.assertEqual(props[0]["external_consumer_module_count"], 2)
        self.assertEqual(props[0]["external_utilization_ratio"], 1.0)

    def test_cross_consistency_schema_with_compress_proofs_skill_cone_analysis(self):
        """Golden-fixture cross-check against skills/compress-lean-proofs without code coupling."""
        skill_scripts = str(ROOT / "skills/compress-lean-proofs/scripts")
        if skill_scripts not in sys.path:
            sys.path.insert(0, skill_scripts)
        import cone_analysis  # type: ignore

        # Golden fixture: 3 root_targets, 1 statement_pinned, 1 single-use wrapper, 1 shared keeper, 1 dead.
        corpus = Corpus({
            "schema_version": 2,
            "corpus_id": "golden-cross-check",
            "nodes": [
                {"name": "p", "kind": "primitive"},
                {"name": "M.GoalDef", "kind": "definition", "domain": "M", "signature": {"p": 1}, "body": {"p": 1}, "signature_tokens": 4, "body_tokens": 4},
                {"name": "M.SharedMacro", "kind": "theorem", "domain": "M", "signature": {"p": 1}, "body": {"p": 200}, "signature_tokens": 5, "body_tokens": 200},
                {"name": "M.SingleWrapper", "kind": "theorem", "domain": "M", "signature": {"p": 1}, "body": {"M.SharedMacro": 1}, "signature_tokens": 6, "body_tokens": 3},
                {"name": "M.GoalA", "kind": "theorem", "domain": "M", "signature": {"M.GoalDef": 1}, "body": {"M.SingleWrapper": 1}, "signature_tokens": 5, "body_tokens": 3},
                {"name": "M.GoalB", "kind": "theorem", "domain": "M", "signature": {"M.GoalDef": 1}, "body": {"M.SharedMacro": 1}, "signature_tokens": 5, "body_tokens": 3},
                {"name": "M.GoalC", "kind": "theorem", "domain": "M", "signature": {"M.GoalDef": 1}, "body": {"M.SharedMacro": 1}, "signature_tokens": 5, "body_tokens": 3},
                {"name": "M.DeadHelper", "kind": "theorem", "domain": "M", "signature": {"p": 1}, "body": {"p": 5}, "signature_tokens": 4, "body_tokens": 5},
            ],
        })
        maam_out = mine_macros(corpus, root_targets=["M.GoalA", "M.GoalB", "M.GoalC"])

        # Equivalent audit JSON passed to skills/compress-lean-proofs/scripts/cone_analysis.py.
        skill_audit = {
            "declarations": [
                {"name": "M.GoalDef", "display_name": "M.GoalDef", "module": "M", "kind": "definition", "role": "statement_pinned", "start_line": 1, "end_line": 2, "expr_nodes": 8, "signature_expr_nodes": 4, "value_expr_nodes": 4, "direct_dependencies": [], "signature_dependencies": []},
                {"name": "M.SharedMacro", "display_name": "M.SharedMacro", "module": "M", "kind": "theorem", "role": "open_intermediate", "start_line": 3, "end_line": 25, "expr_nodes": 205, "signature_expr_nodes": 5, "value_expr_nodes": 200, "direct_dependencies": [], "signature_dependencies": []},
                {"name": "M.SingleWrapper", "display_name": "M.SingleWrapper", "module": "M", "kind": "theorem", "role": "open_intermediate", "start_line": 26, "end_line": 28, "expr_nodes": 9, "signature_expr_nodes": 6, "value_expr_nodes": 3, "direct_dependencies": ["M.SharedMacro"], "signature_dependencies": []},
                {"name": "M.GoalA", "display_name": "M.GoalA", "module": "M", "kind": "theorem", "role": "root_target", "start_line": 29, "end_line": 31, "expr_nodes": 8, "signature_expr_nodes": 5, "value_expr_nodes": 3, "direct_dependencies": ["M.GoalDef", "M.SingleWrapper"], "signature_dependencies": ["M.GoalDef"]},
                {"name": "M.GoalB", "display_name": "M.GoalB", "module": "M", "kind": "theorem", "role": "root_target", "start_line": 32, "end_line": 34, "expr_nodes": 8, "signature_expr_nodes": 5, "value_expr_nodes": 3, "direct_dependencies": ["M.GoalDef", "M.SharedMacro"], "signature_dependencies": ["M.GoalDef"]},
                {"name": "M.GoalC", "display_name": "M.GoalC", "module": "M", "kind": "theorem", "role": "root_target", "start_line": 35, "end_line": 37, "expr_nodes": 8, "signature_expr_nodes": 5, "value_expr_nodes": 3, "direct_dependencies": ["M.GoalDef", "M.SharedMacro"], "signature_dependencies": ["M.GoalDef"]},
                {"name": "M.DeadHelper", "display_name": "M.DeadHelper", "module": "M", "kind": "theorem", "role": "dead", "is_dead": True, "start_line": 38, "end_line": 40, "expr_nodes": 9, "signature_expr_nodes": 4, "value_expr_nodes": 5, "direct_dependencies": [], "signature_dependencies": []},
            ]
        }
        skill_out = cone_analysis.analyze_local_cone(skill_audit, {"M": b"\n" * 45})

        # 4-role counts must match identically across both independent pipelines.
        counts = skill_out["summary"]["counts_by_role"]
        self.assertEqual(maam_out["role_summary"], {
            "root_target": counts.get("root_target", 0),
            "statement_pinned": counts.get("statement_pinned", 0),
            "open_intermediate": counts.get("open_intermediate", 0),
            "dead": counts.get("dead", 0),
        })
        # Dead declarations and single-use unroll candidates must agree.
        self.assertEqual(
            set(maam_out["compression_debt_profile"]["dead_and_redundant_code"]["dead_declaration_names"]),
            {d["name"] for d in skill_out["dead_branch_candidates"]},
        )
        self.assertEqual(
            {d["name"] for d in maam_out["candidate_macro_set"]["dissolve_or_inline_candidates"]},
            {d["name"] for d in skill_out["unroll_inline_candidates"]},
        )
        # SharedMacro survives as macro in MAAM and appears in skill's shared_core_keepers.
        self.assertEqual(maam_out["candidate_macro_set"]["all_explicit_macro_names"], ["M.SharedMacro"])
        self.assertIn("M.SharedMacro", {d["name"] for d in skill_out["shared_core_keepers"]})

    def test_cli_mine_macros_runs_and_writes_output(self):
        corpus, planted, _ = build_monoid_planted_macro_corpus(radius=15, planted_values=[2, 4, 8], single_use_wrappers=4)
        with tempfile.TemporaryDirectory() as td:
            cpath = Path(td) / "corpus.json"
            out = Path(td) / "macros.json"
            raw = {
                "schema_version": 2,
                "corpus_id": corpus.corpus_id,
                "nodes": [
                    {
                        "name": n.name,
                        "kind": n.kind,
                        "domain": n.domain,
                        "signature": n.signature,
                        "body": n.body,
                        "signature_tokens": n.signature_tokens,
                        "body_tokens": n.body_tokens,
                    }
                    for n in corpus.nodes.values()
                ],
            }
            cpath.write_text(json.dumps(raw), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                rc = cli.main(["mine-macros", "--corpus", str(cpath), "--output", str(out)])
            self.assertEqual(rc, 0)
            res = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(set(res["candidate_macro_set"]["all_explicit_macro_names"]), planted)

    def test_cli_mine_macros_source_root_blocks_path_escape(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            outside = base / "OutsideSecret.lean"
            outside.write_text("@[simp] theorem escaped : True := trivial\n", encoding="utf-8")
            src_root = base / "src"
            src_root.mkdir()
            cpath = base / "corpus.json"
            out = base / "macros.json"
            cpath.write_text(json.dumps({
                "schema_version": 2,
                "corpus_id": "escape-check",
                "nodes": [
                    {"name": "p", "kind": "primitive"},
                    {
                        "name": "escaped",
                        "kind": "theorem",
                        "domain": str(base / "OutsideSecret"),
                        "signature": {"p": 1},
                        "body": {"p": 2},
                        "signature_tokens": 5,
                        "body_tokens": 2,
                    },
                    {
                        "name": "Goal",
                        "kind": "theorem",
                        "domain": "SafeMod",
                        "signature": {"p": 1},
                        "body": {"escaped": 1},
                        "signature_tokens": 4,
                        "body_tokens": 2,
                    },
                ],
            }), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                rc = cli.main([
                    "mine-macros", "--corpus", str(cpath),
                    "--root-target", "Goal", "--source-root", str(src_root),
                    "--output", str(out),
                ])
            self.assertEqual(rc, 0)
            res = json.loads(out.read_text(encoding="utf-8"))
            # OutsideSecret.lean outside `--source-root` must NOT have been read.
            self.assertEqual(res["candidate_macro_set"]["implicit_automation_macros_count"], 0)


if __name__ == "__main__":
    unittest.main()
