# 项目架构与多管道解耦说明

[English](ARCHITECTURE.md) | [首页](../README.zh-CN.md) | [独立证明压缩 Skill](PROOF_COMPRESSION_SKILL.zh-CN.md)

MAAM 将**证明生产**、**证明压缩**、**只读指标评价**与**历史实验档案**彻底拆分为四条职责单一的独立管道，各管道之间仅通过只读 Lean 源码快照与标准化 JSON 清单通信。

## 四管道总览

| 管道 | 位置 | 职责 | 解耦契约 |
| --- | --- | --- | --- |
| **1. 证明生产与迁移** | 任意外部求解器、人类作者或 [skills/evaluate-theory-package/](../skills/evaluate-theory-package/SKILL.md) | 产出可编译的 Lean 4 证明与候选理论包，并在外部记录模型与调用成本 | `maam/` 核心包零内置供应商 SDK 与 API 计费状态机 |
| **2. 证明压缩与重构** | [skills/compress-lean-proofs/](../skills/compress-lean-proofs/SKILL.md)（由 [.agents/skills.json](../.agents/skills.json) 自动发现） | 死声明裁剪、冗余导入收敛、局部重写、跨模块共享引理抽取及 Challenge-Solution 内核等价门禁（`VerifyEquiv.lean`） | 零 `maam` 导入；单向导出只读收据与 `study.json` |
| **3. 只读评价引擎（`maam/`）** | [maam/](../maam/)（约 4,470 行 Python + 2 个统一 Lean 组件：`Export.lean` 与 `KernelAudit.lean`） | 计算静态兴趣指标（`T0`/`I0`/`I1`/`E_F`）、流式 JSONL 导出、全 DAG 内核与三层公理审计、整包联合字节压缩（`zlib-9`/`bzip2-9`）、三段式分账、理论包核验/消融与多仓库跨论文复用审计 | 纯只读评价器；不含证明改写器与大模型调用代码 |
| **4. 历史实验与发布归档** | `archive/experiments` 分支、`v0.1.0` 标签、GitHub Releases（`v0.2.0`+） | 在 `main` 之外永久保存历史 `experiments/`、原始 `results/`、完整 `reports/` 与拆分前控制器（`v0.1.0`）；Release 仅发布验证结果与可视化图表 | 以输入数据 SHA-256 与账本重算校验，不再用僵化的脚本字节自锁阻碍迭代 |

## `maam/` 内部四层无倒挂依赖结构

- **Layer 0 · 零业务原语层**：[common.py](../maam/common.py)（`canonical`、`digest`、`inside`、`seal`/`unseal`、`session_lock`、`data_fingerprints_match`）、[corpus.py](../maam/corpus.py)、[numeric.py](../maam/numeric.py)、[compression.py](../maam/compression.py)、[lean_sandbox.py](../maam/lean_sandbox.py)。
- **Layer 1 · 静态指标与统一流式 Lean 导出层**：[pagerank.py](../maam/pagerank.py)、[calculator.py](../maam/calculator.py)、[proofs.py](../maam/proofs.py)、[index.py](../maam/index.py)、[monoids.py](../maam/monoids.py)、[lean.py](../maam/lean.py)、[Export.lean](../maam/Export.lean)（统一单一流式 JSONL 格式，按需开启源码上下文 token 解析）。
- **Layer 2 · 现代组合核算与跨论文复用层**：[attribution.py](../maam/attribution.py)、[reuse.py](../maam/reuse.py)、[precompression.py](../maam/precompression.py)、[lake_project.py](../maam/lake_project.py)、[external_discovery.py](../maam/external_discovery.py)、[external_audit.py](../maam/external_audit.py)、[external_accounting.py](../maam/external_accounting.py)、[cross_paper_reuse.py](../maam/cross_paper_reuse.py)（兼容门面）、[KernelAudit.lean](../maam/KernelAudit.lean)（统一线性时间 DAG 去重 `Expr` 节点计数与三层公理审计，支持可选白名单、目标等价核验、源码 token 切分与模块清点）。本层仅依赖 Layer 0，对旧 `migration.py` 与 `theory.py` 零反向依赖。
- **Layer 3 · 受控参考迁移与消融评估层**：[theory.py](../maam/theory.py)、[migration.py](../maam/migration.py)、[ablation.py](../maam/ablation.py)、[baseline.py](../maam/baseline.py)（全部统一调用 [KernelAudit.lean](../maam/KernelAudit.lean)）。

## 溯源策略：区分数据指纹与代码演化

- **严格强校验**：输入源码与清单指纹（`experiment_sha256`、`suite_sha256`、`package_sha256`、`source_sha256`、`study_sha256`、`cohort_manifest_sha256`）、封印记录完整性、Lean 内核目标等价与公理策略。
- **仅作信息溯源**：工具版本号（`tool_version`）、`git_commit` 以及历史归档记录中的 `evaluator_sha256` / `checker_sha256`。代码修复与迭代由 Git 提交和 Release 标签（如 `v0.1.0`）追踪，不再因为修 bug 改变脚本字节而阻断历史账本回放或既有会话读取。

## 分支分层与 Release 存储策略

- **`main` 分支**：仅维护纯净工程代码（`maam/`）、独立 Agent Skills（`skills/`）、核心中英文文档（`docs/`）与 CI 必需的最小活跃夹具（`examples/`、4 个活跃 `experiments/*` 套件及确定性回归基线 `results/`）。
- **`archive/experiments` 分支**：永久只追加归档全部 15 个冻结 `experiments/` 套件、全部 64 份历史与 v2 `results/` 证据（含 `independent/`、`evolution/`、`ablation/`、`migration/`）以及完整 `reports/` 分析报告（Mathlib 与有限幺半群）。
- **`data/` 目录**：本地临时运行产物目录，保持 `.gitignore` 忽略。
- **GitHub Releases（`v0.2.0` 起）**：仅附带经验证的跑通结果包与由 [scripts/generate_release_charts.py](../scripts/generate_release_charts.py) 基于真实 JSON 生成的可视化图表。

## 历史拆分模块的归档位置

拆分前的证明重写原型、成组求证控制器、单题旧工具基线搜索、DeepSeek API 计费与迁移调用器，以及 6 个一次性历史试验驱动（`independent`、`evolution`、`method_use`、`construct_use`、`closure_transport`、`theorem_contract`）均已永久封存于 Git 标签与 GitHub Release `v0.1.0`，随时可检出复现或横向对照。
