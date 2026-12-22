# Discovery Handoff Schema (`discover-math-theory` -> Blind Review / MAAM)

`discover-math-theory` is strictly decoupled from `maam` (zero `import maam`).
All handoffs occur via plain, self-describing UTF-8 JSON and `.lean` files.

## 0. Optional Audited Prior-Art Allowlist: `prior-art-axioms.json`

When a workspace supplies known, human-audited classical theorems that lack
existing formal proofs in Lean (inside a read-only `ClassicalPriorArt.lean`),
it ships an accompanying read-only `prior-art-axioms.json`:

```json
{
  "schema_version": 1,
  "module": "ClassicalPriorArt.lean",
  "module_sha256": "<sha256 of ClassicalPriorArt.lean>",
  "allowed_prior_art_axioms": [
    {
      "name": "ClassicalPriorArt.priestley_duality_equiv",
      "citation": "H. A. Priestley, Bull. LMS 2 (1970), 186-190",
      "statement_summary": "Bounded distributive lattices are dually equivalent to Priestley spaces."
    }
  ]
}
```

Verification contract:
- `discovery_harness.py` checks `module_sha256` against `ClassicalPriorArt.lean`
  and allows ONLY the explicitly named prior-art axioms in addition to
  `["Classical.choice", "Quot.sound", "propext"]`.
- `Theory.lean`, `ModelsAndApplications.lean`, and `BlindExtension.lean` are
  still strictly forbidden from declaring any `axiom`, `sorry`, or
  `native_decide`.
- Every receipt transparently lists `allowed_prior_art_axioms_used`.

## 1. Frozen Flagship Contract: `flagships.json`

Written by `discovery_harness.py freeze-flagships` at the end of Stroke 1.5 and
enforced throughout Stroke 2:

```json
{
  "schema_version": 2,
  "skill": "discover-math-theory",
  "skill_version": "0.2.1",
  "lean_version": "<lean --version banner>",
  "workspace_mode": "standalone | lake",
  "base_sha256": "<sha256 of Base.lean>",
  "prior_art_sha256": "<sha256 of ClassicalPriorArt.lean or null>",
  "flagships": [
    {
      "name": "OriginalTheory.main_structural_theorem",
      "pp_type": "<pretty-printed Lean kernel type>",
      "pp_type_sha256": "<sha256 of pp_type>",
      "kernel_checkable": true,
      "note": "kernel_definitional_match"
    }
  ]
}
```

During Stroke 2 (`audit --flagships flagships.json`), the harness compiles the
workspace modules and an isolated kernel check asserting that every frozen
flagship still exists with its exact locked Lean kernel type and clean axiom
stratification.

## 2. Primary Receipt: `discovery-receipt.json`

Written by `discovery_harness.py audit --output discovery-receipt.json`:

- `schema_version`: `2`
- `skill`: `"discover-math-theory"`, `skill_version`: `"0.2.1"`
- `mode`: `"diverge"` | `"converge"`
- `workspace_mode`: `"standalone"` | `"lake"`
- `status`: `"verified"` | `"failed"`
- `lean_version`: detected Lean 4 version banner
- `flagship_preservation`: `null` (in `diverge` mode) or `{ "all_preserved": true, "checked": [...] }`
- `axioms`:
  - `allowed_foundation_axioms`: `["Classical.choice", "Quot.sound", "propext"]`
  - `allowed_prior_art_axioms_configured`: list of allowlisted prior-art axioms (possibly `[]`)
  - `allowed_prior_art_axioms_used`: subset actually depended on by `Theory`/`Models`
  - `clean_axioms_checked`: integer count of verified public declarations
  - `forbidden_axioms`: `{}`
- `source_fingerprints`: SHA-256 of `Base.lean`, optional `ClassicalPriorArt.lean`, `Theory.lean`, `ModelsAndApplications.lean`
- `structural_accounting` (emitted in `converge` mode):
  - `theory_syntax_tokens`, `models_syntax_tokens`, `whole_package_total_tokens`, `theory_proof_body_tokens`
  - `theory_concepts_count`, `theory_theorems_count`, `models_theorems_count`
  - `unused_theory_decls_in_models`, `single_use_theory_decls_in_models`, `multi_use_theory_decls_in_models`
  - `shallow_possibly_trivial_theorems`, `substantive_theory_theorems`
  - `models_cross_decl_5gram_repetition_debt`
  - `top_theory_hubs` (standalone DAG depth + PageRank centrality telemetry; not a substitute for MAAM's official kernel α-DAG audit)
- `rebrand_risk_diagnostics` (emitted in `converge` mode):
  - `risk_level`: `"clean"` | `"low_warning"` | `"moderate"` | `"high"`
  - `summary_signals`: `top5_hubs_def_count`, `top5_substantive_theorem_hubs`, `top5_hubs_total`, `avg_theory_theorem_T0_ref`, `avg_theory_theorem_I0_ref`, `avg_theory_theorem_body_to_stmt_tokens`, `theory_proof_body_tokens`, `theory_proof_to_models_ratio`, `unused_theory_ratio`, `single_use_theory_count`, `shallow_theorem_ratio`, `classical_bypass_delta_tokens`, `has_separation_flagship`
  - `classical_bypass`: verified bypass module telemetry when `--classical-bypass` is passed
  - `flags`: structured self-check alerts (`vocabulary_facade_low_depth_hubs`, `hollow_theory_models_heavy_imbalance`, `low_average_theorem_depth`, `high_unused_declaration_bloat`, `high_shallow_theorem_ratio`, `negative_net_compression_vs_classical_bypass`, `no_separation_flagship_detected`)
- `compute_audit`: per-module compile wall-clock seconds

## 3. Anonymized Blind Fertility Kit (`blind-kit/`)

Written by `discovery_harness.py pack-blind --output-dir <blind-kit>`:
- `lean-toolchain` (and Lake environment link/config if packed from a Lake workspace)
- `Base.lean` (read-only)
- optional `ClassicalPriorArt.lean` + `prior-art-axioms.json` (read-only)
- `Theory.lean` (read-only, frozen snapshot)
- `BlindExtension.lean` (blank template)
- `verify_blind.py` (standalone kernel + fail-closed multi-line `#print axioms` + stratified prior-art allowlist + direct and transitive `Theory.lean` declaration reuse verifier, zero `maam` imports)
  - Emits `status`, `extension_tokens`, `extension_theorems`, `theory_decls_reused_directly`, `theory_decl_direct_reuse_count`, `theory_decls_reused_transitively`, `theory_decl_transitive_reuse_count`, `theory_decl_transitive_reuse_ratio`, `theory_total_decls`, `compile_seconds`, `clean_axioms_checked`, and `allowed_prior_art_axioms_used`.
- `blind-manifest.json` (SHA-256 digests of frozen sources; zero arm/origin metadata)

## 4. Downstream Read-Only MAAM Audit

After Stroke 2 (or Stroke 3), point MAAM directly at the workspace or completed
blind kit for official `lean4-syntax-v1` + `lean4-expr-alpha-dag-v1` + stratified
kernel axiom auditing:

```bash
python3 -m maam audit-project --project /path/to/ws --output maam-audit.json
```
