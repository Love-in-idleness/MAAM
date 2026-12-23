# Unified Agent Integration (`maam_agents`)

[简体中文](AGENT_INTEGRATION.zh-CN.md) | [Architecture](ARCHITECTURE.md) | [README](../README.md)

`maam_agents` is a thin, zero-third-party-dependency unified entry layer that connects **DSH (DeepSeek Harness)**, **Codex**, and **Antigravity** to all three active MAAM workflows through a standard stdio MCP server, an identical CLI fallback, a routing skill ([skills/maam-workbench/SKILL.md](../skills/maam-workbench/SKILL.md)), and an Antigravity native plugin installer.

## Decoupling Guarantee

- `maam_agents/` sits strictly **above** `maam/` and `skills/` with one-way delegation (via isolated subprocesses).
- `maam/` and standalone skills (`skills/compress-lean-proofs/`, `skills/discover-math-theory/`, `skills/evaluate-theory-package/`) maintain **zero imports** from `maam_agents` (enforced by AST tests in [tests/test_maam_agents.py](../tests/test_maam_agents.py)).
- No LLM provider SDKs, API-key billing machines, or custom multi-process swarms are bundled.
- Audited project directories are **never mutated**: full JSON artifacts and append-only `.maam-runs.jsonl` histories are stored under `$MAAM_AGENTS_STATE_DIR` (or `$XDG_STATE_HOME/maam-agents`, defaulting to `~/.local/state/maam-agents`).

## Installation & Quick Start

Requires Python 3.11+ (zero third-party Python dependencies). Install persistently (avoid applying `setup --yes` from an ephemeral `uvx` cache):

```bash
# Option A: isolated global CLI install (recommended for external users)
uv tool install git+https://github.com/Love-in-idleness/MAAM.git
# or: pipx install git+https://github.com/Love-in-idleness/MAAM.git

# Option B: editable source checkout
git clone https://github.com/Love-in-idleness/MAAM.git && cd MAAM
python3 -m venv .venv && .venv/bin/pip install -e .
```

Then run diagnostics and lossless setup:

```bash
# 1. Scoped read-only diagnostics
maam-agents doctor --scope all
maam-agents doctor --scope lean4 --client codex
maam-agents doctor --scope antt --client dsh --dsh-profile web

# 2. Preview lossless client setup (--dry-run is the default)
maam-agents setup --client dsh --dsh-profile web --dry-run
maam-agents setup --client codex --dry-run
maam-agents setup --client antigravity --dry-run

# 3. Apply after review (creates timestamped .bak backups automatically)
maam-agents setup --client dsh --dsh-profile web --yes
maam-agents setup --client codex --yes
maam-agents setup --client antigravity --yes

# 4. Clean uninstall
maam-agents uninstall --client <dsh|codex|antigravity> --dry-run
maam-agents uninstall --client <dsh|codex|antigravity> --yes
```

From a source checkout without installing, substitute `python3 -m maam_agents` for `maam-agents`.

## Supported Clients

| Client | MCP Registration Target | Skill / Bundle Target | Safety Controls |
| --- | --- | --- | --- |
| **DSH (DeepSeek Harness)** | `$DSH_HOME/profiles/<profile>/cordis.patch.yml` (or `$DSH_HOME/cordis.patch.yml` with `--dsh-profile global`) | `$DSH_HOME/skills/{maam-workbench,compress-lean-proofs,discover-math-theory}/` | Managed sentinel block preserves existing `!!js` tags & comments; fail-closed on unmanaged conflict or non-sequence YAML; sets `toolCallTimeoutMs: 600000`. |
| **Codex** | `$CODEX_HOME/config.toml` | `~/.agents/skills/{maam-workbench,compress-lean-proofs,discover-math-theory}/` | Managed sentinel block verified before & after with Python `tomllib`; proves unrelated keys are unchanged; sets `tool_timeout_sec = 600`. |
| **Antigravity** | **Plugin mode (default):** `~/.gemini/config/plugins/maam-workbench/` (`plugin.json` + `mcp_config.json` + synced skills + `.maam-sync.json`)<br>**Standalone (`--antigravity-mode standalone`):** `~/.gemini/config/mcp_config.json` | Bundled inside plugin or `~/.gemini/config/skills/{maam-workbench,compress-lean-proofs,discover-math-theory}/` | Never modifies `~/.gemini/config/config.json`; tracks SHA-256 skill drift in `doctor`. |

## Unified Tool Surface (12 Tools, MCP + CLI Identical)

| Group | Tools |
| --- | --- |
| **Diagnostics & History** | `maam_doctor`, `maam_history` |
| **Lean 4 & AnTT Auditing** | `maam_audit_project`, `maam_export_corpus`, `maam_mine_macros`, `maam_evaluate_reuse` |
| **Lean 4 Proof Compression** | `compress_analyze`, `compress_unroll_or_check`, `compress_verify_and_export` |
| **Dual-Stroke Theory Discovery** | `discover_audit`, `discover_freeze_flagships`, `discover_blind_cycle` |

- **Role scoping (`serve --role`)**: supports `full` (12 tools), `auditor` (6), `compressor` (6), `discover-author` (6), and `blind-reviewer` (2: `maam_doctor` + `discover_blind_cycle(action="verify")` only).
- **Compact evidence envelopes**: MCP responses stay within an 8 KB budget carrying `measurement_basis`, `kernel_build`, `native_extensions`, `unknown_or_null_fields`, `artifact_path`, and `artifact_sha256` without losing full provenance.
- **CLI fallback**: every tool can be called directly without MCP, e.g. `python3 -m maam_agents maam_audit_project --project /path/to/proj` or `python3 -m maam_agents call maam_mine_macros --args '{"corpus":"..."}'`.

## Honest Security Boundary for Blind Fertility Reviews

In a bring-your-own-agent-CLI architecture (DSH / Codex / Antigravity), host CLIs retain native local shell and filesystem access. MCP `--role` restricts tool surface and prevents accidental mistakes, but is **not** an OS-level sandbox. True zero-history blind isolation relies on `discover_blind_cycle(action="pack")` exporting `blind-kit/` strictly **outside** the author workspace (physically omitting `ModelsAndApplications.lean` and `novelty-audit.md`), running a fresh zero-history reviewer session rooted at `blind-kit/`, and verifying SHA-256 integrity and multi-line `#print axioms` stratification via `discover_blind_cycle(action="verify")`.
