# Standalone Proof Compression Skill (`compress-lean-proofs`)

[简体中文](PROOF_COMPRESSION_SKILL.zh-CN.md) | [Tool Reuse & Compression Objective](REUSE_COMPRESSION_OBJECTIVE.md)

Proof compression and proof refactoring are separated from MAAM's evaluation-metric pipeline. MAAM (`python -m maam`) acts as a read-only evaluator, auditor, and portfolio accountant, while proof transformation lives in the standalone, zero-`maam`-dependency Agent Skill at [skills/compress-lean-proofs/](../skills/compress-lean-proofs/SKILL.md).

> **Pre-split baseline & archive:** The historical integrated architecture (including `maam refactor-proofs`, `maam group-*`, and the tightly coupled `baseline_search`/`method_card` modules) is preserved permanently under Git tag and GitHub Release `v0.1.0`. Complete historical `experiments/`, raw `results/`, and `reports/` live on branch `archive/experiments`, and rendered result bundles/charts are published on GitHub Releases (`v0.2.0`+).

## Two-Pipeline Architecture

1. **Pipeline 1 — Local Semantic Proof Compression (`skills/compress-lean-proofs/`, v0.4.2)**:
   - Consumes existing verified Lean 4 proofs (standalone `.lean` files, external Lake repositories, MAAM suite archives, or isolated grouped worker requests).
   - Follows a **local `Unroll → Cancel Boundaries / Weaken / Bypass → Re-encapsulate` workflow** inspired by large-scale formal proof compression (`grh-lean`): freezes only the final root target theorems (`root_target`), declarations referenced in target signatures (`statement_pinned`), and the axiom policy, while identifying **dissolvable abstraction clusters** (`def_layer` + exclusive `proof_bottleneck_cluster`), protecting **implicit automation macros** (`@[simp]`, `instance`, `@[ext]`, `@[grind]`, `@[aesop]`, `@[norm_cast]`, `@[push_cast]`), and providing mechanical `unroll` tools to physically inline helpers and excise old cluster layers before rewriting.
   - Enforces Challenge-Solution equivalence via single-pass module-scoped `lean/VerifyEquiv.lean` (exact normalized theorem signatures, universe parameters, 3-tier stratified axioms including `Lean.ofReduceBool` / `native_decide` rejection, strict alpha-normalized mdata-free DAG node counts `alpha_kernel_dag_nodes`, tree-to-DAG redundancy `compound_tree_to_dag_log2`, 4-role dependency classification, and kernel-level `And`/`Iff`/`structure` projection usage analysis) instead of brittle Python self-hashing locks.
   - Automatically detects Lake projects (`lakefile.toml`/`lakefile.lean`, `[leanOptions]` strict linter inheritance, custom `srcDir`, `lake-manifest.json` path dependencies, `lean-toolchain`, and cached `lake env printenv LEAN_PATH`; disable with `--no-lake-env`), and supports `--auto-targets` and `--strict-mathlib-linters`.
   - Provides a composable 4-stage local workflow:
     - **Stage 0 (`analyze`) — Freeze & Map Dissolvable Clusters:** Runs `VerifyEquiv.lean` and `cone_analysis.py` to freeze `challenge.json`, classify declarations (`root_target` / `statement_pinned` / `open_intermediate` / `dead`), group collapsible non-pinned `def` shells and dominated proof subtrees into ranked `dissolvable_abstraction_clusters` (`C1`, `C2`, ...), guard `protected_implicit_macros`, detect over-strong `And`/`Iff`/`structure` interfaces, and emit a compact 1-page `slice.md` map.
     - **Stage 1 (`unroll`) — Mechanical Pre-Unroll & Clean-Room De-Anchored Re-proving:** `--mode inline` automatically prunes dead declarations, drops redundant imports, and mechanically inlines eligible non-macro single-caller helper lemmas (Lean-checked per step); `--mode clean-room --cluster C2` extracts a **100% old-proof-free** micro-challenge (minimal pinned definitions + exit theorem signature `:= by sorry` + frozen `cleanroom-challenge.json` + `scaffold_imports`) so a fresh zero-history subagent can re-prove without legacy proof-strategy anchoring, and `--mode splice` mechanically splices the verified clean-room proof back while deleting all old cluster members and merging only newly introduced `import`s (with compile-gated scaffold fallback); `--mode cluster` provides excised sketches & external call-site briefs for non-pinned `def_layer` dissolution.
     - **Stage 2 (`check` + `run` Tier 2 + Agent Semantic Refactoring) — Unroll, Weaken, Bypass & Re-encapsulate:** Guided by `cone-analysis.json` and `slice.md`, iterate rapidly with `compress_pipeline.py check` (~1–2s pure Lean typecheck + diagnostics + `module_lean_syntax_tokens` / comment-stripped metrics), unroll brittle local helpers, weaken over-strong intermediate interfaces, bypass hand-rolled lemmas with standard library / Mathlib results, and re-encapsulate genuinely reused steps (`in_degree >= 2`) via intra-module or cross-module shared extraction (`lean/RefactorSites.lean`). Enforces a diminishing-returns stop-loss rule (`< 2%` gain on `module_lean_syntax_tokens` & `alpha_kernel_dag_nodes`, max 2 polish passes) and preserves existing public docstrings (`/-- ... -/`) under `--edition readable`. Supports `--edition readable` (default, disables opaque `by grind` golf), `--edition compact` (enables Lean >= 4.22 `by grind` and hypothesis-guided `by grind [h...]`), and `--edition fast`.
     - **Stage 3 (`verify` + `export-study`) — Kernel Verification, Refactor Ledger & Handoff:** Re-verifies edited proofs against `challenge.json` using single-pass module-scoped `VerifyEquiv.lean` (skipping `RefactorSites.lean` by default; supports `--overwrite`), emits a kernel-backed `refactor-ledger.json` (deleted dead declarations, bypassed/weakened intermediates, introduced helpers with caller lists, dropped imports, `docstrings_dropped`, primary **`module_lean_syntax_tokens`** and **`alpha_kernel_dag_nodes`** deltas alongside legacy `code_only_*` / `zlib-9` / `bzip2-9` sizes), and writes read-only `compression-receipt.json`, `study.json`, and `kernel-dag-by-module.json`.
2. **Pipeline 2 — Evaluation & Accounting (`python -m maam`)**:
   - Consumes frozen read-only outputs via `maam precompression --study ...` or `maam external-reuse` without importing or coupling to proof-rewriting code.

## Workspace Discovery & Usage

Workspace discovery is declared in [.agents/skills.json](../.agents/skills.json), exposing both `compress-lean-proofs` and the frozen `evaluate-theory-package` skill without duplicating files.

### General Lean 4 / Lake Project

```bash
# 1. Freeze challenge & generate local cone hotspots (cone-analysis.json + slice.md)
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py analyze \
  --project-dir /path/to/project \
  --module ProofA --module ProofB \
  --background-module Base \
  --target thm_a --target thm_b \
  --workdir /tmp/cone-analysis

# Or pin every public named theorem in a module automatically via --auto-targets
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py run \
  --project-dir /path/to/project \
  --module ProofA \
  --auto-targets \
  --edition readable \
  --workdir /tmp/compressed-out
```

### Verify Agent Edits & Hand Off to MAAM

```bash
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py verify \
  --challenge /tmp/cone-analysis/challenge.json \
  --project-dir /path/to/project \
  --source-dir /tmp/edited-sources \
  --workdir /tmp/verify-edited

python3 skills/compress-lean-proofs/scripts/compress_pipeline.py export-study \
  --receipt /tmp/compressed-out/compression-receipt.json \
  --output-dir /tmp/study-handoff

python -m maam precompression \
  --study /tmp/study-handoff/study.json \
  --output /tmp/maam-metrics.json
```

## Verified Benchmark Evidence (v2)

Running the standalone 4-goal group-theory benchmark ([examples/hom_kernel_compression/](../examples/hom_kernel_compression/), extracted from the archived `hom_kernel_evolution` baseline on `archive/experiments`) on Lean `4.24.0` through the standalone skill and evaluating read-only via `maam precompression` yields (full JSON in `archive/experiments:results/proof-refactoring-v2.json` and Release `v0.2.0`):

- **Source tokens:** `1985 → 1651` (`-334` tokens, matching v1 while also dropping 4 redundant transitive `import Base` lines).
- **UTF-8 source bytes:** `-980` bytes (`7756 → 6776` on the archived bundle; `7766 → 6786` on `examples/hom_kernel_compression/`); **joint `zlib-9`:** `1786 → 1660` (`-126` bytes on the archived bundle; `1779 → 1663` on the standalone fixture).
- **Kernel verification:** all 4 goals preserved, zero axioms/sorry, `CompressedShared.shared_1` reached by all 4 targets and `CompressedShared.shared_2` reached by 2 targets, and downstream `maam precompression` bookkeeping identities verified.

Additionally verified on Lean `4.28.0` multi-module projects (dead-declaration tree-shaking, redundant import removal, local rewrites, and Challenge-Solution rejection of injected `sorry` and weakened theorem signatures).
