# MAAM 工程开发规范

- **交流语言**：使用简体中文与用户沟通，不使用中英双语对照格式。

- **项目结构与四管道解耦边界**：
  - 项目按四条独立管道解耦维护：① 语料图指标计算器（`maam/` Layer 1 语言无关数学核心）；② 独立零 `maam` 依赖 Skills（证明压缩与重构 `skills/compress-lean-proofs/`、双冲程数学理论发现与反重命名盲测闭环 `skills/discover-math-theory/`）；③ 只读多后端结构计量、归因与审计引擎（`maam/` Layer 2 协议评估层 + `maam/backends/{lean,antt}/` Layer 3 可插拔后端）；④ 外部求解/生成 Agent。
  - Layer 1（`common`、`corpus`、`numeric`、`monoids`、`pagerank`、`calculator`、`proofs`、`attribution`、`compression`）与 Layer 2（`backend`、`cohort`、`structural_cost`、`precompression`、`macro_mining`、`accounting`）全部模块不得直接导入具体后端（`maam.backends.lean` / `maam.backends.antt`），仅通过 `maam.backends.registry` 与分层协议（`SourceAnalysisBackend`、`KernelExportBackend`、`CohortReuseBackend`）调度。
  - 各后端之间（如 `antt` 与 `lean`）及全部现代评估层对隔离历史命名空间 `maam/legacy/`（`theory`、`migration`、`baseline`、`reuse`、`ablation`、`index`）保持零反向导入；禁止在 `maam/` 顶层保留无下游需求的兼容别名或双键名冗余；禁止将证明改写器、单一厂商 LLM API/计费包装或一次性试跑控制器重新耦合回 `maam/` 核心包。

- **口径隔离、双账本帕累托与 TCB 守卫**：
  - 统一使用语言无关指标名 `module_syntax_tokens`、`alpha_kernel_dag_nodes`、`kernel_steps`、`elaboration_steps` 与后端自有 `foundation_axioms`。
  - 每份结构账本必须附带显式 `measurement_basis`（如 `lean4-syntax-v1`、`antt-syntax-v1`、`lean4-expr-alpha-dag-v1`、`antt-stored-items-2-dag-v1`、`antt-steps-v1`）、`kernel_build` 与 `native_extensions`；跨后端、跨内核构建、跨计算口径或跨原生 TCB 扩展（如 `[]` 与 `["nat"]`）的比较一律由 `assert_compatible_measurements` 拒收。
  - 仅在 `compute_deterministic = true` 且存在确定性 `kernel_steps` 时启用 `(L, T_kernel)` 双账本帕累托比较（`pareto_compare_static_kernel`，显式识别 `compressed_static_inflated_kernel` 计算走私）；前端 `elaboration_steps` 仅作非门禁诊断；绝不为 Lean 4 伪造内核步数拆分，未提供确定性内核步数时诚实退化为 `static_only`。
  - 多实例算法与决策过程评估（`evaluate_algorithm_amortization`）须按整包计费一次评估 `(L, T_kernel)` 盈亏平衡点，并强制区分 `development` 与 `held_out` 分集以识别查表式过拟合。

- **后端专属契约（Lean 4 与 AnTT）**：
  - **Lean 4 后端（`maam/backends/lean/`）**：`MAAMSyntax.lean` 是共享词法与切片逻辑的唯一真源；修改后必须运行 `python3 scripts/sync_lean_shared.py --sync`，确保 `Export.lean` 与 `KernelAudit.lean` 与其逐字节同步。
  - **AnTT 后端（`maam/backends/antt/`）**：
    - 无原生 `Prop` 区分，统一使用三值 `proposition: true | false | null`，不得隐式伪造定理类型；`macro_mining` 依据内核封装/展开边界（`is_sealed` + `CofSym`）将非 `Prop` 封装声明划分为 `eligible_opaque_sealed`（可入 $\Delta_{\text{inline}}$ 贪心宏挖掘）与 `open_unfolded_helper`（受保护不参与黑盒证明体内联），封装健康度 `sealed_encapsulation_retention_ratio` 必须按唯一跨声明边计数且与透明 `abbrev` 边分离。
    - 仅接受本次运行新鲜调用官方 `antt`（`--no-cache`）与 `antt-export` 产生的导出文件，纯 Python 解码 `"antt stored items 2"`，不引入自定义 Rust 查询工具，不修改外部 `~/Source/rattle/` 源码；只要存在任意模块含洞、未接受公理、导出失败或 `reused_declarations != 0`，对应 DAG 或确定性步数必须记为 `null`。
    - 跨库复用队列（`CohortReuseBackend`）通过 `antt-project.json` 的 `mounts` 解析挂载关系，须通过 `audit_cohort_package` 对共享包单独执行一次无裁剪审计（防止下游 `antt-export` 裁剪低估包 DAG），且基线必须拦截直接与传递 `mounts` 泄漏。

- **计量诚实性、数据指纹与演进边界**：
  - 完整保留失败与中断尝试；候选理论包与共享辅助模块按整包计费一次；未知、含洞、未核验或被缓存污染的指标一律保持 `null`，严禁记为零，不得宣称已找到全局最短证明。
  - 冻结的实验输入、候选包版本及带指纹的归档证据不可原地修改；修改候选包须新增版本。
  - 审计与复核严格校验输入数据 SHA-256 指纹与内核等价性（如 `maam.common.data_fingerprints_match`），不得新增阻塞代码迭代的运行期脚本自哈希硬锁；工具版本号与源码哈希仅作溯源记录。
  - `skills/evaluate-theory-package/SKILL.md` 受既有迁移协议指纹校验，修改前须明确确认。

- **分支分层、证据归档与 Release 策略**：
  - `main` 分支仅保留工程源码、独立 Skills、核心中英文档及 CI 必需的最小活跃夹具（`examples/`、活跃 `experiments/*` 套件、小型官方向量夹具 `tests/fixtures/` 与确定性回归基线），不得向 `main` 提交大体积原始实验日志、临时构建产物或重型历史证据包。
  - `archive/experiments` 分支永久保存全部历史冻结实验定义（`experiments/`）、完整原始验证结果（`results/`）与语料分析报告（`reports/`），遵循只追加、不原地篡改原则；解耦前完整代码基线保留在 `v0.1.0` 标签。
  - `data/` 目录仅用于本地临时运行产物，保持 `.gitignore` 忽略，不提交远端。
  - GitHub Release 仅附带经验证的运行结果归档包与由 `scripts/generate_release_charts.py` 基于真实 JSON 生成的可视化图表。

- **文档规范与验证要求**：
  - 核心文档按中英文分文件维护（英文 `*.md`，简体中文 `*.zh-CN.md`），并在文件顶部互相链接；历史实验文档保留在 `docs/archive/`，不随意改动。
  - 文档与汇报中明确区分已实现的控制、已观测到的证据与未完成的研究目标；发布图表前须检查视觉排版无重叠与裁切。
  - 代码改动后必须执行对应验证并确认全部通过：`python3 scripts/sync_lean_shared.py --check`、`python3 scripts/verify_results.py` 与 `python3 -m unittest discover -s tests -v`（改动仅涉局部时先跑定向 `unittest`，合并/提交前跑全量回归）。
