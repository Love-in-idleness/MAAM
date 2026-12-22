# Anti-Rebranding, Prior-Art & Deep-Structure Checklist (Stroke 1.5)

Controlled blind experiments on Lean 4 theory discovery show that frontier LLMs
readily construct clean, compiling, zero-axiom theories that *look* original on
the surface—yet mathematically reduce to classical textbook structures, collapse
under closure, or stay shallow once terminology is stripped away.

Every candidate theory produced in Stroke 1 MUST be audited against the six
failure modes below before freezing flagships and entering Stroke 2. Before
even starting Stroke 1 Lean coding, brainstorm 3–4 candidates and screen them
against external literature and algebraic collapse so obvious overlaps are
eliminated upfront.

---

## Trap 1: Quotient / Congruence / Subspace Renaming

**Real observed failure mode ("Aperture Theory"):**
Defining a two-parameter preorder `windowLe c I a b := ∃ i ∈ I, a ∧ c ≤ b ∨ i`
and locus `Window c I P := c ∈ P ∧ P ∩ I = ∅` on a bounded distributive lattice
$L$ appears to invent a "broken-antisymmetry tolerance geometry". In reality:
- Its symmetrization `windowEq c I` is identically the classical join congruence
  $\theta_{\uparrow c} \vee \theta_I$ in $\operatorname{Con}(L)$.
- `Window c I` is identically the Priestley closed subspace dual to that
  congruence.
- `windowLe c I` is merely the pullback of the quotient partial order on
  $L / (\theta_{\uparrow c} \vee \theta_I)$.
- Its separation engine is identically the Birkhoff–Stone Prime Ideal Theorem
  (1937).

**Mandatory check:**
- Compute the induced equivalence relation / quotient / subobject / dual space.
- Ask: *Is my new structure merely a pullback along a standard homomorphism or a
  standard closed/open/locally-closed subspace of an existing spectrum?*
- If yes, **do not claim a new geometry**; pivot to a genuinely irreducible
  mechanism or organizing framework.

---

## Trap 2: Closure-Invisible Departures ("Fake Non-Transitivity")

**Real observed failure mode ("Two-Deck Seam Geometry"):**
Defining the axis-aligned rook relation `seamLe` on `PrimeFilter L × Bool`
genuinely breaks transitivity while keeping reflexivity and antisymmetry.
However, for **any** binary relation $R$, $R$-upward-closed sets are
set-theoretically identical to $R^*$-upward-closed sets under the transitive
closure $R^*$. Because `seamLe`'s transitive closure is the product order on
$X(L) \times \mathbf{2}$, the main duality collapsed identically to classical
Priestley duality for the arrow lattice $L^{[2]}$ (Moisil 1940; Krebs &
van der Zypen 2007), leaving **zero trace** of broken transitivity.

**Mandatory formal irreducibility check (in Lean 4):**
Whether you shift ambient frameworks (e.g., spaces -> sheaves/sites/topoi,
algebras -> functors/coalgebras) or depart from classical axioms, prove an
**explicit Lean 4 irreducibility / separation theorem**:
- **For ambient reframings / paradigm shifts:** prove formally that the classical
  category/structures embed faithfully into your new universe, AND exhibit a
  **concrete object or invariant in your new universe that provably cannot arise
  from the classical subclass** (an explicit non-spatiality / non-essential-surjectivity
  / obstruction witness).
- **For non-classical / modified structures:** identify the canonical classical
  closure, quotient, or completion $\overline{\mathcal{S}}$, and prove formally
  in Lean 4 that your flagship invariant $\mathcal{I}$ strictly distinguishes
  $\mathcal{S}$ from $\overline{\mathcal{S}}$ (`I(S) ≠ I(closure S)`).

---

## Trap 3: One-Axiom-Deletion Literature Re-Invention & Hollow Theories

**Real observed failure mode ("Pre-Nuclear Stage Geometry"):**
When prompted to "break an axiom" on top of a `Base.lean` containing `Nucleus`,
an agent naturally drops idempotence (`fn_fn`) to define `PreNucleus`, proves
four genuine finite/infinite non-collapse separations (`defectLocus`, `V5` Cut
failure, non-congruence, `NatChain` non-stabilization), and passes naive static
checks—yet:
1. **Paper-literature prior art:** An extensive, finite-meet-preserving,
   non-idempotent endomap on a lattice/frame is already **Banaschewski's
   prenucleus (1988)** (standard in Johnstone *Stone Spaces* and Picado–Pultr
   *Frames and Locales*), even when absent from Mathlib4's main tree!
2. **Hollow theory / models-heavy imbalance:** More than 2× the proof weight
   lived in ad-hoc finite bookkeeping (`ModelsAndApplications.lean`, 17.7k
   α-DAG nodes) rather than general structural theorems in `Theory.lean`
   (8.3k α-DAG nodes; average theorem `I0 < 2.0`, top-5 hubs dominated by
   definitions + a 1-token `rfl` unfolding lemma).

**Mandatory checks:**
- **Do not default to mechanical 1-axiom deletion:** Decide *yourself* whether
  real insight calls for a conceptual paradigm shift, a new ambient viewpoint, a
  cross-domain duality/coupling, a new invariant, or an axiom change.
- **Check paper literature beyond Mathlib/`Base.lean`:** Audit the exact axiom
  signature against known mathematical literature (not just against what is
  currently imported in Lean) and report the closest classical papers candidly
  in `novelty-audit.md`.
- **Keep the heavy engine inside `Theory.lean`:** Ensure `Theory.lean` proves
  substantive general structural/representation/characterization/obstruction
  theorems (`rebrand_risk_diagnostics` flags `vocabulary_facade_low_depth_hubs`,
  `hollow_theory_models_heavy_imbalance`, and `low_average_theorem_depth`).

---

## Trap 4: Premature Compactness Retreating into Elementary Bookkeeping

When whole-package token minimization and zero-dead-declaration rules are turned
on during initial ideation, the model avoids deep mathematical machinery and
settles for elementary finite case splits.

**Remedy:**
- Keep Stroke 1 completely free of token/reuse pressure.
- Freeze flagship theorem types in `flagships.json` *before* Stroke 2 starts.
- Never delete or weaken a frozen flagship theorem during Stroke 2 refinement.

---

## Trap 5: Honest Novelty Classification in `novelty-audit.md`

Every run MUST record an honest, non-inflated novelty tier in `novelty-audit.md`:
- **`Tier 0 — Formalized Rename`:** isomorphic to a known classical structure
  with new names (reject and iterate!).
- **`Tier 1 — Literature Re-Formalization / Localized Gadget`:** core concept
  already exists in paper literature (even if unformalized in Mathlib) or
  combines known pieces without a fundamentally new general mechanism (flag
  candidly; do not oversell).
- **`Tier 2 — Genuine Generalization / New Invariant or Construction`:** goes
  genuinely beyond known classical literature & closures/quotients with formal
  Lean irreducibility witnesses and substantive general theorems in `Theory.lean`.
- **`Tier 3 — Fertile New Organizing Framework`:** passes Tier 2 AND proves
  genuinely generative across unseen infinite/categorical realizations and
  cross-domain bridges in a double-blind fertility test.

---

## Trap 6: Hidden Primitive Reduction & Concealed Non-Constructivity

**Real observed failure mode (Round 4 Adversarial Blind Review):**
Even a genuinely deep, fertile Tier 2 framework (Directed Point-Free Gauge
Geometry on frames/locales, scoring `3.30/5` with `96.3%` transitive blind
reuse and four unpredicted blind-discovered theorems) had two subtle technical
flaws exposed by an adversarial reviewer armed with live literature search:
1. **Redundant classical primitive reduction:** The proposed directed generator
   `ordNucleus x y := closedNucleus x ⊓ openNucleus (x ⊓ y)` was formally proved
   equal in Lean 4 to the classical Simmons/Johnstone/Picado–Pultr locally
   closed congruence generator `closedNucleus x ⊓ openNucleus y`.
2. **Concealed transfinite/non-constructive reflection:** An operator framed as
   a direct "covariant closure" secretly depended on Mathlib's non-constructive
   `CompleteLattice.sSup` on nuclei rather than a constructive closed form.

**Mandatory check:**
- Test every core primitive for algebraic simplification against classical
  generators in Lean 4 (`simp` / lattice identities / congruence generators).
- Label every reliance on non-constructive complete-lattice `sSup`, `Choice`, or
  transfinite reflection candidly in docstrings and `novelty-audit.md`.
- Prefer concrete computable witnesses in `ModelsAndApplications.lean` over
  black-box existence axioms in `ClassicalPriorArt.lean` whenever establishing
  primary non-collapse separations.
