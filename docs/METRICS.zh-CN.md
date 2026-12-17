# 指标与操作定义

[English](METRICS.md)

## 测量对象

MAAM 评价的对象是六元组 `(proposition, supplied proof, corpus, primitive boundary, representation, parameters)`，仅凭自然语言命题无法计算这些指标。

对于依赖图中的非原始节点 `u`，记 `w(u, v)` 为 `u` 的命题类型与证明体中引用 `v` 的总次数：

```math
U(u) = \sum_v w(u, v)\,U(v), \qquad U(g) = 1 \quad (g \text{ 为原始节点}).
```

分别对命题类型与证明体求和得到 `Us` 与 `Ub`。引用定理时会展开其类型与证明体的合计长度，符合论文图模型。该过程只做递归引用代换，不做 beta 归约、最优定义搜索或最短证明搜索。

- 通用 JSON 语料接口默认严格拒绝含环图（`condense_cycles=False`）；仅在显式传入 `--condense-cycles` 时执行 Tarjan SCC 收缩并记录 `scc_summary`。
- Lean 导出器（`maam/Export.lean`）默认跳过非 `safe` 声明（`info.isUnsafe || info.isPartial`，覆盖全部编译器 `*._unsafe_rec` 递归桩），依托 Lean 内核入库序天然保证 DAG 严格无环；用户手写的 `partial def`（`.opaqueInfo` 空壳）独立标记 `partial_def: true`，编译器生成的内部辅助定理（`_proof_1`、`match_1`、`eq_1`）标记 `compiler_internal: true`（保留在图中确保 `U`/`I1` 闭合传播，默认在具名定理排行榜中过滤）。
- 固定目标组合与跨论文复用账本默认采用**模块级 Lean 4 语法 token**（`module_lean_syntax_tokens`，剥离注释、docstring、空白与文件头 `import`，但完整计入 `variable`/`notation`/`macro`）与**严格 α-等价内核 DAG 节点数**（`alpha_kernel_dag_nodes`，透明跳过 `.mdata` 并归一化 binder 名）；旧 `zlib-9`/`bzip2-9` 字节指标仅作为 `--legacy-byte-metrics` 历史兼容选项保留。

## 论文指标（[ABFM §5](https://arxiv.org/html/2603.20396v1#S5)）

```math
T_0 = \frac{U_s + U_b}{W_s + W_b}, \qquad
I_0 = \frac{W_b}{W_s}, \qquad
I_{\mathrm{primitive}} = \frac{U_b}{U_s}.
```

- **长度口径（严守同量纲）**：`T0`、`I0`、`I1` 在 `references` 同单位口径下定义，保证展开量 `U` 与包装量 `W` 量纲一致。v2 导出额外单列经验斜率 `log2_U_per_source_token = log2(U) / declaration_tokens`（绝不与 `T0` 混称）；历史 `source_tokens` 语料仍兼容并显式给出混合量纲提示。
- **边界与空值**：原始边界节点约定 `Ws = Us = 1`、`Wb = Ub = 0`；无证明体的公理不视为已证定理；猜想的证明长度为 `null`，故 `T0`、`I0` 与综合分为 `null`（分母为零时亦然）；对 `partial_def = true` 的 `.opaqueInfo` 空壳（内核值仅为 `Inhabited.default`），策略膨胀比 $\rho_{\mathrm{elab}} = W_b^{\mathrm{dag}} / W_b^{\mathrm{tok}}$ 留空（`null`）。

## PageRank 与相对分

内在指标经对数归一化（最大值为零时取零；指标不完整或受 `sorry` 污染的节点不提供内在偏好）：

```math
\widetilde T(u) = \frac{\log(1 + T_0(u))}{\max_v \log(1 + T_0(v))}, \qquad
\widetilde I(u) = \frac{\log(1 + I_0(u))}{\max_v \log(1 + I_0(v))}.
```

```math
J_0(u) = \beta\,\widetilde T(u) + (1 - \beta)\,\widetilde I(u), \qquad
q(u) = (1 - \epsilon)\,\frac{J_0(u)}{\sum_v J_0(v)} + \frac{\epsilon}{N}.
```

若所有 `J0` 为零则均匀跳转，并以 `epsilon = 10^-12` 平滑。依赖边从使用者指向被使用者，转移概率与引用重数成比例，悬挂节点质量按 `q` 再分配：

```math
\pi(v) = (1 - \alpha)\,q(v)
+ \alpha \sum_{u:\,W(u) > 0} \pi(u)\,\frac{w(u, v)}{W(u)}
+ \alpha\,q(v) \sum_{u:\,W(u) = 0} \pi(u), \qquad I_1(v) = \pi(v).
```

默认参数 `alpha = 0.85`、`beta = 0.5` 为可调工程初值。输出包含迭代步数、平稳方程 L1 残差与总质量，未收敛时直接报错。

相对分 `score`（0–100）仅对指标完整、无 admission 污染且 `kind = theorem` 的节点计算，同分取平均秩（单元素对照组为 50）：

```math
\operatorname{score}(u) = 100\,\frac{\#\{v : I_1(v) < I_1(u)\} + \tfrac{1}{2}(\#\{v : I_1(v) = I_1(u)\} - 1)}{n - 1}.
```

综合分随语料、边界、证明改写与参数变化，不可跨语料直接比较。

## 证明效率（[BDF §3.4.1](https://arxiv.org/html/2604.06107v1#S3.SS4.SSS1)）

对显式给定的有限推理超图（公理集 `A`、命题长度 `l`、规则 `r => P`）：

```math
m_F(P) = \min\left(\{l(P) : P \in A\} \cup \left\{l(P) + \sum_{s \in r} m_F(s) : r \Rightarrow P\right\}\right), \qquad
E_F(P) = \frac{m_F(P)}{l(P)}.
```

没有公理或无前提规则支撑的循环无法自证（不可导出时返回 `null`）。该算法在给定的有限**树证明**空间求精确最小值（重复子证明重复计费），并非 DAG 共享子证明最优化或全局形式系统最小值，也不会自动混入 `score`。

## 实验性宏集挖掘与可因子化压缩债（`maam mine-macros`）

- **贪心候选宏集 $\hat M$**：最优宏集选择等价于 NP-hard 的最小文法问题。`maam/macro_mining.py` 计算启发式贪心候选集 $\hat M$ 并报告 4 种遍历序的 Jaccard 稳定度（`global_optimum_claimed: false`）。双策略内联启发式 $\Delta_{\mathrm{inline}}(v)$（取直接展开与逐调用者局部 `have` 复制的较小值）严格限定作用于证明体显式引用的 `open_intermediate` 定理，严禁作用于 `def`/`structure`/`inductive`、`root_target`/`statement_pinned` 契约以及 `@[simp]`/`instance`/`@[ext]`/`@[grind]` 等隐式自动化宏。
- **压缩债（可因子化冗余）**：以非原始复合子项的树/DAG 冗余比（`body_compound_tree_to_dag_log2`）、源码局部归一化 n-gram 重复度、死代码比例与未引用导入刻画压缩债，绝不误伤精妙短小的直接证明。

## 已知解释边界

- 静态指标不直接度量规格充分性、推广范围、AI 理解难度或未来复用价值。
- 依赖展开量不代表每次都需要重新学习全部前置理论；较长的模块化证明可能比更短的整体证明更易使用。
- 源码长度、内核证明项大小、引用树展开与共享声明账本属于不同成本模型，不可混淆。
- 冗长或较差的证明会抬高 `I0`；本工具不声称识别最优证明，启发式分位数仅作可检验研究信号，而非命题价值的概率。
