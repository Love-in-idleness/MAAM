# 独立证明压缩 Skill（`compress-lean-proofs`）

[English](PROOF_COMPRESSION_SKILL.md) | [工具复用与整包压缩目标](REUSE_COMPRESSION_OBJECTIVE.zh-CN.md)

证明压缩与重写管线已从 MAAM 指标评价核心中彻底拆离。`python -m maam` 聚焦为纯粹的只读评价器、审计器与成本账本，而证明改写、死代码裁剪与共享引理抽取能力独立沉淀为无 `maam` 依赖的 Agent Skill：[skills/compress-lean-proofs/SKILL.md](../skills/compress-lean-proofs/SKILL.md)。

> **拆分前基线与实验归档**：拆分前包含 `maam refactor-proofs`、`maam group-*` 与旧单题基线搜索模块的完整一体版本永久封存在 Git 标签与 GitHub Release `v0.1.0` 中。完整历史 `experiments/`、原始 `results/` 与 `reports/` 永久保存在 `archive/experiments` 分支，跑通结果与可视化图表发布在 GitHub Release（`v0.2.0`+）。

## 双管道架构

1. **管道一：局部语义证明压缩与重构管线（`skills/compress-lean-proofs/`，v0.4.2）**
   - 接收已有已核验的 Lean 4 证明（通用 `.lean` 文件、外部 Lake 仓库、MAAM 套件归档，或隔离的成组 Worker 请求）。
   - 采用受大规模形式化证明压缩（`grh-lean`）启发的**局部 `Unroll → 边界抵消 / 弱化 / 旁路 → Re-encapsulate` 工作流**：仅冻结最终目标定理（`root_target`）、目标签名可达声明（`statement_pinned`）与公理基线，通过内核依赖图自动识别**可溶解抽象簇**（`def_layer` 非签名定义层 + `proof_bottleneck_cluster` 独占证明瓶颈），显式保护**隐式自动化宏**（`@[simp]`、`instance`、`@[ext]`、`@[grind]`、`@[aesop]`、`@[norm_cast]`、`@[push_cast]`），并提供机械 `unroll` 工具实际执行辅助引理内联与旧抽象层物理切除。
   - 以模块作用域单遍遍历版 `lean/VerifyEquiv.lean` 执行 Challenge-Solution 等价门禁（固定归一化定理签名、宇宙层级参数、三类分层公理含 `Lean.ofReduceBool`/`native_decide` 拦截、严格 α-等价且去 `.mdata` 的内核 DAG 节点数 `alpha_kernel_dag_nodes`、树/DAG 可因子化冗余比 `compound_tree_to_dag_log2`、四类角色切分以及内核级 `And`/`Iff`/`structure` 投影使用分析），不再使用阻碍迭代的 Python 源码自校验锁。
   - 自动探测 Lake 工程环境（识别 `lakefile.toml`/`lakefile.lean`、自动继承 `[leanOptions]` 严格 linter、自定义 `srcDir`、`lake-manifest.json` 路径依赖、`lean-toolchain` 及缓存式 `lake env printenv LEAN_PATH`，可用 `--no-lake-env` 关闭），支持 `--auto-targets` 与 `--strict-mathlib-linters`。
   - 按四阶段局部闭环推进：
     - **阶段 0（`analyze`）— 冻结契约与识别可溶解抽象簇**：运行 `VerifyEquiv.lean` 与 `cone_analysis.py` 冻结 `challenge.json`，输出四类角色归属（`root_target` / `statement_pinned` / `open_intermediate` / `dead`）、按 DAG 排序的可溶解抽象簇（`C1`, `C2`, ...）、受保护的隐式自动化宏清单（`protected_implicit_macros`）、过强 `And`/`Iff`/`structure` 接口弱化候选，以及无代码膨胀的 1 页紧凑地图 `slice.md`。
     - **阶段 1（`unroll`）— 机械预展开与 Clean-Room 去锚定盲盒重证**：`--mode inline` 自动删死声明、剪冗余导入并将符合条件的非宏单调用辅助引理机械内联进调用方 `by` 块（逐项经 Lean 编译门禁）；`--mode clean-room --cluster C2` 抽取出**完全不含旧证明体与旧辅助名的纯净子挑战**（仅含最小签名锁定定义 + 出口定理签名 `:= by sorry` + 独立 `cleanroom-challenge.json` + 初始 `scaffold_imports`），交由零历史新会话打破旧证法锚定并从零重证，再由 `--mode splice` 自动删去旧簇全部内部声明并仅增量合并真正新引入的 `import`（失败时按编译门禁回退恢复脚手架导入）；`--mode cluster` 则为非签名 `def_layer` 提供物理切除草稿与外部调用点简报。
     - **阶段 2（`check` + `run` Tier 2 + Agent 语义重构）— 展开、弱化、绕过与再封装**：结合 `cone-analysis.json` 与 `slice.md`，迭代草稿期先用 `compress_pipeline.py check` 做 ~1–2 秒极速类型检查（返回编译诊断、`module_lean_syntax_tokens` 与去注释代码量/文档数），展开脆弱局部辅助引理、弱化冗余中间接口、用标准库或 Mathlib 结论绕过手写长证明，并对确实被多处复用（`in_degree >= 2`）的共享推理通过模块内或跨模块抽取（`lean/RefactorSites.lean`）重新封装；同时遵循边际收益 `< 2%`（按 `module_lean_syntax_tokens` 与 `alpha_kernel_dag_nodes`，最多 2 轮精修）的止损预算，并在 `--edition readable` 下保留既有公开文档注释（`/-- ... -/`）。支持 `--edition readable`（默认，不启用不透明 `by grind` 压缩）、`--edition compact`（在 Lean >= 4.22 上启用 `by grind` 与假设引导 `by grind [h...]`）与 `--edition fast`。
     - **阶段 3（`verify` + `export-study`）— 内核门禁、重构账本与只读交接**：在里程碑与终验时对照 `challenge.json` 运行模块作用域加速版 `VerifyEquiv.lean`（默认跳过 `RefactorSites.lean`，支持 `--overwrite`），自动生成内核驱动的 `refactor-ledger.json`（死声明删除、中间引理绕过/弱化、新增共享辅助及其调用者列表、丢弃导入、`docstrings_dropped`、主结构指标 `module_lean_syntax_tokens` 与 `alpha_kernel_dag_nodes` 以及历史 `code_only_*`/`zlib-9`/`bzip2-9` 差值），并单向输出只读 `compression-receipt.json`、`study.json` 与 `kernel-dag-by-module.json`。
2. **管道二：指标评价与整包核算管线（`python -m maam`）**
   - 通过 `maam precompression --study ...` 或 `maam external-reuse` 只读消费压缩产物，评价器不耦合任何证明压缩策略。

## 工作区自动发现与使用方式

仓库根目录的 [.agents/skills.json](../.agents/skills.json) 注册了 `skills` 目录，在零文件复制、零破坏既有 [evaluate-theory-package](../skills/evaluate-theory-package/SKILL.md) 指纹的前提下，同时提供 `compress-lean-proofs` 与 `evaluate-theory-package` 的自动发现。

### 通用 Lean 4 / Lake 工程

```bash
# 1. 冻结契约并生成局部依赖锥热点（cone-analysis.json + slice.md）
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py analyze \
  --project-dir /path/to/project \
  --module ProofA --module ProofB \
  --background-module Base \
  --target thm_a --target thm_b \
  --workdir /tmp/cone-analysis

# 或通过 --auto-targets 自动锁定模块内全部公开具名定理
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py run \
  --project-dir /path/to/project \
  --module ProofA \
  --auto-targets \
  --edition readable \
  --workdir /tmp/compressed-out
```

### 核验手动/智能体编辑并交接给 MAAM 计量

```bash
python3 skills/compress-lean-proofs/scripts/compress_pipeline.py verify \
  --challenge /tmp/cone-analysis/challenge.json \
  --project-dir /path/to/project \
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
