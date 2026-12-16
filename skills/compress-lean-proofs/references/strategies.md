# Local Lean 4 Proof Compression Strategies (Unroll → Simplify → Re-encapsulate)

Ordered by actual structural leverage (following `grh-lean` / `PROOF_PRECOMPRESSION.md`
Prop. 1 and empirical testing on Mathlib / `formal-papers`).

## 1. Highest Leverage: Structural Local Cone Refactoring (Agent-Led)

Always run `compress_pipeline.py analyze` first with **only the final goal(s) $G$**
as `--target`, then work through `slice.md` in this order:

1. **Delete dead branches (`dead_branch_candidates`):** Remove any internal
   declaration unreachable from $G$.
2. **Weaken over-strong intermediate interfaces (`weaken_interface_candidates`):**
   - If an `open_intermediate` lemma proves $P \land Q$ and `used_projections`
     is `["left"]`, weaken its statement to $P$ and delete the unused proof of $Q$.
   - If an `open_intermediate` lemma proves $P \leftrightarrow Q$ and only
     `["mp"]` (or `["mpr"]`) is used, weaken it to a one-way implication.
   - If an `open_intermediate` `structure` has `unused_structure_fields`, remove
     those fields or dissolve the structure into direct hypotheses/values.
3. **Unroll & Inline (`unroll_inline_candidates`):**
   - Inline single-caller (`in_degree == 1`) intermediate lemmas and thin `def`
     wrappers into their sole caller.
   - Once unrolled into one view, collapse redundant intermediate rewrites,
     type coercions, `have` chains, and duplicate case splits.
4. **Bypass heavy exclusive-cone bottlenecks (`bypass_bottleneck_candidates`):**
   - Inspect nodes with large `exclusive_expr_nodes` / `exclusive_lines` and
     high `narrow_interface_ratio`.
   - Ask two mathematical questions before touching tactics:
     1. Does Mathlib already prove this statement (or a slightly stronger one)?
     2. Can the caller bypass this intermediate concept directly with a simpler
        local argument?
5. **Re-encapsulate genuine shared math (`shared_core_keepers` & `intra_module_reroll_candidates`):**
   - After simplifying, extract clean local `private lemma`s only where multiple
     call sites genuinely share a non-trivial proof obligation (`in_degree >= 2`).
   - Do **not** keep single-use wrappers unless needed for `readable` edition
     clarity.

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
