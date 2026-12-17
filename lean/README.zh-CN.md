# Lean 4.24.0 适配器

[English](README.md)

`maam/Export.lean` 从展开后的 Lean 命题类型与证明体中提取每个 `const` 和 `Sort` 的出现次数，并显式记录原始边界节点。

本适配器已在 **Lean 4.24.0** 上通过 GitHub Actions `Lean adapter` 工作流（含编译、演示命题导出、指标核对与 `sorry` 污染排除，证据见 [results/remote_validation.json](../results/remote_validation.json)）。全库 Mathlib 管线、源码 token 统计与 SCC 收缩见 [docs/REPRODUCTION.zh-CN.md](../docs/REPRODUCTION.zh-CN.md)。

## 独立冒烟检查

安装 Lean `4.24.0` 后执行：

```bash
(cd lean && lean -o Demo.olean Demo.lean)
python -m maam export-lean --runner lean --project lean --module Demo \
  --target Demo.andRight --target Demo.modusPonens --target Demo.andSwap \
  --target Demo.admittedExample --output results/lean-demo.json
python -m maam rank --corpus results/lean-demo.json --format text
python -m maam score --corpus results/lean-demo.json --name Demo.admittedExample
```

## 从本地 Mathlib 导出局部模块

在 MAAM 根目录针对已编译的 Mathlib 仓库运行（使用该仓库自带的 Lean 版本与 Lake 环境）：

```bash
python -m maam export-lean --project /absolute/path/to/mathlib4 \
  --module Mathlib.Analysis.Real.Hyperreal --target Hyperreal.infinitesimal_zero \
  --expand-prefix Mathlib.Analysis.Real.Hyperreal --output data/hyperreal-local.json
python -m maam score --corpus data/hyperreal-local.json --name Hyperreal.infinitesimal_zero
```

此例仅构建带显式模块边界的局部依赖闭包，其评分不同于全库索引。原论文固定 Mathlib 快照为 `d167cc6dc962ab340507362ea2f4bcfcff44f01b`（Lean `4.24.0`），更换版本会改变评分。

## 边界与长度口径

- **非 `safe` 过滤与无环保证**：`maam/Export.lean` 默认跳过全部非 `safe` 声明（`info.isUnsafe || info.isPartial`，完整覆盖编译器 `*._unsafe_rec` 递归桩），依托 Lean 内核序天然保证导出图为严格 DAG；同时显式标注用户级 `partial def` 的 `.opaqueInfo` 空壳（`partial_def: true`）与编译器内部辅助声明（`compiler_internal: true`）。显式 `--target` 指向非 `safe` 常量时直接报错；仅在复现历史未过滤全库 SCC 统计时使用 `--include-non-safe` 与 `--condense-cycles`。
- **共享语法与严格 α-DAG 底座**：`maam/MAAMSyntax.lean` 经 `scripts/sync_lean_shared.py` 原样同步至 `maam/Export.lean` 与 `maam/KernelAudit.lean`，统一支持 `declValSimple`/`declValEqns`/`whereStructInst` 多形态切分（复杂形态标 `unsplit`）、区间并集去重的 `covered_declaration_tokens` / `unattributed_module_tokens` 以及 `mdata` 透明、binder 名归一化的 `alpha_kernel_dag_nodes`。
- **引用计数 vs. 源码 token**：`T0`/`I0`/`I1` 严守 `references` 同量纲口径，`log2_U_per_source_token` 作为独立经验斜率单列报告。
