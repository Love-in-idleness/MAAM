# 项目架构与多后端解耦说明

[English](ARCHITECTURE.md) | [首页](../README.zh-CN.md) | [AnTT 后端说明](ANTT_BACKEND.zh-CN.md) | [证明压缩 Skill](PROOF_COMPRESSION_SKILL.zh-CN.md) | [理论发现 Skill](DISCOVER_MATH_THEORY_SKILL.zh-CN.md) | [统一 Agent 接入层](AGENT_INTEGRATION.zh-CN.md)

MAAM 将**数学评价原理**与**具体证明助手实现**（`Lean 4`、`AnTT`）彻底解耦，同时保持**证明生产**、**证明压缩**、**只读评价**与**历史档案**四条管道彼此独立。

## 核心解耦原则

MAAM 的数学核心（`T0`/`I0`/`I1`、PageRank、整包计费、摊销曲线与贪心宏挖掘）仅依赖后端产出的三样契约：

1. 带成本的依赖图（`CorpusIR`）及三值命题角色 `proposition: true | false | null`；
2. 结构化内核/静态审计结论（`AuditIR`）；
3. 显式 `measurement_basis`（如 `lean4-syntax-v1`、`antt-syntax-v1`、`lean4-expr-alpha-dag-v1`、`antt-stored-items-2-dag-v1`、`antt-steps-v1`）、`kernel_build` 与 `native_extensions` TCB 标识。不同口径、不同内核构建或不同原生扩展之间的指标比较一律直接拒收；确定性 `(L, T_kernel)` 双账本帕累托比较（`pareto_compare_static_kernel`）封堵内核归约步数走私，且绝不为 Lean 4 伪造内核步数拆分。

## 四管道总览

| 管道 | 位置 | 职责 | 解耦契约 |
| --- | --- | --- | --- |
| **1. 证明生产与迁移** | 任意外部求解器、人类作者或 [skills/evaluate-theory-package/](../skills/evaluate-theory-package/SKILL.md) | 产出可编译的形式化证明与候选理论包，在外部记录模型与调用成本 | `maam/` 核心包零内置供应商 SDK 与 API 计费状态机 |
| **2. 独立 Lean 4 Skills（证明压缩与理论发现）** | [skills/compress-lean-proofs/](../skills/compress-lean-proofs/SKILL.md) 与 [skills/discover-math-theory/](../skills/discover-math-theory/SKILL.md)（由 [.agents/skills.json](../.agents/skills.json) 自动发现） | 证明压缩与重构（死声明裁剪、Clean-Room 盲盒重证、共享引理抽取、`VerifyEquiv.lean`）及双冲程数学理论发现（预形式化文献查重、深结构反重命名门禁、SHA-256 先验公理白名单、旗舰内核锁与对抗式双盲繁殖力验证包） | 零 `maam` 导入；统一输出 `module_syntax_tokens` 与只读 JSON 交接包（`study.json`、`discovery-receipt.json`、`blind-kit/`） |
| **3. 只读多后端评价引擎（`maam/`）** | [maam/](../maam/) 核心 + [maam/backends/lean/](../maam/backends/lean/) + [maam/backends/antt/](../maam/backends/antt/) | 计算 `T0`/`I0`/`I1`/`E_F`、统一 `export-corpus` 与 `audit-project`、`precompression`、`mine-macros`、Palomar/`comparator` 适配与跨论文 `external-reuse` | 纯只读评价器；语言无关核心绝不直接导入具体后端 |
| **4. 历史实验与发布归档** | `archive/experiments` 分支、`v0.1.0` 标签、GitHub Releases（`v0.2.0`+） | 在 `main` 之外永久保存历史 `experiments/`、原始 `results/`、完整 `reports/` 与拆分前控制器（`v0.1.0`） | 以输入数据 SHA-256 与账本重算校验 |

## `maam/` 内部三层无倒挂结构

- **Layer 1 · 语言无关数学与 IR 核心**：[common.py](../maam/common.py)、[corpus.py](../maam/corpus.py)、[numeric.py](../maam/numeric.py)、[monoids.py](../maam/monoids.py)、[pagerank.py](../maam/pagerank.py)、[calculator.py](../maam/calculator.py)、[proofs.py](../maam/proofs.py)、[attribution.py](../maam/attribution.py)、[compression.py](../maam/compression.py)（opt-in 历史字节压缩）。对 Lean 与 AnTT 零直接导入、零语言关键词硬编码。
- **Layer 2 · 多后端协议与结构评价层**：[backend.py](../maam/backend.py)（将后端拆分为 `SourceAnalysisBackend`、`KernelExportBackend`、`CohortReuseBackend` 三个组合小协议，并提供 `assert_compatible_measurements` 与 `pareto_compare_static_kernel`）、[cohort.py](../maam/cohort.py)、[structural_cost.py](../maam/structural_cost.py)、[precompression.py](../maam/precompression.py)、[macro_mining.py](../maam/macro_mining.py)（含基于封装-展开边界的宏挖掘与唯一边 `encapsulation_health`）、[accounting.py](../maam/accounting.py)（跨库队列复用与 `evaluate_algorithm_amortization`）、[cli.py](../maam/cli.py) 与 [backends/registry.py](../maam/backends/registry.py)。
- **Layer 3 · 可插拔证明助手后端**：
  - **Lean 4 后端（[maam/backends/lean/](../maam/backends/lean/)）**：`backend.py`、`tokenizer.py`、`project.py`、`exporter.py`、`sandbox.py`、`discovery.py`、`audit.py`、`palomar.py` 与单文件 Lean 脚本 `MAAMSyntax.lean` / `Export.lean` / `KernelAudit.lean`（由 [scripts/sync_lean_shared.py](../scripts/sync_lean_shared.py) 强制校验同步）。
  - **AnTT 后端（[maam/backends/antt/](../maam/backends/antt/)）**：`backend.py`、`tokenizer.py`、`project.py`、`export_reader.py`（纯 Python `"antt stored items 2"` 二进制解码器）、`exporter.py`、`audit.py`、`discovery.py`（基于 `mounts` 的 `CohortReuseBackend`）。对 `maam.backends.lean` 与 `maam.legacy` 零导入，且不引入任何自定义 Rust 工具。
- **隔离的历史命名空间（[maam/legacy/](../maam/legacy/)）**：仅集中保存 `theory.py`、`migration.py`、`baseline.py`、`reuse.py`、`ablation.py`、`index.py`，以支持历史 Lean 4.24 归档回放并保持受指纹保护的 `skills/evaluate-theory-package/SKILL.md` 完整；`maam/` 顶层不保留任何兼容别名垫片。

## 溯源与分支存储策略

- **严格强校验**：冻结输入 SHA-256 指纹、`measurement_basis` 口径一致、`kernel_build` 构建一致、内核目标等价与公理策略。
- **仅作信息溯源**：工具版本号（`tool_version`）、`git_commit` 与本地墙钟编译/审计耗时。
- **`main` / `archive/experiments` / `data/`**：`main` 仅维护源码、独立 Skills、核心中英文档、最小活跃夹具（`examples/`、活跃 `experiments/*`、Apache-2.0 AnTT 测试向量夹具 `tests/fixtures/antt/`）及确定性回归基线；`archive/experiments` 永久只追加归档历史套件与 `reports/`；`data/` 保持 `.gitignore` 忽略。
