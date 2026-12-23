---
name: maam-workbench
description: >-
  Unified routing skill for MAAM (Lean 4 & AnTT kernel auditing, macro mining,
  whole-package reuse accounting, Lean 4 proof compression, and Dual-Stroke math
  theory discovery with blind fertility testing) via `maam-agents` MCP or CLI
  fallback across DSH, Codex, and Antigravity.
---

# MAAM Workbench

Use this skill whenever the user wants to audit a Lean 4 or AnTT project,
compress/refactor Lean 4 proofs, or discover/stress-test a new mathematical
theory with MAAM. It routes requests to the right workflow and enforces
measurement honesty across **DSH (DeepSeek Harness)**, **Codex**, and
**Antigravity**.

> **Architecture Boundary:** This skill contains documentation only (zero Python
> code). All execution delegates one-way through `maam-agents` MCP tools or its
> identical CLI fallback. Never mutate audited read-only project directories.

---

## 1. Connect Only When Needed

If MAAM MCP tools are already available in your active session (match by logical
tool suffix, e.g., `maam_audit_project` or DSH's `mcp__maam__maam_audit_project`),
proceed directly to **Section 2**. Do **not** run `doctor` or `setup` before
every task.

If tools are missing, a call fails due to setup/registration, or a backend
binary is absent, read [connection and recovery](references/connection-and-recovery.md):

1. Run a **scoped** read-only diagnostic first:
   - `python3 -m maam_agents doctor --scope lean4 --client <dsh|codex|antigravity>`
   - `python3 -m maam_agents doctor --scope antt --client <dsh|codex|antigravity>`
   - Never block a Lean 4 task because AnTT is absent, or an AnTT task because Lean 4 is absent.
2. Always preview configuration changes first (`--dry-run`) and ask for approval
   before applying (`--yes`). `setup` creates `.bak` backups and never installs
   Lean, Lake, AnTT, Node.js, or Python.
3. **CLI fallback (zero blocker):** Every MCP tool is also a direct CLI command
   emitting the exact same compact JSON envelope:
   ```bash
   python3 -m maam_agents maam_audit_project --project /path/to/proj --backend auto
   python3 -m maam_agents call discover_audit --args '{"workspace":"/path/to/ws","mode":"diverge"}'
   ```

---

## 2. Route by User Goal

Pick the workflow from the user's request and invoke the logical tool (ignoring
client-specific prefixes such as DSH's `mcp__maam__`):

### Route A — Lean 4 & AnTT Read-Only Auditing, Macro Mining & Reuse Accounting
- **Single-project kernel audit:** `maam_audit_project` (`backend: auto | lean4 | antt`).
- **Export declaration DAG corpus:** `maam_export_corpus` (JSONL defaults into user state dir, never polluting the project).
- **Macro mining & encapsulation retention health:** `maam_mine_macros` on an exported corpus.
- **Whole-package compression / cross-paper / AnTT `mounts` cohort reuse:** `maam_evaluate_reuse` (`mode: precompression | external_reuse`).
- **Inspect past runs without re-running:** `maam_history`.

### Route B — Lean 4 Proof Compression & Refactoring
Load the companion `compress-lean-proofs` skill for detailed proof-editing
strategy, then drive the kernel-verified loop via:
1. `compress_analyze` — freeze root target $G$ (`challenge.json`) and diagnose `cone-analysis.json` / `slice.md`.
2. `compress_unroll_or_check` — iterate with `action="check"` (~1–2s fast check) or `action="unroll"` (`inline | cluster | clean-room | splice`).
3. `compress_verify_and_export` — verify against frozen `challenge.json` and optionally export read-only `study.json`, then hand off to `maam_evaluate_reuse`.

### Route C — Open-Ended Mathematical Theory Discovery & Blind Fertility Loop
Load the companion `discover-math-theory` skill for Dual-Stroke methodology,
then execute in strict order:
1. **Stroke 1 (Diverge):** ideate & screen prior art with zero compactness penalty; check via `discover_audit` (`mode="diverge"`).
2. **Stroke 1.5 (Freeze Flagships):** lock general theorems & separation witnesses via `discover_freeze_flagships`.
3. **Stroke 2 (Converge):** refine under locked flagships and check `rebrand_risk_diagnostics` via `discover_audit` (`mode="converge"`, `flagships=...`).
4. **Stroke 3 (Physical Blind Isolation):** call `discover_blind_cycle` (`action="pack"`, with `output_dir` strictly **outside** the author workspace).
   - **Honest security boundary:** MCP `--role` is a tool-surface guardrail, not an OS sandbox (host CLIs still have local shell/file access). True zero-history blind review requires launching a **fresh zero-history subagent/session** rooted strictly at `blind_kit_dir` (which physically omits `ModelsAndApplications.lean` and `novelty-audit.md`), then verifying `BlindExtension.lean` with `discover_blind_cycle(action="verify")`.
5. **Final Official Audit:** hand off to `maam_audit_project` for official `lean4-syntax-v1` + α-DAG + stratified axiom accounting.

---

## 3. Evidence Honesty Rules (Always Enforce)

- Separate **observed kernel measurements** (`verdict`, `module_syntax_tokens`,
  `alpha_kernel_dag_nodes`, `kernel_steps`, stratified axioms) from **static
  diagnostics / inferences** and **unknown (`null`) fields**.
- Never report `null` as `0`. If `unknown_or_null_fields` is non-empty, report
  why those metrics are unavailable (e.g., holes, unaccepted axioms, export
  failure, non-deterministic Lean kernel compute).
- Always cite `measurement_basis`, `kernel_build`, `native_extensions`, and
  `artifact_path` / `artifact_sha256` from the returned envelope. Never compare
  metrics across incompatible backends, kernel builds, or native extensions.
- Keep failed and rejected runs in the record; inspect full details via
  `artifact_path` rather than guessing truncated fields.
