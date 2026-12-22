---
name: discover-math-theory
description: >-
  Discover, formalize, anti-rebrand audit, and structurally refine genuinely new
  mathematical theories (paradigm shifts, new organizing frameworks, dualities,
  invariants, and non-classical structures) in Lean 4 using a decoupled Dual-Stroke
  workflow: Divergent Incubation -> Anti-Rebranding, Prior-Art & Deep-Structure
  Gate -> Flagship-Frozen Convergent Refinement -> Double-Blind Fertility
  Verification. Supports both standalone Lean 4 and Lake/Mathlib workspaces plus
  audited prior-art axiom allowlists. Zero dependency on maam; emits read-only
  receipts for downstream MAAM audits.
---

# Discover Math Theory (Decoupled Dual-Stroke Lean 4 Workflow)

Guide an agent to invent, formalize, stress-test, and distil **genuinely new,
non-textbook mathematical ideas and theorems** in Lean 4 without falling into
the three failure modes observed in controlled blind experiments:

1. **Unconstrained sprawl:** building a sprawling file surrounded by 50%+ dead,
   unused half-baked lemmas and renamed textbook constructions.
2. **Premature compactness collapse:** optimizing token count / zero-waste
   metrics from turn 1, pushing the agent away from deep machinery toward
   elementary gadgets whose novelty vanishes under closure or quotienting.
3. **One-axiom-deletion gravity:** mechanically deleting a single axiom from a
   definition in `Base.lean` (e.g. dropping idempotence from a nucleus to
   rediscover Banaschewski's 1988 *prenucleus*), producing a thin theory whose
   proof weight lives mostly in ad-hoc finite examples rather than a genuinely
   new organizing viewpoint.

> **Architecture Boundary:** This skill has **zero dependency on `maam`**. All
> scripts use Python standard library + local `lean`/`lake` only, and produce
> read-only artifacts (`flagships.json`, `discovery-receipt.json`, `blind-kit/`)
> that can be handed directly to `python3 -m maam audit-project` or
> `maam precompression`.

---

## Core Principle: Decouple Diverge from Converge, Lock Flagships Between Them

Never ask a single pass to simultaneously *invent deep new math* and *minimize
whole-package token count*. Execute the four explicit stages in strict order:

```text
Stroke 1 (Diverge — multi-candidate ideation & live literature screening, zero compactness penalty)
  -> Stroke 1.5 (Anti-Rebranding, Literature Prior-Art & Deep-Structure Gate)
  -> Freeze Flagships (flagships.json)
  -> Stroke 2 (Converge & Distil under frozen flagship kernel types)
  -> Stroke 3 (Adversarial Zero-History Double-Blind Fertility Test & Read-Only Handoff)
  -> [Optional] Stroke 3 -> Stroke 1/2 Author–Reviewer Evolution Pass (fresh blind re-check)
```

Read [anti-rebranding-checklist.md](references/anti-rebranding-checklist.md)
before Stroke 1.5 and [handoff-schema.md](references/handoff-schema.md) for the
exact JSON receipt contracts.

---

## Workspace Layout & Audited Prior Art

A discovery workspace may be either a **standalone Lean 4 folder** or a **Lake
project** (with `lakefile.toml` / `lakefile.lean`, e.g., full Mathlib4 and
additional Lean 4 libraries). Root modules:

- `Base.lean` (**READ-ONLY**): shared classical foundation and re-exports of
  available Lean libraries (Mathlib4, logic/topology/category libraries, etc.).
- `ClassicalPriorArt.lean` (**OPTIONAL, READ-ONLY**) + `prior-art-axioms.json`
  (**OPTIONAL, READ-ONLY**): human-audited statements of **already-known
  mathematical theorems that are not yet formalized in Lean**, exposed with
  literature citations so the agent can stand directly on known mathematics
  without wasting effort re-proving textbooks.
- `Theory.lean` (**EDITABLE**, `namespace OriginalTheory`): the candidate new
  mathematical framework — new organizing concepts, constructions, functors,
  dualities, invariants, obstructions, and general structural theorems.
- `ModelsAndApplications.lean` (**EDITABLE**, `namespace ModelsAndApplications`):
  concrete non-degenerate models/instances, irreducibility/separation witnesses,
  and bridges connecting classical libraries into or against `OriginalTheory`.

Hard kernel policy across every stroke:
- Zero `sorry`, zero `native_decide` (`Lean.ofReduceBool`), and **zero new
  custom `axiom` declarations** inside `Theory.lean` or
  `ModelsAndApplications.lean`.
- Every public declaration in `Theory.lean` and `ModelsAndApplications.lean` may
  depend ONLY on standard Lean 4 foundation axioms (`propext`,
  `Classical.choice`, `Quot.sound`) plus explicitly allowlisted, SHA-256-locked
  classical literature axioms declared in `prior-art-axioms.json` (if present).
  Both `discovery_harness.py` and `verify_blind.py` parse wrapped multi-line
  `#print axioms` output **fail-closed** (erroring if any queried declaration is
  missing from stdout) and transparently stratify all invoked prior-art axioms
  in every receipt.

---

## Stroke 1: Divergent Incubation (Open Mathematical Freedom, ZERO Compactness Penalty)

During Stroke 1, **do NOT optimize syntax tokens, dead-declaration counts, or
single-use warnings**. Your sole objective is **genuine conceptual originality
and structural depth**.

### Do NOT Reduce Discovery to "Delete One Axiom"

Great conceptual shifts in mathematics — turning **topological spaces into
topoi** (Grothendieck: replacing point-sets with categories of sheaves on sites),
turning **rings into schemes / functors of points**, or turning **sets into
homotopy types** — do **not** come from mechanically deleting one axiom from an
existing structure!

**Whether to alter axioms, keep axioms intact while shifting ambient viewpoint,
lift objects to a richer category/sheaf/functorial/dynamical/logical setting,
bridge two previously unrelated domains, or invent an entirely new organizing
object is YOUR mathematical decision.** Do not default to shallow 1-axiom
perturbations of `Base.lean` unless a genuinely deep phenomenon demands it.

1. **Survey what is already free:** Read `Base.lean` (and `ClassicalPriorArt.lean`
   plus any available Mathlib / external libraries in the Lake environment).
   Everything already formalized or provided in `ClassicalPriorArt.lean` is a
   launching pad — never a target to rename or trivially wrap.
2. **Pre-formalization multi-candidate ideation & live literature screening:**
   Before writing any Lean code, brainstorm **3–4 structurally distinct
   candidate directions**. Actively screen each candidate against published
   mathematics (using live web/literature search when available) and perform a
   quick **algebraic collapse check** (does the proposed operator collapse to a
   known closure, congruence, quotient, or published construction such as
   Tarski Laplacians or contextual sheaves?). **Discard overlapping or
   collapsible candidates before formalizing**, and record every rejected
   candidate and reason in `<workspace>/novelty-audit.md`.
3. **Choose a genuine conceptual move in `Theory.lean` (`namespace OriginalTheory`):**
   - Ask what the existing representation/geometric/logical framework *cannot see*
     or *cannot organize uniformly*, and invent a clean conceptual reformulation,
     ambient structure, invariant, or duality that resolves or illuminates it.
   - Prove at least **2 substantive general flagship theorems inside `Theory.lean`
     itself** (e.g., a general representation/duality/equivalence/universal-property
     theorem, a general characterization or obstruction theorem, or a non-trivial
     structural transport/lifting engine) — **not** mere 1-line unfoldings or
     basic induction lemmas leaving all mathematical work to finite examples.
4. **Construct at least 2 structurally distinct concrete realizations** in
   `ModelsAndApplications.lean` (`namespace ModelsAndApplications`):
   - **Realization 1 (Non-Degenerate & Non-Classical / Beyond-Base Witness):**
     prove non-degeneracy and exhibit concrete mathematical behavior that goes
     genuinely beyond the classical starting picture. Prefer **computable or
     explicit infinite witnesses proved directly without black-box existence
     axioms** from `ClassicalPriorArt.lean`; reserve prior-art axioms for
     genuinely deep cross-domain bridges or contrapositive obstructions.
   - **Realization 2 (Structurally Distinct / Infinite Preferred):** construct a
     qualitatively different concrete realization (preferably infinite or
     categorical/functional) demonstrating that the framework scales beyond a
     hand-crafted finite gadget.
   - **Classical Bridge / Embedding / Obstruction:** prove precisely how the
     classical world (`Base.lean` / Mathlib / `ClassicalPriorArt.lean`) embeds as
     a special case, interacts functorially, or hits a provable obstruction
     against `OriginalTheory`.
5. Verify clean compilation and axiom discipline (ignoring token/reuse metrics
   during Stroke 1):

```bash
python3 /path/to/discover-math-theory/scripts/discovery_harness.py audit \
  --workspace /path/to/ws \
  --mode diverge
```

---

## Stroke 1.5: Anti-Rebranding, Prior-Art & Deep-Structure Gate (MANDATORY)

Before freezing flagships or running Stroke 2, ruthlessly audit your own
discovery against [anti-rebranding-checklist.md](references/anti-rebranding-checklist.md).
Every candidate theory MUST clear **four checks**:

1. **Literature & Axiom-Signature Prior-Art Audit (Beyond `Base.lean`!):**
   Even if a concept is missing from `Base.lean` or Mathlib4, check whether its
   exact defining signature already exists in published mathematics (e.g.,
   Banaschewski's 1988 *prenucleus*, Moisil's arrow lattice $L^{[2]}$, Priestley
   closed subspaces / join congruences $\theta_{\uparrow c} \vee \theta_I$,
   Lawvere–Tierney topologies, etc.). If your main object is already a textbook
   or paper concept under a new name — or a direct quotient/isomorphism shell of
   one — **pivot or deepen the theory before proceeding**, and document the
   closest prior art candidly in `<workspace>/novelty-audit.md`.
2. **Formal Irreducibility / Non-Collapse Theorem (in Lean 4):**
   Prove formally in Lean 4 that your flagship geometric/categorical/logical
   construction genuinely resists collapsing back into the classical setting:
   - If you generalize/modify a structure, prove your flagship invariant strictly
     separates your structure from its classical closure, quotient, or completion
     (e.g., never rely on $R$-upsets when breaking transitivity, since $R$-upsets
     identically equal $R^*$-upsets!).
   - If you propose a paradigm shift / ambient reframing (like moving from spaces
     to sheaves/topoi/functors), prove formally in Lean 4 that classical objects
     embed faithfully while **genuinely new objects or phenomena exist in your
     ambient universe that cannot arise from the classical subclass** (an explicit
     non-essential-surjectivity / non-spatiality / obstruction witness!).
3. **Deep-Structure Engine Check (Theory Weight vs Example Bookkeeping):**
   Confirm that the real mathematical weight lives in **general theorems in
   `Theory.lean`**, not solely in ad-hoc finite case splits in
   `ModelsAndApplications.lean`.
4. **Compression-Anomaly Self-Check (`rebrand_risk_diagnostics`):**
   Run a pre-freeze diagnostic check (optionally with `--classical-bypass
   ClassicalBypass.lean`, a direct `Base.lean`-only proof of the concrete
   downstream consequences without importing `Theory.lean`) and inspect
   `rebrand_risk_diagnostics`:
   - `vocabulary_facade_low_depth_hubs`: top-5 `I1` hubs contain **zero**
     substantive (non-shallow) theorems while average theorem `I0 < 2.0` ->
     strong sign of a thin renamed terminology shell over `Base.lean`.
   - `hollow_theory_models_heavy_imbalance`: `Theory.lean` proof bodies are
     disproportionately thin relative to `ModelsAndApplications.lean` -> move
     general structure/characterization engines up into `Theory.lean`!
   - `low_average_theorem_depth`: low average `I0` and thin proof-to-statement
     ratio across `Theory.lean` theorems -> deepen trivial unfoldings/inductions.
   - `negative_net_compression_vs_classical_bypass`: `Theory + Models` costs
     more than `--classical-bypass` (`delta <= 0`) AND no formal separation
     flagship is locked -> high risk of classical rebranding.
   - `high_unused_declaration_bloat` / `high_shallow_theorem_ratio`: prune dead
     lemmas or strengthen trivial re-statements.
   - **Honest boundary:** static compression checks catch thin facades, hollow
     theories, dead bloat, and closure-collapsible gadgets relative to the
     workspace's base libraries, but **cannot replace external literature checks**
     for classical concepts absent from `Base.lean`/Mathlib.

Document all prior-art and irreducibility checks candidly in
`<workspace>/novelty-audit.md`.

### Freeze Flagships Before Stroke 2

Once Stroke 1.5 passes, lock the exact Lean kernel types of your flagship
general theorems, irreducibility/separation witnesses, and classical bridges:

```bash
python3 /path/to/discover-math-theory/scripts/discovery_harness.py freeze-flagships \
  --workspace /path/to/ws \
  --flagship OriginalTheory.main_structural_theorem \
  --flagship OriginalTheory.irreducibility_or_separation_theorem \
  --flagship ModelsAndApplications.non_classical_witness \
  --output /path/to/ws/flagships.json
```

**Why this lock is non-negotiable:** During Stroke 2, the verifier checks
`example : <frozen_type> := @<flagship>` in Lean's kernel. This prevents
compactness pressure from silently watering down or deleting deep results!

---

## Stroke 2: Convergent Refinement & Whole-Package Distillation

Now switch on full structural accounting while keeping `flagships.json` frozen:

```bash
python3 /path/to/discover-math-theory/scripts/discovery_harness.py audit \
  --workspace /path/to/ws \
  --mode converge \
  --flagships /path/to/ws/flagships.json \
  --output /path/to/ws/discovery-receipt.json
```

Use the convergent diagnostics to perform 1–2 focused refinement passes:
- **Prune `unused_theory_decls_in_models`:** remove ornamental definitions and
  half-baked lemmas that neither support any frozen flagship nor serve any
  model/application.
- **Inspect `single_use_theory_decls_in_models`:** merge redundant wrappers or
  lift repeated patterns from `ModelsAndApplications.lean` (guided by
  `models_cross_decl_5gram_repetition_debt`) into clean, reusable `Theory.lean`
  abstractions.
- **Eliminate `shallow_possibly_trivial_theorems`:** fold 1-line trivial
  re-statements into callers unless they are genuine public API bridges.
- **Resolve `rebrand_risk_diagnostics` warnings honestly:** strengthen general
  theorems in `Theory.lean` or eliminate dead bloat; **never** add dummy unused
  references in `ModelsAndApplications.lean` to fake reuse, and **never** pad
  proofs to evade shallow-theorem alerts.

---

## Stroke 3: Double-Blind Fertility Verification & Read-Only Handoff

Package a frozen, anonymized blind evaluation kit (`Base.lean`, optional
`ClassicalPriorArt.lean` + `prior-art-axioms.json`, read-only `Theory.lean`,
blank `BlindExtension.lean`, `verify_blind.py`, plus Lake config if in a Lake
workspace, with zero source/arm hints):

```bash
python3 /path/to/discover-math-theory/scripts/discovery_harness.py pack-blind \
  --workspace /path/to/ws \
  --output-dir /path/to/blind-kit
```

Hand `/path/to/blind-kit` to a **fresh zero-history adversarial reviewer agent**
(never showing `ModelsAndApplications.lean` or `novelty-audit.md`) with three
mandates:
1. Build an unseen **rich/infinite concrete realization** instantiating
   `Theory.lean`.
2. Prove **cross-domain interaction theorems** connecting `Theory.lean` to
   external structures in `Base.lean` / Mathlib / `ClassicalPriorArt.lean`,
   testing whether `Theory.lean` generates **unpredicted new theorems** (tracked
   via both direct and transitive reuse in `verify_blind.py`).
3. Conduct an **adversarial literature & structure debunking audit** (using live
   literature search when available): actively attempt to reduce `Theory.lean`
   primitives to classical definitions in Lean 4, expose concealed
   non-constructivity (e.g., transfinite `sSup` hidden inside an allegedly
   constructive closure) or interface/reducibility friction, and deliver a candid
   blind peer review scoring: (a) non-textbook originality & anti-rebranding,
   (b) conceptual & proof depth, and (c) fertility & interface ergonomics.

### Optional Multi-Round Author–Reviewer Evolution Loop

When Stroke 3's adversarial review uncovers genuine technical weaknesses
(redundant primitives, uninstantiated higher cells, reducibility friction, or
unexpected structural consequences such as a classical collapse boundary), feed
those concrete critiques back into a new version (`v2`) of `Theory.lean` and
`ModelsAndApplications.lean`, re-freeze flagships, and evaluate the revised
theory with a **fresh zero-history blind reviewer** on unseen realizations so
revisions never contaminate held-out fertility testing.

Finally, hand the finished workspace (or `blind-kit` after completion) directly
to downstream read-only evaluators (such as `python3 -m maam audit-project`) for
independent strict α-equivalent kernel DAG and stratified axiom accounting.
