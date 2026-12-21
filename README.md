# MAAM

[简体中文](README.zh-CN.md)

MAAM is a multi-backend research toolkit for measuring how formal mathematics is organised across proof assistants (currently **Lean 4** and **AnTT**). Its language-neutral mathematical core computes static compression, hierarchical dependency, and whole-package reuse metrics over cost-annotated dependency graphs, while pluggable backends handle source tokenization, kernel export, and fresh verification.

## Quick Start

Requires Python 3.11+ (core commands use only the Python standard library):

```bash
python -m maam score --corpus examples/paper_simple_lemma.json --name simple_lemma --format text
python -m maam rank --corpus examples/toy_corpus.json --format text
python -m maam audit-project --backend antt --project /path/to/antt/lib
python -m maam export-corpus --backend antt --project /path/to/antt/lib --output data/std.jsonl
```

The first command measures a supplied proof of `A ∧ B → B`, reporting reductive compression `T0 = 1` and proof-to-statement ratio `I0 = 4/3`. The second ranks a small synthetic corpus. All metrics depend on the chosen corpus, explicit `measurement_basis`, `kernel_build`, and primitive boundary.

## Documentation

### Research Objective & Plan
- [Architecture & Pipeline Separation](docs/ARCHITECTURE.md) — Three-layer principle/backend decoupling, split backend protocols, measurement-basis guards, four-pipeline layout, and `v0.1.0` archival boundary.
- [AnTT Backend Guide](docs/ANTT_BACKEND.md) — Pure-Python `"antt stored items 2"` binary reader, fresh `antt report --no-cache` + `antt-export` audit pipeline, `proposition: null` handling, and observed `std` library calibration.
- [Tool Reuse & Whole-Package Compression Objective](docs/REUSE_COMPRESSION_OBJECTIVE.md) — Current research focus, full-cost accounting, proof-selection rules, and stopping criteria.
- [Research Plan & Progress](docs/RESEARCH_PLAN.md) — Milestones (M0–M4), observed experimental evidence, and open research questions.

### User & Technical Guides
- [Metrics & Operational Definitions](docs/METRICS.md) — `T0`, `I0`, PageRank `I1`, `E_finite`, and known interpretive limits.
- [Data Formats](docs/DATA.md) — JSON schemas for reference corpora, precision handling, and finite proof hypergraphs.
- [Lean Adapter](lean/README.md) — Exporting declarations and dependencies from Lean 4 projects (`maam export-corpus --backend lean4`).
- [Theory-Package Evaluation](docs/THEORY_PACKAGES.md) — Isolated Lean verification and full-package cost ledgers.
- [Proof Precompression & Portfolio Accounting](docs/PROOF_PRECOMPRESSION.md) — Read-only complete-route measurement (`maam precompression --study ...`), charging shared modules once across optional adoption, mandatory delivery, and installed reuse.
- [Standalone Proof Compression Skill](docs/PROOF_COMPRESSION_SKILL.md) — Independent, zero-`maam`-dependency Lean 4 proof compression pipeline (`skills/compress-lean-proofs/`): dead-declaration tree-shaking, import minimization, local rewrites, Clean-Room re-proving, cross-module shared-lemma extraction, and read-only handoff to MAAM.
- [Cross-Paper Reuse & External Lean 4 Repositories](docs/EXTERNAL_REUSE.md) — Multi-repository Lake discovery, stratified foundation/assumption/sorry kernel auditing, and cross-paper whole-package compression (`maam external-discover`, `maam external-reuse --verify-kernel`).
- [Fixed-Snapshot Reproduction](docs/REPRODUCTION.md) — Mathlib snapshot (`d167cc6dc962ab340507362ea2f4bcfcff44f01b`) and monoid coverage experiments ([status](results/reproduction_status.json); full `reports/` archived on branch `archive/experiments` and Release `v0.2.0`).

## Current Status

- **Implemented**: Principle-vs-implementation decoupled multi-backend architecture (`v0.3.0`): (1) language-neutral mathematical and evaluation core (`score`/`rank`/`efficiency`/`precompression`/`mine-macros`/`accounting`) enforcing unified `module_syntax_tokens`, explicit `measurement_basis` & `kernel_build` mismatch rejection, and tri-state `proposition: true | false | null` roles; (2) pluggable **Lean 4** backend ([maam/backends/lean/](maam/backends/lean/)) with shared `MAAMSyntax.lean`, `Export.lean`, `KernelAudit.lean`, Palomar/`comparator` adapter, and cross-paper Lake cohort discovery; (3) pluggable **AnTT** backend ([maam/backends/antt/](maam/backends/antt/)) featuring a pure-Python `"antt stored items 2"` binary reader (zero custom Rust tools), fresh `antt report --no-cache` + `antt-export` auditing, `derived_dag_nodes` / `@clauses` separation, `reaches_univalence` and `CofSym` unfolding telemetry; (4) standalone zero-`maam`-dependency Lean proof compression Skill ([skills/compress-lean-proofs/](skills/compress-lean-proofs/)). Historical protocols stay isolated in `maam/legacy/`; complete historical `experiments/`, raw `results/`, and `reports/` are archived on branch `archive/experiments` and tag `v0.1.0`.
- **Observed**:
  - **AnTT `std` calibration (85 modules, 2,455 own declarations incl. 9 `@generated` + 29 `Prim.*` boundaries)**: fresh `antt report --no-cache` (`0.84s`) + `antt-export` (`1.62s`) verified clean (`verdict: verified_clean`, 0 axioms, 0 native extensions, 0 holes), measuring `185,503` `module_syntax_tokens` (`antt-syntax-v1`), `275,264` folded `alpha_kernel_dag_nodes` (`antt-stored-items-2-dag-v1`), `3,426` separated `derived_dag_nodes`, `354,389` raw kernel item DAG nodes, `109` declarations reaching univalence, `429` declarations with controlled unfolding, and `0` dependency cycles.
  - **Lean 4 benchmarks**: M1 hom/kernel reference migration shrinks local proof body `77 → 29` tokens while total nonshared source grows `89 → 353` tokens; on the four-goal group-theory benchmark ([examples/hom_kernel_compression/](examples/hom_kernel_compression/)), the standalone skill compresses baseline proofs `1985 → 1651` tokens and hands off read-only to `maam precompression`.
- **Open**: Cross-paper AnTT reuse cohorts, optional `antt-core --kernel proved` slow-kernel cross-check integration, baseline optimization sufficiency, causal concept attribution, broad held-out transfer, automatic multi-round candidate search, and learning-loop acceptance remain uncompleted.

## References

Metric implementations draw on [*Compression is all you need: Modeling Mathematics*](https://arxiv.org/abs/2603.20396v1) (ABFM) and [*Artificial Intelligence and the Structure of Mathematics*](https://arxiv.org/abs/2604.06107v1) (BDF).
