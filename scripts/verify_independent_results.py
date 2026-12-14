#!/usr/bin/env python3
"""Reconstruct the independent-context cohort from complete archived records."""
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from maam.independent import restore_archive
from maam.theory import digest, read_object


def require(condition, message="independent verification failed"):
    if not condition:
        raise AssertionError(message)


def verify():
    archive = ROOT / "results/independent"
    receipt = read_object(archive / "receipt.json")
    require(receipt["status"] in {"local_verified_pending_clean_replay", "verified_clean_replay"}, "unexpected receipt status")
    for name, expected in receipt["reports_sha256"].items():
        require(digest((archive / name).read_bytes()) == expected, name)
    require(receipt["controller_sha256"] == digest((ROOT / "maam/independent.py").read_bytes()), "controller_sha256 mismatch")
    require(receipt["replay_runner_sha256"] == digest((ROOT / "scripts/check_independent.py").read_bytes()), "replay_runner_sha256 mismatch")
    with tempfile.TemporaryDirectory() as temp:
        summary = restore_archive(archive, Path(temp) / "run")
    require(summary["status"] == "completed" and summary["registered_workers"] == 40, "summary status/workers mismatch")
    require(summary["freeze_commit"] == receipt["freeze_commit"], "freeze_commit mismatch")
    require(summary["attempts"] == receipt["original_attempts"], "attempts mismatch")
    require(summary["scope"]["generation_budget_verified"] is False, "generation_budget_verified changed")
    require(summary["scope"]["held_out_evaluation"] is False, "held_out_evaluation changed")
    require(summary["scope"]["training_eligible"] is False, "training_eligible changed")
    require(summary["scope"]["fair_model_performance_claim"] is False, "fair_model_performance_claim changed")
    if receipt["status"] == "verified_clean_replay":
        validation = read_object(archive / "validation.json")
        require(receipt["workflow_conclusion"] == "success", "workflow_conclusion mismatch")
        require(validation["status"] == "passed" and validation["attempts"] == summary["attempts"], "validation status/attempts mismatch")
        require(all(c["matched"] for c in validation["cases"]), "validation case unmatched")
        require(validation["original_summary_sha256"] == digest((archive / "summary.json").read_bytes()), "original_summary_sha256 mismatch")
        require(validation["original_scope"] == summary["scope"], "original_scope mismatch")
        require(sum(c["original_infrastructure_failure"] for c in validation["cases"]) == len(summary["infrastructure_failures"]), "infrastructure_failures count mismatch")
    print("Independent-context cohort: complete original requests, prompts, attempts, feedback and cost inventories replayed; generation-budget limits remain explicit.")


if __name__ == "__main__":
    verify()
