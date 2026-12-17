# Local Lean 4 Proof Compression Strategies (Unroll → Simplify → Re-encapsulate)

Ordered by actual structural leverage (following `grh-lean` / `PROOF_PRECOMPRESSION.md`
Prop. 1 and empirical testing on Mathlib / `formal-papers`).

## 1. Highest Leverage: Dissolve Abstraction Layers & Cancel Boundaries

Always run `compress_pipeline.py analyze` first with **only the final goal(s) $G$**
as `--target`, then run `compress_pipeline.py unroll` before hand-editing:

1. **Mechanical Pre-Unroll (`unroll --mode inline`):** Automatically delete dead
   branches, prune redundant `import` lines, and mechanically inline eligible
   single-caller helper lemmas into their sole caller's `by` block.
2. **Break Proof-Strategy Anchoring via Clean-Room Re-proving (`unroll --mode clean-room` + `--mode splice`):**
   - A single agent who already read the legacy proof stays anchored to its old
     mathematical strategy (e.g., keeping a 1D product + Bernoulli's inequality
     or `Finset.argmax` even after excising them).
   - For high-leverage clusters (`C1`, `C2`, ...), generate an **old-proof-FREE**
     micro-challenge (`--mode clean-room --cluster C2`) containing ONLY minimal
     pinned definitions and the exit theorem signature `:= by sorry` (zero old
     proof code, zero old helper names).
   - Hand `cleanroom/` + `cleanroom-challenge.json` + `CLEANROOM_TASK.md` to a
     **fresh zero-history subagent**, verify it cleanly, and mechanically splice
     it back (`--mode splice`) whenever it beats the old cluster's tokens & DAG.
   - For non-pinned `def_layer` clusters whose exit signatures mention the
     internal `def`, also use `--mode cluster` to inspect external call sites
     and replace the concrete `def` with a direct existential witness/predicate.
3. **Weaken over-strong intermediate interfaces (`weaken_interface_candidates`):**
   - If an `open_intermediate` lemma proves $P \land Q$ and `used_projections`
     is `["left"]`, weaken its statement to $P$ and delete the unused proof of $Q$.
   - If an `open_intermediate` lemma proves $P \leftrightarrow Q$ and only
     `["mp"]` (or `["mpr"]`) is used, weaken it to a one-way implication.
   - If an `open_intermediate` `structure` has `unused_structure_fields`, remove
     those fields or dissolve the structure into direct hypotheses/values.
4. **Re-encapsulate genuine shared math (`shared_core_keepers` & `intra_module_reroll_candidates`):**
   - Only *after* dissolving redundant clusters and cancelling boundaries, extract
     clean local `private lemma`s where multiple call sites genuinely share a
     non-trivial proof obligation (`in_degree >= 2`), and never inline or delete
     `protected_implicit_macros` (`@[simp]`, `instance`, `@[ext]`, `@[grind]`,
     `@[aesop]`, `@[norm_cast]`, `@[push_cast]`).
   - Pass `--strict-mathlib-linters` (or keep `lakefile.toml` in `--project-dir`)
     to catch `unusedDecidableInType` and `flexible` linter violations early.
   - Never use `native_decide` (`Lean.ofReduceBool` is rejected) and avoid
     unbounded `by grind` bloat when direct lemmas yield smaller kernel DAGs.

## 2. Medium Leverage: Mechanical Pre/Post-Pass (`compress_pipeline.py run`)

Run mechanical passes to clear noise before refactoring or polish afterward:

1. **Redundant import minimization:** Drop unused `import` lines (and in Mathlib
   repos, optionally inspect `#min_imports` / `lake exe shake`).
2. **Local symbolic cleanup:** Delete dead `have` bindings, fold verbose `have`
   terms (`compact_local`), unwrap `:= by \n exact t`, collapse `have/rw/exact`
   into `simpa only [...] using (...)`, and keep emitted lines `<= 100` chars.
3. **Intra-module shared `have` extraction:** Factor repeated alpha-equivalent
   outer `have` proofs inside a module (`tier2-local-shared`).
4. **Lean native linter cleanup:** Inspect `unusedVariables` and `unusedTactic`
   diagnostics from `analyze` / `verify`.

## 3. Version-Filtered Automation Tactics (`compact` vs `readable` vs `fast`)

Check `lean.version` in `analyze-receipt.json` before choosing tactics:

| Strategy / Tactic | Minimum Lean / Library | Best Editions | Notes |
| :--- | :--- | :--- | :--- |
| `grind` / `grind [h1, h2]` | **Lean >= 4.22.0** (`Init`) | `compact` | High leverage on first-order, set-theoretic, and congruence-closure proofs; pass universal `Prop` hypotheses `[h1, ...]` when bare `grind` stalls. Disabled by default in `--edition readable` and `--edition fast`. |
| `omega` | Lean 4.x (`Init` / `Std`) | `readable`, `compact`, `fast` | Fast, clean linear arithmetic closure over `Nat`/`Int`. |
| `simp_all` / `simp only [...]` | Lean 4.x (`Init` / `Mathlib`) | `readable`, `compact`, `fast` | Pin broad `simp` with `simp? -> simp only [...]` in `fast` and `readable` editions. |
| `exact?`, `apply?`, `rw?` | Lean 4.x (`Init` / `Mathlib`) | `readable`, `compact`, `fast` | Always materialize `Try this:` into a concrete term before finalizing. |
| `ring`, `linarith`, `nlinarith`, `positivity`, `gcongr`, `aesop?` | `Mathlib` | `readable`, `compact` | Use only when Mathlib is already imported; never add heavy Mathlib imports to shrink an `Init`-only file. |

## 4. Edition Rules, Verification Loop & Stop-Loss Discipline

- **`readable`:** Prioritize human clarity—meaningful lemma names, concise
  structured proofs, pinned `simp only`, zero opaque `by grind` golf. **Do not
  delete existing public docstrings (`/-- ... -/`)**; judge compression by
  `module_lean_syntax_tokens`, `alpha_kernel_dag_nodes` (`expr_nodes`), and
  secondary `code_only_zlib_9_bytes`.
- **`compact`:** Minimize `module_lean_syntax_tokens`, strict
  `alpha_kernel_dag_nodes`, comment-stripped bytes, and `zlib-9`/`bzip2-9`
  bytes while respecting repository style linters (`<= 100` chars/line).
- **`fast`:** Minimize `compile_seconds` and import closure.
- **Fast/Slow Loop:** Run `analyze` once upfront → iterate edits using fast
  `compress_pipeline.py check` (~1–2s) → run full `compress_pipeline.py verify
  --overwrite` only at structural milestones and final handoff.
- **Stop-Loss Budget:** After landing dead-branch pruning, interface weakening,
  bottleneck bypass, redundant import cleanup, and genuine shared helper
  re-encapsulation, stop once a polish pass yields `< 2%` savings in both
  `module_lean_syntax_tokens` (`source_tokens`) and `alpha_kernel_dag_nodes`
  (`expr_nodes`) (or after at most 2 polish passes).
- **Always record `refactor-ledger.json` via `verify`:** Distinguish what was
  saved by deleting dead code, unrolling/inlining intermediates, weakening
  over-strong statements, bypassing heavy subtrees, vs. tactic-level golfing,
  alongside `code_only_*` metrics and `docstrings_dropped`.
