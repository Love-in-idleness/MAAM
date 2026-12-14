#!/usr/bin/env python3
"""Replay archived whole-package ledgers and exact finite portfolio frontiers."""
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from maam.ablation import analyse_variants, load_study
from maam.theory import digest


def require(condition, message="ablation verification failed"):
    if not condition:
        raise AssertionError(message)


def verify():
    folder=ROOT/"results/ablation"
    receipt=json.loads((folder/"receipt.json").read_text())
    require(receipt["status"]=="verified" and receipt["workflow_conclusion"]=="success", "ablation receipt status mismatch")
    for filename,expected in receipt["reports_sha256"].items():
        require(digest((folder/filename).read_bytes())==expected, filename)
    study=load_study(ROOT/"experiments/hom_kernel_ablation/study.json")
    variants=[json.loads((folder/(v["variant"]["id"]+".json")).read_text()) for v in study["loaded"]]
    comparison=json.loads((folder/"comparison.json").read_text())
    require(analyse_variants(study,variants)==comparison, "replayed ablation comparison differs")
    require(comparison["fingerprints"]==study["fingerprints"], "ablation fingerprints mismatch")
    require(comparison["held_out_evaluation"] is False and comparison["training_eligible"] is False, "ablation scope flags changed")
    require(comparison["protocol"]["search_performed"] is False, "ablation search_performed flag changed")
    require(len(comparison["common_measured_tasks"])==20, "ablation common_measured_tasks count mismatch")
    require(sum(v["verified_attempts"] for v in comparison["coverage"].values())==140, "ablation verified_attempts mismatch")
    require(sum(v["measured_attempts"] for v in comparison["coverage"].values())==140, "ablation measured_attempts mismatch")
    require(all(f["status"]=="exact_finite_portfolio" for f in comparison["frontiers"].values()), "ablation frontier status mismatch")
    for provenance in comparison["provenance"].values():
        require(provenance["code_commit"]==receipt["implementation_commit"], "ablation code_commit mismatch")
        require(provenance["workflow_run_id"]==str(receipt["workflow_run_id"]), "ablation workflow_run_id mismatch")
    checks=json.loads((folder/"validation.json").read_text())
    require(checks["status"]=="passed" and checks["verified_attempts"]==checks["measured_attempts"]==140, "ablation validation summary mismatch")
    require(checks["study_fingerprints"]==study["fingerprints"], "ablation validation fingerprints mismatch")
    require(len(checks["cases"])==receipt["control_cases"]==3, "ablation control cases count mismatch")
    require(all(c["matched"] for c in checks["cases"].values()), "ablation control case unmatched")
    require(receipt["runner_sha256"]==digest((ROOT/"scripts/check_ablation.py").read_bytes()), "ablation runner_sha256 mismatch")
    print("M3 archived 140 verified/inventoried proofs, complete package costs and finite Pareto frontiers replayed.")


if __name__=="__main__":verify()
