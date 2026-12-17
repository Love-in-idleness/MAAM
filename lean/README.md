# Lean 4.24.0 Adapter

[简体中文](README.zh-CN.md)

`maam/Export.lean` exports reference multiplicities from elaborated Lean signatures and proof bodies, recording every `const` and `Sort` occurrence along with explicit primitive boundaries.

This adapter passes the `Lean adapter` GitHub Actions workflow on **Lean 4.24.0** (compilation, demo export, metric checks, and `sorry`-taint exclusion; see [results/remote_validation.json](../results/remote_validation.json)). For the separate full Mathlib pipeline, source-token counting, and SCC condensation, see [docs/REPRODUCTION.md](../docs/REPRODUCTION.md).

## Standalone Smoke Check

After installing Lean `4.24.0`:

```bash
(cd lean && lean -o Demo.olean Demo.lean)
python -m maam export-lean --runner lean --project lean --module Demo \
  --target Demo.andRight --target Demo.modusPonens --target Demo.andSwap \
  --target Demo.admittedExample --output results/lean-demo.json
python -m maam rank --corpus results/lean-demo.json --format text
python -m maam score --corpus results/lean-demo.json --name Demo.admittedExample
```

## Exporting a Local Mathlib Module

Run from the MAAM root against an existing built Mathlib checkout (using its own Lean version and Lake environment):

```bash
python -m maam export-lean --project /absolute/path/to/mathlib4 \
  --module Mathlib.Analysis.Real.Hyperreal --target Hyperreal.infinitesimal_zero \
  --expand-prefix Mathlib.Analysis.Real.Hyperreal --output data/hyperreal-local.json
python -m maam score --corpus data/hyperreal-local.json --name Hyperreal.infinitesimal_zero
```

This creates a bounded local dependency closure whose scores differ from the full-corpus Mathlib index. The paper's pinned Mathlib snapshot is `d167cc6dc962ab340507362ea2f4bcfcff44f01b` (Lean `4.24.0`); changing the snapshot changes scores.

## Boundary & Length Conventions

- **Safe filtering & cycles**: By default `maam/Export.lean` skips all non-`safe` declarations (`info.isUnsafe || info.isPartial`, covering compiler `*._unsafe_rec` stubs) so Lean's kernel ordering guarantees a strict DAG, while flagging user `partial def` `.opaqueInfo` stubs (`partial_def: true`) and compiler-generated helpers (`compiler_internal: true`). Explicitly passing `--target` on a non-safe constant fails closed; pass `--include-non-safe` (and `--condense-cycles` on `Corpus.load`) only when reproducing legacy unfiltered SCC analyses.
- **Shared syntax & alpha-DAG base**: `maam/MAAMSyntax.lean` is synced verbatim into `maam/Export.lean` and `maam/KernelAudit.lean` via `scripts/sync_lean_shared.py`, providing multi-form splitting (`declValSimple`, `declValEqns`, `whereStructInst`, with `unsplit` disclosure), interval-union `covered_declaration_tokens` / `unattributed_module_tokens`, and `mdata`-transparent binder-normalized `alpha_kernel_dag_nodes`.
- **Reference counts vs. source tokens**: `T0`, `I0`, and `I1` stay strictly in the `references` basis; `log2_U_per_source_token` is reported separately as an empirical scaling slope.
