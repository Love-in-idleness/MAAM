---
name: compress-lean-proofs
description: >-
  Compress, refactor, tree-shake, and deduplicate Lean 4 proofs into shorter,
  modular, or faster-compiling verified proof portfolios while strictly preserving
  original theorem signatures and axiom policies. Use for standalone Lean 4 / Lake
  proof compression, cross-module shared-lemma extraction, grouped precompression
  worker responses, or producing read-only compressed artifacts for downstream
  MAAM evaluation.
---

# Compress Lean 4 Proofs

Transform existing verified Lean 4 proofs into cleaner, smaller, or faster-compiling
verified proof portfolios. Keep proof transformation completely separate from
downstream mathematical-value or metric evaluation.

## Core Invariants

1. **Fixed contract:** Original root theorem signatures, universe parameters, and
   axiom policies (`propext`, `Classical.choice`, `Quot.sound`, plus any explicitly
   declared assumption axioms) must remain unchanged. Reject `sorryAx`, `unsafe`,
   or undeclared axioms.
2. **Open intermediate structure:** Dead declarations, redundant imports, local
   `have` steps, tactic scripts, and cross-module helper decompositions may change
   freely as long as every root target passes `lean/VerifyEquiv.lean`.
3. **Never overwrite originals silently:** Write all candidates, logs, receipts,
   and verified compressed outputs into a new working directory. Keep rejected
   and inconclusive attempts visible.
4. **Separate compression from evaluation:** Report verified proof changes and
   basic size/time observations only; do not claim global minimality, causal
   attribution, or general mathematical value. Hand off read-only artifacts to
   MAAM (`maam precompression` or `maam external-reuse`) when formal metric
   evaluation is needed.

Read [invariants.md](references/invariants.md) for the full Challenge-Solution
equivalence rules and anti-cheat checklist.

## Optimization Modes

Choose an explicit optimization objective before running:

- **`compact` (default):** Minimize total charged source tokens, UTF-8 bytes, and
  kernel expression nodes.
- **`modular`:** Prefer verified cross-target shared helper lemmas (actually
  reached by at least two targets) with clean signatures without bloating total
  tokens beyond baseline.
- **`fast`:** Prioritize compilation speed, minimal imports, and locked-down
  `simp only [...]` over heavy search tactics.

## Workflow (Tier 0 -> Tier 4)

### Tier 0 & Tier 1-2: Automated Scan and Symbolic Compression

Run the standalone pipeline first (zero external Python dependencies, zero
`maam` imports):

```bash
python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py scan \
  --project-dir /path/to/project \
  --module ModA --module ModB \
  --background-module Base \
  --target ModA.thm1 --target ModB.thm2 \
  --output /tmp/scan.json

python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py run \
  --project-dir /path/to/project \
  --module ModA --module ModB \
  --background-module Base \
  --target ModA.thm1 --target ModB.thm2 \
  --mode compact \
  --workdir /tmp/compressed-run
```

The automated run automatically detects Lake projects (`lakefile.toml`/`lakefile.lean`, custom `srcDir`, `lake-manifest.json` path dependencies, `lean-toolchain`, and cached `lake env printenv LEAN_PATH`, opt-out via `--no-lake-env`) and executes in order:
1. **Tier 0 (Challenge freeze):** Compiles baseline in isolation and writes
   `challenge.json` with exact normalized `type_key`, `level_params`, and axioms.
2. **Tier 1A (Tree-shaking):** Deletes kernel-unreachable internal declarations.
3. **Tier 1B (Import minimization):** Drops unreferenced non-background imports.
4. **Tier 1C (Local symbolic cleanup):** Removes dead `have` bindings, folds
   verbose `have` terms (`compact_local`), and applies safe local patterns
   (`simpa`, single-`exact` unwrap, consecutive `intro` merge).
5. **Tier 2A–2B (Cross-module shared lemmas & concrete `exact?` reproof):**
   Clusters alpha-equivalent outer `have` bindings via `lean/RefactorSites.lean`,
   extracts shared helper lemmas, prunes newly-dead upstream local bindings,
   requires kernel-verified reachability from at least two distinct targets, and
   materializes concrete `Try this:` terms.
6. **Tier 2C (Lean >= 4.22 `grind` proof collapse):** Automatically tries
   kernel-verified `:= by grind` on verbose targets and long live `have` sites
   (when Lean >= 4.22.0 and `--mode` is not `fast`; opt-out via `--no-grind`),
   pruning any shared helper left unused after collapse.

### Tier 3: Version-Aware Agent Refactoring (Optional Deep Pass)

Inspect `compression-receipt.json` (`diagnostics`, `attempts`, `next_step_hints`)
and read [strategies.md](references/strategies.md) before editing proofs further:

- Filter strategies by the detected Lean version (for example, use `grind` only
  on Lean >= 4.22; use `simp? -> simp only`, `omega`, `ring`, `aesop?`, or
  `lake exe shake` only when Mathlib is present).
- If `lean-lsp-mcp` is available in your environment, use live LSP goal and
  diagnostic feedback to iterate quickly on a scratch copy of `compressed/`.
- For multi-file redundant libraries, prefer unrolling narrow intermediate
  wrappers, simplifying across module boundaries, and re-packaging shared lemmas.
- After any manual or agent edit, gate the result against the frozen Challenge
  file:

```bash
python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py verify \
  --challenge /tmp/compressed-run/challenge.json \
  --source-dir /tmp/edited-copy \
  --workdir /tmp/verify-edited
```

Only accept an edited portfolio when `verify` exits `0` (`status == "verified"`),
`all_goals_preserved == true`, and `clean_kernel_axioms == true`.

### Tier 4: Read-Only Handoff to Evaluation Pipelines

Export verified before/after routes as a frozen `study.json` for downstream
MAAM portfolio accounting (`python -m maam precompression --study ...`):

```bash
python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py export-study \
  --receipt /tmp/compressed-run/compression-receipt.json \
  --output-dir /tmp/maam-study-handoff
```

See [handoff-schema.md](references/handoff-schema.md) for output schemas and
integration with `maam external-reuse`.

## Grouped Worker Mode (Isolated Request)

If given a single grouped `request.json` from an external controller, read only
that request and this skill. Construct shared local helpers and one proof term
per requested target, then package the response without running Lean:

```bash
python3 /path/to/compress-lean-proofs/scripts/pack_group_response.py \
  --request request.json \
  --action candidate \
  --helpers helpers.lean \
  --proof t1=t1.term --proof t2=t2.term \
  --bridge bridge.txt \
  --output response.json
```
