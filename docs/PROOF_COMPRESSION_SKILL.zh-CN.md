# 独立证明压缩 Skill（`compress-lean-proofs`）

[English](PROOF_COMPRESSION_SKILL.md) | [工具复用与整包压缩目标](REUSE_COMPRESSION_OBJECTIVE.zh-CN.md)

证明压缩与重写管线已从 MAAM 指标评价核心中彻底拆离。`python -m maam` 聚焦为纯粹的只读评价器、审计器与成本账本，而证明改写、死代码裁剪与共享引理抽取能力独立沉淀为无 `maam` 依赖的 Agent Skill：[skills/compress-lean-proofs/SKILL.md](../skills/compress-lean-proofs/SKILL.md)。

> **拆分前基线与实验归档**：拆分前包含 `maam refactor-proofs`、`maam group-*` 与旧单题基线搜索模块的完整一体版本永久封存在 Git 标签与 GitHub Release `v0.1.0` 中。完整历史 `experiments/`、原始 `results/` 与 `reports/` 永久保存在 `archive/experiments` 分支，跑通结果与可视化图表发布在 GitHub Release（`v0.2.0`+）。

## 双管道架构

1. **管道一：证明压缩生产管线（`skills/compress-lean-proofs/`）**
   - 接收已有已核验的 Lean 4 证明（通用 `.lean` 文件、外部 Lake 仓库、MAAM 套件归档，或隔离的成组 Worker 请求）。
   - 以独立内核核验器 `lean/VerifyEquiv.lean` 执行 Challenge-Solution 等价门禁（固定归一化定理签名、宇宙层级参数与三类分层公理），不再使用阻碍迭代的 Python 源码自校验锁。
   - 自动探测 Lake 工程环境（识别 `lakefile.toml`/`lakefile.lean`、自定义 `srcDir`、`lake-manifest.json` 路径依赖、`lean-toolchain` 及缓存式 `lake env printenv LEAN_PATH`，可用 `--no-lake-env` 关闭）。
   - 按四层可组合流程推进：
     - **Tier 0（基线冻结）**：隔离编译基线并冻结 `challenge.json`。
     - **Tier 1（零 LLM 符号清洗）**：基于内核真实可达图的死声明裁剪（Tree-Shaking）、冗余 `import` 收敛、Lean 原生 `unusedVariables`/`unusedTactic` 诊断提取、死 `have` 删除、`compact_local` 与确定性局部策略模式（`simpa`、单行 `by exact` 脱壳、连续 `intro` 合并）。
     - **Tier 2（跨模块共享引理抽取 + Lean 4.22+ `grind` 自动收敛）**：借助 `lean/RefactorSites.lean` 聚类 alpha-等价外层 `have`，抽取共享辅助模块、剪除失活前置绑定、强制核验至少被两个不同目标可达并固化 `exact?` 的 `Try this:` 项；在 Lean >= 4.22.0 上自动对冗长目标与长 `have` 块尝试内核核验的 `by grind` 收敛（可用 `--no-grind` 关闭）。
     - **Tier 3（版本感知 Agent 深度重构）**：按 Lean 版本过滤策略库（如 Lean >= 4.22 可用 `grind`），支持 `compact` / `modular` / `fast` 三种目标模式及可选 `lean-lsp-mcp` 实时反馈，改完后一律通过 `compress_pipeline.py verify` 门禁。
     - **Tier 4（单向只读交接）**：输出 `compression-receipt.json`、核验后的 `compressed/` 源码，以及可供下游直接消费的 `study.json`。
2. **管道二：指标评价与整包核算管线（`python -m maam`）**
   - 通过 `maam precompression --study ...` 或 `maam external-reuse` 只读消费压缩产物，评价器不耦合任何证明压缩策略。

## 工作区自动发现与使用方式

仓库根目录的 [.agents/skills.json](../.agents/skills.json) 注册了 `skills` 目录，在零文件复制、零破坏既有 [evaluate-theory-package](../skills/evaluate-theory-package/SKILL.md) 指纹的前提下，同时提供 `compress-lean-proofs` 与 `evaluate-theory-package` 的自动发现。

### 通用 Lean 4 / Lake 工程

```bash
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py scan \
  --project-dir /path/to/project \
  --module ProofA --module ProofB \
  --background-module Base \
  --target thm_a --target thm_b

python3 skills/compress-lean-proofs/scripts/compress_pipeline.py run \
  --project-dir /path/to/project \
  --module ProofA --module ProofB \
  --background-module Base \
  --target thm_a --target thm_b \
  --mode compact \
  --workdir /tmp/compressed-out
```

### 核验手动/智能体编辑并交接给 MAAM 计量

```bash
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py verify \
  --challenge /tmp/compressed-out/challenge.json \
  --source-dir /tmp/edited-sources \
  --workdir /tmp/verify-edited

python3 skills/compress-lean-proofs/scripts/compress_pipeline.py export-study \
  --receipt /tmp/compressed-out/compression-receipt.json \
  --output-dir /tmp/study-handoff

python -m maam precompression \
  --study /tmp/study-handoff/study.json \
  --output /tmp/maam-metrics.json
```

## 真实核验结果（v2）

使用独立 Skill 在 Lean `4.24.0` 上运行四题群论基准（独立夹具 [examples/hom_kernel_compression/](../examples/hom_kernel_compression/)，对应 `archive/experiments` 分支的 `hom_kernel_evolution` 基线），再由 `maam precompression` 只读计量，完整 JSON 记录保存在 `archive/experiments` 分支的 `results/proof-refactoring-v2.json` 以及 `v0.2.0` Release 附件中：

- **源码词元**：`1985 → 1651`（缩减 `334` 词元，与 `v1` 持平并额外清除了 4 行可传递省略的冗余 `import Base`）。
- **UTF-8 源码字节**：净减 `980` 字节（归档版 `7756 → 6776`，独立夹具 `7766 → 6786`）；**`zlib-9` 联合压缩字节**：归档版 `1786 → 1660`（`-126` 字节），独立夹具 `1779 → 1663`（`-116` 字节）。
- **内核核验**：全部 4 个原目标签名保持一致、零公理/零 `sorry`、`CompressedShared.shared_1` 被全部 4 个目标可达、`CompressedShared.shared_2` 被 2 个目标可达，且下游 `maam precompression` 分账恒等式全部通过。

此外已在 Lean `4.28.0` 多文件工程上实测验证了死声明裁剪、冗余导入删除、局部策略压缩，以及防作弊门禁对注入 `sorry` 和弱化定理签名的准确拒绝。
