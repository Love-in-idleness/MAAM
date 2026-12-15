# Standalone Proof Compression Skill (`compress-lean-proofs`)

[简体中文](PROOF_COMPRESSION_SKILL.zh-CN.md) | [Tool Reuse & Compression Objective](REUSE_COMPRESSION_OBJECTIVE.md)

Proof compression and proof refactoring are separated from MAAM's evaluation-metric pipeline. MAAM (`python -m maam`) acts as a read-only evaluator, auditor, and portfolio accountant, while proof transformation lives in the standalone, zero-`maam`-dependency Agent Skill at [skills/compress-lean-proofs/](../skills/compress-lean-proofs/SKILL.md).

> **Pre-split baseline & archive:** The historical integrated architecture (including `maam refactor-proofs`, `maam group-*`, and the tightly coupled `baseline_search`/`method_card` modules) is preserved permanently under Git tag and GitHub Release `v0.1.0`. Complete historical `experiments/`, raw `results/`, and `reports/` live on branch `archive/experiments`, and rendered result bundles/charts are published on GitHub Releases (`v0.2.0`+).

## Two-Pipeline Architecture

1. **Pipeline 1 — Proof Compression (`skills/compress-lean-proofs/`)**:
   - Consumes existing verified Lean 4 proofs (standalone `.lean` files, external Lake repositories, MAAM suite archives, or isolated grouped worker requests).
   - Enforces Challenge-Solution equivalence via `lean/VerifyEquiv.lean` (exact normalized theorem signatures, universe parameters, and 3-tier stratified axioms) instead of brittle Python self-hashing locks.
   - Automatically detects Lake projects (`lakefile.toml`/`lakefile.lean`, custom `srcDir`, `lake-manifest.json` path dependencies, `lean-toolchain`, and cached `lake env printenv LEAN_PATH`; disable with `--no-lake-env`).
   - Runs composable compression tiers:
     - **Tier 0:** Freeze `challenge.json` from verified baseline.
     - **Tier 1:** Deterministic zero-LLM symbolic cleanup — kernel-backed dead-declaration tree-shaking, redundant import minimization, Lean `unusedVariables`/`unusedTactic` diagnostic inspection, dead `have` deletion, `compact_local`, and safe tactic rewrites (`simpa`, single-`exact` unwrap, consecutive `intro` merge).
     - **Tier 2:** Cross-module alpha-equivalent shared-lemma extraction (`lean/RefactorSites.lean`) with upstream dead-binding pruning and kernel-verified reachability from at least two distinct targets, concrete `exact?` term materialization, plus automated Lean >= 4.22 `by grind` collapse on verbose targets and long live `have` sites (gated by `VerifyEquiv.lean`, opt-out via `--no-grind`).
     - **Tier 3:** Version-aware agent refactoring (`references/strategies.md` filters strategies by Lean version such as `grind` on Lean >= 4.22, supports `compact`/`modular`/`fast` modes and optional `lean-lsp-mcp` live feedback), gated by `compress_pipeline.py verify`.
     - **Tier 4:** Emits read-only artifacts (`compression-receipt.json`, verified `compressed/` sources, and `export-study` manifests).
2. **Pipeline 2 — Evaluation & Accounting (`python -m maam`)**:
   - Consumes frozen read-only outputs via `maam precompression --study ...` or `maam external-reuse` without importing or coupling to proof-rewriting code.

## Workspace Discovery & Usage

Workspace discovery is declared in [.agents/skills.json](../.agents/skills.json), exposing both `compress-lean-proofs` and the frozen `evaluate-theory-package` skill without duplicating files.

### General Lean 4 / Lake Project

```bash
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py scan \
  --project-dir /path/to/project \
  --module ProofA --module ProofB \
  --background-module Base \
  --target thm_a --target thm_b

python3 skills/compress-lean-proofs/scripts/compress_pipeline.py run \
  --project-dir /path/to/project \
  --module ProofA --module ProofB \
  --background-module Base \
  --target thm_a --target thm_b \
  --mode compact \
  --workdir /tmp/compressed-out
```

### Verify Agent Edits & Hand Off to MAAM

```bash
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py verify \
  --challenge /tmp/compressed-out/challenge.json \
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
