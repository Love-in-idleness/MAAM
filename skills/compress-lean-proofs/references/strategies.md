# Local Lean 4 Proof Compression Strategies (Unroll → Simplify → Re-encapsulate)

Ordered by actual structural leverage (following `grh-lean` / `PROOF_PRECOMPRESSION.md`
Prop. 1 and empirical testing on Mathlib / `formal-papers`).

## 1. Highest Leverage: Dissolve Abstraction Layers & Cancel Boundaries

Always run `compress_pipeline.py analyze` first with **only the final goal(s) $G$**
as `--target`, then run `compress_pipeline.py unroll` before hand-editing:

1. **Mechanical Pre-Unroll (`unroll --mode inline`):** Automatically delete dead
   branches, prune redundant `import` lines, and mechanically inline eligible
   single-caller helper lemmas into their sole caller's `by` block.
2. **Dissolve Collapsible Abstraction Clusters (`dissolvable_abstraction_clusters`, `C1`, `C2`, ...):**
   - Never treat a non-pinned `open_intermediate` definition (like a concrete
     `Finset.argmax` selector, custom modular wrapper, or auxiliary `structure`)
     as sacred just because its internal helper shell gives it high `in_degree`.
   - Materialize `unroll --mode cluster --cluster C1` to see the cluster's exact
     exit obligations and external call sites with old internal boxes excised.
   - **Cancel round-trip boundaries:** If a cluster builds an intermediate object
     or product only to immediately bound/project it back (e.g., 1D exact
     cardinality product + Bernoulli's inequality back to a linear sum bound),
     delete the intermediate layer and prove the exit directly (e.g., union bound).
   - **Replace heavy concrete `def`s with existential witnesses/predicates:** If
     $G$'s statement never mentions an intermediate `def`, dissolve the `def` and
     prove the existential property directly.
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
     non-trivial proof obligation (`in_degree >= 2`).
   - Pass `--strict-mathlib-linters` (or keep `lakefile.toml` in `--project-dir`)
     to catch `unusedDecidableInType` and `flexible` linter violations early.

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
  delete existing public docstrings (`/-- ... -/`)** to artificially lower raw
  UTF-8 bytes; judge compression by `source_tokens`, `expr_nodes`, and
  `code_only_zlib_9_bytes`.
- **`compact`:** Minimize total charged tokens, comment-stripped bytes,
  `zlib-9`/`bzip2-9` bytes, and kernel DAG nodes while respecting repository
  style linters (`<= 100` chars/line).
- **`fast`:** Minimize `compile_seconds` and import closure.
- **Fast/Slow Loop:** Run `analyze` once upfront → iterate edits using fast
  `compress_pipeline.py check` (~1–2s) → run full `compress_pipeline.py verify
  --overwrite` only at structural milestones and final handoff.
- **Stop-Loss Budget:** After landing dead-branch pruning, interface weakening,
  bottleneck bypass, redundant import cleanup, and genuine shared helper
  re-encapsulation, stop once a polish pass yields `< 2%` savings in both
  `source_tokens` and `expr_nodes` (or after at most 2 polish passes).
- **Always record `refactor-ledger.json` via `verify`:** Distinguish what was
  saved by deleting dead code, unrolling/inlining intermediates, weakening
  over-strong statements, bypassing heavy subtrees, vs. tactic-level golfing,
  alongside `code_only_*` metrics and `docstrings_dropped`.
