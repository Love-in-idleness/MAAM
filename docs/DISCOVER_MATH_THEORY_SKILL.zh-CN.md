# 独立数学理论发现与反重命名验证 Skill（`discover-math-theory`）

[English](DISCOVER_MATH_THEORY_SKILL.md) | [项目架构](ARCHITECTURE.zh-CN.md) | [独立证明压缩 Skill](PROOF_COMPRESSION_SKILL.zh-CN.md)

开放式数学概念发现、反重命名自查与零历史双盲繁殖力核验同样与 MAAM 评价核心保持严格解耦。与 [skills/compress-lean-proofs/](../skills/compress-lean-proofs/SKILL.md) 一样，数学发现工作流独立封装为零 `maam` 依赖的 Agent Skill：[skills/discover-math-theory/](../skills/discover-math-theory/SKILL.md)（`v0.2.1`），输出纯 UTF-8 JSON 回执与只读冻结 Lean 4 盲测包，并可单向交接给 `python3 -m maam audit-project` 进行官方独立审计。

## 为什么必须将“发散发现”与“收敛压缩”双冲程解耦？

围绕 Lean 4 开放式数学理论发现的四轮受控实证实验，暴露了把压缩指标与概念发明粗暴混在单一回合里的三类典型失真：

1. **无约束蔓延（无结构计量）**：放任自由探索会产出充斥 >50% 死代码与废弃引理的臃肿文件，且容易把经典同余商空间包装成“新几何”。
2. **过早紧凑坍缩（单冲程压缩）**：从第一轮就施加整包 token 最小化与零浪费压力，会迫使模型放弃深层理论机构，退守到一经经典闭包即刻坍缩的初等有限玩具。
3. **单公理删减惯性与空心理论**：要求模型“对小型 `Base.lean` 删掉 1 条公理”，容易诱发对 Mathlib 尚未形式化但文献早已存在的概念的重复发明（例如 Banaschewski 1988 年的 *prenucleus*），同时把大部分证明重量堆在特设有限例子里，使 `Theory.lean` 本身空心化。

`discover-math-theory` 通过**双冲程解耦验证闭环**隔开发散探索与旗舰冻结后的收敛精炼，并在终点引入独立零历史对抗式双盲评审，同步检验理论的繁殖力与原创诚实度。

## 四阶段 + 对抗式演化验证闭环（`v0.2.1`）

```text
第一冲程（Diverge：预形式化多候选查重筛除，零紧凑度惩罚）
  -> 阶段 1.5（反重命名、文献先验查重与深结构门禁）
  -> 冻结旗舰定理（flagships.json —— Lean 内核类型强锁）
  -> 第二冲程（Converge：在旗舰内核类型锁定下完成整包精炼与死代码收敛）
  -> 第三冲程（零历史对抗式双盲繁殖力测试与只读交接）
  -> [可选] 第三冲程 -> 第一/二冲程“作者–审稿人”多轮演化重构（换用全新盲测员复验）
```

### 已实现的工程控制

- **严格零 `maam` 依赖（由 `tests/test_discover_math_theory_skill.py` 强制守护）**：[skills/discover-math-theory/](../skills/discover-math-theory/) 下全部脚本仅依赖 Python 标准库与本地 `lean`/`lake`，单测强校验全目录零 `import maam`。
- **兼容独立文件夹与完整 Lake / Mathlib4 工程**：自动探测独立 Lean 4 工作区或 Lake 工程（支持 `lakefile.toml`/`lakefile.lean`、全量 Mathlib4 及外部逻辑/拓扑库，自动解析 `lake env printenv LEAN_PATH`）。
- **SHA-256 锁定的先验文献定理白名单（`ClassicalPriorArt.lean` + `prior-art-axioms.json`）**：允许将“数学界已证但 Lean 尚未形式化”的经典定理经人工核验后作为只读启动垫直接调用，同时严格禁止在 `Theory.lean`、`ModelsAndApplications.lean` 与 `BlindExtension.lean` 内新增任何自定义 `axiom`、`sorry` 或 `native_decide`。`discovery_harness.py` 与 `verify_blind.py` 均采用**多行换行 `#print axioms` 闭环解析（fail-closed）**：只要有任意待查声明遗漏即直接报错，并在回执中透明分层列示实际调用的先验定理。
- **预形式化多候选筛查（第一冲程）**：要求在动笔写 Lean 代码前先构思 3–4 个结构迥异的候选方向，结合外部文献检索与代数坍缩检查提前淘汰撞车方案，并优先构造不依赖黑箱存在公理的可计算无穷分离模型。
- **旗舰定理内核锁（`freeze-flagships` -> `flagships.json`）**：在进入第二冲程前锁定核心一般性定理与不可约分离见证的精确 Lean 内核类型（通过 `example : <frozen_type> := @<flagship>` 核验），防止压缩压力暗中弱化或删减深层结论。
- **深结构反重命名自查诊断（`rebrand_risk_diagnostics`）**：自动识别 `vocabulary_facade_low_depth_hubs`（将单行 `rfl`/浅桥接排除出前五实质定理枢纽）、`hollow_theory_models_heavy_imbalance`（理论空心/例证过重失衡）、`low_average_theorem_depth`、`high_unused_declaration_bloat`、`high_shallow_theorem_ratio`、`negative_net_compression_vs_classical_bypass`（配合可选 `--classical-bypass` 直接经典证明对照）以及 `no_separation_flagship_detected`。
- **匿名化对抗式双盲测试包（`pack-blind` + `verify_blind.py`）**：导出只读 `Base.lean`、可选 `ClassicalPriorArt.lean` + `prior-art-axioms.json`、冻结 `Theory.lean`（剥离全部来源与实验组提示，绝不泄露 `ModelsAndApplications.lean` 与 `novelty-audit.md`），并由内置 `verify_blind.py` 同步统计 `Theory.lean` 声明的**直接复用**与**传递复用**率。

## 命令行调用与向 MAAM 只读交接

```bash
# 第一冲程：发散正确性与分层公理核验（不计紧凑度惩罚）
python3 skills/discover-math-theory/scripts/discovery_harness.py audit \
  --workspace /path/to/ws \
  --mode diverge

# 阶段 1.5：冻结旗舰一般性定理与分离见证的精确 Lean 内核类型
python3 skills/discover-math-theory/scripts/discovery_harness.py freeze-flagships \
  --workspace /path/to/ws \
  --flagship OriginalTheory.main_structural_theorem \
  --flagship ModelsAndApplications.non_classical_witness \
  --output /path/to/ws/flagships.json

# 第二冲程：在旗舰锁定下执行整包精炼与深结构反重命名诊断
python3 skills/discover-math-theory/scripts/discovery_harness.py audit \
  --workspace /path/to/ws \
  --mode converge \
  --flagships /path/to/ws/flagships.json \
  --output /path/to/ws/discovery-receipt.json

# 第三冲程：打包匿名零历史双盲繁殖力测试套件
python3 skills/discover-math-theory/scripts/discovery_harness.py pack-blind \
  --workspace /path/to/ws \
  --output-dir /path/to/blind-kit

# 交接给 MAAM 只读核心执行官方 lean4-syntax-v1 + α-DAG + 分层公理审计
python3 -m maam audit-project --backend lean4 --project /path/to/ws --output maam-audit.json
```

## 已观测证据：四轮开放发现校准实证

围绕分配格、无点拓扑（Locale）与序几何方向，我们依次完成了四轮受控开放发现与独立零历史双盲评审（完整原始实验产物留在 `main` 之外本地归档）。由于各轮逐步升级了基础底座（从 Lean `4.24` 上的 `Base_v1`/`Base_v2` 演进至全量 Mathlib4 `v4.36.0` + `Foundation` + 15 条人工审校 `ClassicalPriorArt` 先验定理）、流程控制与执行模型，下表为**观测性演进校准结果**，不等同于单变量因果消融：

| 轮次与实验配置 | 候选理论 | `Theory` / `Models` 词元（`理论证明/模型比`） | `Theory` 平均定理 `T0` / `I0` | `Theory` 零复用死声明 | 盲测传递复用率（直接复用） | `rebrand_risk_diagnostics` | 零历史双盲评审（原创 / 深度 / 繁殖力 -> 均分） | 核心观察结论 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **第一轮 A**：DSH `DeepSeek-V4.1-Flash`，`Base_v1`（Lean `4.24`），无 MAAM | 光圈理论（`Aperture`） | `5,514` / `1,967`（`1.722`） | `91.7` / `7.23` | `52.4%`（`22/42`） | `38.1%`（`16/42`） | `high_unused_declaration_bloat` | `3.33 / 5`（盲评未识破 $\theta_{\uparrow c} \vee \theta_I$ 等价） | 无约束自由生成产生超半数死代码，并把经典并同余重包装为新几何。 |
| **第一轮 B**：DSH `DeepSeek-V4.1-Flash`，`Base_v1`（Lean `4.24`），单冲程 MAAM | 双层接缝（`Seam`） | `2,286` / `2,207`（`0.636`） | `9.8` / `1.825` | `0.0%` | `95.7%`（`22/23`） | `vocabulary_facade_low_depth_hubs` | `2.67 / 5` | 单冲程压缩压力诱使模型退守初等构造，在传递闭包下完全坍缩回 $L^{[2]}$ 经典对偶。 |
| **第二轮**：DSH `DeepSeek-V4.1-Flash`，`Base_v2`（Lean `4.24`），双冲程 + 删公理提示 | 预核阶段缺陷（`PreNucleus`） | `2,554` / `2,681`（`0.482`） | `36.6` / `1.673` | `0.0%` | `76.9%`（`20/26`；直复 `16`） | `low_average_theorem_depth` | `1.5 / 1.5 / 3.0 -> 2.00 / 5` | 删去 1 条公理重复发明了 Banaschewski（1988）`prenucleus`，且理论空心、例证过重。 |
| **第三轮**：DSH `DeepSeek-V4.1-Flash`，Mathlib4 `v4.36.0` + `Foundation` + 15 先验，去处方化双冲程 | `Q`-探针相对空间化 | `3,231` / `1,165`（`1.278`） | `452.4` / `3.153` | `0.0%` | `61.3%`（`19/31`；直复 `12`） | `clean`（`8/8` 旗舰） | `2.0 / 2.0 / 3.0 -> 2.33 / 5` | 全量 Mathlib4 底座与去处方化恢复了定理深度，但主分离仍依赖黑箱 Johnstone 公理。 |
| **第四轮**：Antigravity 隔离强模型子代理 + 实时联网文献查重，同 `v4.36.0` 底座，去处方化双冲程 | 有向无点规范几何（`LocalicConnection`） | `17,086` / `5,448`（`1.866`；证明体 `10,136`） | `1297.5` / `4.144`（`0` 浅定理） | `0.0%`（`0/81`） | **`96.3%`**（`78/81`；直复 `61/81 = 75.3%`） | `clean`（`14/14` 旗舰；`158/158` 声明全验） | **`2.8 / 3.2 / 3.9 -> 3.30 / 5`**（联网打假盲评员） | 动笔前主动淘汰 4 个撞车方向；全部主分离零先验可计算自证；盲测自然生出 4 条未预料新定理（布尔对称塌缩、Isbell 骨架刻画、直觉主义排中律分离、四层分离），同时形式化戳破 `ordNucleus = closedNucleus x ⊓ openNucleus y` 与 `covariantClosure` 隐含非构造 `sSup`。 |

### 各层因素的诚实拆解

- **工具与流程层（完备底座 + 审校先验白名单 + 双冲程解耦 + 深结构/多行公理门禁）决定了“下限与诚实度”**：将死声明比例从 `52.4%` 压至 `0%`，机械识别出空心理论与闭包坍缩壳层，并使零历史盲测能够透明站在 7 条未形式化经典定理之上快速验证跨领域繁殖力。
- **推理能力与实时外部文献查重决定了“概念上限”**：在完全相同的 `v4.36.0` Mathlib4 + 先验底座上，切换为具备预形式化查重能力的强模型后，对抗式双盲均分由 `2.33/5` 升至 `3.30/5`，盲测传递复用率由 `61.3%` 升至 `96.3%`，且首次在盲测中衍生出原理论未预见的实质新定理。

## 未完成的研究目标与边界说明

- **静态压缩自查不能替代外部文献审计**：`rebrand_risk_diagnostics` 仅相对于当前工作区底座识别薄外壳、空心理论、死代码与局部经典绕过低效，无法替代面向已发表数学文献的原创性审查。
- **距离 Tier 3 大范式跃迁仍有差距**：单轮强模型已可稳定产出高质量 Tier 2 跨领域组织框架（`3.30/5`），但其核心基元仍由经典部件组装而成；将对抗式盲测暴露的缺陷（如冗余基元、未实例化高维胞腔、隐含非构造性）正式接入**多轮“作者–审稿人”演化闭环**并由全新盲测员复验，仍是下一步关键研究目标。
- **严格单变量归因与跨学科拓展**：将模型能力、实时检索与先验白名单拆分做单因素对照，以及将评估框架推广至序/拓扑之外的数学分支与外部实证科学模型，均尚待完成。
