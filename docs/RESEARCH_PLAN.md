# Research Plan and Progress

[简体中文](RESEARCH_PLAN.zh-CN.md) | [Current Objective](REUSE_COMPRESSION_OBJECTIVE.md)

## Current Phase (2026-10-29)

The active research entry point is [Tool Reuse and Whole-Package Compression](REUSE_COMPRESSION_OBJECTIVE.md), focusing on whether proof savings offset the complete cost of introducing reusable mathematical tools under fixed goals and strict verification. Earlier designs, trials, and historical experiment logs remain archived under `docs/` without creating new API call allowances.

## Research Objective

MAAM evaluates new propositions, definitions, and cohesive **candidate theory packages** (definitions, properties, lemmas, and transport bridges) in Lean to provide auditable feedback for mathematical exploration and future AI learning:

- **Evaluation unit**: A candidate theory package (`base`, `core`, `declarations`, `bridges`, `dependencies`, `conjectures`, `applicability`, `provenance`) evaluated jointly first, then inspected via ablations (e.g., naming only, definitions only, full package) rather than summing static node scores.
- **Core comparison**: With background library `K`, predetermined task set `T`, and proof-search budget `B` fixed, compare `Run(K, T, B)` vs. `Run(K + P, T, B)`, charging the complete cost of `P` once and keeping source size, internal proof size, search resources, verification time, and solved goals separate.
- **Comparison outputs**: Contextual dominance, trade-offs (incomparability), empirical equivalence, or insufficient evidence — no single scalar score or universal ranking is forced.
- **Role of static metrics**: Static metrics ([METRICS.md](METRICS.md)) remain descriptive and retrieval signals, not validated predictors of a new concept's future value.

## Milestones & Progress Summary

| Phase | Target Deliverable | Implemented Controls | Observed Evidence | Remaining Gaps |
| --- | --- | --- | --- | --- |
| **M0: Design** | Scope, package schema, evidence conventions | Complete (`RESEARCH_PLAN`, `REUSE_COMPRESSION_OBJECTIVE`, theoretical notes) | — | Cognitive/future-value models deferred as non-blocking research |
| **M1: Verified Comparison** | Isolated Lean runner, manifests, hom/kernel reference migration, audit checks | Complete ([THEORY_PACKAGES.md](THEORY_PACKAGES.md), [COMPRESSED_PACKAGES.md](archive/COMPRESSED_PACKAGES.md)) | Local proof body `77 → 29` tokens; total nonshared source `89 → 353` tokens | Single reference task; does not establish general value |
| **M2: Systematic Migration** | ~20 goals, `evaluate-theory-package` skill, metered LLM interface, held-out split | Partially complete: independent contexts, DeepSeek stage-gated & budgeted runner, retained-proof selector, bounded old-tool sweeps, guidance/construction trials, v2 theorem contract | 40 verified independent witnesses; formal metered v1: 16 DeepSeek calls (US\$0.296767125 est.), 13/16 verified, 5 shared goals `2572 → 3679` tokens (incl. 1100-token package); guidance trial `24/24` (26 calls, US\$0.057759); construction trial `24/24` (39 calls, exposed `def/theorem` contract ambiguity); v2 contract `12/12` fixed controls & 449 passing tests | Baseline optimization sufficiency, strict causal attribution, broader task coverage, and held-out effectiveness remain unaccepted |
| **M3: Packages & Delayed Value** | Ablations, version archives, cost/use comparison, multi-round search | Partially complete: ablations, `v1 → v2` evolution, provenance adapter, read-only v2 structural portfolio accounting (`module_lean_syntax_tokens` + `alpha_kernel_dag_nodes`, [METRICS.md](METRICS.md)), cross-paper external Lake auditing + Palomar/`comparator` adapter ([EXTERNAL_REUSE.md](EXTERNAL_REUSE.md)), experimental greedy macro mining & factorable compression debt (`maam mine-macros`), safe-filtered `MAAMSyntax.lean` exporter, isolated `maam/legacy/` Step-1 retirement, standalone `compress-lean-proofs` skill ([PROOF_COMPRESSION_SKILL.md](PROOF_COMPRESSION_SKILL.md); pre-split monolith archived at `v0.1.0`), and standalone Dual-Stroke discovery & adversarial double-blind fertility skill `discover-math-theory` ([DISCOVER_MATH_THEORY_SKILL.md](DISCOVER_MATH_THEORY_SKILL.md)) | 2 dev goals after DeepSeek old-tool search: `367 → 186` tokens (`121 + 1100 = 1221` with package); precompression calibration `405 → 233 → 173` bytes (`-60` optional diff); standalone skill four-goal refactoring v2: `1985 → 1651` tokens / `7756 → 6776` bytes / `1786 → 1660` joint `zlib-9` bytes ([`archive/experiments:results/proof-refactoring-v2.json`](https://github.com/Love-in-idleness/MAAM/blob/archive/experiments/results/proof-refactoring-v2.json)); MAAM v2.1 passes all 4 falsification tests (monoid $A_n$ planted macro recovery, live Lean 4 alpha/comment/variable/notation invariance, `native_decide`/`omega`/`decide` exposure, and 6/6 zero-cycle `formal-papers` hubs under strict DAG mode); 4-round open discovery calibration cut dead theory bloat `52.4% → 0%` and in Round 4 reached `96.3%` (`78/81`) blind transitive reuse and `3.30/5` adversarial blind review with 4 unpredicted theorems while exposing a classical primitive reduction and concealed `sSup` | Held-out transfer of extracted lemmas, multi-round Author–Reviewer theory evolution toward Tier 3 paradigm shifts, single-variable causal ablations of discovery controls, large-scale `grh-lean` commit-pinned runs, and metered model usage remain incomplete |
| **M4: Learning Interface** | Replayable traces, preference/comparison datasets, training feedback adapter | Not started | — | Replayable training loop and reward-hacking checks unimplemented |

## Protocol Principles

1. **Freeze & isolate**: Fix base library, goals, equivalence criteria, cost conventions, prover config, and budgets. Check transitive imports and automation so candidate concepts cannot leak into the baseline.
2. **Dev/held-out split**: Group tasks by reasoning pattern so near-duplicates do not cross splits. Develop candidates only on development tasks; once held-out results inform revisions, fresh unused tasks are required.
3. **Local migration & retention**: Preserve verified originals. Adopt a migrated proof only when verified and strictly shorter in complete `Proof` source tokens; record longer reusable decompositions separately.
4. **Honest accounting**: Report gross savings and net savings after charging `P` once. Retain failed/interrupted runs and keep unknown generation costs unknown rather than zero.

## Archived Design & Experiment Index

Historical documents in `docs/` remain preserved as immutable records of earlier stages:

- **Baselines, precompression & refactoring**: [BASELINE_PREPARATION.md](archive/BASELINE_PREPARATION.md), [BASELINE_SEARCH.md](archive/BASELINE_SEARCH.md), [BASELINE_METHODS.md](archive/BASELINE_METHODS.md), [BASELINE_STABILITY.md](archive/BASELINE_STABILITY.md), [MODEL_BASELINE.md](archive/MODEL_BASELINE.md), [RETAINED_COMPRESSION.md](archive/RETAINED_COMPRESSION.md), [MODEL_PORTFOLIO.md](archive/MODEL_PORTFOLIO.md), [PROOF_PRECOMPRESSION.md](PROOF_PRECOMPRESSION.md), [GROUPED_PROOF_SEARCH.md](archive/GROUPED_PROOF_SEARCH.md), [PROOF_REFACTORING.md](archive/PROOF_REFACTORING.md)
- **Migration & metered trials**: [MIGRATION_PROTOCOL.md](MIGRATION_PROTOCOL.md), [INDEPENDENT_EXPERIMENT.md](archive/INDEPENDENT_EXPERIMENT.md), [GENERATION.md](archive/GENERATION.md), [METERED_TRANSFER.md](archive/METERED_TRANSFER.md), [PACKAGE_ABLATIONS.md](archive/PACKAGE_ABLATIONS.md), [VERSION_EVOLUTION.md](archive/VERSION_EVOLUTION.md)
- **Method use & contracts**: [METHOD_RESEARCH_DESIGN.md](archive/METHOD_RESEARCH_DESIGN.md), [METHOD_USE.md](archive/METHOD_USE.md), [CLOSURE_TRANSPORT.md](archive/CLOSURE_TRANSPORT.md), [CONSTRUCTION_USE.md](archive/CONSTRUCTION_USE.md), [THEOREM_CONTRACT.md](archive/THEOREM_CONTRACT.md), [METHOD_REUSE_REVIEW.md](archive/METHOD_REUSE_REVIEW.md)
- **Theoretical notes**: [COMPRESSION_FRAMEWORK.md](archive/COMPRESSION_FRAMEWORK.md), [COGNITIVE_COMPRESSION.md](archive/COGNITIVE_COMPRESSION.md), [PROOF_METHODS.md](archive/PROOF_METHODS.md), [EXECUTABLE_METHOD.md](archive/EXECUTABLE_METHOD.md)
