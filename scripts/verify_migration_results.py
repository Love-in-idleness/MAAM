#!/usr/bin/env python3
"""Replay archived accounting and fingerprints; fresh Lean runs are separate."""
import json
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from maam.common import data_fingerprints_match, digest, is_sha256_hex
from maam.legacy.migration import load_suite


def read(path):
    return json.loads(path.read_text())


def require(condition, message="migration verification failed"):
    if not condition:
        raise AssertionError(message)


def check_pair(comparison,left,right,tasks,package_tokens):
    require(comparison["held_out_evaluation"] is False and comparison["training_eligible"] is False, "scope flags changed")
    require(comparison["generation_budget_verified"] is False, "generation_budget_verified changed")
    require(left["condition"]=="baseline" and right["condition"]=="treatment", "condition order mismatch")
    require(left["fingerprints"]==right["fingerprints"]==comparison["fingerprints"], "pair fingerprints mismatch")
    require(left["budget"]==right["budget"]==comparison["budget"], "pair budget mismatch")
    require(left["solver"]==right["solver"]==comparison["solver"], "pair solver mismatch")
    task_ids=[t["id"] for t in tasks]
    sets=[]
    for report in (left,right):
        require([t["id"] for t in report["tasks"]]==task_ids, "task order mismatch")
        solved=set()
        for task,row in zip(tasks,report["tasks"]):
            require(all(row[k]==task[k] for k in ("id","split","goal","module","family")), "task metadata mismatch")
            require(len(row["attempts"])<=report["budget"]["max_attempts_per_task"], "attempt cap exceeded")
            chosen=row["selected"]
            if chosen is None:
                require(row["status"]=="not_observed_solved", "unsolved status mismatch")
                continue
            require(row["status"]=="verified", "verified status mismatch")
            target=chosen["target"]
            require(target["name"]=="Submission.solve" and target["expected"]==task["goal"], "target mismatch")
            require(target["goal_preserved"] is True, "goal_preserved mismatch")
            src=target["source"]
            require(src["declaration_tokens"]==src["signature_tokens"]+src["body_tokens"]+1, "source partition mismatch")
            require(chosen["proof_source_tokens"]>=src["declaration_tokens"], "proof_source_tokens mismatch")
            require(chosen["package_source_tokens"]==(0 if report["condition"]=="baseline" else package_tokens), "package_source_tokens mismatch")
            solved.add(task["id"])
        sets.append(solved)
    require(comparison["coverage"]["baseline"]==sorted(sets[0]), "baseline coverage mismatch")
    require(comparison["coverage"]["treatment"]==sorted(sets[1]), "treatment coverage mismatch")
    common=sets[0]&sets[1]
    ledger=comparison["common_task_source_ledger"]
    require(ledger["task_ids"]==sorted(common), "common task_ids mismatch")
    costs=[sum(t["selected"]["proof_source_tokens"] for t in r["tasks"] if t["id"] in common)
           for r in (left,right)]
    require(ledger["baseline_tokens"]==(costs[0] if common else None), "baseline_tokens mismatch")
    require(ledger["treatment_including_package_tokens"]==(costs[1]+package_tokens if common else None), "treatment_including_package_tokens mismatch")
    require(ledger["package_tokens_charged_once"]==(package_tokens if common else None), "package_tokens_charged_once mismatch")
    require(ledger["net_tokens_saved"]==(costs[0]-costs[1]-package_tokens if common else None), "net_tokens_saved mismatch")
    for row,a,b in zip(comparison["tasks"],left["tasks"],right["tasks"]):
        require(row["id"]==a["id"]==b["id"], "task row id mismatch")
        before,after=a["selected"],b["selected"]
        require(row["local_body_tokens_saved"]==(before["target"]["source"]["body_tokens"]-after["target"]["source"]["body_tokens"] if before and after else None), "local_body_tokens_saved mismatch")
        require(row["local_expr_nodes_saved"]==(before["target"]["proof_expr_nodes"]-after["target"]["proof_expr_nodes"] if before and after else None), "local_expr_nodes_saved mismatch")


def verify():
    folder=ROOT/"results/migration"
    receipt=read(folder/"validation.json")
    require(receipt["status"]=="verified" and receipt["workflow_conclusion"]=="success", "receipt status mismatch")
    for filename,expected in receipt["reports_sha256"].items():
        require(digest((folder/filename).read_bytes())==expected, filename)
    frozen=load_suite(ROOT/"experiments/hom_kernel_migration/suite.json")
    comparison=read(folder/"comparison.json")
    data_keys=("suite_sha256","package_sha256","source_sha256")
    code_keys=("evaluator_sha256","reference_evaluator_sha256","checker_sha256")
    require(data_fingerprints_match(comparison["fingerprints"],frozen["fingerprints"],data_keys,code_keys=code_keys), "comparison fingerprints mismatch")
    provenance=comparison["reference_provenance"]
    require(provenance["reference_proofs_sha256"]==digest((ROOT/"experiments/hom_kernel_migration/reference_proofs.json").read_bytes()), "reference_proofs_sha256 mismatch")
    require(is_sha256_hex(provenance["runner_sha256"]), "runner_sha256 format mismatch")
    for condition in ("baseline","treatment"):
        p=comparison["provenance"][condition]
        require(p["code_commit"]==receipt["implementation_commit"], "code_commit mismatch")
        require(p["workflow_run_id"]==str(receipt["workflow_run_id"]), "workflow_run_id mismatch")
    # The archived M1 checker measured this exact byte-identical candidate.
    m1=read(ROOT/"results/theory-package-reference.json")
    require(m1["fingerprints"]["checker_sha256"]==comparison["fingerprints"]["checker_sha256"], "M1/M2 archived checker_sha256 mismatch")
    require(m1["fingerprints"]["source_sha256"]["Candidate"]==frozen["fingerprints"]["source_sha256"]["Candidate"], "Candidate source_sha256 mismatch")
    package_tokens=sum(s["source_tokens"] for s in m1["audits"]["treatment"]["sources"] if s["module"]=="Candidate")
    check_pair(comparison,read(folder/"baseline-summary.json"),read(folder/"treatment-summary.json"),frozen["manifest"]["tasks"],package_tokens)
    require(len(comparison["coverage"]["baseline"])==len(comparison["coverage"]["treatment"])==20, "coverage count mismatch")
    require(comparison["solver"]["mode"]=="supplied_reference", "solver mode mismatch")
    forward=read(folder/"forward-comparison.json")
    check_pair(forward,read(folder/"forward-baseline-summary.json"),read(folder/"forward-treatment-summary.json"),frozen["manifest"]["tasks"],package_tokens)
    require(forward["worker_artifacts_sha256"]==digest((ROOT/"experiments/hom_kernel_migration/skill_forward.json").read_bytes()), "worker_artifacts_sha256 mismatch")
    require(forward["solver"]["mode"]=="interactive_agent", "forward solver mode mismatch")
    require(forward["coverage"]["baseline"]==forward["coverage"]["treatment"]==["d02"], "forward coverage mismatch")
    negative=read(folder/"negative.json")
    require(data_fingerprints_match(negative["fingerprints"],frozen["fingerprints"],data_keys,code_keys=code_keys), "negative fingerprints mismatch")
    require(negative["status"]=="passed" and len(negative["cases"])==receipt["negative_cases"]==6, "negative cases mismatch")
    require(all(case["matched"] for case in negative["cases"].values()), "negative case unmatched")
    verified=read(folder/"verification.json")
    require(verified["status"]=="passed" and verified["verified_reference_witnesses"]==receipt["verified_reference_witnesses"]==40, "verified witnesses mismatch")
    require(len(verified["forward_workers"])==receipt["verified_skill_worker_witnesses"]==2, "forward_workers count mismatch")
    require(all(row["status"]=="verified" for row in verified["forward_workers"]), "forward worker not verified")
    print("M2 archived fingerprints, 40 reference witnesses, 2 skill-worker witnesses and accounting replayed.")


if __name__=="__main__":
    verify()
