[English](./ARCHIVE_INDEX.md)

# MAAM 实验与证据归档索引（`archive/experiments`）

本分支是 MAAM 项目的永久历史归档分支，集中保存全部冻结实验定义（`experiments/`）、原始验证日志与结果 JSON（`results/`）以及大规模分析报告（`reports/`）。

## 仓库分层存储策略

- **`main` 分支**：仅保留纯净的工程源码（`maam/`）、独立 Agent Skills（`skills/`）、核心中英文文档（`docs/`）以及 CI 必需的最小活跃测试夹具（`examples/`、4 个活跃 `experiments/*` 套件与确定性回归基线 `results/`）。
- **`archive/experiments` 分支**（本分支）：原样保留全部 15 个冻结 `experiments/` 套件、全部 64 份历史与 v2 `results/` 证据（含 `results/independent/`、`results/evolution/`、`results/ablation/`、`results/migration/` 与 `results/proof-refactoring-v1`/`v2`）以及完整的 `reports/` 输出（Mathlib 与有限幺半群分析）。
- **`v0.1.0` 标签**：解耦前的完整代码快照，保留所有旧版单体控制器、LLM 运行器与历史脚本，便于随时回溯对比。
- **GitHub Releases（`v0.2.0` 及后续版本）**：仅附带跑通的验证结果包以及由 `scripts/generate_release_charts.py` 生成的可视化图表。

## 归档清单

### 1. 冻结实验套件（`experiments/`，258.6 KB）
- 同时在 `main` 保留的活跃 CI 套件：`hom_kernel`、`hom_kernel_migration`、`hom_kernel_ablation`、`precompression_v1`。
- 仅在本归档分支保留的历史实验套件：`baseline_methods_v1`、`baseline_search_v1`、`closure_transport_v1`、`closure_use_v1`、`grouped_search_v1`、`hom_kernel_evolution`、`hom_kernel_independent`、`left_inverse_method_v1`、`metered_transfer_v1`、`method_use_v1`、`theorem_contract_v2`。

### 2. 验证结果日志与证据包（`results/`，4.53 MB）
- **独立上下文迁移对照**：`results/independent/`（1.96 MB，40 个 worker、46 次提交尝试）。
- **包演化与密封尝试**：`results/evolution/`（1.01 MB，baseline 与 v2 密封证明包）。
- **M3 理论包消融实验**：`results/ablation/`（736.7 KB，4 组变体、140 份通过验证的证明、`full` 变体 38 点 Pareto 前沿）。
- **M2 迁移基准套件**：`results/migration/`（96.2 KB，20 题公共任务账本）。
- **证明压缩重构基准**：`results/proof-refactoring-v1.json` 与 `results/proof-refactoring-v1/`（v0.1.0 旧控制器），以及 `results/proof-refactoring-v2.json`（v0.2.0 独立 `compress-lean-proofs` Skill + 只读 `maam precompression` 交接）。
- **历史 v1 专项试验**：`precompression-calibration-v1.json`、`closure-use-v1.json`、`closure-transport-v1.json`、`method-use-v1.json`、`method-reuse-v1.json`、`method-development-v1.json`、`grouped-search-calibration-v1.json`、`grouped-search-development-v1.json`、`model-retained-compression-v1.json`、`model-baseline-v1.json`、`retained-compression-v1.json`、`baseline-stability-v1.json`、`compressed-reference-v1.json`、`theorem-contract-v2.json`。
- **静态与参考基线**：`paper_example.json`、`toy_ranking.json`、`unproved.json`、`finite_efficiency.json`、`parameter_sensitivity.json`、`theory-package-*.json`、`mathlib_*.json`、`reproduction_status.json`、`remote_validation.json`、`validation.json`。

### 3. 语料库与幺半群分析报告（`reports/`，535.1 KB）
- `reports/mathlib/`（529.3 KB）：固定快照 Mathlib 4（`d167cc6d`，463,719 条声明，1,377 万条边）的统计 CSV、JSON 汇总与分布图。
- `reports/monoids/`（4.3 KB）：有限加法与自由幺半群精确表示校验（`reports/monoids/summary.json`、`finite_coverage.csv`）。

## 完整性原则

本分支中的冻结实验清单与历史归档文件遵循**只追加、不原地篡改**原则。新增实验运行应使用新版本目录或通过新的 GitHub Release 产物发布，不得原地覆盖历史证据。
