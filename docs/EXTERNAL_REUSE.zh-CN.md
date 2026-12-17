# 跨论文理论包复用与多仓库 Lean 4 接入指南

[English](EXTERNAL_REUSE.md) | [工具复用与整包压缩目标](REUSE_COMPRESSION_OBJECTIVE.zh-CN.md)

MAAM 不再局限于单一 Mathlib 快照或 Lean 4.24.0。本文档说明通用的外部 Lake 项目适配层（[maam/lake_project.py](../maam/lake_project.py)）、统一全 DAG 与三类公理分层内核审计器（[maam/KernelAudit.lean](../maam/KernelAudit.lean)）与跨论文理论包复用评估引擎（[maam/cross_paper_reuse.py](../maam/cross_paper_reuse.py)）。

## 适配的外部形式化仓库生态

管线同时兼容单仓 Lake 库与多子项目论文仓库：

- **`google-deepmind/formal-papers` + `PaperLib` + `formal-papers-<period>`**：以 `PaperLib` 作为共享理论库，结合各年代伴生仓库中彼此独立的论文子项目（如 `arxiv/*`、`journals/*`、`books/*`，每篇含独立 `lakefile.toml`、`lean-toolchain`、`formalization.yaml`），并原生分层追踪 `@[megatheorem]` 私有公理。
- **`google-deepmind/formal-quantum-computation`** 与 **`google-deepmind/formal-conjectures`**：非纯数学/专题或猜想型 Lean 4 Lake 仓库，支持独立工具链版本与依赖清单。
- **`Palomar` / `leanprover/comparator` 提交仓库**：通过 [maam/palomar_adapter.py](../maam/palomar_adapter.py)（`maam palomar-inspect --repo ... [--run-comparator]`）将单个 Palomar 仓库（`Challenge.lean`、`Solution.lean`、`comparator.json`、`formalization.yaml`）映射为 MAAM 群组清单中的 `paper` 条目，并支持可选调用外部 `comparator` 二进制。
- **任意第三方 Lean 4 / Lake 共享库及其下游应用工程**。

## 使用方式

### 1. 发现并冻结跨论文复用群组清单

```bash
python -m maam external-discover \
  --package-root /path/to/formal-papers \
  --papers-root /path/to/formal-papers-2026 \
  --package-prefix PaperLib \
  --output cohort.json
```

常用可选参数：
- `--candidate-subset-prefix PaperLib.Algebra`：将候选理论包 `P` 聚焦到指定子命名空间（自动计入其在 `PaperLib` 内的完整传递闭包）。
- `--assumption-prefix PaperLib`：将指定模块前缀内声明的公理归入显式跟踪的假设/`megatheorem` 公理，而非未登记公理。
- `--baseline PAPER_ID=/path/to/no-package-baseline`：为群组内每篇论文附带无共享包对照基线源码，启用严格的 `D_A` 与 `D_B` 净压缩对照（若基线中泄露了候选包 `import`，将直接拒绝）。

### 2. 评估整包压缩、跨论文复用度与分层公理账本

静态源码与导入闭包计量（零第三方 Python 依赖）：

```bash
python -m maam external-reuse --manifest cohort.json --output report.json
```

启用真实 Lean 4 内核依赖与公理分层审计（在隔离临时目录中按拓扑顺序编译与审计，绝不污染原外部仓库；未传 `--lean` 时自动按各项目的 `lean-toolchain` 解析本地工具链）：

```bash
python -m maam external-reuse --manifest cohort.json --verify-lean --output report-verified.json
```

也可通过便捷脚本直接发现并评估：

```bash
python scripts/evaluate_external_reuse.py --package-root /path/to/formal-papers --papers-root /path/to/formal-papers-2026
```

## 计费口径与事实边界

1. **整包与实际闭包双口径并列**：同时报告声明候选包完整体积（`whole_declared_package`）、实际被群组传递依赖的闭包体积（`used_package_closure`）以及包利用率（`package_utilization_ratio`），绝不隐瞒未用声明的引入成本。
2. **模块级结构主账本**：通过 [maam/structural_cost.py](../maam/structural_cost.py) 计算模块级全量语法 token（`module_lean_syntax_tokens`，剥离注释、docstring、空白与文件头 `import`，完整计入 `variable`/`notation`/`macro`）；开启 `--verify-lean` 时同时汇总严格 α-等价 `alpha_kernel_dag_nodes` 与不入指纹的本地编译耗时观测 `compile_timing`。旧 `zlib-9`/`bzip2-9` 字节口径仅通过 `--legacy-byte-metrics` 按需输出。
3. **严格区分观测复用与对照净收益**：
   - 仅分析外部既有仓库（无无包对照基线）时，明确标为 `comparison_kind = "observational_reuse_ledger"` 与 `causal_effect_established = false`，报告模块跨论文扇出（`paper_fanout`）、按固定顺序的累积前缀摊销曲线、观测共享覆盖倍率（`observational_shared_coverage_multiplier`）以及去重分发差值（`shared_distribution_savings`），不冒称为无包基线的因果节省。
   - 提供完整无包对照基线时，输出 `controlled_comparison`（`net_syntax_tokens_saved`、`outcome_syntax_tokens`、完整累积前缀对照曲线，以及 `--legacy-byte-metrics` 下的历史字节对照）。
4. **三类公理分层账本**：明确区分核心三公理（`core_axioms`：`propext`、`Classical.choice`、`Quot.sound`）、已登记假设/`megatheorem` 公理（`declared_assumption_axioms`）以及 `sorryAx`/未登记公理（`untracked_or_sorry_axioms`）。仅当后两者均为空且无 `unsafe` 依赖时才标记 `unconditional_core_only = true`。
5. **非形式忠实度边界**：针对 `google-deepmind/formal-papers` 等 AI 自动形式化仓库，原样保留 `formalization.yaml` 来源元数据并将 `informal_statement_faithfulness_verified` 显式置为 `false`——Lean 内核仅验证形式证明相对于形式陈述与所列公理成立，不证明陈述忠实于原始非形式论文。
