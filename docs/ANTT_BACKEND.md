# AnTT Backend Guide

[简体中文](ANTT_BACKEND.zh-CN.md) | [Architecture](ARCHITECTURE.md) | [README](../README.md)

The AnTT backend ([maam/backends/antt/](../maam/backends/antt/)) integrates MAAM with **AnTT** (cubical dependent type theory, without pulling in the wider Rattle systems compiler) using **zero custom Rust crates**.

## Design & Official Tool Pipeline

1. **Static Analysis ([tokenizer.py](../maam/backends/antt/tokenizer.py), [project.py](../maam/backends/antt/project.py)):**
   - Parses `antt-project.json` (`name`, `src`, `mounts`, `native-extensions`, `axioms`) and walks `<src>/Lib.antt` via `mod` / `pub mod` (preserving logical paths so standard symlinks such as `lib/src/*.antt -> ../../third_party/...` resolve identically to AnTT).
   - Tokenizes AnTT surface syntax under measurement basis `antt-syntax-v1`: strips `--` line comments and nested `{- ... -}` comments (`{-# ... #-}` included), **preserves holes** (`{! ... !}`, `?`, `?name`), strips only bare header declarations (`[pub] mod Name`, bare `use`, bare `from ... use`), and counts parameterized `mod ... where`, applied `use`/`from` lines, record `open t use`, `infix*`, `unfolding`, `ruleset`, `instances`, `instance`, and `abbrev` inside `module_syntax_tokens`.
2. **Fresh Two-Stage Kernel Audit, Deterministic Step Capture & Binary DAG Reader ([export_reader.py](../maam/backends/antt/export_reader.py), [audit.py](../maam/backends/antt/audit.py), [exporter.py](../maam/backends/antt/exporter.py)):**
   - Stage 1 invokes `antt report --no-cache <project_dir>` to capture structured verdicts, hole counts, `trust.assumed`, `trust.on_trust_by_module`, `trust.native_extensions`, normalized `kernel_build` (`src-<hash>`), and deterministic per-module `kernel_steps` + `elaboration_steps` (`compute_measurement_basis = "antt-steps-v1"`, strictly gated on `admitted_full`, `reused_declarations == 0`, and `elaborated_this_run == true` across every own module; otherwise `null`).
   - Stage 2 (only when admitted in full with zero holes, zero unaccepted axioms, and zero `on_trust` items) invokes official `antt-export [--natives] -o <tmp> <src_dir>` into a fresh temporary directory and decodes `"antt stored items 2"` in pure Python (`dag_measurement_basis = "antt-stored-items-2-dag-v1"`).
   - **Trust Model Honesty:** Per AnTT's `docs/export-format.md`, SHA-256 digests in `"antt stored items 2"` verify per-message encoding integrity, not name-to-digest binding or admission provenance. Therefore MAAM only accepts `.antt-export` files produced freshly during its own invocation of `antt-export`, never pre-exported external binaries.
3. **Mounted Cross-Library Cohort Reuse ([discovery.py](../maam/backends/antt/discovery.py)):**
   - Implements `CohortReuseBackend` via `antt-project.json` `mounts` (supporting mount aliases, in-repo symlinks, and strict anti-leak baseline checks).
   - Because `antt-export` prunes unreached declarations from mounted libraries, `audit_cohort_package` audits the shared package directly once so every package module receives unpruned `alpha_kernel_dag_nodes` and `kernel_steps`, while each downstream library records its own unpruned metrics, reached kernel package closure, and cross-library sealed encapsulation retention.

## Accounting & Projection Rules

- **No Native `Prop` & Contract-Encapsulation Macro Mining:** AnTT has no `Prop` sort or proof irrelevance. Definitions are emitted with `kind = "definition"` and `proposition = null` unless declared via `--proposition NAME`. `Calculator` records `comparison_basis = "all_bodied_declarations_no_proposition_kind"` when no explicit targets are given. In `mine-macros`, sealed non-`Prop` declarations (`is_sealed = true`) are partitioned by kernel contract boundaries: items with zero signature consumers and zero live `CofSym` unfolding consumers qualify as `eligible_opaque_sealed` for $\Delta_{\text{inline}}$ greedy macro mining, whereas sealed items explicitly unfolded by downstream bodies are protected separately as `open_unfolded_helper`. Sealed abstraction retention (`sealed_encapsulation_retention_ratio`) is counted over unique cross-declaration edges, cleanly separated from transparent `abbrev` edges.
- **Deterministic `(L, T_kernel)` Pareto & Native TCB Guard:** `pareto_compare_static_kernel` compares `(L_static, T_kernel)` whenever `compute_deterministic = true` (classifying `strictly_improved`, `tied`, `space_time_tradeoff` incl. `compressed_static_inflated_kernel`, or `strictly_worse`), keeping front-end `elaboration_steps` as a non-gating diagnostic. Comparisons across mismatched `native_extensions`, `compute_measurement_basis`, `measurement_basis`, or `kernel_build` fail closed.
- **Compiler-Generated Item Folding:** Sealed definitions (`M.f`, `M.f.@unfolding`, `M.@{f}`) and pre-definition `@where` / `@0` helpers fold onto their owner declaration `M.f` in strict kernel topological order (`item.number`). Post-definition `@clauses` definitional-equation checks are recorded in `backend_telemetry.clause_check_dag_nodes` rather than pulling reverse-order references across mutual blocks. `Prim.*` and the 7 kernel prelude definitions map to `primitive` boundaries.
- **Data Declaration Derived-Term Separation:** User-facing `formation_ty` + `ctor_ty` + HIT `faces` count toward `signature_dag_nodes` / `alpha_kernel_dag_nodes`; kernel-derived `elim_ty`, `ctor_tm`, and `iota.lhs/rhs` are reported separately in `derived_dag_nodes`.
- **Observational Telemetry Only (Not Injected into Scores):**
  - `reaches_univalence`: transitive reachability of cubical univalence tags `V`/`VIn`/`VProj` (44/45/46).
  - `unfolded_dependencies`: explicit opaque-boundary crossings detected via `CofSym` (tag 53) and foreign `@unfolding` references.

## Observed Calibration on AnTT `std` & Mounted Libraries

1. **Single-Library `std` Calibration (`85` modules, `2,455` own declarations incl. `9` promoted `@generated` items + `29` `Prim.*` boundaries = `2,484` corpus nodes, `0` cycles, `0` leaked own-module primitives):**
   - **Verdict:** `verified_clean` (`antt report --no-cache`: `0.84s`; `antt-export`: `1.62s`; `0` axioms, `0` native extensions, `0` holes)
   - **Static & compute ledger:** `185,503` `module_syntax_tokens` (`antt-syntax-v1`), `275,264` folded `alpha_kernel_dag_nodes` (`antt-stored-items-2-dag-v1`), `3,426` separated `derived_dag_nodes`, `354,389` raw kernel item DAG nodes; deterministic `kernel_steps = 199,086` (`1.07` steps/token) and `elaboration_steps = 1,237,227` (`antt-steps-v1`).
   - **Contract-encapsulation macro mining (`0` `Prop` tags):** `647` `eligible_opaque_sealed`, `53` `open_unfolded_helper`, `158` `protected_implicit_automation`; `219` explicit `opaque_sealed_macro`s (`min_jaccard = 0.9467`, `mean_jaccard = 0.9672` across 4 orders; top macros include `std.Nat.le_antisymm`, `std.List.Base.Pairwise-cons`, `std.Sorted.ind`, `std.Mu.ind`). Unique-edge sealed encapsulation retention: `2,115 / 2,701 = 78.30%` (separated from `8,305` transparent `abbrev` edges).
   - **Univalence & unfolding telemetry:** `109 / 2,455` declarations reach univalence (`V`); `429 / 2,455` unfold at least one sealed dependency.
2. **Mounted 6-Library Cohort Calibration (`std` shared package + `native`, `native-text`, `reals`, `reals-classical`, `solver`, `solver/examples`; `uniform_kernel_build = true`, `clean_kernel_axioms = true`, `compute_deterministic = true`):**
   - **Package reuse:** `60 / 85` `std` modules in static import closure (`70.59%` utilization; `57` shared by ≥2 libraries) and `31 / 85` in kernel DAG closure (`114,797` tokens, `159,463` DAG, `113,677` kernel steps).
   - **Joint & deduplication ledger (observational only; `causal_effect_established = false`):** `whole_declared_package` = `185,503` tokens / `275,264` DAG / `199,086` kernel steps; `joint_papers_only` = `384,124` tokens / `934,413` DAG / `3,167,840` kernel steps; `joint_shared_once` = `523,183` tokens / `1,134,934` DAG / `3,312,239` kernel steps; `shared_distribution_savings` = `620,440` tokens / `910,150` DAG / `635,720` kernel steps.
   - **Compute-to-syntax density contrast:** `std` (`1.07` kernel steps/token) and `solver` (`1.40` steps/token; `124,275 / 88,696`) vs `solver/examples` (`55.19` steps/token; `1,473,575 / 26,700`) directly demonstrate how computational reflection shrinks static size while concentrating work in kernel reduction steps.
   - **Cross-library sealed encapsulation retention (`paper → std`):** `native` `91.18%` (`248/272`), `native-text` `100%` (`33/33`), `reals` `100%` (`24/24`), `reals-classical` `100%` (`9/9`), `solver` `100%` (`30/30`).
   - **Stratified TCB & axioms:** `native`, `reals`, `reals-classical`, `solver`, `solver/examples` enable `native_extensions = ["nat"]`; `native-text` enables `["char", "nat", "string"]` (`uniform_native_extensions = false`); `reals-classical` additionally assumes `Prim.Axiom.lem` and `Prim.Axiom.ac`.

## Deferred Scope

- Optional dual-kernel recheck via `antt-core --kernel proved` (Aeneas-verified slow kernel, noting its consistency proof covers the axiom-free rule subset only).
