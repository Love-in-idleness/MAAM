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
import extract_shared
import local_rewrites
import pack_group_response
import tree_shake
import verify_portfolio
from maam.precompression import compare_study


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
            raw = report["metrics"]["source_utf8_bytes"]["optional_adoption"]["selected"]
            self.assertEqual(raw["historical"]["cost"], len(old_src))
            self.assertEqual(raw["prepared"]["cost"], len(new_src))
            self.assertGreater(
                report["metrics"]["source_utf8_bytes"]["optional_adoption"]["attribution"]["old_tool_preparation_saving"],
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


if __name__ == "__main__":
    unittest.main()
