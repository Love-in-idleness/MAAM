# AnTT 后端技术说明

[English](ANTT_BACKEND.md) | [架构说明](ARCHITECTURE.zh-CN.md) | [首页](../README.zh-CN.md)

AnTT 后端（[maam/backends/antt/](../maam/backends/antt/)）将 MAAM 接入 **AnTT**（立方依赖类型论证明助手，不耦合 Rattle 系统编译器与底层硬件模型），且**零自定义 Rust 工具**。

## 设计与官方工具链管线

1. **静态分析（[tokenizer.py](../maam/backends/antt/tokenizer.py)、[project.py](../maam/backends/antt/project.py)）**：
   - 解析 `antt-project.json`（`name`、`src`、`mounts`、`native-extensions`、`axioms`），沿 `<src>/Lib.antt` 的 `mod` / `pub mod` 树展开模块（保留逻辑路径，兼容 `lib/src/*.antt` 指向 `third_party/` 的合法符号链接）。
   - 在 `antt-syntax-v1` 口径下切分源码：剥离 `--` 行注释与嵌套 `{- ... -}` 块注释（含 `{-# ... #-}`），**绝不剥离证明洞**（`{! ... !}`、`?`、`?name`）；仅剥离不产生内核项的裸模块头（无参 `[pub] mod Name`、无参 `use`、无参 `from ... use`），而带参 `mod ... where`、带参应用式 `use`/`from`、记录值展开 `open t use`、`infix*`、`unfolding`、`ruleset`、`instances`、`instance` 与 `abbrev` 均计入 `module_syntax_tokens` 以防作弊。
2. **新鲜两段式内核审计、确定性步数采集与纯 Python 二进制解码（[export_reader.py](../maam/backends/antt/export_reader.py)、[audit.py](../maam/backends/antt/audit.py)、[exporter.py](../maam/backends/antt/exporter.py)）**：
   - 第一段调用 `antt report --no-cache <project_dir>` 获取结构化结论、洞统计、`trust.assumed`、`trust.on_trust_by_module`、`trust.native_extensions`、归一化 `kernel_build`（`src-<hash>`），以及逐模块确定性 `kernel_steps` 与 `elaboration_steps`（口径 `antt-steps-v1`，严格要求全库通过且每个自有模块 `reused_declarations == 0` 且 `elaborated_this_run == true`，否则步数一律记 `null`）。
   - 第二段仅在全库通过、0 洞、0 未登记公理且 0 `on_trust` 项时，在私有临时目录新鲜调用官方 `antt-export [--natives] -o <tmp> <src_dir>`，并由纯 Python 解码器完整解析 `"antt stored items 2"` 二进制流（`dag_measurement_basis = "antt-stored-items-2-dag-v1"`）。
   - **信任模型诚实性**：按 AnTT 官方 `docs/export-format.md`，二进制流中的 SHA-256 摘要校验单条消息编解码完整性，但不绑定名称与摘要配对或准入来源。因此 MAAM 仅信任本次运行亲自调用 `antt-export` 新鲜生成的文件，绝不把外部预导出的二进制当作审计证据。
3. **跨库挂载复用队列（[discovery.py](../maam/backends/antt/discovery.py)）**：
   - 通过 `antt-project.json` 的 `mounts` 实现完整 `CohortReuseBackend`（支持挂载别名映射、仓库内合法符号链接以及基线反挂载泄漏检查）。
   - 鉴于 `antt-export` 会裁剪下游库未触达的挂载包声明，`audit_cohort_package` 对共享包独立执行一次新鲜审计以提供无裁剪 `alpha_kernel_dag_nodes` 与 `kernel_steps`，同时为每个下游库精确记录其自有指标、内核实际触达的共享包闭包以及跨库封装保持率。

## 计量与投影规则

- **无原生 `Prop` 与基于封装-展开边界的宏挖掘**：AnTT 没有 `Prop` 与证明无关性。默认所有定义输出 `kind = "definition"`、`proposition = null`，可由 `--proposition NAME` 显式声明目标命题；未指定对照集时，`Calculator` 明确标记 `comparison_basis = "all_bodied_declarations_no_proposition_kind"`。在 `mine-macros` 中，针对 `proposition = null` 的封装声明（`is_sealed = true`），依据内核边界细分为：零签名消费者且零下游活跃 `CofSym` 展开消费者的 `eligible_opaque_sealed`（进入 $\Delta_{\text{inline}}$ 贪心宏挖掘，标注为 `opaque_sealed_macro`），以及被下游主体显式展开的 `open_unfolded_helper`（受保护不参与黑盒内联）。封装健康度指标 `sealed_encapsulation_retention_ratio` 按唯一跨声明边计数，并与透明 `abbrev` 边分离。
- **确定性 `(L, T_kernel)` 双账本帕累托比较与原生 TCB 守卫**：`pareto_compare_static_kernel` 在 `compute_deterministic = true` 时按 `(L_static, T_kernel)` 判定 `strictly_improved`、`tied`、`space_time_tradeoff`（含静默计算走私标记 `compressed_static_inflated_kernel`）或 `strictly_worse`，前端 `elaboration_steps` 独立作非门禁诊断；`native_extensions`、`compute_measurement_basis`、`measurement_basis` 或 `kernel_build` 任一不一致均直接拒收。
- **编译器生成项归并与保序防环**：封装定义（`M.f`、`M.f.@unfolding`、`M.@{f}`）及前置辅助项（`@where`、`@0`）严格按内核拓扑序号 `item.number` 归并至源声明 `M.f`；后置方程检查项 `@clauses` 单列于 `backend_telemetry.clause_check_dag_nodes`，避免跨互递归块引入伪环；`Prim.*` 与 7 条内核前奏项统一作为 `primitive` 边界。
- **`data` 声明派生项分离**：仅用户手写的 `formation_ty` + `ctor_ty` + HIT `faces` 计入 `signature_dag_nodes` 与主 `alpha_kernel_dag_nodes`；内核自动派生的 `elim_ty`、`ctor_tm` 与 `iota.lhs/rhs` 独立记录于 `derived_dag_nodes`。
- **仅作观测、不混入打分的遥测**：
  - `reaches_univalence`：立方单价性标签 `V`/`VIn`/`VProj`（tag 44/45/46）的传递可达性（不伪称为“必需单价性”）。
  - `unfolded_dependencies`：通过 `CofSym`（tag 53）与跨声明 `@unfolding` 引用直接观测的受控展开边界。

## `std` 标准库与多库挂载队列实测校准结果

1. **单库 `std` 校准（`85` 模块、`2,455` 条自有声明含 `9` 条提升为 `compiler_internal` 的 `@generated` 项 + `29` 条 `Prim.*` 边界 = `2,484` 语料节点，0 环、零自有声明伪原始边界泄漏）**：
   - **核验结论**：`verified_clean`（`antt report --no-cache` 耗时 `0.84s`，`antt-export` 耗时 `1.62s`；0 公理、0 原生扩展、0 洞）
   - **静态与计算双账本**：`module_syntax_tokens = 185,503`（`antt-syntax-v1`）、归并后 `alpha_kernel_dag_nodes = 275,264`（`antt-stored-items-2-dag-v1`）、独立计列的 `derived_dag_nodes = 3,426`、原始内核项总计 `354,389`；确定性步数 `kernel_steps = 199,086`（`1.07` 步/token）、`elaboration_steps = 1,237,227`（`antt-steps-v1`）。
   - **封装边界宏挖掘（零 `Prop` 标注）**：识别出 `647` 个 `eligible_opaque_sealed`、`53` 个 `open_unfolded_helper`、`158` 个隐式自动化/展开宏；检出 `219` 个显式 `opaque_sealed_macro`（4 序最小 Jaccard `0.9467`、均值 `0.9672`，头部宏包括 `std.Nat.le_antisymm`、`std.List.Base.Pairwise-cons`、`std.Sorted.ind`、`std.Mu.ind`）。唯一边封装保持率 `2,115 / 2,701 = 78.30%`（与 `8,305` 条透明 `abbrev` 边分离）。
   - **遥测验证**：`109 / 2,455` 条声明传递到达单价性 `V`；`429 / 2,455` 条声明存在显式展开。
2. **6 个真实挂载下游库队列校准（共享包 `std` + 下游库 `native`、`native-text`、`reals`、`reals-classical`、`solver`、`solver/examples`；`uniform_kernel_build = true`、`clean_kernel_axioms = true`、`compute_deterministic = true`）**：
   - **复用覆盖**：静态导入闭包使用 `60 / 85` 个 `std` 模块（利用率 `70.59%`，`57` 个被至少 2 个库共享），内核 DAG 实际触达 `31 / 85` 个 `std` 模块（`114,797` token、`159,463` DAG、`113,677` 内核步）。
   - **整包与去重账本（仅观测性分账，`causal_effect_established = false`）**：`whole_declared_package` = `185,503` token / `275,264` DAG / `199,086` 内核步；`joint_papers_only` = `384,124` token / `934,413` DAG / `3,167,840` 内核步；`joint_shared_once` = `523,183` token / `1,134,934` DAG / `3,312,239` 内核步；`shared_distribution_savings` = `620,440` token / `910,150` DAG / `635,720` 内核步。
   - **计算密度对比实证**：`std`（`1.07` 内核步/token）与 `solver`（`1.40` 步/token，`124,275 / 88,696`）对比调用求解器的 `solver/examples`（`55.19` 步/token，`1,473,575 / 26,700`），实证了计算反射如何在压缩静态代码的同时将开销集中到内核归约步数。
   - **跨库封装保持率（`paper → std`）**：`native` `91.18%`（`248/272`）、`native-text` `100%`（`33/33`）、`reals` `100%`（`24/24`）、`reals-classical` `100%`（`9/9`）、`solver` `100%`（`30/30`）。
   - **TCB 与公理分层**：`native`、`reals`、`reals-classical`、`solver`、`solver/examples` 启用 `native_extensions = ["nat"]`，`native-text` 启用 `["char", "nat", "string"]`（`uniform_native_extensions = false`）；`reals-classical` 额外引入基础公理 `Prim.Axiom.lem` 与 `Prim.Axiom.ac`。

## 延后事项

- 可选 `antt-core --kernel proved`（Aeneas 形式化验证慢内核）双内核交叉复核（需同时注明其一致性证明仅覆盖无公理核心规则）。
