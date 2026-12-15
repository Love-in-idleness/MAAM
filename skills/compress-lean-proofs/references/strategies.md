# Version-Aware Lean 4 Proof Compression Strategies

Ordered by empirical impact observed across LeanLean, Flow Proof Optimizer,
ProofOptimizer, Lean Refactor, Proof-Refactor, `lean4-skills`, and `grh-lean`.

## 1. Highest Leverage: Dependency & Module Restructuring

1. **Prune unreachable declarations (Tier 1A):** Delete private/internal helper
   lemmas not reached from any root target (`is_dead == true` in `VerifyEquiv`).
2. **Minimize imports (Tier 1B):** Remove unused `import` lines. In Mathlib
   projects, `lake exe shake` or `#min_imports` can surface deeper transitive
   trims.
3. **Cross-module shared lemma extraction (Tier 2):** Extract repeated typed
   sub-proofs into a single shared module; verify that >= 2 targets actually
   depend on it and net portfolio cost improves.
4. **Unroll -> Simplify -> Re-roll (Tier 3, multi-file bloat):** When generated
   proofs split trivial steps across overly narrow wrapper lemmas, inline those
   wrappers, simplify across boundaries, and re-factor only truly shared math.

## 2. Medium Leverage: Local Symbolic & Linter Cleanup

1. **Lean native linters:** Inspect `unusedVariables` and `unusedTactic`
   warnings; drop dead `have` steps and no-op tactics.
2. **Term-mode folding:** Replace short `by exact t` or verbose `have h : T := by ...`
   blocks with direct proof terms (`compact_local`, `unwrap_single_exact`).
3. **Tactic combinators:** Collapse repetitive case splits with `<;>` or
   `rcases ... with ...` and merge consecutive `intro` lines.
4. **Pin down `simp`:** Run `simp?` and replace broad `simp` with explicit
   `simp only [...]` to prevent version fragility and speed up elaboration.

## 3. Version-Filtered Automation Tactics (Tier 3)

Check `lean.version` in `scan` / `compression-receipt.json` before applying:

| Strategy / Tactic | Minimum Lean / Library | Best Modes | Notes |
| --- | --- | --- | --- |
| `exact?`, `apply?`, `rw?` | Lean 4.x (`Init` / `Mathlib`) | `compact`, `modular`, `fast` | Always replace `exact?` with the concrete term it suggests before finalizing in `fast` mode. |
| `simpa only [...] using ...` | Lean 4.x (`Init`) | `compact`, `fast` | Replaces multi-line `have`/`rw`/`exact` chains cleanly. |
| `omega` | Lean 4.x (`Init` / `Std`) | `compact`, `fast` | Fast linear integer/nat arithmetic closure. |
| `grind` | **Lean >= 4.22.0** (`Init`) | `compact` | SMT-style congruence closure + E-matching + cutsat + Groebner; avoid on Lean < 4.22 (e.g. 4.24 supports it, earlier toolchains do not). Verify compile time if `--mode fast`. |
| `ring`, `linarith`, `nlinarith`, `gcongr`, `aesop?` | `Mathlib` | `compact`, `modular` | Check that Mathlib is already imported; never add a heavy Mathlib import solely to shorten a small `Init`-only file. |

## 4. Mode-Specific Guidelines

- **`compact`:** Favor smallest total source tokens and UTF-8 bytes across all
  charged modules (including any shared helper module).
- **`modular` (Proof-Refactor 4-phase loop):**
  1. Identify complex or repeated sub-proof fragments.
  2. Design helper lemmas with clean, human-meaningful signatures.
  3. Prove helpers cleanly and independently.
  4. Rewrite main proofs to invoke helpers and verify via `compress_pipeline.py verify`.
- **`fast`:** Minimize total `compile_seconds`; avoid unbounded `simp`, `aesop`,
  or slow search tactics; prefer explicit terms, `simp only`, and minimal imports.

## 5. Optional Live LSP Acceleration

When `lean-lsp-mcp` is connected in the active agent environment:
- Inspect live goal states (`lean_goal`) and linter diagnostics
  (`lean_diagnostics`) on a scratch copy of `workdir/compressed/`.
- Always run `scripts/compress_pipeline.py verify --challenge ...` as the final
  kernel gate before accepting the refactored portfolio.
