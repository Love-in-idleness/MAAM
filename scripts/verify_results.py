#!/usr/bin/env python3
"""Recompute committed reports, allowing floating-point roundoff across platforms."""

import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from maam import Calculator, Corpus, ProofSystem
from scripts.reproduce import toy_corpus


def require(condition, message="verification failed"):
    if not condition:
        raise AssertionError(message)


def compare(actual, expected, path="report"):
    if (type(actual) in (float, int) and type(expected) in (float, int)
            and (type(actual) is float or type(expected) is float)):
        if not math.isclose(actual, expected, rel_tol=1e-10, abs_tol=1e-13):
            raise AssertionError(f"{path}: {actual} != {expected}")
    elif isinstance(actual, dict) and isinstance(expected, dict):
        if actual.keys() != expected.keys():
            raise AssertionError(f"{path}: different object keys")
        for k in actual:
            compare(actual[k], expected[k], path+"."+k)
    elif isinstance(actual, list) and isinstance(expected, list):
        if len(actual) != len(expected):
            raise AssertionError(f"{path}: different array lengths")
        for index, (a, e) in enumerate(zip(actual, expected)):
            compare(a, e, f"{path}[{index}]")
    elif type(actual) != type(expected) or actual != expected:
        raise AssertionError(f"{path}: {actual!r} != {expected!r}")


def main():
    corpus = Corpus.load(ROOT/"examples/toy_corpus.json")
    compare(json.loads((ROOT/"examples/toy_corpus.json").read_text()), toy_corpus())
    toy = Calculator(corpus)
    reports = {
        "paper_example.json": Calculator(Corpus.load(ROOT/"examples/paper_simple_lemma.json")).evaluate("simple_lemma"),
        "toy_ranking.json": toy.rank(),
        "unproved.json": toy.evaluate("Toy.OpenQuestion"),
        "finite_efficiency.json": ProofSystem.load(ROOT/"examples/finite_proofs.json").evaluate("D"),
    }
    runs = []
    for alpha in (0, .5, .85):
        for beta in (0, .5, 1):
            calc = Calculator(corpus, alpha=alpha, beta=beta)
            runs.append({"alpha": alpha, "beta": beta,
                         "ranking": [{"name": r["name"], "score": r["score"], "I1": r["I1"]}
                                     for r in calc.rank()["ranking"]]})
    reports["parameter_sensitivity.json"] = {"scope": "synthetic only; no human-interest calibration", "runs": runs}
    for filename, expected in reports.items():
        compare(json.loads((ROOT/"results"/filename).read_text()), expected, filename)
    print("5 committed reports reproduced; float tolerance rtol=1e-10, atol=1e-13.")
    reference = ROOT / "results/theory-package-reference.json"
    if reference.exists():
        from scripts.check_theory_package import check_reference
        from maam.common import data_fingerprints_match
        from maam.legacy.theory import compare_audits, load_experiment
        experiment = ROOT / "experiments/hom_kernel/experiment.json"
        frozen = load_experiment(experiment)
        report = json.loads(reference.read_text())
        check_reference(report)
        data_keys = ("experiment_sha256", "package_sha256", "source_sha256")
        code_keys = ("checker_sha256", "evaluator_sha256")
        require(
            data_fingerprints_match(report["fingerprints"], frozen["fingerprints"], data_keys, code_keys=code_keys),
            "theory.fingerprints data mismatch",
        )
        compare(report["comparison"], compare_audits(frozen["manifest"], report["audits"]), "theory.accounting")
        negative = json.loads((ROOT / "results/theory-package-negative.json").read_text())
        require(
            data_fingerprints_match(
                negative["reference_fingerprints"], frozen["fingerprints"], data_keys, code_keys=code_keys
            ),
            "theory.negative_fingerprints data mismatch",
        )
        require(negative["status"] == "passed" and len(negative["cases"]) == 6, "negative report count/status mismatch")
        require(all(case["matched"] and case["status"] == "rejected" for case in negative["cases"].values()),
                "negative cases must all be rejected and matched")
        receipt = json.loads((ROOT / "results/theory-package-validation.json").read_text())
        require(receipt["status"] == "verified" and receipt["workflow_conclusion"] == "success",
                "validation receipt status mismatch")
        require(receipt["implementation_commit"] == report["provenance"]["code_commit"],
                "validation receipt commit mismatch")
        require(str(receipt["workflow_run_id"]) == report["provenance"]["workflow_run_id"],
                "validation receipt workflow_run_id mismatch")
        require(receipt["negative_cases"] == len(negative["cases"]),
                "validation receipt negative_cases mismatch")
        print("Archived theory-package data fingerprints and accounting replayed; fresh Lean verification is a separate workflow.")
    if (ROOT / "results/migration/validation.json").exists():
        from scripts.verify_migration_results import verify
        verify()
    if (ROOT / "results/ablation/receipt.json").exists():
        from scripts.verify_ablation_results import verify
        verify()


if __name__ == "__main__":
    main()
