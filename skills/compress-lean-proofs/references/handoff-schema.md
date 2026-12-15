# Pipeline Handoff Schema (`compress-lean-proofs` -> Evaluation)

`compress-lean-proofs` produces read-only, self-describing artifacts so
downstream evaluators (such as MAAM) never need to import or know about proof
compression internals.

## 1. Primary Output: `compression-receipt.json`

Written to `<workdir>/compression-receipt.json` by `compress_pipeline.py run`:

- `schema_version`: `1`
- `skill`: `"compress-lean-proofs"`, `skill_version`: semver string
- `status`: `"compressed_verified"` (or `"baseline_verification_failed"`)
- `mode`: `"compact"` | `"modular"` | `"fast"`
- `lean`: detected executable, banner, semver, and capability flags
- `targets`: list of verified root theorem names
- `selected_route`: winning route label (e.g., `"tier2-shared-2"`, `"tier1-local"`, or `"baseline"`)
- `selected_audited_modules`: all charged modules in the winning route (including any extracted shared module)
- `baseline_metrics` / `compressed_metrics`: `source_tokens`, `source_utf8_bytes`, `zlib_9_bytes`, `bzip2_9_bytes`, `expr_nodes`, `compile_seconds`, `by_module`
- `delta`: signed savings (`baseline - compressed`; positive means smaller)
- `axioms`: 3-tier stratified ledger (`core_axioms`, `declared_assumption_axioms`, `untracked_or_sorry_axioms`, `unsafe_dependencies`, `clean_kernel_axioms`)
- `baseline_files` / `compressed_files`: relative paths and SHA-256 digests under `<workdir>/baseline/` and `<workdir>/compressed/`
- `attempts`: complete log of every tried candidate (verified, rejected, or inconclusive)

## 2. Frozen Verification Gate: `challenge.json`

Written to `<workdir>/challenge.json` during Tier 0. Consumed by:

```bash
python3 scripts/compress_pipeline.py verify \
  --challenge <workdir>/challenge.json \
  --source-dir <edited_dir> \
  --workdir <verify_out>
```

## 3. Downstream MAAM Precompression Handoff (`export-study`)

`compress_pipeline.py export-study` writes a self-contained directory containing
`study.json` (schema v1, `phase = "precompression_source_portfolios"`) and all
referenced `.lean` files with pinned SHA-256 digests:

```bash
python3 scripts/compress_pipeline.py export-study \
  --receipt <workdir>/compression-receipt.json \
  --output-dir <study_dir>

# Downstream Pipeline 2 (MAAM read-only evaluator):
python -m maam precompression \
  --study <study_dir>/study.json \
  --output <metrics_report.json>
```

## 4. Downstream MAAM Cross-Paper Reuse Handoff (`external-reuse`)

For external Lake paper repositories, `<workdir>/compressed/` preserves the
original relative Lean module layout and can be passed directly as a paper
project directory or `--baseline PAPER_ID=<workdir>/compressed` to
`python -m maam external-discover` and `python -m maam external-reuse`.
