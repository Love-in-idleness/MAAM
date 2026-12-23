# Connection, Setup, and Recovery (`maam-agents`)

Use this runbook only when MAAM MCP tools are unavailable, stale, or a backend
executable cannot be found.

## Supported Clients

- `dsh` (DeepSeek Harness)
- `codex` (OpenAI Codex CLI)
- `antigravity` (Google Antigravity)

## Step 1: Scoped Read-Only Diagnostics

Diagnose only what the current task needs:

```bash
# Lean 4 task on Codex
python3 -m maam_agents doctor --scope lean4 --client codex
python3 -m maam_agents doctor --scope clients --client codex

# AnTT task on DSH
python3 -m maam_agents doctor --scope antt --client dsh
python3 -m maam_agents doctor --scope clients --client dsh --dsh-profile web

# Antigravity plugin or standalone status
python3 -m maam_agents doctor --scope clients --client antigravity
```

Interpret the diagnostic fields:
- `python.is_ephemeral == true` (`WARN_EPHEMERAL_PYTHON`): install persistently
  (`pip install -e .`, `uv tool install`, or `pipx install`) or pass `--python`
  so desktop/background clients can still launch the server after cache cleanup.
- `clients.antigravity.stale_plugin_skills == true`: plugin Skill copies drifted
  from the installed package; re-run `setup --client antigravity`.
- `clients.<id>.mcp_registration == "configured_unmanaged"`: an unmanaged entry
  already exists; `setup` fails closed with `ERR_UNMANAGED_CONFIG_CONFLICT` and
  prints a manual snippet rather than overwriting user config.

## Step 2: Preview Plan (`--dry-run`) Before Applying (`--yes`)

### DSH (DeepSeek Harness)
- Edits `$DSH_HOME/profiles/<profile>/cordis.patch.yml` (or `$DSH_HOME/cordis.patch.yml`
  with `--dsh-profile global`) strictly inside a `# >>> maam-agents:begin ...`
  sentinel block so existing `!!js` YAML tags and comments stay untouched.
- Sets `toolCallTimeoutMs: 600000` (10 min) for Lean 4 / AnTT builds.
- Syncs all three companion skills (`maam-workbench`, `compress-lean-proofs`, `discover-math-theory`) into `$DSH_HOME/skills/`.

```bash
python3 -m maam_agents setup --client dsh --dsh-profile web --dry-run
# After user approval:
python3 -m maam_agents setup --client dsh --dsh-profile web --yes
# Verify merged Cordis config:
dsh --profile web --dump-config
```

### Codex
- Edits `$CODEX_HOME/config.toml` strictly inside a sentinel block, verifying
  TOML syntax before and after via Python `tomllib` and ensuring unrelated keys
  are unchanged.
- Sets `tool_timeout_sec = 600`.
- Syncs all three companion skills (`maam-workbench`, `compress-lean-proofs`, `discover-math-theory`) into `~/.agents/skills/`.

```bash
python3 -m maam_agents setup --client codex --dry-run
# After user approval:
python3 -m maam_agents setup --client codex --yes
# Verify:
codex mcp list
```

### Antigravity
- **Plugin mode (default, recommended):** writes `~/.gemini/config/plugins/maam-workbench/`
  (`plugin.json`, `mcp_config.json`, synced skills, and `.maam-sync.json`).
  Never edits `~/.gemini/config/config.json`.
- **Standalone mode (`--antigravity-mode standalone`):** merges `mcpServers.maam`
  into `~/.gemini/config/mcp_config.json` and syncs all three companion skills
  into `~/.gemini/config/skills/`.

```bash
python3 -m maam_agents setup --client antigravity --dry-run
# After user approval:
python3 -m maam_agents setup --client antigravity --yes
```

## Step 3: Clean Uninstall & Rollback

Every write creates a timestamped `.bak.<UTC>` backup beside the modified file.
To cleanly remove managed blocks or the Antigravity plugin:

```bash
python3 -m maam_agents uninstall --client <dsh|codex|antigravity> --dry-run
python3 -m maam_agents uninstall --client <dsh|codex|antigravity> --yes
```

## Step 4: Direct CLI Fallback (No MCP Required)

If MCP cannot be connected immediately, invoke any tool directly via CLI with
identical JSON output envelopes:

```bash
python3 -m maam_agents list-tools
python3 -m maam_agents maam_audit_project --project /path/to/proj --backend auto
python3 -m maam_agents maam_mine_macros --corpus /path/to/corpus.jsonl --top-k 20
python3 -m maam_agents discover_audit --workspace /path/to/ws --mode diverge
python3 -m maam_agents compress_analyze --project-dir /path/to/proj --module Foo --target Foo.main
```
