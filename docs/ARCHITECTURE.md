# Architecture & Pipeline Separation

[简体中文](ARCHITECTURE.zh-CN.md) | [README](../README.md) | [AnTT Backend](ANTT_BACKEND.md) | [Proof Compression Skill](PROOF_COMPRESSION_SKILL.md) | [Theory Discovery Skill](DISCOVER_MATH_THEORY_SKILL.md) | [Agent Integration](AGENT_INTEGRATION.md)

MAAM separates **mathematical evaluation principles** from **proof-assistant implementations** (`Lean 4`, `AnTT`), and separates **proof production**, **proof compression**, **read-only evaluation**, and **historical archives** into four independent pipelines.

## Core Decoupling Principle

MAAM's mathematical engine (`T0`/`I0`/`I1`, PageRank, whole-package accounting, amortization, and greedy macro mining) depends strictly on three backend-supplied contracts:

1. A cost-annotated dependency graph (`CorpusIR`) with tri-state `proposition: true | false | null` roles;
2. A structured kernel/static verification verdict (`AuditIR`); and
3. Explicit `measurement_basis` (e.g. `lean4-syntax-v1`, `antt-syntax-v1`, `lean4-expr-alpha-dag-v1`, `antt-stored-items-2-dag-v1`, `antt-steps-v1`), `kernel_build`, and `native_extensions` TCB tags. Comparisons across mismatched bases, builds, or native TCB extensions fail closed. Deterministic `(L, T_kernel)` Pareto dominance (`pareto_compare_static_kernel`) prevents reduction-cost smuggling without fabricating deterministic kernel steps for Lean 4.

## Four-Pipeline Layout

| Pipeline | Location | Responsibility | Coupling Contract |
| --- | --- | --- | --- |
| **1. Proof Production / Migration** | External solvers, humans, or [skills/evaluate-theory-package/](../skills/evaluate-theory-package/SKILL.md) | Produce compilable formal proofs and candidate theory packages; track provider usage externally | Zero provider SDKs or API billing inside `maam/` |
| **2. Standalone Lean 4 Skills (Compression & Theory Discovery)** | [skills/compress-lean-proofs/](../skills/compress-lean-proofs/SKILL.md) & [skills/discover-math-theory/](../skills/discover-math-theory/SKILL.md) (auto-discovered via [.agents/skills.json](../.agents/skills.json)) | Proof compression/refactoring (`VerifyEquiv.lean`, Clean-Room re-proving, shared-lemma extraction) and Dual-Stroke mathematical theory discovery (pre-formalization literature screening, deep-structure anti-rebranding self-checks, SHA-256-locked prior-art allowlists, flagship kernel locks, adversarial blind fertility kits) | Zero `maam` imports; emit unified `module_syntax_tokens` and read-only JSON receipts (`study.json`, `discovery-receipt.json`, `blind-kit/`) |
| **3. Read-Only Multi-Backend Evaluation Engine (`maam/`)** | [maam/](../maam/) core + [maam/backends/lean/](../maam/backends/lean/) + [maam/backends/antt/](../maam/backends/antt/) | Compute `T0`/`I0`/`I1`/`E_F`, multi-backend `export-corpus` & `audit-project`, `precompression`, `mine-macros`, Palomar/`comparator` ingestion, and cross-paper `external-reuse` | Pure read-only evaluator; language-neutral core never imports concrete backends directly |
| **4. Historical Studies & Releases** | Branch `archive/experiments`, Git tag `v0.1.0`, GitHub Releases (`v0.2.0`+) | Preserve immutable historical `experiments/`, raw `results/`, full `reports/`, and pre-split controllers (`v0.1.0`) off `main` | Verified via data SHA-256 fingerprints and accounting replay |

## Three-Layer Structure Inside `maam/`

- **Layer 1 — Language-Neutral Mathematical & IR Core:** [common.py](../maam/common.py), [corpus.py](../maam/corpus.py), [numeric.py](../maam/numeric.py), [monoids.py](../maam/monoids.py), [pagerank.py](../maam/pagerank.py), [calculator.py](../maam/calculator.py), [proofs.py](../maam/proofs.py), [attribution.py](../maam/attribution.py), [compression.py](../maam/compression.py) (opt-in legacy byte metrics). Zero proof-assistant keywords or backend imports.
- **Layer 2 — Multi-Backend Protocols & Structural Evaluation:** [backend.py](../maam/backend.py) (`SourceAnalysisBackend`, `KernelExportBackend`, `CohortReuseBackend`, `assert_compatible_measurements`, `pareto_compare_static_kernel`), [cohort.py](../maam/cohort.py), [structural_cost.py](../maam/structural_cost.py), [precompression.py](../maam/precompression.py), [macro_mining.py](../maam/macro_mining.py) (including contract-encapsulation macro mining and unique-edge `encapsulation_health`), [accounting.py](../maam/accounting.py) (cross-paper cohort reuse + `evaluate_algorithm_amortization`), [cli.py](../maam/cli.py), and [backends/registry.py](../maam/backends/registry.py).
- **Layer 3 — Pluggable Formal Backends:**
  - **Lean 4 ([maam/backends/lean/](../maam/backends/lean/)):** `backend.py`, `tokenizer.py`, `project.py`, `exporter.py`, `sandbox.py`, `discovery.py`, `audit.py`, `palomar.py`, and single-file Lean scripts `MAAMSyntax.lean` / `Export.lean` / `KernelAudit.lean` (kept byte-identical via [scripts/sync_lean_shared.py](../scripts/sync_lean_shared.py)).
  - **AnTT ([maam/backends/antt/](../maam/backends/antt/)):** `backend.py`, `tokenizer.py`, `project.py`, `export_reader.py` (pure-Python `"antt stored items 2"` binary parser), `exporter.py`, `audit.py`, `discovery.py` (`CohortReuseBackend` via `mounts`). Zero imports from `maam.backends.lean` or `maam.legacy`, and zero custom Rust crates.
- **Isolated Historical Namespace ([maam/legacy/](../maam/legacy/)):** Retains `theory.py`, `migration.py`, `baseline.py`, `reuse.py`, `ablation.py`, and `index.py` strictly for replaying archived Lean 4.24 calibration suites and keeping the fingerprinted `skills/evaluate-theory-package/SKILL.md` intact, with zero top-level compatibility shims in `maam/`.

## Provenance & Branch Storage Policy

- **Strictly enforced:** Frozen input SHA-256 fingerprints, `measurement_basis` compatibility, `kernel_build` consistency, kernel goal equivalence, and axiom policies.
- **Informational only:** Tool version (`tool_version`), `git_commit`, and wall-clock compile/audit timings.
- **`main` vs `archive/experiments` vs `data/`:** `main` keeps source code, standalone skills, bilingual docs, minimal active fixtures (`examples/`, active `experiments/*`, small Apache-2.0 AnTT vectors in `tests/fixtures/antt/`), and deterministic core baselines; `archive/experiments` holds append-only historical bundles and full `reports/`; `data/` stays `.gitignore`d.
