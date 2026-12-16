# Compression Invariants & Anti-Cheat Checklist

Every candidate proof portfolio produced by `compress-lean-proofs` is untrusted
until `lean/VerifyEquiv.lean` passes in a fresh compilation directory.

## 1. Frozen Root Contract vs. Open Intermediate Layer

Stage 0 (`analyze` or `run`) freezes `challenge.json` from the verified baseline
and classifies every declaration in `auditedModules` into one of four roles:

- **`root_target` (STRICTLY FROZEN):** Every root target $G$ must remain a
  `theorem` with the exact same fully qualified name, normalized `expectedTypeKey`,
  and `expectedLevelParams` (plus `Meta.isDefEq` against `expectedConst` when
  provided).
- **`statement_pinned` (INTERFACE FROZEN):** Audited declarations transitively
  referenced by a root target's **type** (`info.type`). Their signatures must
  remain compatible so root targets keep their exact `expectedTypeKey`.
- **`open_intermediate` (100% OPEN):** Audited helper theorems, `def`s,
  `abbrev`s, and `structure`s reached only through root target **proof bodies**.
  They may be freely inlined/unrolled, weakened ($P \land Q \to P$,
  $\leftrightarrow \to \to$, unused structure fields dropped), bypassed,
  deleted, or re-encapsulated.
- **`dead` (REMOVABLE):** Declarations unreachable from every root target.

No root target may be weakened, generalized/narrowed in signature, or turned
into an `axiom`/`def`.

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

## 3. Accounting Honesty & Refactor Ledger

- **Whole-file / whole-helper charging:** Every audited module and any newly
  introduced shared module is charged in total tokens, UTF-8 bytes, `zlib-9`,
  `bzip2-9`, and kernel DAG `expr_nodes`.
- **Kernel-backed refactor ledger:** `verify` emits `refactor-ledger.json`
  comparing baseline and refactored kernel audits (`deleted_dead_declarations`,
  `inlined_or_bypassed_intermediates`, `weakened_or_retyped_intermediates`,
  `reproved_declarations`, `introduced_helpers`, and import diffs).
- **No silent erasure:** Rejected candidates, timeouts, and inconclusive runs
  remain recorded under `attempts/` and in `compression-receipt.json`.
- **No script-hash lockouts:** Tool versions are logged for provenance; kernel
  verification is the sole source of soundness truth.
