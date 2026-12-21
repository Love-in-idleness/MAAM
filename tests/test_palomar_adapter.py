"""Tests for Palomar / leanprover/comparator repository adapter."""
from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from maam import CorpusError, cli
from maam.accounting import evaluate_cohort
from maam.backends.lean.discovery import discover_reuse_cohort
from maam.backends.lean.palomar import (
    inspect_palomar_repo,
    palomar_repo_to_cohort_paper,
    run_comparator_check,
)


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_palomar_fixture(root: Path) -> tuple[Path, Path]:
    pkg = root / "shared-pkg"
    _write(pkg / "lean-toolchain", "leanprover/lean4:v4.24.0\n")
    _write(pkg / "lakefile.toml", 'name = "SharedLib"\n\n[[lean_lib]]\nname = "SharedLib"\n')
    _write(
        pkg / "SharedLib/Basic.lean",
        "namespace SharedLib\ntheorem add_zero_eq (n : Nat) : n + 0 = n := rfl\nend SharedLib\n",
    )

    repo = root / "palomar-demo"
    _write(repo / "lean-toolchain", "leanprover/lean4:v4.24.0\n")
    _write(repo / "lakefile.toml", 'name = "palomar_demo"\n\n[[lean_lib]]\nname = "Challenge"\n[[lean_lib]]\nname = "Solution"\n')
    _write(
        repo / "comparator.json",
        json.dumps({
            "challenge_module": "Challenge",
            "solution_module": "Solution",
            "theorem_names": ["main_goal"],
            "permitted_axioms": ["propext", "Quot.sound", "Classical.choice"],
            "enable_nanoda": True,
        }),
    )
    _write(
        repo / "formalization.yaml",
        'schema_version: "0.4"\npaper:\n  id: "palomar:demo-001"\n',
    )
    _write(
        repo / "Challenge.lean",
        "theorem main_goal (n : Nat) : n + 0 = n := by sorry\n",
    )
    _write(
        repo / "Solution.lean",
        "import SharedLib.Basic\ntheorem main_goal (n : Nat) : n + 0 = n := SharedLib.add_zero_eq n\n",
    )
    return pkg, repo


class PalomarAdapterTests(unittest.TestCase):
    def test_inspect_and_map_palomar_repo_into_maam_cohort(self):
        with tempfile.TemporaryDirectory() as td:
            pkg, repo = _make_palomar_fixture(Path(td))
            info = inspect_palomar_repo(repo)
            self.assertEqual(info["challenge_module"], "Challenge")
            self.assertEqual(info["solution_module"], "Solution")
            self.assertTrue(info["comparator_config"]["enable_nanoda"])
            self.assertGreater(info["structural_summary"]["challenge_syntax_tokens"], 0)
            self.assertGreater(info["structural_summary"]["solution_syntax_tokens"], 0)

            # Build a cohort manifest for SharedLib and plug the Palomar repo in as a paper entry.
            cohort = discover_reuse_cohort(pkg, [repo], study_id="palomar-cohort", only_reusing_papers=False)
            pkg_mods = {m["module"]: m for m in cohort["package"]["modules"]}
            entry = palomar_repo_to_cohort_paper(
                repo,
                package_prefixes=cohort["package"]["prefixes"],
                package_modules_map=pkg_mods,
            )
            self.assertEqual(entry["paper_id"], "palomar:demo-001")
            self.assertEqual([m["module"] for m in entry["modules"]], ["Solution"])
            self.assertEqual(entry["direct_package_imports"], ["SharedLib.Basic"])
            self.assertEqual(entry["package_import_closure"], ["SharedLib.Basic"])
            self.assertEqual(entry["palomar"]["theorem_names"], ["main_goal"])
            self.assertEqual(entry["palomar"]["challenge_module"], "Challenge")

            cohort["papers"] = [entry]
            report = evaluate_cohort(cohort, verify_kernel=False)
            self.assertEqual(report["status"], "static_measured_cross_paper_reuse")
            self.assertEqual(report["package_summary"]["used_closure_module_count"], 1)
            self.assertEqual(report["papers"][0]["paper_id"], "palomar:demo-001")
            # Challenge.lean's `sorry` must not taint Solution's static axiom summary.
            self.assertEqual(report["papers"][0]["static_axioms"]["sorry_or_admit_tokens_in_paper"], 0)

    def test_missing_declared_files_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            _, repo = _make_palomar_fixture(Path(td))
            (repo / "Solution.lean").unlink()
            with self.assertRaisesRegex(CorpusError, "solution module file missing"):
                inspect_palomar_repo(repo)

    def test_comparator_check_honest_unavailable_and_mocked_execution(self):
        with tempfile.TemporaryDirectory() as td:
            _, repo = _make_palomar_fixture(Path(td))
            with patch("maam.backends.lean.palomar.shutil.which", return_value=None):
                res = run_comparator_check(repo, comparator_bin="nonexistent-comparator")
            self.assertEqual(res["status"], "comparator_unavailable")
            self.assertFalse(res["comparator_executed"])
            self.assertIsNone(res["verified"])

            ok_proc = subprocess.CompletedProcess([], 0, "OK", "")
            with patch("maam.backends.lean.palomar.shutil.which", return_value="/usr/bin/comparator"), \
                 patch("maam.backends.lean.palomar.subprocess.run", return_value=ok_proc):
                res_ok = run_comparator_check(repo)
            self.assertEqual(res_ok["status"], "comparator_verified")
            self.assertTrue(res_ok["verified"])

    def test_cli_palomar_inspect(self):
        with tempfile.TemporaryDirectory() as td:
            _, repo = _make_palomar_fixture(Path(td))
            out = Path(td) / "palomar.json"
            with redirect_stdout(io.StringIO()):
                rc = cli.main([
                    "palomar-inspect",
                    "--repo", str(repo),
                    "--package-prefix", "SharedLib",
                    "--output", str(out),
                ])
            self.assertEqual(rc, 0)
            data = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(data["status"], "palomar_inspected")
            self.assertEqual(data["cohort_paper_entry"]["paper_id"], "palomar:demo-001")


if __name__ == "__main__":
    unittest.main()
