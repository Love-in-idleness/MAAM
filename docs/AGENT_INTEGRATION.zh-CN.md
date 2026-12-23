# 统一 Agent 接入层（`maam_agents`）

[English](AGENT_INTEGRATION.md) | [项目架构](ARCHITECTURE.zh-CN.md) | [首页](../README.zh-CN.md)

`maam_agents` 是一层零第三方依赖的极薄统一接入模块，通过标准 stdio MCP 服务、同构 CLI 兜底、总控路由 Skill（[skills/maam-workbench/SKILL.md](../skills/maam-workbench/SKILL.md)）与 Antigravity 原生插件装配器，将 **DSH（DeepSeek Harness）**、**Codex** 与 **Antigravity** 三端统一接入 MAAM 的全部三条活跃工作流（理论发现、证明压缩、Lean 4 / AnTT 只读审计）。

## 解耦守卫边界

- `maam_agents/` 位于 `maam/` 与 `skills/` **之上**，仅通过隔离进程单向调度底层模块。
- `maam/` 与全部独立 Skills（`skills/compress-lean-proofs/`、`skills/discover-math-theory/`、`skills/evaluate-theory-package/`）对 `maam_agents` 保持**零反向导入**（由 [tests/test_maam_agents.py](../tests/test_maam_agents.py) 的 AST 测试强制守卫）。
- 零内置大模型厂商 SDK、零计费状态机、零自研重型多进程调度器。
- **绝不污染被审计项目目录**：完整 JSON 产物与追加式 `.maam-runs.jsonl` 历史均落在用户级状态目录 `$MAAM_AGENTS_STATE_DIR`（或 `$XDG_STATE_HOME/maam-agents`，默认 `~/.local/state/maam-agents`）。

## 安装与快速开始

需要 Python 3.11+（零第三方 Python 依赖）。请使用持久化环境安装（避免在一次性 `uvx` 临时缓存中运行 `setup --yes`）：

```bash
# 方式 A：隔离全局工具安装（推荐外部用户使用）
uv tool install git+https://github.com/Love-in-idleness/MAAM.git
# 或使用 pipx：pipx install git+https://github.com/Love-in-idleness/MAAM.git

# 方式 B：克隆源码可编辑安装
git clone https://github.com/Love-in-idleness/MAAM.git && cd MAAM
python3 -m venv .venv && .venv/bin/pip install -e .
```

安装完成后即可体检并无损注册到客户端：

```bash
# 1. 分域只读环境体检
maam-agents doctor --scope all
maam-agents doctor --scope lean4 --client codex
maam-agents doctor --scope antt --client dsh --dsh-profile web

# 2. 预览无损配置计划（默认 --dry-run，不修改任何文件）
maam-agents setup --client dsh --dsh-profile web --dry-run
maam-agents setup --client codex --dry-run
maam-agents setup --client antigravity --dry-run

# 3. 确认后应用（修改前自动创建带 UTC 时间戳的 .bak 备份）
maam-agents setup --client dsh --dsh-profile web --yes
maam-agents setup --client codex --yes
maam-agents setup --client antigravity --yes

# 4. 干净卸载受管配置
maam-agents uninstall --client <dsh|codex|antigravity> --dry-run
maam-agents uninstall --client <dsh|codex|antigravity> --yes
```

若在仓库根目录未安装直接运行，将上述 `maam-agents` 替换为 `python3 -m maam_agents` 即可。

## 支持的三端客户端

| 客户端 | MCP 注册目标 | Skill / 插件目标 | 安全与无损控制 |
| --- | --- | --- | --- |
| **DSH（DeepSeek Harness）** | `$DSH_HOME/profiles/<profile>/cordis.patch.yml`（指定 `--dsh-profile global` 时写入 `$DSH_HOME/cordis.patch.yml`） | `$DSH_HOME/skills/{maam-workbench,compress-lean-proofs,discover-math-theory}/` | 受管标记块编辑，逐字节保留用户已有 `!!js` 标签与注释；遇到未受管冲突或非序列 YAML 立即 fail-closed；默认 `toolCallTimeoutMs: 600000`。 |
| **Codex** | `$CODEX_HOME/config.toml` | `~/.agents/skills/{maam-workbench,compress-lean-proofs,discover-math-theory}/` | 受管标记块编辑，写入前后均经标准库 `tomllib` 校验并验证其余键树完全不变；默认 `tool_timeout_sec = 600`。 |
| **Antigravity** | **插件模式（默认）：** `~/.gemini/config/plugins/maam-workbench/`（`plugin.json` + `mcp_config.json` + 同步 Skills + `.maam-sync.json`）<br>**独立模式（`--antigravity-mode standalone`）：** `~/.gemini/config/mcp_config.json` | 插件内一体打包或 `~/.gemini/config/skills/{maam-workbench,compress-lean-proofs,discover-math-theory}/` | 严禁手改 `~/.gemini/config/config.json`；`doctor` 自动基于 SHA-256 检测插件 Skill 漂移。 |

## 统一工具面（12 个工具，MCP 与 CLI 同构）

| 分组 | 工具清单 |
| --- | --- |
| **环境与历史留痕** | `maam_doctor`、`maam_history` |
| **Lean 4 & AnTT 多后端只读审计** | `maam_audit_project`、`maam_export_corpus`、`maam_mine_macros`、`maam_evaluate_reuse` |
| **Lean 4 证明压缩** | `compress_analyze`、`compress_unroll_or_check`、`compress_verify_and_export` |
| **双冲程数学理论发现与盲测** | `discover_audit`、`discover_freeze_flagships`、`discover_blind_cycle` |

- **角色工具裁剪（`serve --role`）**：支持 `full`（12 个）、`auditor`（6 个）、`compressor`（6 个）、`discover-author`（6 个）与 `blind-reviewer`（2 个：仅 `maam_doctor` 与 `discover_blind_cycle(action="verify")`）。
- **紧凑证据信封**：MCP 返回体默认控制在 8 KB 以内，显式携带 `measurement_basis`、`kernel_build`、`native_extensions`、`unknown_or_null_fields`、`artifact_path` 与 `artifact_sha256`，不以 `0` 替代 `null`。
- **无阻断 CLI 兜底**：任意工具均可脱离 MCP 直接执行并返回同一套 JSON 信封，如 `python3 -m maam_agents maam_audit_project --project /path/to/proj` 或 `python3 -m maam_agents call maam_mine_macros --args '{"corpus":"..."}'`。

## 双盲繁殖力测试的安全边界说明

在自带 Agent CLI（DSH / Codex / Antigravity）轻架构下，宿主 CLI 本身仍具备本地终端与文件读写能力。MCP 的 `--role` 用于收敛工具面、降低上下文开销与防误操作，**不等同于操作系统级沙箱**。真正的零历史双盲隔离依托两道物理边界：`discover_blind_cycle(action="pack")` 强制将 `blind-kit/` 导出到作者工作区**之外**的独立目录（物理剔除 `ModelsAndApplications.lean` 与 `novelty-audit.md`），以该目录为根启动全新零历史评审会话，并由 `discover_blind_cycle(action="verify")` 校验全部冻结文件 SHA-256 与多行 `#print axioms` 闭环。
