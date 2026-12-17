"""Independent unit and handoff tests for the standalone compress-lean-proofs skill."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = ROOT / "skills" / "compress-lean-proofs"
SCRIPTS_DIR = SKILL_DIR / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import _common
import compress_pipeline
import cone_analysis
import extract_shared
import local_rewrites
import pack_group_response
import tree_shake
import unroll_workbench
import verify_portfolio
from maam.precompression import compare_study
from maam.structural_cost import count_lean_module_tokens as maam_count_lean_module_tokens


class SkillIsolationAndLayoutTests(unittest.TestCase):
    def test_skill_scripts_have_zero_maam_imports(self):
        script_files = sorted(SCRIPTS_DIR.glob("*.py"))
        self.assertGreaterEqual(len(script_files), 6)
        for path in script_files:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotEqual(alias.name.split(".")[0], "maam", f"{path.name} imports maam")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotEqual(node.module.split(".")[0], "maam", f"{path.name} imports maam")

    def test_skill_metadata_and_workspace_discovery_exist(self):
        skill_md = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
        self.assertTrue(skill_md.startswith("---\n"))
        self.assertIn("name: compress-lean-proofs", skill_md)
        self.assertTrue((SKILL_DIR / "agents" / "openai.yaml").is_file())
        self.assertTrue((SKILL_DIR / "lean" / "VerifyEquiv.lean").is_file())
        self.assertTrue((SKILL_DIR / "lean" / "RefactorSites.lean").is_file())

        discovery = json.loads((ROOT / ".agents" / "skills.json").read_text(encoding="utf-8"))
        paths = [entry["path"] for entry in discovery.get("entries", [])]
        self.assertIn("skills", paths)


class LocalRewritesAndTreeShakeTests(unittest.TestCase):
    def test_splices_utf8_spans_and_rejects_overlaps(self):
        term = "by\n  -- λ\n  have h := True.intro\n  exact h"
        raw = term.encode("utf-8")
        site = {"start": raw.index(b"have "), "stop": raw.index(b"\n  exact")}
        self.assertEqual(
            local_rewrites.splice_bytes(term, [(site, "have h := trivial")]),
            "by\n  -- λ\n  have h := trivial\n  exact h",
        )
        with self.assertRaises(_common.CompressionError):
            local_rewrites.splice_bytes(term, [(site, ""), (site, "")])

    def test_compact_local_preserves_deep_indentation_and_drops_dead_have(self):
        term = (
            "by\n"
            "  cases h with\n"
            "  | inl x =>\n"
            "      have dead : True := True.intro\n"
            "      have keep : True := by\n"
            "        have step := True.intro\n"
            "        exact step\n"
            "      exact keep\n"
        )
        raw = term.encode("utf-8")
        dead_start = raw.index(b"have dead")
        dead_stop = raw.index(b"\n      have keep")
        keep_start = raw.index(b"have keep")
        keep_stop = raw.index(b"\n      exact keep")
        sites = [
            {"name": "dead", "start": dead_start, "stop": dead_stop, "live": False, "type": "True", "term": "trivial"},
            {
                "name": "keep",
                "start": keep_start,
                "stop": keep_stop,
                "live": True,
                "type": "True",
                "term": "True.intro\n-- line2",
            },
        ]
        compacted, ops = local_rewrites.compact_local(term, sites)
        self.assertNotIn("have dead", compacted)
        self.assertIn("\n        -- line2", compacted)
        self.assertEqual([op["kind"] for op in ops], ["delete_dead_have", "fold_have_term"])

    def test_deterministic_tactic_patterns_simpa_unwrap_and_intro_merge(self):
        src1 = (
            "theorem t1 (a b : Nat) (h : a = b) : b = a := by\n"
            "  have k := h.symm\n"
            "  rw [Nat.add_zero] at k\n"
            "  exact k\n"
        )
        out1, info1 = local_rewrites.apply_tactic_pattern(src1, "simpa_local_hypothesis")
        self.assertTrue(info1["matched"])
        self.assertIn("simpa only [Nat.add_zero] using (h.symm)", out1)

        src2 = "theorem t2 (P Q : Prop) : P -> Q -> P := by\n  intro hp\n  intro hq\n  exact hp\n"
        out2, ops2 = local_rewrites.apply_all_local_patterns(src2)
        self.assertIn("intro hp hq", out2)
        self.assertTrue(any(op["pattern"] == "merge_consecutive_intros" for op in ops2))

        src3 = "theorem t3 : True := by\n  exact trivial\n"
        out3, info3 = local_rewrites.apply_tactic_pattern(src3, "unwrap_single_exact")
        self.assertTrue(info3["matched"])
        self.assertEqual(out3, "theorem t3 : True := trivial\n")

    def test_tree_shake_prunes_dead_declarations_and_redundant_imports(self):
        src = (
            "import Base\n"
            "import UnusedMod\n\n"
            "theorem dead_aux : True := trivial\n\n"
            "theorem main_thm : True := trivial\n"
        )
        decls = [
            {
                "name": "dead_aux",
                "module": "ProofA",
                "kind": "theorem",
                "is_dead": True,
                "start_line": 4,
                "end_line": 4,
                "direct_dependencies": [],
            },
            {
                "name": "main_thm",
                "module": "ProofA",
                "kind": "theorem",
                "is_dead": False,
                "start_line": 6,
                "end_line": 6,
                "direct_dependencies": ["Base.foo"],
            },
        ]
        grouped = tree_shake.dead_declarations_by_module(
            decls, protected_modules={"Base"}, protected_names={"main_thm"}
        )
        self.assertIn("ProofA", grouped)
        pruned, log = tree_shake.prune_dead_declarations(src, grouped["ProofA"])
        self.assertNotIn("dead_aux", pruned)
        self.assertIn("main_thm", pruned)
        self.assertEqual(len(log), 1)

        redundant = tree_shake.candidate_redundant_imports(
            pruned,
            module_name="ProofA",
            declarations=decls,
            module_decl_map={"Base": {"Base.foo"}, "UnusedMod": {"UnusedMod.bar"}},
        )
        self.assertEqual(redundant, ["UnusedMod"])
        trimmed, ok = tree_shake.remove_import_line(pruned, "UnusedMod")
        self.assertTrue(ok)
        self.assertNotIn("import UnusedMod", trimmed)

    def test_parse_lean_diagnostics_extracts_unused_tactic_and_variable(self):
        diag = local_rewrites.parse_lean_diagnostics(
            "Mod.lean:12:4: warning: unused variable `x` [linter.unusedVariables]\n"
            "Mod.lean:18:2: warning: This tactic is never executed (unusedTactic)\n"
        )
        self.assertEqual(len(diag["unused_variables"]), 1)
        self.assertEqual(len(diag["unused_tactics"]), 1)


class SharedExtractionAndHandoffTests(unittest.TestCase):
    def test_arguments_match_types_and_reject_ambiguous_premises(self):
        anchor = {"binders": [{"index": 0, "key": "T"}, {"index": None, "key": "P"}]}
        target = {"support": ["Object"], "context": [{"name": "hp", "key": "P"}]}
        self.assertEqual(extract_shared.call_arguments(anchor, target), ["Object", "hp"])
        target["context"].append({"name": "hq", "key": "P"})
        self.assertIsNone(extract_shared.call_arguments(anchor, target))

    def test_apply_shared_prunes_dead_upstream_bindings_only_when_unused(self):
        proof = "by\n  have support := True.intro\n  have h : True := support\n  exact h"
        helper = {
            "name": "support",
            "start": 5,
            "stop": proof.index("\n  have h"),
            "in_body": False,
            "users": ["h"],
        }
        used = {
            "name": "h",
            "start": proof.index("have h"),
            "stop": proof.index("\n  exact"),
            "in_body": True,
            "users": [],
        }
        proposal = {
            "seed": ("Mod1", used),
            "body": " : True := True.intro",
            "calls": [("Mod1", used, []), ("Mod2", used, [])],
        }
        texts = {"Mod1": proof, "Mod2": proof, "Mod3": "True.intro"}
        catalog = {
            "Mod1": [helper, used],
            "Mod2": [{**helper, "users": ["h", "stillNeeded"]}, used],
        }
        changed, shared_src, uses, evidence = extract_shared.apply_shared(
            texts, catalog, [proposal], ["Base"], namespace="CompressedShared"
        )
        self.assertEqual(uses, ("Mod1", "Mod2"))
        self.assertIn("theorem shared_1 : True", shared_src)
        self.assertNotIn("have support", changed["Mod1"])
        self.assertIn("have support", changed["Mod2"])
        self.assertEqual(changed["Mod3"], texts["Mod3"])
        self.assertEqual(
            evidence["removed_bindings"],
            [{"item": "Mod1", "local_name": "support", "former_users": ["h"]}],
        )

    def test_pack_group_response_validates_fingerprints_and_budget(self):
        src = "theorem g : True := trivial\n"
        inner = {
            "sources": [{"module": "Base", "content": src, "sha256": pack_group_response.sha256(src.encode())}],
            "budget": {"max_proof_bytes": 2048},
        }
        req_body = {"targets": [{"id": "t1", "goal": "G1"}, {"id": "t2", "goal": "G2"}], "inner_request": inner}
        req = {**req_body, "request_sha256": pack_group_response.sha256(pack_group_response.canonical(req_body))}

        resp = pack_group_response.build_response(
            req,
            action="candidate",
            helpers="have reuse : True := trivial",
            proofs={"t1": "by exact reuse", "t2": "by exact reuse"},
            bridge="Both goals use the local helper.",
        )
        self.assertEqual(resp["action"], "candidate")

        with self.assertRaises(ValueError):
            pack_group_response.build_response(
                req, action="candidate", helpers="", proofs={"t1": "trivial"}, bridge="missing t2"
            )
        with self.assertRaises(ValueError):
            pack_group_response.build_response(
                {**req, "request_sha256": "0" * 64}, action="retain", reason="tampered"
            )

    def test_version_filtered_strategy_hints_gate_grind_by_lean_version(self):
        old_hints = {h["id"] for h in _common.strategy_hints_for_version({"semver": [4, 20, 0]})}
        new_hints = {h["id"] for h in _common.strategy_hints_for_version({"semver": [4, 28, 0]})}
        self.assertNotIn("grind_automation", old_hints)
        self.assertIn("grind_automation", new_hints)

    def test_export_study_handoff_consumed_directly_by_maam_precompression(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "run"
            (work / "baseline").mkdir(parents=True)
            (work / "compressed").mkdir(parents=True)
            base_src = b"def Goal : Prop := True\n"
            old_src = b"import Base\ntheorem solve : Goal := by\n  have u : True := trivial\n  exact u\n"
            new_src = b"import Base\ntheorem solve : Goal := trivial\n"
            (work / "baseline" / "Base.lean").write_bytes(base_src)
            (work / "baseline" / "Proof.lean").write_bytes(old_src)
            (work / "compressed" / "Base.lean").write_bytes(base_src)
            (work / "compressed" / "Proof.lean").write_bytes(new_src)

            receipt = {
                "schema_version": 1,
                "skill": "compress-lean-proofs",
                "skill_version": _common.SKILL_VERSION,
                "study_id": "handoff-smoke",
                "status": "compressed_verified",
                "background_modules": ["Base"],
                "targets": ["solve"],
                "selected_route": "tier1-local",
                "selected_audited_modules": ["Proof"],
                "attempts": {"baseline": {"audited_modules": ["Proof"]}},
                "baseline_files": {
                    "Base": {"path": "Base.lean", "sha256": _common.sha256_bytes(base_src)},
                    "Proof": {"path": "Proof.lean", "sha256": _common.sha256_bytes(old_src)},
                },
                "compressed_files": {
                    "Base": {"path": "Base.lean", "sha256": _common.sha256_bytes(base_src)},
                    "Proof": {"path": "Proof.lean", "sha256": _common.sha256_bytes(new_src)},
                },
            }
            receipt_path = _common.write_json(work / "compression-receipt.json", receipt)
            study_dir = Path(td) / "study"
            compress_pipeline.export_maam_study(receipt_path, study_dir)

            # Pipeline 2 (MAAM read-only evaluator) consumes the exported study directly.
            report = compare_study(study_dir / "study.json")
            self.assertEqual(report["status"], "measured_source_portfolios")
            self.assertEqual(report["primary_metric"], "module_lean_syntax_tokens")
            tok = report["metrics"]["module_lean_syntax_tokens"]["optional_adoption"]["selected"]
            self.assertGreater(tok["historical"]["cost"], tok["prepared"]["cost"])
            self.assertGreater(
                report["metrics"]["module_lean_syntax_tokens"]["optional_adoption"]["attribution"]["old_tool_preparation_saving"],
                0,
            )

    def test_export_study_handles_empty_background_and_keeps_prepared_shared_separate(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "run"
            (work / "baseline").mkdir(parents=True)
            (work / "compressed").mkdir(parents=True)
            old_src = b"theorem solve : True := by\n  exact trivial\n"
            shared_src = b"theorem shared_1 : True := trivial\n"
            new_src = b"import CompressedShared\ntheorem solve : True := shared_1\n"
            (work / "baseline" / "Solo.lean").write_bytes(old_src)
            (work / "compressed" / "CompressedShared.lean").write_bytes(shared_src)
            (work / "compressed" / "Solo.lean").write_bytes(new_src)

            receipt = {
                "schema_version": 1,
                "skill": "compress-lean-proofs",
                "skill_version": _common.SKILL_VERSION,
                "study_id": "solo-no-bg",
                "status": "compressed_verified",
                "background_modules": [],
                "targets": ["solve"],
                "selected_route": "tier2-shared-1",
                "selected_audited_modules": ["CompressedShared", "Solo"],
                "attempts": {"baseline": {"audited_modules": ["Solo"]}},
                "baseline_files": {"Solo": {"path": "Solo.lean", "sha256": _common.sha256_bytes(old_src)}},
                "compressed_files": {
                    "CompressedShared": {"path": "CompressedShared.lean", "sha256": _common.sha256_bytes(shared_src)},
                    "Solo": {"path": "Solo.lean", "sha256": _common.sha256_bytes(new_src)},
                },
            }
            receipt_path = _common.write_json(work / "compression-receipt.json", receipt)
            study_dir = Path(td) / "study"
            study = compress_pipeline.export_maam_study(receipt_path, study_dir)
            self.assertEqual(study["background_modules"], ["BackgroundPlaceholder"])
            self.assertEqual(study["candidate"]["modules"], ["CandidatePlaceholder"])
            report = compare_study(study_dir / "study.json")
            self.assertEqual(report["status"], "measured_source_portfolios")

    def test_modular_mode_rejects_bloated_shared_route_over_baseline(self):
        baseline = {"metrics": {"source_tokens": 100, "source_utf8_bytes": 400, "expr_nodes": 50, "compile_seconds": 1.0}}
        bloated_shared = {
            "verified_shared_reused": True,
            "metrics": {"source_tokens": 180, "source_utf8_bytes": 700, "expr_nodes": 80, "compile_seconds": 1.0},
        }
        good_shared = {
            "verified_shared_reused": True,
            "metrics": {"source_tokens": 95, "source_utf8_bytes": 380, "expr_nodes": 48, "compile_seconds": 1.0},
        }
        self.assertLess(
            compress_pipeline._select_key(baseline, "modular", baseline_tokens=100),
            compress_pipeline._select_key(bloated_shared, "modular", baseline_tokens=100),
        )
        self.assertLess(
            compress_pipeline._select_key(good_shared, "modular", baseline_tokens=100),
            compress_pipeline._select_key(baseline, "modular", baseline_tokens=100),
        )

    def test_extract_try_this_term_supports_lean424_and_lean428_formats(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            (d / "cmd-01.stdout").write_text("info: Try this:\n  [apply] exact CompressedShared.shared_1 a b\n")
            self.assertEqual(compress_pipeline._extract_try_this_term(d), "CompressedShared.shared_1 a b")
            (d / "cmd-01.stdout").write_text("Try this:\n  exact\n          fun x => foo x\n")
            self.assertEqual(compress_pipeline._extract_try_this_term(d), "fun x => foo x")
            (d / "cmd-01.stdout").write_text("info: Try this: exact foo x y\n")
            self.assertEqual(compress_pipeline._extract_try_this_term(d), "foo x y")

    def test_lake_auto_detection_srcdir_manifest_path_deps_and_caching(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dep = root / "SiblingLib"
            (dep / ".lake/build/lib/lean").mkdir(parents=True)
            proj = root / "AppProj"
            (proj / "src/App").mkdir(parents=True)
            (proj / ".lake/build/lib/lean").mkdir(parents=True)
            (proj / "vendor_pkgs/Extra/.lake/build/lib/lean").mkdir(parents=True)
            (proj / "lakefile.toml").write_text('name = "App"\nsrcDir = "src"\n', encoding="utf-8")
            (proj / "lake-manifest.json").write_text(
                json.dumps({
                    "version": "1.1.0",
                    "packagesDir": "vendor_pkgs",
                    "packages": [{"type": "path", "name": "SiblingLib", "dir": "../SiblingLib"}],
                }),
                encoding="utf-8",
            )
            (proj / "src/App/Main.lean").write_text("theorem ok : True := trivial\n", encoding="utf-8")

            # Passing nested src/App discovers parent Lake root and srcDir automatically.
            self.assertEqual(_common.find_lake_root(proj / "src/App"), proj.resolve())
            src_dirs = _common.detect_lake_src_dirs(proj)
            self.assertIn((proj / "src").resolve(), src_dirs)
            loaded = compress_pipeline.load_project_sources(proj, ["App.Main"])
            self.assertIn("App.Main", loaded)

            paths = _common.detect_lake_search_paths(proj, use_lake_env=False)
            self.assertIn(str((proj / ".lake/build/lib/lean").resolve()), paths)
            self.assertIn(str((proj / "vendor_pkgs/Extra/.lake/build/lib/lean").resolve()), paths)
            self.assertIn(str((dep / ".lake/build/lib/lean").resolve()), paths)

    def test_replace_theorem_proof_with_grind_rewrites_verbose_body_and_preserves_neighbors(self):
        src = (
            "namespace Demo\n"
            "theorem verbose_eq (a b c : Nat) (h1 : a = b) (h2 : b = c) : a = c := by\n"
            "  have s1 : a = b := h1\n"
            "  have s2 : b = c := h2\n"
            "  exact Eq.trans s1 s2\n\n"
            "theorem untouched : True := trivial\n"
            "end Demo\n"
        )
        updated, info = local_rewrites.replace_theorem_proof_with_grind(src, "Demo.verbose_eq")
        self.assertTrue(info["matched"])
        self.assertIn("theorem verbose_eq (a b c : Nat) (h1 : a = b) (h2 : b = c) : a = c := by grind\n", updated)
        self.assertIn("theorem untouched : True := trivial\n", updated)
        # Re-applying to an already `by grind` theorem is a no-op.
        again, info2 = local_rewrites.replace_theorem_proof_with_grind(updated, "Demo.verbose_eq")
        self.assertFalse(info2["matched"])
        self.assertEqual(again, updated)

    def test_symlink_prebuilt_siblings_exposes_only_non_source_oleans(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            lake_lib = root / "lake_lib"
            (lake_lib / "MyLib").mkdir(parents=True)
            (lake_lib / "MyLib" / "Prebuilt.olean").write_bytes(b"prebuilt")
            (lake_lib / "MyLib" / "Target.olean").write_bytes(b"stale-target")
            (lake_lib / "OtherLib").mkdir(parents=True)
            (lake_lib / "OtherLib" / "Keep.olean").write_bytes(b"other")

            artifact = root / "artifact"
            (artifact / "MyLib").mkdir(parents=True)
            verify_portfolio._symlink_prebuilt_siblings(artifact, [str(lake_lib)], {"MyLib.Target"})

            self.assertTrue((artifact / "MyLib" / "Prebuilt.olean").is_symlink())
            self.assertFalse((artifact / "MyLib" / "Target.olean").exists())
            self.assertFalse((artifact / "OtherLib" / "Keep.olean").exists())

    def test_local_rewrites_handles_block_comments_docstrings_and_strings(self):
        src = (
            "/- Copyright header with nested /- block -/ comment\n"
            "  := by\n"
            "    exact fake_inside_comment\n"
            "-/\n"
            "module\n"
            "public import Mathlib.Data.List.Basic\n\n"
            "/-- Docstring mentioning \"quoted string\" -/\n"
            "public theorem demo_unwrap (n : Nat) : n = n := by\n"
            "  exact rfl\n\n"
            "public theorem demo_simpa (a b : Nat) (h_eq : a = b) (h_proof : b = b) : a = b := by\n"
            "  have h_local := h_proof\n"
            "  rw [h_eq] at h_local\n"
            "  exact h_local\n"
        )
        updated, applied = local_rewrites.apply_all_local_patterns(src)
        self.assertGreaterEqual(len(applied), 2)
        self.assertIn("exact fake_inside_comment", updated)
        self.assertIn("public theorem demo_unwrap (n : Nat) : n = n := rfl", updated)
        self.assertIn("simpa only [h_eq] using (h_proof)", updated)

    def test_lean_436_module_system_imports_append_and_public_theorem_grind(self):
        src = (
            "/- License -/\n"
            "module\n\n"
            "public meta import Lean\n"
            "public import Mathlib.Data.Set.Basic\n"
            "import all Foo.Internal\n\n"
            "public theorem verbose_pub (a b c : Nat) (h1 : a = b) (h2 : b = c) : a = c := by\n"
            "  have s1 : a = b := h1\n"
            "  have s2 : b = c := h2\n"
            "  exact Eq.trans s1 s2\n"
        )
        self.assertEqual(
            _common.scan_imports(src),
            ["Lean", "Mathlib.Data.Set.Basic", "Foo.Internal"],
        )
        appended = compress_pipeline._append_import(src, "CompressedShared")
        self.assertLess(appended.index("module\n"), appended.index("import CompressedShared\n"))
        self.assertLess(appended.index("import all Foo.Internal\n"), appended.index("import CompressedShared\n"))
        removed, ok = tree_shake.remove_import_line(appended, "Lean")
        self.assertTrue(ok)
        self.assertNotIn("public meta import Lean", removed)
        grind_src, info = local_rewrites.replace_theorem_proof_with_grind(src, "verbose_pub")
        self.assertTrue(info["matched"])
        self.assertIn("public theorem verbose_pub (a b c : Nat) (h1 : a = b) (h2 : b = c) : a = c := by grind", grind_src)

    def test_local_rewrites_respects_100_char_line_limit_and_import_blank_collapse(self):
        long_sig = (
            "theorem long_signature_name_for_mathlib_style_lint (a b c : Nat) (h1 : a = b) : a = b := by\n"
            "  exact Eq.trans h1 rfl\n"
        )
        unwrapped, info = local_rewrites.apply_tactic_pattern(long_sig, "unwrap_single_exact")
        self.assertTrue(info["matched"])
        self.assertTrue(all(len(line) <= 100 for line in unwrapped.splitlines()))
        self.assertIn(":=\n  Eq.trans h1 rfl\n", unwrapped)

        import_src = "module\n\npublic import A\n\nimport B\n\n/-! doc -/\n"
        trimmed, removed = tree_shake.remove_import_line(import_src, "B")
        self.assertTrue(removed)
        self.assertNotIn("\n\n\n", trimmed)

    def test_cone_analysis_roles_weaken_unroll_bypass_and_slice_md(self):
        src = (
            "def Carrier (n : Nat) : Nat := n\n"
            "structure Box where\n  used : True\n  junk : True\n"
            "theorem pair_thm : True ∧ True := ⟨trivial, trivial⟩\n"
            "theorem iff_thm : True ↔ True := Iff.rfl\n"
            "theorem wrap : True := pair_thm.1\n"
            "theorem dead_one : True := trivial\n"
            "theorem root_goal : Carrier 0 = 0 := rfl\n"
        ).encode("utf-8")
        audit = {
            "targets": [{"name": "root_goal", "module": "M", "type_pretty": "Carrier 0 = 0", "signature_expr_nodes": 5, "proof_expr_nodes": 50}],
            "declarations": [
                {"name": "Carrier", "display_name": "Carrier", "module": "M", "kind": "definition", "role": "statement_pinned", "is_dead": False, "expr_nodes": 10, "signature_expr_nodes": 4, "value_expr_nodes": 6, "return_shape": "other", "used_projections": ["whole"], "structure_fields": [], "unused_structure_fields": [], "direct_dependencies": [], "start_line": 1, "end_line": 1},
                {"name": "Box", "display_name": "Box", "module": "M", "kind": "inductive", "role": "open_intermediate", "is_dead": False, "expr_nodes": 12, "signature_expr_nodes": 12, "value_expr_nodes": 0, "return_shape": "other", "used_projections": ["whole"], "structure_fields": ["used", "junk"], "unused_structure_fields": ["junk"], "direct_dependencies": [], "start_line": 2, "end_line": 4},
                {"name": "pair_thm", "display_name": "pair_thm", "module": "M", "kind": "theorem", "role": "open_intermediate", "is_dead": False, "expr_nodes": 160, "signature_expr_nodes": 10, "value_expr_nodes": 150, "return_shape": "and", "used_projections": ["left"], "structure_fields": [], "unused_structure_fields": [], "direct_dependencies": [], "start_line": 5, "end_line": 5},
                {"name": "iff_thm", "display_name": "iff_thm", "module": "M", "kind": "theorem", "role": "open_intermediate", "is_dead": False, "expr_nodes": 40, "signature_expr_nodes": 8, "value_expr_nodes": 32, "return_shape": "iff", "used_projections": ["mp"], "structure_fields": [], "unused_structure_fields": [], "direct_dependencies": [], "start_line": 6, "end_line": 6},
                {"name": "wrap", "display_name": "wrap", "module": "M", "kind": "theorem", "role": "open_intermediate", "is_dead": False, "expr_nodes": 80, "signature_expr_nodes": 5, "value_expr_nodes": 75, "return_shape": "other", "used_projections": ["whole"], "structure_fields": [], "unused_structure_fields": [], "direct_dependencies": ["pair_thm"], "start_line": 7, "end_line": 7},
                {"name": "dead_one", "display_name": "dead_one", "module": "M", "kind": "theorem", "role": "dead", "is_dead": True, "expr_nodes": 15, "signature_expr_nodes": 5, "value_expr_nodes": 10, "return_shape": "other", "used_projections": [], "structure_fields": [], "unused_structure_fields": [], "direct_dependencies": [], "start_line": 8, "end_line": 8},
                {"name": "root_goal", "display_name": "root_goal", "module": "M", "kind": "theorem", "role": "root_target", "is_dead": False, "expr_nodes": 55, "signature_expr_nodes": 5, "value_expr_nodes": 50, "return_shape": "other", "used_projections": [], "structure_fields": [], "unused_structure_fields": [], "direct_dependencies": ["Carrier", "Box", "wrap", "iff_thm"], "start_line": 9, "end_line": 9},
            ],
        }
        cone = cone_analysis.analyze_local_cone(audit, {"M": src})
        self.assertEqual(cone["summary"]["dead_count"], 1)
        self.assertEqual(cone["summary"]["weaken_interface_count"], 3)
        weaken_kinds = {w["weaken_kind"] for w in cone["weaken_interface_candidates"]}
        self.assertEqual(
            weaken_kinds,
            {"drop_unused_right_conjunct", "weaken_iff_to_forward_implication", "prune_unused_structure_fields"},
        )
        bypass_names = [b["display_name"] for b in cone["bypass_bottleneck_candidates"]]
        self.assertIn("wrap", bypass_names)
        md = cone_analysis.render_unroll_slice_md(cone, {"M": src})
        self.assertIn("Frozen Root Contract", md)
        self.assertIn("drop_unused_right_conjunct", md)
        self.assertIn("prune_unused_structure_fields", md)

    def test_diff_refactor_ledger_and_guided_grind_helpers(self):
        before_audit = {
            "all_goals_preserved": True,
            "axioms": {"clean_kernel_axioms": True},
            "sources": [{"module": "M", "source_tokens": 100, "expr_nodes": 300}],
            "declarations": [
                {"name": "dead_h", "display_name": "dead_h", "module": "M", "kind": "theorem", "role": "dead", "is_dead": True, "type_key": "T1", "expr_nodes": 20, "value_expr_nodes": 10, "return_shape": "other", "structure_fields": [], "direct_dependencies": [], "start_line": 1, "end_line": 2},
                {"name": "wrap_h", "display_name": "wrap_h", "module": "M", "kind": "theorem", "role": "open_intermediate", "is_dead": False, "type_key": "T2", "expr_nodes": 80, "value_expr_nodes": 60, "return_shape": "other", "structure_fields": [], "direct_dependencies": [], "start_line": 3, "end_line": 6},
                {"name": "pair_h", "display_name": "pair_h", "module": "M", "kind": "theorem", "role": "open_intermediate", "is_dead": False, "type_key": "P_AND_Q", "expr_nodes": 90, "value_expr_nodes": 70, "return_shape": "and", "structure_fields": [], "direct_dependencies": [], "start_line": 7, "end_line": 10},
                {"name": "goal", "display_name": "goal", "module": "M", "kind": "theorem", "role": "root_target", "is_dead": False, "type_key": "G", "expr_nodes": 110, "value_expr_nodes": 90, "return_shape": "other", "structure_fields": [], "direct_dependencies": ["wrap_h", "pair_h"], "start_line": 11, "end_line": 15},
            ],
        }
        after_audit = {
            "all_goals_preserved": True,
            "axioms": {"clean_kernel_axioms": True},
            "sources": [{"module": "M", "source_tokens": 45, "expr_nodes": 120}],
            "declarations": [
                {"name": "pair_h", "display_name": "pair_h", "module": "M", "kind": "theorem", "role": "open_intermediate", "is_dead": False, "type_key": "P_ONLY", "expr_nodes": 40, "value_expr_nodes": 30, "return_shape": "other", "structure_fields": [], "direct_dependencies": [], "start_line": 1, "end_line": 2},
                {"name": "clean_helper", "display_name": "clean_helper", "module": "M", "kind": "theorem", "role": "open_intermediate", "is_dead": False, "type_key": "H", "expr_nodes": 30, "value_expr_nodes": 20, "return_shape": "other", "structure_fields": [], "direct_dependencies": [], "start_line": 3, "end_line": 4},
                {"name": "goal", "display_name": "goal", "module": "M", "kind": "theorem", "role": "root_target", "is_dead": False, "type_key": "G", "expr_nodes": 50, "value_expr_nodes": 30, "return_shape": "other", "structure_fields": [], "direct_dependencies": ["pair_h", "clean_helper"], "start_line": 5, "end_line": 7},
            ],
        }
        ledger = cone_analysis.diff_refactor_ledger(
            before_audit,
            after_audit,
            {"M": b"import Unused\nimport Used\n-- before\n"},
            {"M": b"import Used\n-- after\n"},
            audited_modules=["M"],
        )
        self.assertEqual([d["name"] for d in ledger["deleted_dead_declarations"]], ["dead_h"])
        self.assertEqual([d["name"] for d in ledger["inlined_or_bypassed_intermediates"]], ["wrap_h"])
        self.assertEqual([d["name"] for d in ledger["weakened_or_retyped_intermediates"]], ["pair_h"])
        self.assertEqual([d["name"] for d in ledger["introduced_helpers"]], ["clean_helper"])
        self.assertEqual(ledger["dropped_imports"], {"M": ["Unused"]})

        hdr = "theorem dist (htriangle : ∀ x y z, d x z ≤ d x y + d y z) (hsymm : ∀ x y, d x y = d y x) (h : 1 ≤ 2) :"
        self.assertEqual(local_rewrites.extract_universal_hyp_binders(hdr), ["htriangle", "hsymm"])

    def test_strip_lean_comments_docstring_count_and_fast_check(self):
        src = (
            "/-! Module doc with /- nested -/ comment -/\n"
            "/-- Public doc one -/\n"
            "def msg : String := \"-- not a comment /-- neither -/\"\n"
            "/-- Public doc two -/\n"
            "theorem ok : True := by -- trailing comment\n"
            "  trivial\n"
        )
        stripped = _common.strip_lean_comments(src)
        self.assertIn('def msg : String := "-- not a comment /-- neither -/"', stripped)
        self.assertNotIn("Module doc", stripped)
        self.assertNotIn("Public doc", stripped)
        self.assertNotIn("trailing comment", stripped)
        self.assertEqual(_common.count_docstrings(src), 2)

        # Verify diff_refactor_ledger catches dropped docstrings and reports code-only sizes.
        before_audit = {
            "all_goals_preserved": True,
            "axioms": {"clean_kernel_axioms": True},
            "sources": [{"module": "M", "source_tokens": 20, "expr_nodes": 30}],
            "declarations": [],
        }
        after_audit = {
            "all_goals_preserved": True,
            "axioms": {"clean_kernel_axioms": True},
            "sources": [{"module": "M", "source_tokens": 20, "expr_nodes": 30}],
            "declarations": [],
        }
        ledger = cone_analysis.diff_refactor_ledger(
            before_audit,
            after_audit,
            {"M": src.encode("utf-8")},
            {"M": stripped.encode("utf-8")},
            audited_modules=["M"],
        )
        self.assertEqual(ledger["delta"]["docstrings_before"], 2)
        self.assertEqual(ledger["delta"]["docstrings_after"], 0)
        self.assertEqual(ledger["delta"]["docstrings_dropped"], 2)
        self.assertEqual(ledger["delta"]["code_only_utf8_bytes_saved"], 0)

        # Real fast check on a minimal Lean module (and error detection on broken proof).
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            (proj / "Quick.lean").write_text(
                "/-- Doc -/\ntheorem ok : 1 + 1 = 2 := rfl\n", encoding="utf-8"
            )
            ok_res = verify_portfolio.check_modules(
                {"Quick": (proj / "Quick.lean").read_bytes()},
                audited_modules=["Quick"],
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(ok_res["status"], "ok")
            self.assertEqual(ok_res["metrics"]["docstring_count"], 1)
            self.assertGreater(ok_res["metrics"]["code_only_utf8_bytes"], 0)

            bad_res = verify_portfolio.check_modules(
                {"Quick": b"theorem broken : 1 = 2 := rfl\n"},
                audited_modules=["Quick"],
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(bad_res["status"], "failed")
            self.assertIn("error", bad_res)

    def test_dissolvable_clusters_mechanical_unroll_and_lake_options(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "proj"
            proj.mkdir()
            (proj / "lakefile.toml").write_text(
                'name = "Demo"\n[leanOptions]\nautoImplicit = false\nweak.linter.mathlibStandardSet = true\n',
                encoding="utf-8",
            )
            opts = _common.detect_lake_lean_options(proj)
            self.assertIn("-DautoImplicit=false", opts)
            self.assertIn("-Dweak.linter.mathlibStandardSet=true", opts)

            # Build a real Lean module with:
            # 1) dead declaration (`dead_unused`)
            # 2) dissolvable internal def layer (`myBox`, `myBox_val`, `myBox_pos`)
            # 3) single-caller proof lemma (`step_inc`) eligible for mechanical inlining
            mod_src = (
                "def dead_unused (n : Nat) : Nat := n + 99\n\n"
                "def myBox (n : Nat) : Nat := n + 1\n\n"
                "theorem myBox_val (n : Nat) : myBox n = n + 1 := rfl\n\n"
                "theorem myBox_pos (n : Nat) : 0 < myBox n := by\n"
                "  rw [myBox_val]\n"
                "  exact Nat.succ_pos n\n\n"
                "theorem step_inc (n : Nat) : n + 1 = Nat.succ n := by\n"
                "  rfl\n\n"
                "theorem final_goal (n : Nat) : 0 < Nat.succ n := by\n"
                "  have h1 : 0 < myBox n := myBox_pos n\n"
                "  rw [myBox_val, step_inc] at h1\n"
                "  exact h1\n"
            )
            (proj / "ClusterDemo.lean").write_text(mod_src, encoding="utf-8")
            # Remove lakefile.toml before standalone analyze so lake env isn't needed.
            (proj / "lakefile.toml").unlink()

            an_dir = Path(td) / "analyze"
            report = compress_pipeline.analyze_local_portfolio(
                {"ClusterDemo": mod_src.encode("utf-8")},
                audited_modules=["ClusterDemo"],
                targets=[{"name": "final_goal"}],
                workdir=an_dir,
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(report["status"], "analyzed")
            cone = _common.read_json(an_dir / "cone-analysis.json")
            clusters = cone["dissolvable_abstraction_clusters"]
            self.assertTrue(clusters)
            c1 = clusters[0]
            self.assertEqual(c1["id"], "C1")
            self.assertEqual(c1["kind"], "def_layer")
            self.assertIn("myBox", c1["internal_defs"])
            self.assertIn("myBox_val", c1["member_display_names"])
            self.assertIn("myBox_pos", c1["member_display_names"])
            # Crucially, `myBox` must NEVER be misclassified into shared_core_keepers!
            keeper_names = [k["display_name"] for k in cone["shared_core_keepers"]]
            self.assertNotIn("myBox", keeper_names)

            # Mechanical pre-unroll: prunes `dead_unused` AND inlines `step_inc` into `final_goal`!
            unroll_dir = Path(td) / "unroll_inline"
            urep = unroll_workbench.mechanical_pre_unroll(
                an_dir,
                unroll_dir,
                project_root=proj,
                use_lake_env=False,
                prune_imports=False,
            )
            self.assertEqual(urep["status"], "unrolled")
            self.assertIn("dead_unused", urep["deleted_dead_by_module"].get("ClusterDemo", []))
            inlined_names = [x["name"] for x in urep["inlined_declarations"]]
            self.assertIn("step_inc", inlined_names)
            unrolled_src = (unroll_dir / "unrolled" / "ClusterDemo.lean").read_text(encoding="utf-8")
            self.assertNotIn("dead_unused", unrolled_src)
            self.assertIn("have step_inc", unrolled_src)

            # Cluster workbench: generates concise brief + physically excised sketch!
            cl_dir = Path(td) / "cluster_c1"
            crep = unroll_workbench.materialize_cluster_workbench(an_dir, cl_dir, cluster_id="C1")
            brief_txt = Path(crep["brief_md"]).read_text(encoding="utf-8")
            self.assertIn("Cluster `C1`", brief_txt)
            self.assertIn("final_goal", brief_txt)
            sketch_txt = Path(crep["sketch_files"]["ClusterDemo"]).read_text(encoding="utf-8")
            self.assertIn("EXCISED from C1", sketch_txt)
            self.assertNotIn("dead_unused", sketch_txt)

    def test_cleanroom_extraction_deanchoring_and_mechanical_splice(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "proj"
            proj.mkdir()
            # Module with a 3-declaration proof_bottleneck_cluster (exit_thm dominates helper_a + helper_b).
            mod_src = (
                "namespace CleanDemo\n\n"
                "/-- Pinned helper def -/\n"
                "def twice (n : Nat) : Nat := n + n\n\n"
                "private theorem helper_a (n : Nat) : n + 0 = n := Nat.add_zero n\n\n"
                "private theorem helper_b (n : Nat) : n + n = n + (n + 0) := by\n"
                "  rw [helper_a]\n\n"
                "/-- Exit theorem of C1 -/\n"
                "theorem exit_thm (n : Nat) : twice n = n + n := by\n"
                "  have h := helper_b n\n"
                "  rw [helper_a] at h\n"
                "  exact h\n\n"
                "theorem root_goal (n : Nat) : twice n = n + n := exit_thm n\n\n"
                "end CleanDemo\n"
            )
            (proj / "CleanDemo.lean").write_text(mod_src, encoding="utf-8")
            an_dir = Path(td) / "an"
            compress_pipeline.analyze_local_portfolio(
                {"CleanDemo": mod_src.encode("utf-8")},
                audited_modules=["CleanDemo"],
                targets=[{"name": "CleanDemo.root_goal"}],
                workdir=an_dir,
                project_root=proj,
                use_lake_env=False,
            )
            cone = _common.read_json(an_dir / "cone-analysis.json")
            c_id = cone["dissolvable_abstraction_clusters"][0]["id"]

            # 1. Extract Clean-Room challenge: MUST have ZERO trace of helper_a / helper_b!
            cr_dir = Path(td) / "cr"
            manifest = unroll_workbench.materialize_cleanroom_challenge(an_dir, cr_dir, cluster_id=c_id)
            cr_file = Path(manifest["cleanroom_file"])
            cr_txt = cr_file.read_text(encoding="utf-8")
            self.assertIn("def twice", cr_txt)
            self.assertIn("theorem exit_thm", cr_txt)
            self.assertIn("sorry", cr_txt)
            self.assertNotIn("helper_a", cr_txt)
            self.assertNotIn("helper_b", cr_txt)
            self.assertNotIn("root_goal", cr_txt)
            task_txt = Path(manifest["task_md"]).read_text(encoding="utf-8")
            self.assertNotIn("helper_a", task_txt)
            self.assertNotIn("helper_b", task_txt)

            # 2. Simulate fresh clean-room solver replacing `sorry` with a 1-line direct proof!
            solved_txt = cr_txt.replace(":= by\n  sorry", ":= rfl")
            cr_file.write_text(solved_txt, encoding="utf-8")
            cr_ver = compress_pipeline.verify_against_challenge(
                Path(manifest["cleanroom_challenge"]),
                Path(manifest["cleanroom_root"]),
                Path(td) / "cr_verify",
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(cr_ver["status"], "verified")

            # 3. Mechanically splice back into full module and verify root_goal!
            sp_dir = Path(td) / "spliced"
            srep = unroll_workbench.splice_cleanroom_solution(
                cr_dir / "splice-manifest.json",
                Path(manifest["cleanroom_root"]),
                an_dir / "baseline",
                sp_dir,
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(srep["status"], "spliced")
            spliced_src = Path(srep["spliced_file"]).read_text(encoding="utf-8")
            self.assertNotIn("helper_a", spliced_src)
            self.assertNotIn("helper_b", spliced_src)

            full_ver = compress_pipeline.verify_against_challenge(
                an_dir / "challenge.json",
                Path(srep["spliced_root"]),
                Path(td) / "full_verify",
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(full_ver["status"], "verified")
            self.assertTrue(full_ver["refactor_ledger"]["root_targets_preserved"])
            bypassed = [x["name"] for x in full_ver["refactor_ledger"]["inlined_or_bypassed_intermediates"]]
            self.assertIn("CleanDemo.helper_a", bypassed)
            self.assertIn("CleanDemo.helper_b", bypassed)

    def test_v042_structural_token_and_alpha_dag_alignment_with_maam(self):
        rich_src = (
            "/- outer /- nested -/ comment -/\n"
            "module\n"
            "public import Init\n"
            "import Std\n"
            "/-! Module header doc -/\n"
            "variable (n : Nat)\n"
            "local infix:50 \" ≋ \" => fun (a b : Nat) => a = b\n"
            "/-- Decl docstring -/\n"
            "def «weird name» (x : Nat) : String := s!\"val={x + 1}\" ++ r#\"raw\"#\n"
            "theorem t : n ≋ n := rfl\n"
        )
        self.assertEqual(
            _common.count_lean_module_tokens(rich_src),
            maam_count_lean_module_tokens(rich_src),
        )

        base_src = (
            "import Init\n"
            "theorem add_id (x y : Nat) : x + y = x + y := by\n"
            "  have h : x + y = x + y := rfl\n"
            "  exact h\n"
        )
        alpha_src = (
            "import Init\n"
            "theorem add_id (veryLongFirstBinder veryLongSecondBinder : Nat) : "
            "veryLongFirstBinder + veryLongSecondBinder = veryLongFirstBinder + veryLongSecondBinder := by\n"
            "  have veryLongLocalHypothesis : "
            "veryLongFirstBinder + veryLongSecondBinder = veryLongFirstBinder + veryLongSecondBinder := rfl\n"
            "  exact veryLongLocalHypothesis\n"
        )
        comment_src = (
            "/- outer /- nested -/ comment -/\n"
            "import Init\n"
            "/-! Module doc -/\n"
            "-- Line comment\n"
            "/-- Docstring -/\n"
            "theorem   add_id  (x y : Nat) : x + y = x + y := by\n"
            "  have h : x + y = x + y := rfl\n"
            "  exact h\n"
        )
        notation_src = (
            "import Init\n"
            "variable (x y : Nat)\n"
            "local infix:50 \" ≋ \" => fun (a b : Nat) => a + b = a + b\n"
            "theorem add_id : x ≋ y := by\n"
            "  have h : x ≋ y := rfl\n"
            "  exact h\n"
        )
        results = {}
        for label, src in (
            ("base", base_src),
            ("alpha", alpha_src),
            ("comment", comment_src),
            ("notation", notation_src),
        ):
            with tempfile.TemporaryDirectory() as td:
                proj = Path(td)
                targets = [{"name": "add_id"}] if label != "notation" else [{"name": "add_id"}]
                res = verify_portfolio.verify_modules(
                    {"StructMod": src.encode("utf-8")},
                    audited_modules=["StructMod"],
                    targets=targets,
                    artifact_dir=proj / "ver",
                    project_root=proj,
                    use_lake_env=False,
                )
                self.assertEqual(res["status"], "verified", msg=f"{label}: {res}")
                results[label] = res["metrics"]

        b = results["base"]
        for eq_label in ("alpha", "comment"):
            self.assertEqual(results[eq_label]["module_lean_syntax_tokens"], b["module_lean_syntax_tokens"])
            self.assertEqual(results[eq_label]["kernel_code_tokens"], b["kernel_code_tokens"])
            self.assertEqual(results[eq_label]["alpha_kernel_dag_nodes"], b["alpha_kernel_dag_nodes"])
            self.assertEqual(results[eq_label]["expr_nodes"], b["expr_nodes"])
        self.assertGreaterEqual(results["notation"]["module_lean_syntax_tokens"], b["module_lean_syntax_tokens"])

        with tempfile.TemporaryDirectory() as td:
            proj = Path(td)
            nd_src = b"import Init\ntheorem nd_ok : 1 + 1 = 2 := by native_decide\n"
            rej = verify_portfolio.verify_modules(
                {"NdMod": nd_src},
                audited_modules=["NdMod"],
                targets=[{"name": "nd_ok"}],
                artifact_dir=proj / "nd_ver",
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(rej["status"], "rejected")
            self.assertTrue(
                "Lean.ofReduceBool" in rej["failure"] or "Lean.trustCompiler" in rej["failure"],
                msg=rej["failure"],
            )

    def test_v042_implicit_automation_macro_protection_and_compression_debt(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "proj"
            proj.mkdir()
            mod_src = (
                "def addLeft (a b : Nat) : Nat := a + b\n\n"
                "@[simp]\n"
                "theorem helper_simp (n : Nat) : addLeft 0 n = n := Nat.zero_add n\n\n"
                "class HasTag (α : Type) where\n"
                "  tag : α → Nat\n\n"
                "instance instHasTagNat : HasTag Nat where\n"
                "  tag n := addLeft 0 n\n\n"
                "theorem helper_plain (n : Nat) : addLeft 0 n = n := by\n"
                "  simp\n\n"
                "theorem root_goal (n : Nat) : HasTag.tag n = n := by\n"
                "  have h := helper_plain n\n"
                "  simpa [HasTag.tag] using h\n"
            )
            (proj / "MacroDemo.lean").write_text(mod_src, encoding="utf-8")
            an_dir = Path(td) / "an"
            an_rep = compress_pipeline.analyze_local_portfolio(
                {"MacroDemo": mod_src.encode("utf-8")},
                audited_modules=["MacroDemo"],
                targets=[{"name": "root_goal"}],
                workdir=an_dir,
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(an_rep["status"], "analyzed", msg=an_rep)
            cone = _common.read_json(an_dir / "cone-analysis.json")
            self.assertIn("high_redundancy_declarations", cone)
            self.assertIn("compound_tree_to_dag_log2", cone["declarations"][0])
            macro_names = [m["display_name"] for m in cone["protected_implicit_macros"]]
            self.assertIn("helper_simp", macro_names)
            unroll_names = [u["display_name"] for u in cone["unroll_inline_candidates"]]
            self.assertNotIn("helper_simp", unroll_names)
            self.assertNotIn("instHasTagNat", unroll_names)
            self.assertIn("helper_plain", unroll_names)

            unroll_dir = Path(td) / "unroll"
            urep = unroll_workbench.mechanical_pre_unroll(
                an_dir,
                unroll_dir,
                project_root=proj,
                use_lake_env=False,
                prune_imports=False,
            )
            self.assertEqual(urep["status"], "unrolled")
            inlined_names = [x["name"] for x in urep["inlined_declarations"]]
            self.assertIn("helper_plain", inlined_names)
            self.assertNotIn("helper_simp", inlined_names)
            unrolled_src = (unroll_dir / "unrolled" / "MacroDemo.lean").read_text(encoding="utf-8")
            self.assertIn("@[simp]\ntheorem helper_simp", unrolled_src)
            self.assertIn("have helper_plain", unrolled_src)

    def test_v042_cleanroom_splice_incremental_imports_and_export_study_dag(self):
        with tempfile.TemporaryDirectory() as td:
            proj = Path(td) / "proj"
            proj.mkdir()
            base_src = (
                "import Init.Data.Nat.Gcd\n\n"
                "def keepDef (n : Nat) : Nat := n\n\n"
                "private theorem old_a : True := trivial\n\n"
                "private theorem old_b : True := old_a\n\n"
                "theorem exit_thm (n : Nat) : keepDef n = n := by\n"
                "  have _ := old_b\n"
                "  rfl\n\n"
                "theorem root_goal (n : Nat) : keepDef n = n := exit_thm n\n"
            )
            (proj / "SpliceDemo.lean").write_text(base_src, encoding="utf-8")

            an_dir = Path(td) / "an"
            an_rep = compress_pipeline.analyze_local_portfolio(
                {"SpliceDemo": base_src.encode("utf-8")},
                audited_modules=["SpliceDemo"],
                targets=[{"name": "root_goal"}],
                workdir=an_dir,
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(an_rep["status"], "analyzed", msg=an_rep)
            cone = _common.read_json(an_dir / "cone-analysis.json")
            c_id = cone["dissolvable_abstraction_clusters"][0]["id"]

            cr_dir = Path(td) / "cr"
            manifest = unroll_workbench.materialize_cleanroom_challenge(an_dir, cr_dir, cluster_id=c_id)
            self.assertIn("Init.Data.Nat.Gcd", manifest["scaffold_imports"])
            self.assertGreater(manifest["old_cluster_syntax_tokens"], 0)
            self.assertEqual(manifest["old_cluster_alpha_dag_nodes"], manifest["old_cluster_expr_nodes"])

            # Trimmed base_source_dir already dropped unused `import Init.Data.Nat.Gcd`.
            trimmed_base_dir = Path(td) / "trimmed_base"
            trimmed_base_dir.mkdir()
            trimmed_src = "\n".join(
                ln for ln in base_src.splitlines() if not ln.startswith("import Init.Data.Nat.Gcd")
            ) + "\n"
            (trimmed_base_dir / "SpliceDemo.lean").write_text(trimmed_src, encoding="utf-8")

            # Clean-room solver keeps scaffold `import Init.Data.Nat.Gcd` unused and writes direct `rfl`.
            cr_file = Path(manifest["cleanroom_file"])
            cr_file.write_text(cr_file.read_text(encoding="utf-8").replace(":= by\n  sorry", ":= rfl"), encoding="utf-8")

            sp_dir = Path(td) / "spliced_trimmed"
            srep = unroll_workbench.splice_cleanroom_solution(
                cr_dir / "splice-manifest.json",
                Path(manifest["cleanroom_root"]),
                trimmed_base_dir,
                sp_dir,
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(srep["status"], "spliced")
            self.assertEqual(srep["added_imports"], [])
            self.assertEqual(srep["restored_scaffold_imports"], [])
            self.assertNotIn("import Init.Data.Nat.Gcd", Path(srep["spliced_file"]).read_text(encoding="utf-8"))

            # If clean-room solver introduces a genuinely new import, splice merges it cleanly.
            cr_new_imp = cr_file.read_text(encoding="utf-8").replace(
                "import Init.Data.Nat.Gcd\n", "import Init.Data.Nat.Gcd\nimport Init.Data.Nat.Basic\n"
            )
            cr_file.write_text(cr_new_imp, encoding="utf-8")
            sp_new_dir = Path(td) / "spliced_with_new_imp"
            srep_new = unroll_workbench.splice_cleanroom_solution(
                cr_dir / "splice-manifest.json",
                Path(manifest["cleanroom_root"]),
                trimmed_base_dir,
                sp_new_dir,
                project_root=proj,
                use_lake_env=False,
            )
            self.assertEqual(srep_new["status"], "spliced")
            self.assertEqual(srep_new["added_imports"], ["Init.Data.Nat.Basic"])
            self.assertIn("import Init.Data.Nat.Basic", Path(srep_new["spliced_file"]).read_text(encoding="utf-8"))

            # export-study emits kernel-dag-by-module.json directly consumable by maam.precompression.compare_study
            run_dir = Path(td) / "export_run"
            (run_dir / "baseline").mkdir(parents=True)
            (run_dir / "compressed").mkdir(parents=True)
            (run_dir / "baseline" / "Solo.lean").write_text(
                "theorem solve : True := by\n  have h : True := trivial\n  exact h\n", encoding="utf-8"
            )
            (run_dir / "compressed" / "Solo.lean").write_text(
                "theorem solve : True := trivial\n", encoding="utf-8"
            )
            b_blob = (run_dir / "baseline" / "Solo.lean").read_bytes()
            c_blob = (run_dir / "compressed" / "Solo.lean").read_bytes()
            receipt = {
                "schema_version": 1,
                "skill": "compress-lean-proofs",
                "skill_version": _common.SKILL_VERSION,
                "study_id": "v042-dag-handoff",
                "status": "compressed_verified",
                "background_modules": [],
                "targets": ["solve"],
                "selected_route": "tier1-local",
                "selected_audited_modules": ["Solo"],
                "attempts": {"baseline": {"audited_modules": ["Solo"]}},
                "baseline_metrics": {"by_module": {"Solo": {"alpha_kernel_dag_nodes": 40, "expr_nodes": 40}}},
                "compressed_metrics": {"by_module": {"Solo": {"alpha_kernel_dag_nodes": 12, "expr_nodes": 12}}},
                "baseline_files": {"Solo": {"path": "Solo.lean", "sha256": _common.sha256_bytes(b_blob)}},
                "compressed_files": {"Solo": {"path": "Solo.lean", "sha256": _common.sha256_bytes(c_blob)}},
            }
            rpath = _common.write_json(run_dir / "compression-receipt.json", receipt)
            study_dir = Path(td) / "study_out"
            compress_pipeline.export_maam_study(rpath, study_dir)
            dag_map = _common.read_json(study_dir / "kernel-dag-by-module.json")
            self.assertEqual(dag_map["Historical.Solo"], 40)
            self.assertEqual(dag_map["Prepared.Solo"], 12)
            rep = compare_study(study_dir / "study.json", kernel_dag_by_module=dag_map)
            self.assertIn("alpha_kernel_dag_nodes", rep["metrics"])
            self.assertGreater(
                rep["metrics"]["alpha_kernel_dag_nodes"]["optional_adoption"]["attribution"]["old_tool_preparation_saving"],
                0,
            )


if __name__ == "__main__":
    unittest.main()
