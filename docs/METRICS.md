# Metrics and Operational Definitions

[简体中文](METRICS.zh-CN.md)

## Measurement Object

MAAM evaluates the tuple `(proposition, supplied proof, corpus, primitive boundary, representation, parameters)`. A natural-language proposition alone does not determine these metrics.

For a nonprimitive node `u` in the dependency graph, let `w(u, v)` count occurrences of `v` across `u`'s signature and body together:

```math
U(u) = \sum_v w(u, v)\,U(v), \qquad U(g) = 1 \quad (g \text{ primitive}).
```

Summing separately over signature and body references gives `Us` and `Ub`. Referencing a theorem expands its combined signature-and-body length, following the paper's graph model. This is purely recursive reference substitution — it does not perform beta reduction, search for optimal definitions, or find shortest proofs.

- The general JSON corpus interface rejects cycles by default (`condense_cycles=False`); callers can explicitly opt in to Tarjan SCC condensation (`--condense-cycles`) for legacy/unfiltered graphs, recording `scc_summary`.
- Lean exports (`maam/Export.lean`) skip non-`safe` declarations (`info.isUnsafe || info.isPartial`, including compiler `*._unsafe_rec` stubs) by default so Lean's kernel ordering guarantees strict DAG acyclicity; user `partial def` `.opaqueInfo` stubs are flagged `partial_def: true` and compiler-generated helpers (`_proof_1`, `match_1`, `eq_1`) are flagged `compiler_internal: true` (retained for exact `U`/`I1` propagation, excluded from theorem ranking by default).
- Fixed-goal portfolio and cross-paper cost ledgers use **module-level Lean 4 syntax tokens** (`module_lean_syntax_tokens`, stripping comments, docstrings, whitespace, and header `import` lines while retaining `variable`/`notation`/`macro`) and **strict alpha-equivalent kernel DAG nodes** (`alpha_kernel_dag_nodes`, `mdata`-transparent and binder-name normalized). Legacy byte compressors (`zlib-9`/`bzip2-9`) are opt-in via `--legacy-byte-metrics` only.

## Paper Metrics ([ABFM §5](https://arxiv.org/html/2603.20396v1#S5))

```math
T_0 = \frac{U_s + U_b}{W_s + W_b}, \qquad
I_0 = \frac{W_b}{W_s}, \qquad
I_{\mathrm{primitive}} = \frac{U_b}{U_s}.
```

- **Length conventions (unit consistency)**: `T0`, `I0`, and `I1` stay in the homogeneous `references` basis so numerator `U` and denominator `W` share the same unit. In v2 exports, `log2_U_per_source_token = log2(U) / declaration_tokens` is reported separately as an empirical scaling slope (never conflated with `T0`). Legacy `source_tokens` corpora remain supported with an explicit mixed-unit note.
- **Boundary & missing values**: Primitive nodes use `Ws = Us = 1`, `Wb = Ub = 0`. Axioms have no body and are not treated as proved theorems. Conjectures have `null` body lengths, so `T0`, `I0`, and overall scores are `null` (as are ratios with zero denominators). For `partial_def = true` opaque stubs (kernel value `Inhabited.default`), elaboration expansion ratio $\rho_{\mathrm{elab}} = W_b^{\mathrm{dag}} / W_b^{\mathrm{tok}}$ is omitted (`null`).

## PageRank and Relative Score

Intrinsic metrics are normalised via logarithms (zero if the corpus maximum is zero; nodes with incomplete metrics or `sorry` taint contribute no intrinsic preference):

```math
\widetilde T(u) = \frac{\log(1 + T_0(u))}{\max_v \log(1 + T_0(v))}, \qquad
\widetilde I(u) = \frac{\log(1 + I_0(u))}{\max_v \log(1 + I_0(v))}.
```

```math
J_0(u) = \beta\,\widetilde T(u) + (1 - \beta)\,\widetilde I(u), \qquad
q(u) = (1 - \epsilon)\,\frac{J_0(u)}{\sum_v J_0(v)} + \frac{\epsilon}{N}.
```

Teleportation is uniform when all `J0` vanish, with explicit smoothing `epsilon = 10^-12`. Dependency edges point from user to dependency with transition probability proportional to multiplicity, and dangling-node mass is redistributed via `q`:

```math
\pi(v) = (1 - \alpha)\,q(v)
+ \alpha \sum_{u:\,W(u) > 0} \pi(u)\,\frac{w(u, v)}{W(u)}
+ \alpha\,q(v) \sum_{u:\,W(u) = 0} \pi(u), \qquad I_1(v) = \pi(v).
```

Defaults `alpha = 0.85` and `beta = 0.5` are editable engineering choices. Reports include iteration count, L1 stationary residual, and total mass; non-convergence raises an error.

The relative `score` (0–100) is computed only for `kind = theorem` nodes with complete metrics and no admission taint, using midranks for ties (50 for a singleton cohort):

```math
\operatorname{score}(u) = 100\,\frac{\#\{v : I_1(v) < I_1(u)\} + \tfrac{1}{2}(\#\{v : I_1(v) = I_1(u)\} - 1)}{n - 1}.
```

Scores are corpus- and parameter-relative and cannot be compared across different corpora or boundaries.

## Proof Efficiency ([BDF §3.4.1](https://arxiv.org/html/2604.06107v1#S3.SS4.SSS1))

Given an explicit finite inference hypergraph (axioms `A`, statement lengths `l`, rules `r => P`):

```math
m_F(P) = \min\left(\{l(P) : P \in A\} \cup \left\{l(P) + \sum_{s \in r} m_F(s) : r \Rightarrow P\right\}\right), \qquad
E_F(P) = \frac{m_F(P)}{l(P)}.
```

Cycles without an axiom or premise-free rule cannot prove themselves (underivable statements return `null`). This computes the exact minimum in the supplied finite **tree-proof** space (repeated subproofs are charged repeatedly); it is not DAG subproof sharing or a global minimum over all formal systems, and is not mixed into `score`.

## Experimental Macro Mining & Factorable Compression Debt (`maam mine-macros`)

- **Greedy candidate macro set $\hat M$**: Optimal macro selection is equivalent to the NP-hard smallest-grammar problem. `maam/macro_mining.py` computes a heuristic greedy candidate set $\hat M$ with 4-order Jaccard stability diagnostics (`global_optimum_claimed: false`). Its dual-strategy inline heuristic $\Delta_{\mathrm{inline}}(v)$ (minimum of direct expansion vs. per-caller local `have` copy) is restricted strictly to explicit proof-body `open_intermediate` theorems—never touching `def`/`structure`/`inductive`, `root_target`/`statement_pinned` contracts, or implicit automation macros (`@[simp]`, `instance`, `@[ext]`, `@[grind]`).
- **Compression debt (factorable redundancy)**: Quantifies non-primitive compound tree-to-DAG redundancy (`body_compound_tree_to_dag_log2`), local normalized token repetition, dead declarations, and unreferenced imports—never penalizing concise direct proofs with zero internal redundancy.

## Known Interpretive Limits

- Static metrics do not measure specification adequacy, generality, AI comprehension difficulty, or future reuse value.
- Dependency expansion does not represent repeated learning of background theory; longer modular proofs can be easier to use than shorter monolithic proofs.
- Source size, kernel-term size, reference-tree expansion, and shared-declaration ledgers are distinct cost models and must not be conflated.
- Padding a proof can inflate `I0`; MAAM does not claim to find optimal proofs, and percentile scores are testable research signals rather than probabilities of mathematical value.
