#!/usr/bin/env python3
"""Restore complete version/reuse evidence and check its receipt, without Lean."""
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from maam.evolution import restore_archive
from maam.theory import digest, read_object


def require(condition, message="evolution verification failed"):
    if not condition:
        raise AssertionError(message)


def verify():
    archive = ROOT / "results/evolution"
    receipt = read_object(archive / "receipt.json")
    for name, expected in receipt["reports_sha256"].items():
        require(digest((archive / name).read_bytes()) == expected, name)
    require(receipt["runner_sha256"] == digest((ROOT / "scripts/check_evolution.py").read_bytes()), "runner_sha256 mismatch")
    with tempfile.TemporaryDirectory() as temp:
        summary = restore_archive(archive, Path(temp) / "run")
    require(summary["status"] == "completed" and summary["registered_workers"] == 12, "evolution summary status/workers mismatch")
    require(receipt["attempts"] == summary["attempts"], "evolution attempts mismatch")
    require(receipt["freeze_commit"] == summary["freeze_commit"], "evolution freeze_commit mismatch")
    require(all(value is False for value in summary["scope"].values()), "evolution scope flags changed")
    if receipt["status"] == "verified_clean_replay":
        validation = read_object(archive / "validation.json")
        require(receipt["workflow_conclusion"] == "success", "workflow_conclusion mismatch")
        require(validation["status"] == "passed" and validation["attempts"] == summary["attempts"], "validation status/attempts mismatch")
        require(validation["summary_sha256"] == digest((archive / "summary.json").read_bytes()), "validation summary_sha256 mismatch")
        require(all(c["matched"] for c in validation["cases"]), "validation case unmatched")
    else:
        require(receipt["status"] == "local_verified_pending_clean_replay", "unexpected receipt status")
    print("Package ancestry, complete attempts, costs and later-use paths replayed; generation usage remains unknown.")
    return summary


if __name__ == "__main__":
    verify()
