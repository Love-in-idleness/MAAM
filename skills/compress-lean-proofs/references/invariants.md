# Compression Invariants & Anti-Cheat Checklist

Every candidate proof portfolio produced by `compress-lean-proofs` is untrusted
until `lean/VerifyEquiv.lean` passes in a fresh compilation directory.

## 1. Challenge-Solution Equivalence (Palomar Comparator Style)

Before any rewrite runs, Tier 0 freezes `challenge.json` from the verified
baseline:

- **Target names & kinds:** Every root target must remain a `theorem` with the
  exact same fully qualified name.
- **Signature equivalence:**
  - `expectedTypeKey`: alpha-normalized kernel `Expr` representation of the
    theorem's type (binder names and metadata stripped; constants, universe
    levels, and structure preserved).
  - `expectedLevelParams`: exact list of universe level parameters.
  - `expectedConst` (optional): when targets wrap a frozen proposition constant
    (such as `Submission.solve_d01 : Base.Goal`), `Meta.isDefEq` verifies
    definitional equality to that constant.
- **No weakening:** Changing hypotheses, generalizing/narrowing a root theorem
  without preserving the original statement, or replacing a `theorem` with an
  `axiom`/`def` causes immediate rejection.

## 2. Stratified Axiom Policy

`VerifyEquiv.lean` traverses the full transitive closure of all audited modules
and root targets and separates axioms into three ledgers:

1. **`core_axioms`:** Standard Lean 4 foundational axioms (`propext`,
   `Classical.choice`, `Quot.sound`).
2. **`declared_assumption_axioms`:** Axioms explicitly whitelisted by the caller
   (for example, tracked `@[megatheorem]` axioms in research-paper repos).
3. **`untracked_or_sorry_axioms` & `unsafe_dependencies`:** `sorryAx`,
   `Lean.sorryAx`, any undeclared custom `axiom`, or any `unsafe` dependency.
   Must be **empty** (`clean_kernel_axioms == true`) for verification to pass.

## 3. Accounting Honesty & Failure Retention

- **Whole-helper charging:** Any newly introduced shared module (e.g.,
  `CompressedShared.lean`) is included in `audited_modules` and charged once in
  the compressed portfolio's metrics.
- **Verified cross-target reuse:** A shared module is only credited as
  cross-target reuse (`verified_shared_reused == true`) if the kernel dependency
  graph confirms at least two distinct root targets reach declarations inside it.
- **No silent erasure:** Rejected candidates, timeouts, and inconclusive runs
  remain recorded under `attempts/` and in `compression-receipt.json`.
- **No script-hash lockouts:** Tool versions are logged for provenance, but
  upgrading compression scripts never invalidates prior artifacts—kernel
  verification is the sole source of soundness truth.
