# Cross-Paper Reuse & External Lean 4 Repositories

[简体中文](EXTERNAL_REUSE.zh-CN.md) | [Reuse & Compression Objective](REUSE_COMPRESSION_OBJECTIVE.md)

MAAM is no longer limited to a single Mathlib snapshot or Lean 4.24.0. This guide documents the multi-repository Lake adapter ([maam/lake_project.py](../maam/lake_project.py)), the unified DAG & stratified kernel auditor ([maam/KernelAudit.lean](../maam/KernelAudit.lean)), and the cross-paper theory-package reuse evaluator ([maam/cross_paper_reuse.py](../maam/cross_paper_reuse.py)).

## Target Ecosystems

The pipeline handles both standalone Lake libraries and multi-project period repositories:

- **`google-deepmind/formal-papers` + `PaperLib` + `formal-papers-<period>`**: a shared library (`PaperLib`) paired with standalone paper projects (`arxiv/*`, `journals/*`, `books/*`, each carrying its own `lakefile.toml`, `lean-toolchain`, and `formalization.yaml`) plus `@[megatheorem]` private axioms.
- **`google-deepmind/formal-quantum-computation`** and **`google-deepmind/formal-conjectures`**: domain-specific or conjecture-oriented Lean 4 Lake repositories with independent toolchains and dependencies.
- **`Palomar` / `leanprover/comparator` repositories**: single-repo submissions (`Challenge.lean`, `Solution.lean`, `comparator.json`, optional `formalization.yaml`) mapped into MAAM cohort `paper` entries via [maam/palomar_adapter.py](../maam/palomar_adapter.py) (`maam palomar-inspect --repo ... [--run-comparator]`).
- **Any custom Lean 4 / Lake library + downstream consumer projects**.

## Usage

### 1. Discover and Freeze a Cross-Paper Reuse Cohort

```bash
python -m maam external-discover \
  --package-root /path/to/formal-papers \
  --papers-root /path/to/formal-papers-2026 \
  --package-prefix PaperLib \
  --output cohort.json
```

Optional flags:
- `--candidate-subset-prefix PaperLib.Algebra` — restrict the declared candidate package `P` to a specific sub-namespace (charged with its full transitive closure inside `PaperLib`).
- `--assumption-prefix PaperLib` — treat axioms declared under these module prefixes as explicitly tracked assumption / megatheorem axioms rather than untracked axioms.
- `--baseline PAPER_ID=/path/to/no-package-baseline` — attach verified no-package baseline implementations to unlock strict controlled `D_A` vs. `D_B` compression accounting (baselines importing any candidate package module are rejected).

### 2. Evaluate Compression, Reuse Fanout, and Stratified Axioms

Static source and import-closure measurement (zero third-party Python dependencies):

```bash
python -m maam external-reuse --manifest cohort.json --output report.json
```

With live Lean 4 kernel dependency and stratified axiom auditing (compiles in an isolated temporary directory without polluting the external repositories; resolves each project's pinned `lean-toolchain` automatically unless `--lean` is passed):

```bash
python -m maam external-reuse --manifest cohort.json --verify-lean --output report-verified.json
```

Convenience script wrapper:

```bash
python scripts/evaluate_external_reuse.py --package-root /path/to/formal-papers --papers-root /path/to/formal-papers-2026
```

## Accounting & Epistemic Boundaries

1. **Whole-Package vs. Used-Closure Accounting**: Both `whole_declared_package` (`P_declared`) and `used_package_closure` (`P_closure`) are reported alongside `package_utilization_ratio`. Unused declarations inside `P_declared` are never hidden.
2. **Structural Primary Cost Ledger**: Uses [maam/structural_cost.py](../maam/structural_cost.py) (`module_lean_syntax_tokens` stripping comments, docstrings, whitespace, and header imports while retaining `variable`/`notation`/`macro`) and, under `--verify-lean`, strict alpha-equivalent `alpha_kernel_dag_nodes` plus non-fingerprinted local wall-clock `compile_timing`. Legacy `zlib-9`/`bzip2-9` byte metrics remain available via `--legacy-byte-metrics`.
3. **Observational vs. Controlled Comparison**:
   - Without no-package baselines, reports `comparison_kind = "observational_reuse_ledger"`, `causal_effect_established = false`, module `paper_fanout`, cumulative prefix amortization curves, `observational_shared_coverage_multiplier`, and `shared_distribution_savings` (`sum_standalone_papers - joint_shared_once`, explicitly labelled as a deduplication difference rather than a causal gain).
   - With complete no-package baselines for all cohort papers, reports `controlled_comparison` (`net_syntax_tokens_saved`, `outcome_syntax_tokens`, full ordered prefix curves, and optional `legacy_byte_delta` when `--legacy-byte-metrics` is set).
4. **Stratified Axiom Ledger**: Separates `core_axioms` (`propext`, `Classical.choice`, `Quot.sound`), `declared_assumption_axioms` (e.g., `@[megatheorem]` pillar axioms), and `untracked_or_sorry_axioms` (`sorryAx` or undeclared axioms). Only proofs with empty `declared_assumption_axioms` and empty `untracked_or_sorry_axioms` receive `unconditional_core_only = true`.
5. **Informal Faithfulness Boundary**: For AI-generated repositories such as `google-deepmind/formal-papers`, `formalization.yaml` provenance is preserved and `informal_statement_faithfulness_verified` remains explicitly `false`: Lean kernel verification checks formal derivations from stated definitions and axioms, not faithfulness to the original informal paper.
