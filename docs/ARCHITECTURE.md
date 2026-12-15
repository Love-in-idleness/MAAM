# Architecture & Pipeline Separation

[简体中文](ARCHITECTURE.zh-CN.md) | [README](../README.md) | [Standalone Proof Compression Skill](PROOF_COMPRESSION_SKILL.md)

MAAM separates **proof production**, **proof compression**, **read-only evaluation**, and **historical study archives** into distinct pipelines communicating only through read-only Lean source snapshots and JSON manifests.

## Four-Pipeline Layout

| Pipeline | Location | Responsibility | Coupling Contract |
| --- | --- | --- | --- |
| **1. Proof Production / Migration** | External solvers, humans, or [skills/evaluate-theory-package/](../skills/evaluate-theory-package/SKILL.md) | Produce compilable Lean 4 proofs and candidate theory packages; track provider usage externally | Zero provider SDKs or API billing inside `maam/` |
| **2. Proof Compression & Refactoring** | [skills/compress-lean-proofs/](../skills/compress-lean-proofs/SKILL.md) (auto-discovered via [.agents/skills.json](../.agents/skills.json)) | Tree-shake dead declarations, minimize imports, apply local rewrites, extract cross-module shared lemmas, and enforce Challenge-Solution kernel equivalence (`VerifyEquiv.lean`) | Zero `maam` imports; exports read-only receipts and `study.json` |
| **3. Read-Only Evaluation Engine (`maam/`)** | [maam/](../maam/) (~4,470 Python LOC + 2 unified Lean scripts: `Export.lean` & `KernelAudit.lean`) | Compute static interest metrics (`T0`/`I0`/`I1`/`E_F`), streaming JSONL Lean export, DAG-deduplicated kernel auditing with 3-tier stratified axioms, joint byte compression (`zlib-9`/`bzip2-9`), 3-part portfolio accounting, theory-package audits/ablations, and multi-repo cross-paper reuse | Read-only evaluator; no proof rewriting or LLM API calls |
| **4. Historical Studies & Releases** | Branch `archive/experiments`, Git tag `v0.1.0`, GitHub Releases (`v0.2.0`+) | Preserve immutable historical `experiments/`, raw `results/`, full `reports/`, and pre-split controllers (`v0.1.0`) off `main`; publish verified results + visual charts on Releases | Checked by data/input SHA-256 and accounting replay, not brittle script-byte locks |

## Layered Dependency Graph Inside `maam/`

- **Layer 0 — Zero-business-logic primitives:** [common.py](../maam/common.py) (`canonical`, `digest`, `inside`, `seal`/`unseal`, `session_lock`, `data_fingerprints_match`), [corpus.py](../maam/corpus.py), [numeric.py](../maam/numeric.py), [compression.py](../maam/compression.py), [lean_sandbox.py](../maam/lean_sandbox.py).
- **Layer 1 — Static interest metrics & unified streaming Lean export:** [pagerank.py](../maam/pagerank.py), [calculator.py](../maam/calculator.py), [proofs.py](../maam/proofs.py), [index.py](../maam/index.py), [monoids.py](../maam/monoids.py), [lean.py](../maam/lean.py), [Export.lean](../maam/Export.lean) (single streaming JSONL format with optional contextual source-token parsing).
- **Layer 2 — Modern portfolio accounting & multi-repo external reuse:** [attribution.py](../maam/attribution.py), [reuse.py](../maam/reuse.py), [precompression.py](../maam/precompression.py), [lake_project.py](../maam/lake_project.py), [external_discovery.py](../maam/external_discovery.py), [external_audit.py](../maam/external_audit.py), [external_accounting.py](../maam/external_accounting.py), [cross_paper_reuse.py](../maam/cross_paper_reuse.py) (facade), [KernelAudit.lean](../maam/KernelAudit.lean) (unified linear-time DAG `Expr` auditor with 3-tier stratified axioms, optional import whitelists, goal equivalence, source token splits, and module inventories). These modules depend only on Layer 0—never on legacy `migration.py` or `theory.py`.
- **Layer 3 — Controlled reference / migration / ablation evaluators:** [theory.py](../maam/theory.py), [migration.py](../maam/migration.py), [ablation.py](../maam/ablation.py), [baseline.py](../maam/baseline.py) (all sharing the unified [KernelAudit.lean](../maam/KernelAudit.lean)).

## Provenance Policy: Data Fingerprints vs. Code Evolution

- **Strictly enforced:** Frozen input data fingerprints (`experiment_sha256`, `suite_sha256`, `package_sha256`, `source_sha256`, `study_sha256`, `cohort_manifest_sha256`), sealed record integrity, Lean kernel goal equivalence, and axiom policies.
- **Informational only:** Tool version (`tool_version`), `git_commit`, and historical `evaluator_sha256` / `checker_sha256` digests recorded in archived runs. Bugfixes and upgrades to evaluators are tracked through Git commits and releases (e.g., `v0.1.0`), rather than failing replay whenever source bytes change.

## Branch & Release Storage Policy

- **`main`**: Engineering source code (`maam/`), standalone Agent Skills (`skills/`), bilingual core docs (`docs/`), and minimal CI fixtures (`examples/`, 4 active `experiments/*` suites, and deterministic regression baselines in `results/`).
- **`archive/experiments`**: Permanent append-only archive of all 15 frozen `experiments/` suites, all 64 historical and v2 `results/` bundles (including `independent/`, `evolution/`, `ablation/`, `migration/`), and full `reports/` (Mathlib & monoids).
- **`data/`**: Local scratch workspace, `.gitignore`d and never pushed.
- **GitHub Releases (`v0.2.0`+)**: Attach only verified run results and visual charts generated by [scripts/generate_release_charts.py](../scripts/generate_release_charts.py).

## Where Pre-Split Modules Live

The pre-split proof-refactoring, grouped-search, single-task baseline-search, DeepSeek metered generation/transfer runners, and one-off historical trial controllers (`independent`, `evolution`, `method_use`, `construct_use`, `closure_transport`, `theorem_contract`) remain permanently reproducible at Git tag and GitHub Release `v0.1.0`.
