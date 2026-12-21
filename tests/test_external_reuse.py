"""Tests for multi-repository Lean 4 / Lake adapters and cross-paper reuse evaluation."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from maam import CorpusError, cli
from maam.accounting import evaluate_cohort
from maam.backends.lean.discovery import discover_reuse_cohort, load_cohort
from maam.backends.lean.project import (
    discover_lake_projects,
    extract_imports,
    parse_toolchain_spec,
    read_formalization_metadata,
    read_lake_config,
    read_toolchain,
    scan_source_axioms,
    toolchain_sysroot,
)

LEAN_BIN = shutil.which("lean")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _build_paperlib_fixture(root: Path) -> tuple[Path, Path, dict[str, Path]]:
    """Create a realistic mini PaperLib + formal-papers-2026 period repository + optional baselines."""
    pkg = root / "formal-papers"
    _write(pkg / "lean-toolchain", "leanprover/lean4:v4.24.0\n")
    _write(
        pkg / "lakefile.toml",
        'name = "PaperLib"\n\n[[lean_lib]]\nname = "PaperLib"\nglobs = ["PaperLib.*"]\n',
    )
    _write(
        pkg / "lake-manifest.json",
        json.dumps({"version": "1.1.0", "packagesDir": ".lake/packages", "packages": []}),
    )
    _write(
        pkg / "PaperLib/Base.lean",
        """namespace PaperLib.Base
theorem add_zero_symm (n : Nat) : n = n + 0 := rfl
theorem eq_symm_refl {α : Type} (x : α) : x = x := rfl
end PaperLib.Base
""",
    )
    _write(
        pkg / "PaperLib/Algebra.lean",
        """import PaperLib.Base
namespace PaperLib.Algebra
theorem double_zero (n : Nat) : n + 0 + 0 = n := by
  exact (PaperLib.Base.add_zero_symm n).symm
theorem triple_zero (n : Nat) : n + 0 + 0 + 0 = n := by
  exact (PaperLib.Base.add_zero_symm n).symm
end PaperLib.Algebra
""",
    )
    _write(
        pkg / "PaperLib/Unused.lean",
        """import PaperLib.Base
namespace PaperLib.Unused
-- Intentionally unused module to test whole-package vs used-closure accounting.
theorem unused_helper (a b : Nat) : a + b = a + b := rfl
theorem unused_helper_two (a b c : Nat) : a + b + c = a + b + c := rfl
end PaperLib.Unused
""",
    )
    _write(
        pkg / "PaperLib/Mega.lean",
        """import PaperLib.Base
namespace PaperLib.Mega
/-- Simulated megatheorem pillar backed by a declared assumption axiom. -/
axiom famous_pillar : ∀ n : Nat, n = n
theorem pillar_corollary (n : Nat) : n = n := famous_pillar n
end PaperLib.Mega
""",
    )

    period = root / "formal-papers-2026"
    # Paper 1: clean core-only proof reusing PaperLib.Algebra (and transitively PaperLib.Base)
    p1 = period / "arxiv/2601.00001"
    _write(p1 / "lean-toolchain", "leanprover/lean4:v4.24.0\n")
    _write(
        p1 / "lakefile.toml",
        'name = "paper_2601_00001"\n\n[[require]]\nname = "PaperLib"\npath = "../../../formal-papers"\n\n[[lean_lib]]\nname = "Papers"\n',
    )
    _write(
        p1 / "formalization.yaml",
        """schema_version: "0.4"
paper:
  id: "arxiv:2601.00001"
  license: "CC-BY-4.0"
generation:
  model: "gemini-4-experimental"
  autonomous: true
axioms:
  megatheorems: []
""",
    )
    _write(
        p1 / "Papers/Arxiv2601/Main.lean",
        """import PaperLib.Algebra
namespace Papers.Arxiv2601
theorem main_result (n : Nat) : n + 0 + 0 = n := PaperLib.Algebra.double_zero n
end Papers.Arxiv2601
""",
    )

    # Paper 2: reuses PaperLib.Algebra AND PaperLib.Mega (declared assumption axiom)
    p2 = period / "journals/sample-algebra"
    _write(p2 / "lean-toolchain", "leanprover/lean4:v4.24.0\n")
    _write(
        p2 / "lakefile.toml",
        'name = "paper_sample_algebra"\n\n[[require]]\nname = "PaperLib"\npath = "../../../formal-papers"\n\n[[lean_lib]]\nname = "Papers"\n',
    )
    _write(
        p2 / "formalization.yaml",
        """schema_version: "0.4"
paper:
  id: "journal:sample-algebra"
  license: "MIT"
generation:
  model: "gemini-4-experimental"
axioms:
  megatheorems:
    - "PaperLib.Mega.famous_pillar"
""",
    )
    _write(
        p2 / "Papers/SampleAlg/Main.lean",
        """import PaperLib.Algebra
import PaperLib.Mega
namespace Papers.SampleAlg
theorem result_a (n : Nat) : n + 0 + 0 + 0 = n := PaperLib.Algebra.triple_zero n
theorem result_b (n : Nat) : n = n := PaperLib.Mega.pillar_corollary n
end Papers.SampleAlg
""",
    )

    # Paper 3: does NOT import PaperLib at all (filtered out when only_reusing_papers=True)
    p3 = period / "arxiv/2601.99999"
    _write(p3 / "lean-toolchain", "leanprover/lean4:v4.26.0\n")
    _write(p3 / "lakefile.toml", 'name = "unrelated"\n\n[[lean_lib]]\nname = "Papers"\n')
    _write(
        p3 / "Papers/Unrelated/Main.lean",
        "namespace Papers.Unrelated\ntheorem trivial_one : True := True.intro\nend Papers.Unrelated\n",
    )

    # Optional no-package baselines for Paper 1 and Paper 2 (duplicated local proofs)
    b1 = root / "baselines/arxiv_2601_00001"
    _write(
        b1 / "Papers/Arxiv2601/Main.lean",
        """namespace Papers.Arxiv2601
private theorem local_add_zero_symm (n : Nat) : n = n + 0 := rfl
private theorem local_double_zero (n : Nat) : n + 0 + 0 = n := (local_add_zero_symm n).symm
theorem main_result (n : Nat) : n + 0 + 0 = n := local_double_zero n
end Papers.Arxiv2601
""",
    )
    b2 = root / "baselines/journals_sample_algebra"
    _write(
        b2 / "Papers/SampleAlg/Main.lean",
        """namespace Papers.SampleAlg
private theorem local_add_zero_symm (n : Nat) : n = n + 0 := rfl
private theorem local_triple_zero (n : Nat) : n + 0 + 0 + 0 = n := (local_add_zero_symm n).symm
theorem result_a (n : Nat) : n + 0 + 0 + 0 = n := local_triple_zero n
theorem result_b (n : Nat) : n = n := rfl
end Papers.SampleAlg
""",
    )
    return pkg, period, {"arxiv/2601.00001": b1, "journals/sample-algebra": b2}


class LakeProjectAdapterTests(unittest.TestCase):
    def test_toolchain_parsing_supports_arbitrary_versions(self):
        parsed = parse_toolchain_spec("leanprover/lean4:v4.26.0-rc1\n")
        self.assertEqual(parsed["version"], "4.26.0-rc1")
        self.assertEqual(parsed["elan_dir"], "leanprover--lean4---v4.26.0-rc1")
        self.assertTrue(str(toolchain_sysroot("leanprover/lean4:v4.26.0-rc1")).endswith("leanprover--lean4---v4.26.0-rc1"))

    def test_import_and_axiom_scanner_ignores_comments_and_strings(self):
        src = '''
/- outer comment
   import Fake.NestedOuter
   /- inner comment
      import Fake.NestedInner
      axiom fake_in_comment : Prop
      sorry
   -/
-/
-- import Fake.LineComment
def s := "import Fake.InString sorry"
public import PaperLib.Algebra
private import PaperLib.Base
import all Mathlib.Data.Nat.Basic
@[megatheorem] axiom real_pillar : True
'''
        self.assertEqual(
            extract_imports(src),
            ["PaperLib.Algebra", "PaperLib.Base", "Mathlib.Data.Nat.Basic"],
        )
        ax = scan_source_axioms(src)
        self.assertEqual(ax["axiom_declarations"], ["real_pillar"])
        self.assertEqual(ax["megatheorem_tags"], 1)
        self.assertEqual(ax["sorry_or_admit_tokens"], 0)

    def test_discover_lake_projects_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg, period, _ = _build_paperlib_fixture(Path(tmp))
            self.assertEqual(discover_lake_projects(pkg), [pkg.resolve()])
            found = discover_lake_projects(period)
            self.assertEqual(len(found), 3)
            cfg = read_lake_config(pkg)
            self.assertEqual(cfg["package_name"], "PaperLib")
            self.assertEqual(cfg["lean_libs"][0]["name"], "PaperLib")
            self.assertEqual(read_toolchain(pkg)["version"], "4.24.0")
            meta = read_formalization_metadata(period / "journals/sample-algebra")
            self.assertEqual(meta["parsed"]["paper"]["license"], "MIT")
            self.assertEqual(meta["parsed"]["axioms"]["megatheorems"], ["PaperLib.Mega.famous_pillar"])


class CrossPaperReuseTests(unittest.TestCase):
    def test_observational_discovery_compression_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg, period, _ = _build_paperlib_fixture(Path(tmp))
            manifest = discover_reuse_cohort(pkg, [period], study_id="paperlib-mini")
            self.assertEqual([p["paper_id"] for p in manifest["papers"]],
                             ["arxiv/2601.00001", "journals/sample-algebra"])

            manifest_path = Path(tmp) / "cohort.json"
            manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
            report = evaluate_cohort(manifest_path, verify_kernel=False)

            self.assertEqual(report["status"], "static_measured_cross_paper_reuse")
            self.assertEqual(report["comparison_kind"], "observational_reuse_ledger")
            self.assertFalse(report["scope"]["mathlib_only"])
            self.assertFalse(report["scope"]["causal_effect_established"])
            self.assertFalse(report["scope"]["informal_statement_faithfulness_verified"])
            self.assertTrue(report["toolchains"]["uniform_toolchain"])

            # Whole package has 4 modules (including Unused), used closure has 3 modules.
            ps = report["package_summary"]
            self.assertEqual(ps["declared_module_count"], 4)
            self.assertEqual(ps["used_closure_module_count"], 3)
            self.assertAlmostEqual(ps["package_utilization_ratio"], 0.75)
            self.assertEqual(sorted(ps["shared_by_multiple_papers_modules"]),
                             ["PaperLib.Algebra", "PaperLib.Base"])

            comp = report["compression"]
            self.assertEqual(report["schema_version"], 3)
            self.assertFalse(report["legacy_byte_metrics_included"])
            self.assertGreater(
                comp["joint_whole_package_once"]["module_syntax_tokens"],
                comp["joint_shared_once"]["module_syntax_tokens"],
            )
            self.assertGreater(comp["shared_distribution_savings"]["module_syntax_tokens"], 0)
            self.assertGreater(comp["observational_reuse_ledger"]["observational_shared_coverage_multiplier"], 0)
            self.assertFalse(comp["observational_reuse_ledger"]["causal_effect_established"])
            self.assertEqual(len(comp["cumulative_prefix_curve"]), 2)
            self.assertIsNone(comp["controlled_comparison"])

            # Opt-in --legacy-byte-metrics restores zlib-9/bzip2-9 comparisons.
            legacy_report = evaluate_cohort(manifest_path, verify_kernel=False, include_legacy_bytes=True)
            self.assertTrue(legacy_report["legacy_byte_metrics_included"])
            self.assertGreater(legacy_report["compression"]["shared_distribution_savings"]["zlib_9_bytes"], 0)

            # Mutating any frozen source must fail closed on load_cohort.
            (pkg / "PaperLib/Base.lean").write_text("-- tampered\n", encoding="utf-8")
            with self.assertRaisesRegex(CorpusError, "source fingerprint mismatch"):
                load_cohort(manifest_path)

    def test_controlled_baseline_comparison_and_leak_rejection(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg, period, baselines = _build_paperlib_fixture(Path(tmp))
            manifest = discover_reuse_cohort(
                pkg, [period], study_id="paperlib-controlled", baseline_roots=baselines
            )
            report = evaluate_cohort(manifest, verify_kernel=False)
            self.assertEqual(report["comparison_kind"], "controlled_baseline_vs_shared_package")
            self.assertTrue(report["scope"]["baseline_without_package_available"])
            ctrl = report["compression"]["controlled_comparison"]
            self.assertIsNotNone(ctrl)
            self.assertIn("whole_declared_package_charged", ctrl)
            self.assertIn("used_closure_charged", ctrl)
            self.assertEqual(len(ctrl["cumulative_prefix_curve"]), 2)

            # Leaking PaperLib import into a baseline must be rejected.
            _write(
                baselines["arxiv/2601.00001"] / "Papers/Arxiv2601/Main.lean",
                "import PaperLib.Algebra\n",
            )
            with self.assertRaisesRegex(CorpusError, "leaks candidate package imports"):
                discover_reuse_cohort(pkg, [period], baseline_roots=baselines)

    def test_mixed_toolchains_are_explicitly_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg, period, _ = _build_paperlib_fixture(Path(tmp))
            manifest = discover_reuse_cohort(pkg, [period], only_reusing_papers=False)
            report = evaluate_cohort(manifest, verify_kernel=False)
            self.assertFalse(report["toolchains"]["uniform_toolchain"])
            self.assertEqual(
                report["toolchains"]["observed"],
                ["leanprover/lean4:v4.24.0", "leanprover/lean4:v4.26.0"],
            )

    def test_cli_external_discover_and_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg, period, _ = _build_paperlib_fixture(Path(tmp))
            manifest_out = Path(tmp) / "cohort.json"
            report_out = Path(tmp) / "report.json"
            with redirect_stdout(io.StringIO()):
                rc1 = cli.main([
                    "external-discover",
                    "--package-root", str(pkg),
                    "--papers-root", str(period),
                    "--output", str(manifest_out),
                ])
                rc2 = cli.main([
                    "external-reuse",
                    "--manifest", str(manifest_out),
                    "--output", str(report_out),
                ])
            self.assertEqual(rc1, 0)
            self.assertEqual(rc2, 0)
            data = json.loads(report_out.read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "static_measured_cross_paper_reuse")

    @unittest.skipUnless(LEAN_BIN is not None, "Lean toolchain not installed")
    def test_real_lean_kernel_audit_stratifies_core_megatheorem_and_sorry(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg, period, _ = _build_paperlib_fixture(Path(tmp))
            # Add a third reusing paper that uses sorry to verify untracked/sorry isolation.
            p_sorry = period / "arxiv/2601.00003"
            _write(p_sorry / "lean-toolchain", "leanprover/lean4:v4.24.0\n")
            _write(
                p_sorry / "lakefile.toml",
                'name = "paper_sorry"\n\n[[lean_lib]]\nname = "Papers"\n',
            )
            _write(
                p_sorry / "Papers/WithSorry/Main.lean",
                """import PaperLib.Algebra
namespace Papers.WithSorry
theorem broken (n : Nat) : n + 1 = n := by sorry
end Papers.WithSorry
""",
            )
            manifest = discover_reuse_cohort(
                pkg,
                [period],
                study_id="paperlib-kernel-e2e",
                declared_assumption_prefixes=["PaperLib.Mega"],
            )
            report = evaluate_cohort(manifest, verify_kernel=True, lean=LEAN_BIN, compile_in_temp=True)
            self.assertEqual(report["status"], "kernel_verified_cross_paper_reuse")
            self.assertTrue(report["scope"]["kernel_verified"])
            self.assertGreater(report["compression"]["joint_shared_once"]["alpha_kernel_dag_nodes"], 0)
            self.assertIsNotNone(report["compile_timing"])
            self.assertGreater(report["compile_timing"]["total_compile_seconds"], 0)

            by_id = {row["paper_id"]: row["kernel_audit"] for row in report["papers"]}
            # Paper 1: clean core-only proof; kernel detects transitive PaperLib.Base & PaperLib.Algebra.
            a1 = by_id["arxiv/2601.00001"]
            self.assertTrue(a1["axioms"]["clean_kernel_axioms"])
            self.assertTrue(a1["axioms"]["unconditional_core_only"])
            self.assertEqual(a1["axioms"]["declared_assumption_axioms"], [])
            self.assertEqual(a1["axioms"]["untracked_or_sorry_axioms"], [])
            self.assertEqual(a1["transitive_package_modules"], ["PaperLib.Algebra", "PaperLib.Base"])

            # Paper 2: clean w.r.t. sorry, but explicitly depends on declared assumption axiom in PaperLib.Mega.
            a2 = by_id["journals/sample-algebra"]
            self.assertTrue(a2["axioms"]["clean_kernel_axioms"])
            self.assertFalse(a2["axioms"]["unconditional_core_only"])
            self.assertEqual(a2["axioms"]["declared_assumption_axioms"], ["PaperLib.Mega.famous_pillar"])
            self.assertEqual(a2["axioms"]["untracked_or_sorry_axioms"], [])

            # Paper 3: sorryAx caught as untracked_or_sorry_axioms.
            a3 = by_id["arxiv/2601.00003"]
            self.assertFalse(a3["axioms"]["clean_kernel_axioms"])
            self.assertIn("sorryAx", a3["axioms"]["untracked_or_sorry_axioms"])

            # Cohort-level axiom ledger reflects all three strata accurately.
            ledger = report["axiom_ledger"]
            self.assertEqual(ledger["verification_mode"], "kernel_audited")
            self.assertFalse(ledger["clean_kernel_axioms"])
            self.assertEqual(ledger["papers_with_declared_assumptions"], ["journals/sample-algebra"])
            self.assertEqual(ledger["papers_with_untracked_or_sorry"], ["arxiv/2601.00003"])

            # External repositories must remain completely clean of .olean build artifacts.
            self.assertEqual(list(pkg.rglob("*.olean")), [])
            self.assertEqual(list(period.rglob("*.olean")), [])

    def test_megatheorem_command_public_axiom_and_fast_comment_stripping(self):
        from maam.backends.lean.project import extract_imports, scan_lean_modules, scan_source_axioms, strip_lean_comments_and_strings

        src = (
            "/- Header /- nested block comment\n"
            "import Fake.Nested\n"
            "megatheorem fake_pillar : True\n"
            "-/ still comment\n"
            "axiom fake_ax : True\n"
            "-/\n"
            "module\n"
            "public meta import Lean\n"
            "public import Mathlib.Data.List.Basic\n"
            "import all PaperLib.Base\n"
            'def quoteCheck (x\' : Nat) : String := "axiom not_an_axiom; sorry"\n'
            "def charCheck : Char := '\"'\n"
            "public axiom explicit_pub_ax : True\n"
            "megatheorem real_pillar (n : Nat) : n = n\n"
            "@[simp, megatheorem_corollary]\n"
            "public theorem cor_thm (n : Nat) : n = n := real_pillar n\n"
        )
        cleaned = strip_lean_comments_and_strings(src)
        self.assertIn("x'", cleaned)
        self.assertNotIn("Fake.Nested", cleaned)
        self.assertNotIn("not_an_axiom", cleaned)
        self.assertEqual(extract_imports(src), ["Lean", "Mathlib.Data.List.Basic", "PaperLib.Base"])
        sa = scan_source_axioms(src)
        self.assertEqual(sa["axiom_declarations"], ["explicit_pub_ax"])
        self.assertEqual(sa["megatheorem_declarations"], ["real_pillar"])
        self.assertEqual(sa["megatheorem_tags"], 1)
        self.assertEqual(sa["megatheorem_corollary_tags"], 1)
        self.assertEqual(sa["sorry_or_admit_tokens"], 0)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write(root / "PaperLib/Demo.lean", src)
            mods = scan_lean_modules(root, prefixes=["PaperLib"], include_source_bytes=False)
            self.assertIn("PaperLib.Demo", mods)
            self.assertNotIn("source_bytes", mods["PaperLib.Demo"])
            self.assertEqual(mods["PaperLib.Demo"]["static_axioms"]["megatheorem_declarations"], ["real_pillar"])

    def test_compile_in_temp_false_resolves_relative_source_paths(self):
        from maam.backends.lean.audit import audit_paper_lean
        with tempfile.TemporaryDirectory() as tmp:
            pkg, period, _ = _build_paperlib_fixture(Path(tmp))
            manifest = discover_reuse_cohort(pkg, [period], study_id="rel-path-test")
            loaded = load_cohort(manifest)
            paper = manifest["papers"][0]
            captured_cfg = {}

            def fake_run(cmd, **kwargs):
                if "--version" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, "Lean (version 4.24.0, commit abc)", "")
                in_path, out_path = Path(cmd[-2]), Path(cmd[-1])
                captured_cfg.update(json.loads(in_path.read_text(encoding="utf-8")))
                out_path.write_text(json.dumps({
                    "axioms": {
                        "core_axioms": [],
                        "declared_assumption_axioms": [],
                        "untracked_or_sorry_axioms": [],
                        "unsafe_dependencies": [],
                        "clean_kernel_axioms": True,
                        "unconditional_core_only": True,
                    },
                    "transitive_package_modules": [],
                    "module_alpha_dag_nodes": {},
                    "sources": [],
                }), encoding="utf-8")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with patch("maam.backends.lean.audit.resolve_lean_binary", return_value="/fake/lean"), \
                 patch("maam.backends.lean.audit.subprocess.run", side_effect=fake_run):
                audit_paper_lean(loaded, paper, compile_in_temp=False)

            src_mods = {row["moduleName"]: Path(row["path"]) for row in captured_cfg["sources"]}
            self.assertIn("PaperLib.Algebra", src_mods)
            self.assertIn("PaperLib.Base", src_mods)
            self.assertIn("Papers.Arxiv2601.Main", src_mods)
            for p in src_mods.values():
                self.assertTrue(p.is_absolute() and p.is_file())
            self.assertEqual(captured_cfg["auditedModules"], ["Papers.Arxiv2601.Main"])


if __name__ == "__main__":
    unittest.main()
