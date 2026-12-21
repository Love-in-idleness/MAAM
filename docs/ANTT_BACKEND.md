# AnTT Backend Guide

[简体中文](ANTT_BACKEND.zh-CN.md) | [Architecture](ARCHITECTURE.md) | [README](../README.md)

The AnTT backend ([maam/backends/antt/](../maam/backends/antt/)) integrates MAAM with **AnTT** (cubical dependent type theory, without pulling in the wider Rattle systems compiler) using **zero custom Rust crates**.

## Design & Official Tool Pipeline

1. **Static Analysis ([tokenizer.py](../maam/backends/antt/tokenizer.py), [project.py](../maam/backends/antt/project.py)):**
   - Parses `antt-project.json` (`name`, `src`, `mounts`, `native-extensions`, `axioms`) and walks `<src>/Lib.antt` via `mod` / `pub mod` (preserving logical paths so standard symlinks such as `lib/src/*.antt -> ../../third_party/...` resolve identically to AnTT).
   - Tokenizes AnTT surface syntax under measurement basis `antt-syntax-v1`: strips `--` line comments and nested `{- ... -}` comments (`{-# ... #-}` included), **preserves holes** (`{! ... !}`, `?`, `?name`), strips only bare header declarations (`[pub] mod Name`, bare `use`, bare `from ... use`), and counts parameterized `mod ... where`, applied `use`/`from` lines, record `open t use`, `infix*`, `unfolding`, `ruleset`, `instances`, `instance`, and `abbrev` inside `module_syntax_tokens`.
2. **Fresh Two-Stage Kernel Audit & Binary DAG Reader ([export_reader.py](../maam/backends/antt/export_reader.py), [audit.py](../maam/backends/antt/audit.py), [exporter.py](../maam/backends/antt/exporter.py)):**
   - Stage 1 invokes `antt report --no-cache <project_dir>` to capture structured verdicts, hole counts, `trust.assumed`, `trust.on_trust_by_module`, `trust.native_extensions`, and normalized `kernel_build` (`src-<hash>`).
   - Stage 2 (only when admitted in full with zero holes, zero unaccepted axioms, and zero `on_trust` items) invokes official `antt-export [--natives] -o <tmp> <src_dir>` into a fresh temporary directory and decodes `"antt stored items 2"` in pure Python (`dag_measurement_basis = "antt-stored-items-2-dag-v1"`).
   - **Trust Model Honesty:** Per AnTT's `docs/export-format.md`, SHA-256 digests in `"antt stored items 2"` verify per-message encoding integrity, not name-to-digest binding or admission provenance. Therefore MAAM only accepts `.antt-export` files produced freshly during its own invocation of `antt-export`, never pre-exported external binaries.

## Accounting & Projection Rules

- **No Native `Prop`:** AnTT has no `Prop` sort or proof irrelevance. Definitions are emitted with `kind = "definition"` and `proposition = null` unless declared via `--proposition NAME`. `Calculator` records `comparison_basis = "all_bodied_declarations_no_proposition_kind"` when no explicit targets are given; `mine-macros` protects `proposition = null` definitions from automatic proof-body inlining.
- **Compiler-Generated Item Folding:** Sealed definitions (`M.f`, `M.f.@unfolding`, `M.@{f}`) and pre-definition `@where` / `@0` helpers fold onto their owner declaration `M.f` in strict kernel topological order (`item.number`). Post-definition `@clauses` definitional-equation checks are recorded in `backend_telemetry.clause_check_dag_nodes` rather than pulling reverse-order references across mutual blocks. `Prim.*` and the 7 kernel prelude definitions map to `primitive` boundaries.
- **Data Declaration Derived-Term Separation:** User-facing `formation_ty` + `ctor_ty` + HIT `faces` count toward `signature_dag_nodes` / `alpha_kernel_dag_nodes`; kernel-derived `elim_ty`, `ctor_tm`, and `iota.lhs/rhs` are reported separately in `derived_dag_nodes`.
- **Observational Telemetry Only (Not Injected into Scores):**
  - `reaches_univalence`: transitive reachability of cubical univalence tags `V`/`VIn`/`VProj` (44/45/46).
  - `unfolded_dependencies`: explicit opaque-boundary crossings detected via `CofSym` (tag 53) and foreign `@unfolding` references.

## Observed Calibration on AnTT `std`

Verified live against AnTT's standard library (`85` modules, `2,455` own declarations including `9` promoted `@generated` items + `29` `Prim.*` boundaries = `2,484` corpus nodes, `0` cycles, `0` leaked own-module primitives):

- **Verdict:** `verified_clean` (`antt report --no-cache`: `0.84s`; `antt-export`: `1.62s`; `0` axioms, `0` native extensions, `0` holes)
- **Structural ledger:** `185,503` `module_syntax_tokens` (`antt-syntax-v1`), `275,264` folded `alpha_kernel_dag_nodes` (`antt-stored-items-2-dag-v1`), `3,426` separated `derived_dag_nodes`, `354,389` raw kernel item DAG nodes
- **Telemetry:** `109 / 2,455` declarations reach univalence (`V`); `429 / 2,455` declarations unfold at least one sealed dependency (e.g. `std.HProp.collapse` → `std.HProp.to_iff`, `std.HProp.collapse-const` → `std.HProp.collapse`, `std.Mu.out-roll` → `std.Mu.out`, `std.Mu.roll`); `mine-macros` detects `109` implicit automation/unfolding macros (`instance`/`abbrev`/`ruleset`/`instances`).

## Deferred Scope

- Cross-paper AnTT reuse cohorts (`CohortReuseBackend` implementation for mounted shared libraries).
- Optional dual-kernel recheck via `antt-core --kernel proved` (Aeneas-verified slow kernel, noting its consistency proof covers the axiom-free rule subset only).
