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

### Agent Integration (DSH / Codex / Antigravity)

Install persistently and connect your preferred coding agent via MCP + bundled companion skills (no LLM API keys or third-party Python dependencies required):

```bash
uv tool install git+https://github.com/Love-in-idleness/MAAM.git   # or: pip install -e .
maam-agents doctor --scope all
maam-agents setup --client dsh --dsh-profile web --dry-run         # or --client codex / antigravity
maam-agents setup --client dsh --dsh-profile web --yes
```

See [Unified Agent Integration (`maam_agents`)](docs/AGENT_INTEGRATION.md) for Antigravity native plugin installation, DSH/Codex lossless setup details, role scoping, and direct CLI fallback commands.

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
- [Standalone Math Theory Discovery Skill](docs/DISCOVER_MATH_THEORY_SKILL.md) — Independent, zero-`maam`-dependency Lean 4 Dual-Stroke discovery & verification loop (`skills/discover-math-theory/`): pre-formalization multi-candidate literature screening, deep-structure anti-rebranding self-checks, SHA-256-locked prior-art axiom allowlists, flagship kernel locking, adversarial zero-history double-blind fertility testing, and read-only handoff to MAAM.
- [Unified Agent Integration (`maam_agents`)](docs/AGENT_INTEGRATION.md) — Zero-dependency MCP stdio server, identical CLI fallback, routing skill (`skills/maam-workbench/`), scoped `doctor`, and lossless `setup` / Antigravity plugin bundler for **DSH**, **Codex**, and **Antigravity** (strictly one-way above `maam/` and `skills/`).
- [Cross-Paper Reuse & External Lean 4 Repositories](docs/EXTERNAL_REUSE.md) — Multi-repository Lake discovery, stratified foundation/assumption/sorry kernel auditing, and cross-paper whole-package compression (`maam external-discover`, `maam external-reuse --verify-kernel`).
- [Fixed-Snapshot Reproduction](docs/REPRODUCTION.md) — Mathlib snapshot (`d167cc6dc962ab340507362ea2f4bcfcff44f01b`) and monoid coverage experiments ([status](results/reproduction_status.json); full `reports/` archived on branch `archive/experiments` and Release `v0.2.0`).

## Current Status

- **Implemented**: Principle-vs-implementation decoupled multi-backend architecture (`v0.3.0+`): (1) language-neutral mathematical and evaluation core (`score`/`rank`/`efficiency`/`precompression`/`mine-macros`/`accounting`) enforcing unified `module_syntax_tokens`, explicit `measurement_basis` / `kernel_build` / `native_extensions` TCB guards, two-tier deterministic `(L, T_kernel)` Pareto comparison (`pareto_compare_static_kernel`, keeping `elaboration_steps` as non-gating diagnostics), multi-instance algorithm amortization with development/held-out split checks (`evaluate_algorithm_amortization`), and contract-encapsulation macro mining with unique-edge `encapsulation_health`; (2) pluggable **Lean 4** backend ([maam/backends/lean/](maam/backends/lean/)) with shared `MAAMSyntax.lean`, `Export.lean`, `KernelAudit.lean`, Palomar/`comparator` adapter, and cross-paper Lake cohort discovery; (3) pluggable **AnTT** backend ([maam/backends/antt/](maam/backends/antt/)) featuring a pure-Python `"antt stored items 2"` binary reader (zero custom Rust tools), fresh `antt report --no-cache` + `antt-export` auditing with deterministic `antt-steps-v1` capture, `derived_dag_nodes` / `@clauses` separation, `reaches_univalence` and `CofSym` unfolding telemetry, and full `CohortReuseBackend` over `antt-project.json` `mounts`; (4) standalone zero-`maam`-dependency Lean 4 Agent Skills: proof compression ([skills/compress-lean-proofs/](skills/compress-lean-proofs/)) and Dual-Stroke mathematical theory discovery with fail-closed multi-line axiom stratification, deep-structure anti-rebranding gates, and adversarial double-blind fertility verification ([skills/discover-math-theory/](skills/discover-math-theory/)). Historical protocols stay isolated in `maam/legacy/`; complete historical `experiments/`, raw `results/`, and `reports/` are archived on branch `archive/experiments` and tag `v0.1.0`.
- **Observed**:
  - **AnTT `std` calibration (85 modules, 2,455 own declarations incl. 9 `@generated` + 29 `Prim.*` boundaries)**: fresh `antt report --no-cache` (`0.84s`) + `antt-export` (`1.62s`) verified clean (`verdict: verified_clean`, 0 axioms, 0 native extensions, 0 holes), measuring `185,503` `module_syntax_tokens` (`antt-syntax-v1`), `275,264` folded `alpha_kernel_dag_nodes` (`antt-stored-items-2-dag-v1`), `3,426` separated `derived_dag_nodes`, `354,389` raw kernel item DAG nodes, and deterministic `199,086` `kernel_steps` / `1,237,227` `elaboration_steps` (`antt-steps-v1`); contract-encapsulation macro mining without `Prop` tags identifies `647` `eligible_opaque_sealed` declarations, `53` `open_unfolded_helper`s, `219` `opaque_sealed_macro`s (`min_jaccard = 0.9467` across 4 orders), and `78.30%` unique-edge sealed encapsulation retention (`2,115 / 2,701`).
  - **AnTT 6-library mounted cohort (`std` + `native`, `native-text`, `reals`, `reals-classical`, `solver`, `solver/examples`)**: `60 / 85` `std` modules imported (`70.59%` utilization; `31 / 85` reached in kernel DAG), observational deduplication savings of `620,440` tokens / `910,150` DAG / `635,720` kernel steps (`uniform_kernel_build = true`, `clean_kernel_axioms = true`, `causal_effect_established = false`); cross-library sealed retention reaches `91.18%–100%`; compute density jumps from `1.07` kernel steps/token in `std` and `1.40` in `solver` to `55.19` in `solver/examples` (`1,473,575 / 26,700`).
  - **Lean 4 compression & discovery calibration**: M1 hom/kernel reference migration shrinks local proof body `77 → 29` tokens while total nonshared source grows `89 → 353` tokens; on the four-goal group-theory benchmark ([examples/hom_kernel_compression/](examples/hom_kernel_compression/)), `compress-lean-proofs` compresses baseline proofs `1985 → 1651` tokens and hands off read-only to `maam precompression`. Across four open-discovery & zero-history double-blind rounds ([DISCOVER_MATH_THEORY_SKILL.md](docs/DISCOVER_MATH_THEORY_SKILL.md)), `discover-math-theory` reduced dead theory bloat from `52.4%` to `0%`, caught closure-collapsible facades and models-heavy hollow theories, and in Round 4 (Mathlib4 `v4.36.0` + `Foundation` + 15 audited prior-art axioms + live literature screening) verified a `17,086`-token `Theory.lean` (`158/158` multi-line axiom checks clean, `14/14` frozen flagships) achieving `96.3%` (`78/81`) blind transitive reuse, `3.30/5` adversarial blind review, and 4 unpredicted blind-discovered theorems while exposing a classical primitive reduction and concealed non-constructive `sSup`.
- **Open**: Optional `antt-core --kernel proved` slow-kernel cross-check integration, baseline optimization sufficiency, multi-round Author–Reviewer theory evolution toward Tier 3 paradigm shifts, strict causal concept attribution, broad held-out transfer, automatic multi-round candidate search, and learning-loop acceptance remain uncompleted.

## References

Metric implementations draw on [*Compression is all you need: Modeling Mathematics*](https://arxiv.org/abs/2603.20396v1) (ABFM) and [*Artificial Intelligence and the Structure of Mathematics*](https://arxiv.org/abs/2604.06107v1) (BDF).
