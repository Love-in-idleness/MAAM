# MAAM · 形式化数学组织与多后端评估工具集

[English](README.md)

MAAM 是一套面向多证明助手（目前已实现 **Lean 4** 与 **AnTT** 双后端）的形式化数学组织与压缩评估研究工具。语言无关的数学与评估核心只依赖带成本的依赖图、结构化审计结论及显式测量口径，具体证明助手的词法切分、内核导出与核验逻辑则以可插拔后端隔离在 `maam/backends/` 下。

## 快速开始

在仓库根目录使用 Python 3.11+ 运行（核心命令仅依赖 Python 标准库）：

```bash
python -m maam score --corpus examples/paper_simple_lemma.json --name simple_lemma --format text
python -m maam rank --corpus examples/toy_corpus.json --format text
python -m maam audit-project --backend antt --project /path/to/antt/lib
python -m maam export-corpus --backend antt --project /path/to/antt/lib --output data/std.jsonl
```

第一条命令测量 `A ∧ B → B` 的给定证明，返回约化压缩指标 `T0 = 1` 与证明/命题长度比 `I0 = 4/3`；第二条对小型示例语料进行排序；后两条对 AnTT 工程执行无缓存内核审计与语料导出。所有指标均绑定于显式 `measurement_basis`、`kernel_build` 与原始边界，绝不跨后端静默比较。

### Agent 一键接入（DSH / Codex / Antigravity）

持久化安装后即可通过零第三方依赖的 MCP 服务与全套伴随 Skills 接入自带 Agent 运行时（无需额外配置大模型 API 密钥）：

```bash
uv tool install git+https://github.com/Love-in-idleness/MAAM.git   # 或在本地克隆后：pip install -e .
maam-agents doctor --scope all
maam-agents setup --client dsh --dsh-profile web --dry-run         # 亦支持 --client codex / antigravity
maam-agents setup --client dsh --dsh-profile web --yes
```

详见 [统一 Agent 接入层指南（`maam_agents`）](docs/AGENT_INTEGRATION.zh-CN.md)（含 Antigravity 原生插件装配、DSH/Codex 无损配置、角色裁剪与免 MCP 的 CLI 兜底命令）。

## 文档导航

### 研究目标与架构
- [项目架构与多后端解耦说明](docs/ARCHITECTURE.zh-CN.md) — 原理-实现三层解耦、拆分后端协议、口径防混算守卫、四管道边界与 `v0.1.0` 归档说明。
- [AnTT 后端技术说明](docs/ANTT_BACKEND.zh-CN.md) — 纯 Python `"antt stored items 2"` 二进制解码器、新鲜 `antt report --no-cache` + `antt-export` 两段式审计、三值 `proposition` 角色以及 `std` 库实测校准结果。
- [工具复用与整包压缩目标](docs/REUSE_COMPRESSION_OBJECTIVE.zh-CN.md) — 当前阶段主问题、完整成本口径、选证规则与停止条件。
- [研究计划与进度](docs/RESEARCH_PLAN.zh-CN.md) — 里程碑（M0–M4）、已观测实验证据与未完成的研究问题。

### 使用与技术指南
- [指标与操作定义](docs/METRICS.zh-CN.md) — `T0`、`I0`、PageRank `I1`、`E_finite` 及解释边界。
- [数据输入格式](docs/DATA.zh-CN.md) — 引用语料 JSON 结构、大数精度处理与有限证明超图。
- [Lean 接口说明](lean/README.zh-CN.md) — 从 Lean 4 工程导出声明与依赖（`maam export-corpus --backend lean4`）。
- [理论包评估指南](docs/THEORY_PACKAGES.zh-CN.md) — 隔离 Lean 核验与整包成本账本。
- [证明预压缩与整包分账](docs/PROOF_PRECOMPRESSION.md) — 只读完整路线计量入口（`maam precompression --study ...`），共享模块计一次，区分可选采用、完整建库与已建库复用。
- [独立证明压缩 Skill 指南](docs/PROOF_COMPRESSION_SKILL.zh-CN.md) — 零 `maam` 依赖的独立 Lean 4 证明压缩管线（`skills/compress-lean-proofs/`），支持死声明裁剪、冗余导入收敛、局部重写、Clean-Room 盲盒重证、跨模块共享引理抽取与向 MAAM 的只读交接。
- [独立数学理论发现与反重命名验证 Skill 指南](docs/DISCOVER_MATH_THEORY_SKILL.zh-CN.md) — 零 `maam` 依赖的独立 Lean 4 双冲程理论发现与验证闭环（`skills/discover-math-theory/`），整合预形式化多候选文献查重、深结构反重命名门禁、SHA-256 锁定先验公理白名单、旗舰内核锁、对抗式零历史双盲繁殖力测试与向 MAAM 的只读交接。
- [统一 Agent 接入层指南（`maam_agents`）](docs/AGENT_INTEGRATION.zh-CN.md) — 面向 **DSH**、**Codex** 与 **Antigravity** 的零第三方依赖 MCP 服务、同构 CLI 兜底、总控路由 Skill（`skills/maam-workbench/`）、分域 `doctor` 与无损 `setup` / Antigravity 原生插件装配（严格单向位于 `maam/` 与 `skills/` 之上）。
- [跨论文理论包复用与多仓库 Lean 4 接入](docs/EXTERNAL_REUSE.zh-CN.md) — 面向外部 Lake 仓库群的跨论文复用发现、三类公理分层内核审计与整包压缩计量（`maam external-discover`、`maam external-reuse --verify-kernel`）。
- [固定快照复现指南](docs/REPRODUCTION.zh-CN.md) — Mathlib 固定快照（`d167cc6dc962ab340507362ea2f4bcfcff44f01b`）与单子覆盖实验（[复现状态](results/reproduction_status.json)；完整 `reports/` 归档于 `archive/experiments` 分支与 `v0.2.0` Release）。

## 当前进展

- **已实现**：原理-实现解耦的多后端架构（`v0.3.0+`）：（1）语言无关数学与评估核心（`score`/`rank`/`efficiency`/`precompression`/`mine-macros`/`accounting`），统一采用 `module_syntax_tokens` 主指标，内置 `measurement_basis` / `kernel_build` / `native_extensions` TCB 强一致守卫、两级确定性 `(L, T_kernel)` 双账本帕累托比较（`pareto_compare_static_kernel`，`elaboration_steps` 独立作非门禁诊断）、带开发/留出分集校验的多实例算法摊销评估（`evaluate_algorithm_amortization`），以及基于内核封装-展开边界的宏挖掘与唯一边 `encapsulation_health`；（2）可插拔 **Lean 4** 后端（[maam/backends/lean/](maam/backends/lean/)），内聚 `MAAMSyntax.lean`、`Export.lean`、`KernelAudit.lean`、Palomar/`comparator` 适配与 Lake 跨论文发现；（3）可插拔 **AnTT** 后端（[maam/backends/antt/](maam/backends/antt/)），以纯 Python 解码器直读官方 `antt-export` 的 `"antt stored items 2"` 二进制流（零自定义 Rust 工具），结合 `antt report --no-cache` 完成新鲜内核审计与确定性 `antt-steps-v1` 步数采集，分离 `derived_dag_nodes` 与 `@clauses`，观测 `reaches_univalence` 与 `CofSym` 受控展开边界，并基于 `antt-project.json` `mounts` 实现完整 `CohortReuseBackend`；（4）零 `maam` 依赖的独立 Lean 4 Agent Skills：证明压缩 Skill（[skills/compress-lean-proofs/](skills/compress-lean-proofs/)）与双冲程数学理论发现 Skill（[skills/discover-math-theory/](skills/discover-math-theory/)，含多行 `#print axioms` 闭环分层审计、深结构反重命名门禁与对抗式双盲测试闭环）。历史协议模块隔离在 `maam/legacy/`，顶层兼容垫片已全部清除；历史完整实验与报告归档于 `archive/experiments` 分支与 `v0.1.0` 标签。
- **已观测**：
  - **AnTT `std` 标准库全量校准（85 模块、2,455 条自有声明含 9 条 `@generated` + 29 条 `Prim.*` 边界）**：无缓存新鲜运行 `antt report --no-cache`（`0.84s`）与 `antt-export`（`1.62s`），结论 `verified_clean`（0 公理、0 原生扩展、0 洞）；测得 `module_syntax_tokens = 185,503`（`antt-syntax-v1`）、归并后 `alpha_kernel_dag_nodes = 275,264`（`antt-stored-items-2-dag-v1`）、独立计列 `derived_dag_nodes = 3,426`、原始内核项总计 `354,389`，确定性步数 `kernel_steps = 199,086` / `elaboration_steps = 1,237,227`（`antt-steps-v1`）；零 `Prop` 标注下，封装边界宏挖掘识别出 `647` 个 `eligible_opaque_sealed`、`53` 个 `open_unfolded_helper`、`219` 个显式 `opaque_sealed_macro`（4 序最小 Jaccard `0.9467`），唯一边封装保持率 `78.30%`（`2,115 / 2,701`）。
  - **AnTT 6 库挂载队列校准（共享包 `std` + `native`、`native-text`、`reals`、`reals-classical`、`solver`、`solver/examples`）**：静态导入使用 `60 / 85` 个 `std` 模块（利用率 `70.59%`，内核 DAG 实际触达 `31 / 85` 个），观测性共享去重节省 `620,440` token / `910,150` DAG / `635,720` 内核步（`uniform_kernel_build = true`、`clean_kernel_axioms = true`、`causal_effect_established = false`）；跨库封装保持率达 `91.18%–100%`；计算密度从 `std`（`1.07` 内核步/token）与 `solver`（`1.40`）跃升至 `solver/examples` 的 `55.19`（`1,473,575 / 26,700`）。
  - **Lean 4 压缩与开放发现校准**：M1 同态/核参考迁移中局部证明体从 `77` 缩至 `29` token，但计入候选包后非共享源码从 `89` 增至 `353` token；四题群论基准（[examples/hom_kernel_compression/](examples/hom_kernel_compression/)）上，`compress-lean-proofs` 将基线证明从 `1985` 压至 `1651` token 并经只读交接通过 `maam precompression` 核验。四轮开放式理论发现与零历史双盲评审（[DISCOVER_MATH_THEORY_SKILL.zh-CN.md](docs/DISCOVER_MATH_THEORY_SKILL.zh-CN.md)）中，`discover-math-theory` 将死代码比例从 `52.4%` 压至 `0%`，机械捕获闭包坍缩壳层与空心理论，并在第四轮（Mathlib4 `v4.36.0` + `Foundation` + 15 条审校先验 + 实时文献查重）核验通过 `17,086`-token `Theory.lean`（`158/158` 多行公理闭环无瑕、`14/14` 冻结旗舰全保），盲测传递复用率达 `96.3%`（`78/81`）、对抗式双盲均分 `3.30/5` 并衍生出 4 条未预料新定理，同时形式化暴露了一项经典基元约化与隐含非构造 `sSup`。
- **未完成**：可选 `antt-core --kernel proved` 慢内核交叉复核、旧工具基线充分优化、面向 Tier 3 范式跃迁的多轮“作者–审稿人”理论演化、严格因果概念归因、大范围预留任务迁移、自动多轮候选搜索与学习闭环验收仍待完成。

## 参考文献

指标实现参考了 [*Compression is all you need: Modeling Mathematics*](https://arxiv.org/abs/2603.20396v1)（ABFM）与 [*Artificial Intelligence and the Structure of Mathematics*](https://arxiv.org/abs/2604.06107v1)（BDF）。
