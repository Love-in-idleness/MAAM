# AnTT 后端技术说明

[English](ANTT_BACKEND.md) | [架构说明](ARCHITECTURE.zh-CN.md) | [首页](../README.zh-CN.md)

AnTT 后端（[maam/backends/antt/](../maam/backends/antt/)）将 MAAM 接入 **AnTT**（立方依赖类型论证明助手，不耦合 Rattle 系统编译器与底层硬件模型），且**零自定义 Rust 工具**。

## 设计与官方工具链管线

1. **静态分析（[tokenizer.py](../maam/backends/antt/tokenizer.py)、[project.py](../maam/backends/antt/project.py)）**：
   - 解析 `antt-project.json`（`name`、`src`、`mounts`、`native-extensions`、`axioms`），沿 `<src>/Lib.antt` 的 `mod` / `pub mod` 树展开模块（保留逻辑路径，兼容 `lib/src/*.antt` 指向 `third_party/` 的合法符号链接）。
   - 在 `antt-syntax-v1` 口径下切分源码：剥离 `--` 行注释与嵌套 `{- ... -}` 块注释（含 `{-# ... #-}`），**绝不剥离证明洞**（`{! ... !}`、`?`、`?name`）；仅剥离不产生内核项的裸模块头（无参 `[pub] mod Name`、无参 `use`、无参 `from ... use`），而带参 `mod ... where`、带参应用式 `use`/`from`、记录值展开 `open t use`、`infix*`、`unfolding`、`ruleset`、`instances`、`instance` 与 `abbrev` 均计入 `module_syntax_tokens` 以防作弊。
2. **新鲜两段式内核审计与纯 Python 二进制解码（[export_reader.py](../maam/backends/antt/export_reader.py)、[audit.py](../maam/backends/antt/audit.py)、[exporter.py](../maam/backends/antt/exporter.py)）**：
   - 第一段调用 `antt report --no-cache <project_dir>` 获取结构化结论、洞统计、`trust.assumed`、`trust.on_trust_by_module`、`trust.native_extensions` 以及归一化 `kernel_build`（`src-<hash>`）。
   - 第二段仅在全库通过、0 洞、0 未登记公理且 0 `on_trust` 项时，在私有临时目录新鲜调用官方 `antt-export [--natives] -o <tmp> <src_dir>`，并由纯 Python 解码器完整解析 `"antt stored items 2"` 二进制流（`dag_measurement_basis = "antt-stored-items-2-dag-v1"`）。
   - **信任模型诚实性**：按 AnTT 官方 `docs/export-format.md`，二进制流中的 SHA-256 摘要校验单条消息编解码完整性，但不绑定名称与摘要配对或准入来源。因此 MAAM 仅信任本次运行亲自调用 `antt-export` 新鲜生成的文件，绝不把外部预导出的二进制当作审计证据。

## 计量与投影规则

- **无原生 `Prop` 的处理**：AnTT 没有 `Prop` 与证明无关性。默认所有定义输出 `kind = "definition"`、`proposition = null`，可由 `--proposition NAME` 显式声明目标命题；未指定对照集时，`Calculator` 明确标记 `comparison_basis = "all_bodied_declarations_no_proposition_kind"`，`mine-macros` 则自动保护 `proposition = null` 的定义不参与证明体内联。
- **编译器生成项归并与保序防环**：封装定义（`M.f`、`M.f.@unfolding`、`M.@{f}`）及前置辅助项（`@where`、`@0`）严格按内核拓扑序号 `item.number` 归并至源声明 `M.f`；后置方程检查项 `@clauses` 单列于 `backend_telemetry.clause_check_dag_nodes`，避免跨互递归块引入伪环；`Prim.*` 与 7 条内核前奏项统一作为 `primitive` 边界。
- **`data` 声明派生项分离**：仅用户手写的 `formation_ty` + `ctor_ty` + HIT `faces` 计入 `signature_dag_nodes` 与主 `alpha_kernel_dag_nodes`；内核自动派生的 `elim_ty`、`ctor_tm` 与 `iota.lhs/rhs` 独立记录于 `derived_dag_nodes`。
- **仅作观测、不混入打分的遥测**：
  - `reaches_univalence`：立方单价性标签 `V`/`VIn`/`VProj`（tag 44/45/46）的传递可达性（不伪称为“必需单价性”）。
  - `unfolded_dependencies`：通过 `CofSym`（tag 53）与跨声明 `@unfolding` 引用直接观测的受控展开边界。

## `std` 标准库实测校准结果

在本地完整 AnTT `std` 库（`85` 模块、`2,455` 条自有声明含 `9` 条提升为 `compiler_internal` 的 `@generated` 项 + `29` 条 `Prim.*` 边界 = `2,484` 语料节点，0 环、零自有声明伪原始边界泄漏）上的实测结果：

- **核验结论**：`verified_clean`（`antt report --no-cache` 耗时 `0.84s`，`antt-export` 耗时 `1.62s`；0 公理、0 原生扩展、0 洞）
- **结构账本**：`module_syntax_tokens = 185,503`（`antt-syntax-v1`）、归并后 `alpha_kernel_dag_nodes = 275,264`（`antt-stored-items-2-dag-v1`）、分离出的 `derived_dag_nodes = 3,426`、原始内核项总计 `354,389`
- **遥测验证**：`109 / 2,455` 条声明传递到达单价性 `V`；`429 / 2,455` 条声明存在显式展开（如 `std.HProp.collapse` 展开 `std.HProp.to_iff`，`std.HProp.collapse-const` 展开 `std.HProp.collapse`，`std.Mu.out-roll` 展开 `std.Mu.out` 与 `std.Mu.roll`）；`mine-macros` 检出 `109` 条隐式自动化/展开宏（`instance`/`abbrev`/`ruleset`/`instances`）。

## 延后事项

- AnTT 跨论文/多库复用队列（基于 `mounts` 的 `CohortReuseBackend` 实现）。
- 可选 `antt-core --kernel proved`（Aeneas 形式化验证慢内核）双内核交叉复核（需同时注明其一致性证明仅覆盖无公理核心规则）。
