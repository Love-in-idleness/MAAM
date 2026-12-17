---
name: compress-lean-proofs
description: >-
  Compress and semantically refactor Lean 4 proofs using a local
  Unroll -> Simplify/Weaken/Bypass -> Re-encapsulate workflow inspired by
  large-scale formal proof compression (grh-lean). Fixes only the final target
  theorem contract and axiom policy while opening all local intermediate lemmas,
  definitions, and structures to kernel-guided unrolling, interface weakening,
  bottleneck bypassing, clean re-encapsulation, and strict Lean kernel
  verification. Zero dependency on maam.
---

# Compress Lean 4 Proofs (Local Unroll → Simplify → Re-encapsulate)

Transform verified Lean 4 proofs into cleaner, dramatically shorter, or
faster-compiling verified proofs by **fixing only the final target contract $G$**
and **opening the entire local intermediate layer** to structural refactoring.

> **Current Scope:** Local compression (single module or local dependency cone).
> Repository-wide multi-paper global orchestration is intentionally deferred;
> every step below works cleanly on a single Lean 4 / Lake module with zero
> dependency on `maam`.

## Core Principle: Fix $G$, Open Everything Intermediate

Do **not** treat proof compression as regex code-golf on locked helper lemmas.
Lean's kernel partitions every audited module into four roles relative to your
chosen final target theorem(s) $G$:

1. **`root_target` (FROZEN):** The final theorem(s) $G$ you must deliver. Their
   exact normalized `type_key`, universe parameters, and axiom policy are locked
   in `challenge.json`.
2. **`statement_pinned` (INTERFACE FROZEN):** Audited definitions/structures
   referenced transitively by $G$'s **statement** (`info.type`). Keep their
   signatures/semantics intact so $G$'s type stays identical.
3. **`open_intermediate` (100% OPEN):** Audited helper theorems, `def`s,
   `abbrev`s, and `structure`s reached only through $G$'s **proof body** (not
   its statement). You may **inline/unroll, weaken ($P \land Q \to P$,
   $\leftrightarrow \to \to$, prune unused structure fields), bypass with
   Mathlib or a shorter argument, delete, or re-encapsulate** them freely.
4. **`dead` (DELETE IMMEDIATELY):** Declarations unreachable from $G$.

Read [invariants.md](references/invariants.md) for the full Challenge-Solution
contract and anti-cheat rules.

## Delivery Editions

Pick an explicit target edition before refactoring:

- **`readable`:** Clear mathematical structure, meaningful shared local lemmas,
  concise proofs without opaque tactic golf (`--edition readable` disables
  automated `by grind` collapse). **Preserve existing public declaration
  docstrings (`/-- ... -/`)** — never strip public docs; optimize genuine
  structural complexity (**`module_lean_syntax_tokens`** and strict
  **`alpha_kernel_dag_nodes`** / `expr_nodes`, with `code_only_zlib_9_bytes`
  retained as secondary legacy telemetry).
- **`compact` (default):** Minimal `module_lean_syntax_tokens`, strict
  `alpha_kernel_dag_nodes`, and UTF-8 / compressed byte sizes—aggressively
  inline thin wrappers and allow verified `by grind` / `by grind [h...]`
  collapse (never `native_decide`, which triggers `Lean.ofReduceBool`
  rejection).
- **`fast`:** Minimize `compile_seconds`, trim imports, avoid heavy search
  tactics, and pin `simp only [...]`.

## 4-Stage Local Workflow

### Stage 0: Freeze Root Contract $G$ & Diagnose Local Cone (`analyze`)

Specify **only the final target theorem(s) $G$** whenever possible so every
intermediate lemma and helper definition stays `open_intermediate` (use
`--auto-targets` only if every public theorem in the module is genuinely part of
an external public API that cannot change):

```bash
python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py analyze \
  --project-dir /path/to/project \
  --module MyPkg.MyModule \
  --target MyPkg.final_main_theorem \
  --workdir /tmp/compress-analyze
```

`analyze` automatically detects Lake projects (`lakefile.toml`/`lakefile.lean`,
`srcDir`, `lake-manifest.json`, `lean-toolchain`, cached `lake env printenv LEAN_PATH`),
compiles in isolation, and writes four key files into `--workdir`:
- `challenge.json` — frozen root contract ($G$'s kernel `type_key`, `level_params`, axioms).
- `baseline-audit.json` & `baseline/` — exact pre-refactoring kernel inventory and source snapshot.
- `cone-analysis.json` — machine-readable hotspots:
  - `dissolvable_abstraction_clusters` (`C1`, `C2`, ...): **top-priority** collapsible layers—either non-pinned intermediate `def`/`structure` layers (`def_layer`) or exclusive dominated proof subtrees (`proof_bottleneck_cluster`), with their exact narrow exit interface into external callers;
  - `dead_branch_candidates`: unreachable declarations;
  - `weaken_interface_candidates`: `And` lemmas where only `.1` or `.2` is projected, `Iff` lemmas where only `.mp` or `.mpr` is used, and `structure`s with unused fields;
  - `unroll_inline_candidates`: single-caller (`in_degree == 1`) or thin-wrapper `open_intermediate` lemmas and `def`s;
  - `shared_core_keepers` & `intra_module_reroll_candidates`: small cross-cluster utility lemmas (never dissolvable `def` layers) and repeated local `have` clusters.
  - `protected_implicit_macros` & `high_redundancy_declarations`: `@[simp]`, `instance`, `@[ext]`, `@[grind]`, `@[aesop]`, `@[norm_cast]`, `@[push_cast]` helpers protected from mechanical inlining/deletion, plus declarations with high compound tree-to-DAG redundancy (`compound_tree_to_dag_log2`).
- `slice.md` — **compact 1-page executive map** (no duplicated code bloat) showing the frozen contract, dissolvable clusters `C1..Ck`, dead branches, over-strong interfaces, and single-caller unroll sites with exact line ranges.

### Stage 1: Mechanical Unroll & Boundary-Dissolution (`unroll` + Agent)

Do **not** skip straight to local polishing inside existing lemma boxes! Physically
open and dissolve intermediate boundaries first:

1. **Mechanical Pre-Unroll (`unroll --mode inline`):** Automatically delete all
   `dead` declarations, drop redundant `import` lines, and mechanically inline
   eligible single-caller helper lemmas into their sole caller's `by` block
   (each step Lean-typechecked; incompatible steps roll back cleanly):
   ```bash
   python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py unroll \
     --analyze-dir /tmp/compress-analyze \
     --project-dir /path/to/project \
     --mode inline \
     --workdir /tmp/compress-unroll
   ```
2. **Break Proof-Strategy Anchoring via Clean-Room Blind Re-proving (`unroll --mode clean-room` + `--mode splice`):**
   Empirical ablation shows that a single agent who already read a legacy proof
   remains anchored to its old intermediate strategy even after those lemmas are
   excised. For high-leverage clusters (`C1`, `C2`, ...), extract an
   **old-proof-FREE Clean-Room micro-challenge** (containing ONLY minimal pinned
   definitions + exit theorem signature `:= by sorry`, with zero legacy proof
   bodies or old helper names), delegate it to a **fresh zero-history subagent**,
   and splice it back only if it beats the old cluster budget:
   ```bash
   # Extract de-anchored Clean-Room challenge
   python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py unroll \
     --analyze-dir /tmp/compress-analyze \
     --mode clean-room --cluster C2 \
     --workdir /tmp/cleanroom-c2

   # After a fresh subagent solves cleanroom/ and passes verify --challenge cleanroom-challenge.json,
   # mechanically splice it back (removing all old internal cluster lemmas) and verify full module:
   python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py unroll \
     --mode splice \
     --manifest /tmp/cleanroom-c2/splice-manifest.json \
     --solution-dir /tmp/cleanroom-c2/cleanroom \
     --source-dir /tmp/compress-analyze/baseline \
     --project-dir /path/to/project \
     --strict-mathlib-linters \
     --workdir /tmp/spliced-c2
   ```
   (For clusters whose exit signatures mention dissolvable internal `def`s, also
   use `--mode cluster --cluster C1` to inspect external call sites and dissolve
   the internal `def` layer.)
3. **Weaken Over-Strong Interfaces (`weaken_interface_candidates`):**
   - $P \land Q \to P$ when only `.1` is projected; $P \leftrightarrow Q \to (P \to Q)$
     when only `.mp` is used; prune unused fields from non-pinned `structure`s.
4. **Re-encapsulate Genuine Shared Math:** Only *after* dissolving redundant
   layers and cancelling boundaries, factor out clean `private lemma`s where
   multiple call sites genuinely share non-trivial proof steps (`in_degree >= 2`).
   Keep lines `<= 100` characters and preserve existing public declaration
   docstrings (`docstrings_dropped == 0` on retained public declarations).

#### Fast/Slow Edit Loop & Stop-Loss Budget (CRITICAL FOR EFFICIENCY)

Do **not** invoke full `verify` after every small edit. Split fast compilation from
full kernel equivalence auditing:

1. **Iterate with fast `check` (~1–2s):** During exploration, Mathlib lookup, and
   incremental rewrites, run `compress_pipeline.py check` to get instant Lean
   typechecking, diagnostics, and comment-stripped byte / docstring counts:
   ```bash
   python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py check \
     --project-dir /path/to/project \
     --module MyPkg.MyModule
   ```
2. **Gate at milestones & delivery with `verify` (~4–6s):** Run
   `compress_pipeline.py verify --overwrite` only after finishing a coherent
   structural batch (e.g., after dead-code + bottleneck bypass, and once more
   after re-encapsulation & import cleanup).
3. **Stop-Loss / Diminishing-Returns Rule:** Once all dead branches, over-strong
   interfaces, heavy exclusive bottlenecks, redundant imports, and obvious shared
   helpers are resolved, **stop polishing** as soon as an additional pass yields
   `< 2%` reduction in both `module_lean_syntax_tokens` (`source_tokens`) and
   `alpha_kernel_dag_nodes` (`expr_nodes`) (or after at most 2 targeted polish
   passes). Do not burn dozens of steps micro-golfing single tactic lines.

### Stage 2: Mechanical Cleanup Pre/Post-Pass (`run`, Optional)

Use `run` as a fast mechanical pre-pass (before manual/Agent refactoring) or
post-pass (to polish an Agent-refactored scratch copy):

```bash
python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py run \
  --project-dir /path/to/project \
  --module MyPkg.MyModule \
  --target MyPkg.final_main_theorem \
  --edition compact \
  --workdir /tmp/compress-postpass
```

The mechanical pass automatically runs (all kernel-gated):
- Dead declaration pruning & per-import redundancy elimination;
- Comment-safe, 100-col-wrapped local `have` compaction and deterministic tactic patterns;
- Intra-module repeated `have` shared helper extraction (`tier2-local-shared`) and cross-module shared extraction when multiple single-target modules are supplied;
- (`compact` edition on Lean `>= 4.22`) `by grind` and hypothesis-guided `by grind [h...]` proof collapse.

### Stage 3: Kernel Gate & Structural Refactor Ledger (`verify`)

Always gate the final refactored scratch directory against the frozen
`challenge.json` from Stage 0:

```bash
python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py verify \
  --challenge /tmp/compress-analyze/challenge.json \
  --project-dir /path/to/project \
  --source-dir /tmp/edited-copy \
  --workdir /tmp/compress-verify \
  --overwrite
```

`verify` checks exact root goal preservation + stratified axiom purity via
`lean/VerifyEquiv.lean` (skipping `RefactorSites.lean` by default for speed;
pass `--inspect-sites` if needed) and automatically writes **`refactor-ledger.json`**
recording:
- `deleted_dead_declarations` & `inlined_or_bypassed_intermediates`;
- `weakened_or_retyped_intermediates` (changed intermediate signatures);
- `reproved_declarations` & newly `introduced_helpers` (with caller counts);
- `dropped_imports` / `added_imports`, `docstrings_before` / `docstrings_after` /
  `docstrings_dropped`, and exact deltas in **`module_lean_syntax_tokens`**,
  strict **`alpha_kernel_dag_nodes`** (`expr_nodes`), `source_tokens`, UTF-8
  bytes, `zlib-9`, `bzip2-9`, and legacy comment-stripped (`code_only_*`) sizes.

Only accept the result when `verify` exits `0` (`status == "verified"`,
`all_goals_preserved == true`, `clean_kernel_axioms == true`, zero `native_decide`
/ `Lean.ofReduceBool`). If the target repository uses strict Lake lint flags
(e.g. `warningAsError = true`), also confirm `lake build <Module>` passes cleanly.

### Stage 4: Read-Only Handoff to Evaluation Pipelines (`export-study`, Optional)

When feeding verified before/after routes to downstream MAAM accounting
(`python -m maam precompression --study ...`):

```bash
python3 /path/to/compress-lean-proofs/scripts/compress_pipeline.py export-study \
  --receipt /tmp/compress-postpass/compression-receipt.json \
  --output-dir /tmp/maam-study-handoff
```

When verified per-module DAG metrics are available in `receipt`, `export-study`
also emits sibling `kernel-dag-by-module.json`, which MAAM v2.1 consumes directly
via `compare_study(..., kernel_dag_by_module=...)`. See [handoff-schema.md](references/handoff-schema.md) for output schemas.

## Grouped Worker Mode (Isolated Request)

If given a single grouped `request.json` from an external controller, read only
that request and this skill, construct local helpers and proof terms, and
package the response without invoking Lean:

```bash
python3 /path/to/compress-lean-proofs/scripts/pack_group_response.py \
  --request request.json \
  --action candidate \
  --helpers helpers.lean \
  --proof t1=t1.term --proof t2=t2.term \
  --bridge bridge.txt \
  --output response.json
```
