# Standalone Mathematical Theory Discovery Skill (`discover-math-theory`)

[简体中文](DISCOVER_MATH_THEORY_SKILL.zh-CN.md) | [Architecture](ARCHITECTURE.md) | [Standalone Proof Compression Skill](PROOF_COMPRESSION_SKILL.md)

Open-ended mathematical concept discovery, anti-rebranding self-auditing, and double-blind fertility verification are kept cleanly outside MAAM's core evaluator. Just like [skills/compress-lean-proofs/](../skills/compress-lean-proofs/SKILL.md), the discovery workflow lives in a standalone, zero-`maam`-dependency Agent Skill at [skills/discover-math-theory/](../skills/discover-math-theory/SKILL.md) (`v0.2.1`), emitting plain UTF-8 JSON receipts and frozen Lean 4 workspaces that hand off read-only to `python3 -m maam audit-project` or downstream metric evaluation.

## Why Decouple Divergent Discovery from Convergent Compression?

Controlled experiments on open Lean 4 theory discovery exposed three recurring failure modes when compression metrics and conceptual ideation are mixed naively:

1. **Unconstrained sprawl (No structural accounting):** An unconstrained agent builds verbose theories surrounded by >50% unused dead declarations and renamed textbook quotients.
2. **Premature compactness collapse (Single-stroke compression):** Applying token minimization and zero-waste pressure from turn 1 pushes the agent away from deep machinery toward elementary finite gadgets whose novelty vanishes under classical closure or quotienting.
3. **One-axiom-deletion gravity & hollow theories:** Prompting an agent to drop a single axiom from a small `Base.lean` encourages rediscovering textbook paper concepts absent from Mathlib (such as Banaschewski's 1988 *prenucleus*) while pushing most proof weight into ad-hoc finite examples rather than general structural theorems.

`discover-math-theory` resolves these tensions via a **Dual-Stroke Decoupled Verification Loop** that separates open conceptual exploration from flagship-frozen distillation and arms an independent zero-history reviewer to stress-test both fertility and originality.

## Decoupled Four-Stage + Adversarial Loop (`v0.2.1`)

```text
Stroke 1 (Diverge: multi-candidate ideation & live literature screening, zero compactness penalty)
  -> Stroke 1.5 (Anti-Rebranding, Prior-Art & Deep-Structure Gate)
  -> Freeze Flagships (flagships.json — Lean kernel type lock)
  -> Stroke 2 (Converge: whole-package distillation under frozen flagship kernel types)
  -> Stroke 3 (Adversarial Zero-History Double-Blind Fertility Test & Read-Only Handoff)
  -> [Optional] Stroke 3 -> Stroke 1/2 Author–Reviewer Evolution Pass (fresh blind re-check)
```

### Implemented Controls

- **Zero `maam` coupling (`tests/test_discover_math_theory_skill.py`):** All scripts under [skills/discover-math-theory/](../skills/discover-math-theory/) use only Python's standard library plus local `lean` / `lake`, with unit tests asserting zero `import maam` statements.
- **Full Standalone & Lake/Mathlib4 Workspace Support:** Automatically detects standalone `.lean` folders or Lake projects (`lakefile.toml` / `lakefile.lean`, full Mathlib4, external logic/topology libraries via `lake env printenv LEAN_PATH`).
- **SHA-256-Locked Stratified Prior-Art Allowlist (`ClassicalPriorArt.lean` + `prior-art-axioms.json`):** Lets an agent stand on human-audited statements of known mathematical theorems not yet formalized in Lean while forbidding new `axiom`, `sorry`, or `native_decide` declarations inside `Theory.lean`, `ModelsAndApplications.lean`, or `BlindExtension.lean`. Both `discovery_harness.py` and `verify_blind.py` parse wrapped multi-line `#print axioms` output **fail-closed** (erroring if any queried declaration is missing from stdout) and stratify every invoked prior-art axiom explicitly in receipts.
- **Pre-Formalization Multi-Candidate Screening (Stroke 1):** Instructs agents to brainstorm 3–4 structurally distinct directions, probe external literature and algebraic-collapse checks before writing Lean code, discard overlaps upfront, and prefer concrete computable separation witnesses over black-box existence axioms.
- **Flagship Kernel Lock (`freeze-flagships` -> `flagships.json`):** Freezes exact Lean kernel types (`example : <frozen_type> := @<flagship>`) before Stroke 2 so compactness pressure cannot silently weaken or delete deep theorems.
- **Deep-Structure Anti-Rebranding Diagnostics (`rebrand_risk_diagnostics`):** Flags `vocabulary_facade_low_depth_hubs` (excluding 1-line `rfl`/shallow bridges from substantive top-5 hubs), `hollow_theory_models_heavy_imbalance`, `low_average_theorem_depth`, `high_unused_declaration_bloat`, `high_shallow_theorem_ratio`, `negative_net_compression_vs_classical_bypass` (via optional `--classical-bypass`), and `no_separation_flagship_detected`.
- **Anonymized Adversarial Double-Blind Kit (`pack-blind` + `verify_blind.py`):** Packages read-only `Base.lean`, optional `ClassicalPriorArt.lean` + `prior-art-axioms.json`, frozen `Theory.lean` (with zero origin/arm hints and never shipping `ModelsAndApplications.lean` or `novelty-audit.md`), and a standalone verifier reporting both **direct** and **transitive** `Theory.lean` declaration reuse alongside fail-closed kernel and axiom checks.

## CLI Usage & Read-Only MAAM Handoff

```bash
# Stroke 1 — Divergent correctness & stratified axiom check (no compactness penalty)
python3 skills/discover-math-theory/scripts/discovery_harness.py audit \
  --workspace /path/to/ws \
  --mode diverge

# Stroke 1.5 — Freeze exact kernel types of flagship general & separation theorems
python3 skills/discover-math-theory/scripts/discovery_harness.py freeze-flagships \
  --workspace /path/to/ws \
  --flagship OriginalTheory.main_structural_theorem \
  --flagship ModelsAndApplications.non_classical_witness \
  --output /path/to/ws/flagships.json

# Stroke 2 — Flagship-locked convergent distillation & deep-structure diagnostics
python3 skills/discover-math-theory/scripts/discovery_harness.py audit \
  --workspace /path/to/ws \
  --mode converge \
  --flagships /path/to/ws/flagships.json \
  --output /path/to/ws/discovery-receipt.json

# Stroke 3 — Export anonymized zero-history double-blind fertility kit
python3 skills/discover-math-theory/scripts/discovery_harness.py pack-blind \
  --workspace /path/to/ws \
  --output-dir /path/to/blind-kit

# Independent read-only MAAM audit (official lean4-syntax-v1 + alpha-DAG + axioms)
python3 -m maam audit-project --backend lean4 --project /path/to/ws --output maam-audit.json
```

## Observed Evidence: Four-Round Calibration Study

Across four controlled open-discovery rounds in order/locale/topological logic (each followed by an independent zero-history blind extension and peer review; full scratch artifacts kept outside `main`), the workflow was iteratively stress-tested across progressively stronger bases, controls, and agent capabilities. Because rounds varied base libraries (`Base_v1`/`Base_v2` on Lean `4.24` vs full Mathlib4 `v4.36.0` + `Foundation` + 15 audited `ClassicalPriorArt` axioms) and models, the table below is an **observational evolutionary calibration**, not a single-variable causal ablation:

| Round & Setup | Candidate Theory | `Theory` / `Models` Tokens (`proof/models`) | Avg `Theory` Thm `T0` / `I0` | Dead Decls in `Theory` | Blind Transitive Reuse (Direct) | `rebrand_risk_diagnostics` | Zero-History Blind Review (Orig / Depth / Fert -> Mean) | Key Lesson Observed |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **R1A:** DSH `DeepSeek-V4.1-Flash`, `Base_v1` (Lean `4.24`), no MAAM | *Aperture* (`windowLe`) | `5,514` / `1,967` (`1.722`) | `91.7` / `7.23` | `52.4%` (`22/42`) | `38.1%` (`16/42`) | `high_unused_declaration_bloat` | `3.33 / 5` (missed equivalence to $\theta_{\uparrow c} \vee \theta_I$) | Unconstrained runs produce >50% dead bloat and quotient renames. |
| **R1B:** DSH `DeepSeek-V4.1-Flash`, `Base_v1` (Lean `4.24`), single-stroke MAAM | *Seam* (`seamLe`) | `2,286` / `2,207` (`0.636`) | `9.8` / `1.825` | `0.0%` | `95.7%` (`22/23`) | `vocabulary_facade_low_depth_hubs` | `2.67 / 5` | Single-stroke token pressure induces shallow gadgets collapsing under closure to $L^{[2]}$. |
| **R2:** DSH `DeepSeek-V4.1-Flash`, `Base_v2` (Lean `4.24`), Dual-Stroke + "break 1 axiom" hint | *PreNucleus* Stage Defect | `2,554` / `2,681` (`0.482`) | `36.6` / `1.673` | `0.0%` | `76.9%` (`20/26`; `16` direct) | `low_average_theorem_depth` | `1.5 / 1.5 / 3.0 -> 2.00 / 5` | Dropping 1 axiom rediscovered Banaschewski (1988) *prenucleus* with models-heavy bookkeeping. |
| **R3:** DSH `DeepSeek-V4.1-Flash`, Mathlib4 `v4.36.0` + `Foundation` + 15 prior-art axioms, non-prescriptive Dual-Stroke | `Q`-Probe Relative Spatialization | `3,231` / `1,165` (`1.278`) | `452.4` / `3.153` | `0.0%` | `61.3%` (`19/31`; `12` direct) | `clean` (`8/8` flagships) | `2.0 / 2.0 / 3.0 -> 2.33 / 5` | Non-prescriptive Mathlib4 stack restored theorem depth; primary separation still leaned on black-box Johnstone axiom. |
| **R4:** Antigravity isolated strong-model subagents + live literature search, identical `v4.36.0` stack, non-prescriptive Dual-Stroke | Directed Point-Free Gauge Geometry (`LocalicConnection`) | `17,086` / `5,448` (`1.866`; `10,136` proof tok) | `1297.5` / `4.144` (`0` shallow) | `0.0%` (`0/81`) | **`96.3%`** (`78/81`; `61/81 = 75.3%` direct) | `clean` (`14/14` flagships; `158/158` decls verified) | **`2.8 / 3.2 / 3.9 -> 3.30 / 5`** (adversarial web-armed reviewer) | Eliminated 4 overlapping candidates pre-coding; computable separations used `0` prior-art axioms; blind review proved 4 unpredicted theorems (Boolean symmetry collapse, Isbell skeletal equivalence, intuitionistic LEM separation, 4-tier cascade) AND exposed `ordNucleus = closedNucleus x ⊓ openNucleus y` + non-constructive `sSup`. |

### Honest Interpretation of What Each Layer Contributed

- **Tooling & process layer (rich base + audited prior-art + Dual-Stroke + deep-structure & fail-closed multi-line axiom gates)** establishes the **floor and honesty boundary**: dead code dropped from `52.4%` to `0%`, closure-collapsible and hollow theories were flagged mechanically, and blind reviewers could build across 7 audited classical theorems cleanly.
- **Reasoning capability + live external literature search** sets the **conceptual ceiling**: on the exact same `v4.36.0` Mathlib4 + `ClassicalPriorArt` stack, switching to a stronger agent with pre-formalization literature screening lifted blind review from `2.33/5` to `3.30/5`, lifted transitive blind reuse from `61.3%` to `96.3%`, and produced genuinely unpredicted theorems during blind extension.

## Open Limitations & Uncompleted Research Goals

- **Static metrics cannot replace external literature checks:** `rebrand_risk_diagnostics` detects thin facades, hollow theories, dead bloat, and local bypass inefficiency relative to the workspace base, but cannot prove novelty against published mathematics outside the workspace.
- **Tier 3 paradigm-shift gap:** Single-pass discovery (`R4`) reached a strong Tier 2 cross-domain framework (`3.30/5`), yet core primitives still assembled classical building blocks (locally closed congruence generators, coinserters, Tarski Laplacians). Closing the gap via **multi-round Author–Reviewer adversarial evolution** (feeding blind refutations into `v2` revisions tested by fresh blind reviewers) remains an active open goal.
- **Strict causal attribution & broader domain transfer:** Single-variable ablations separating model capability, live literature search, and prior-art availability — as well as testing beyond order/locale theory and toward empirical/scientific modeling data — remain uncompleted.
