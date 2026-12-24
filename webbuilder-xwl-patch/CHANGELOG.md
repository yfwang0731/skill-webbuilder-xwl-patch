# Changelog

`webbuilder-xwl-patch` 的全部重要变更。格式参考 [Keep a Changelog 1.1.0](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号**参考** [语义化版本 2.0.0](https://semver.org/lang/zh-CN/)。**按时间倒序**，日期为 `YYYY-MM-DD`。

>
> **关于本文件里的数字**：凡标「实测 / 复算」的，都是把工具跑在样本工程（`wb/` 下 2777 个 `.xwl`）
> 上得到的，可用 `scripts/selftest.py` 与 `scripts/xwl.py` 的各子命令复现。
> 「回放校验」指**把算法跑在既有文件上比对字节**，与某一次编辑的结果无关。
>
> **规模数的口径**：主口径 ＝ **8 个 wb 根 `modules/**`、排除 `target/`**；精确值、复算命令与语料快照指纹见
> `references/measured-data-skeleton.md` 第十节（**2026-10-19 复采**）。正文里的规模数分三类、**都不回改**：
> ① 同口径的**时点序列** `24957` → `24986` → `25161`；② 已认定**错误**的 `25250`（复算应为 `24957`）；③ 另一口径 `25 077 页`（**页数**、剪枝口径）。⛔ 别把三类当成"同一统计的多个版本"。

---

## [2.0.1] - 2026-12-24

结构守卫与文档指针收口（patch）：无新子命令或参数，对外能力、判定、退出码与文件副作用不变。

- 开发自检文档层接入 `tests/structure_guard.py` 静态结构守卫，在函数体量检查中执行包结构与模块约束检查，加载或执行异常显式判红。
- `contracts/registry.json` 的自检块注册源指针从 `skill/scripts/selftest.py:_blocks` 同步为 `skill/tests/runner/blocks.py:BLOCK_IDS`。
- 修正 `references/distribution.md`、`references/measured-data-criteria.md` 与 `references/workflow-notes-guards-maintenance.md` 3 份文档，统一安装布局、完整性检查、压平判据样本指针与数字扫描入口清单以匹配 `scripts/wb_xwl/` 包结构及拆分后的自检套件路径。
- 随本版一并提交 `CHANGELOG.md` 既有的滚动归档清理（已迁出 `1.9.1`–`1.8.4` 共 5 段，活层不回流旧段）。

## [2.0.0] - 2026-12-23

模块拆分与命令统一（major）：完成运行时与自测解耦，统一 15 个命令与自测入口的参数规则、互斥校验和错误退出码。外部入口路径 `scripts/xwl.py` 与纯标准库运行方式保持不变。

**破坏性变更与升级迁移**：

- `scripts/xwl.py` 变为薄启动器，内部实现移至同级 `scripts/wb_xwl/` 包且不再从入口转导内部函数。直接 `import xwl` 调用内部函数的 Python 脚本请改为从 `wb_xwl.<module>` 显式导入（启动时缺失 `wb_xwl/__init__.py` 会报安装不完整并返回 `rc=2`）。
- 全局关闭长选项缩写（`allow_abbrev=False`）。例如 `paths p.xwl --j` 请改为 `paths p.xwl --json`。
- `check <file> --strict` 已移除（返回 `rc=2` 并提示替代写法），请改为 `check <file> --slot-check error`。
- `folders <file> --register NAME` 已收紧为无值开关，请改为 `folders <file> --register`。
- `new OUT --from-json SRC` 与 `--kind`、`--title`、`--roles` 互斥，且 `--force` 拒绝覆盖模板自身；用模板时只传 `--from-json`。
- `edit` 的 `--expect` 限制为正整数且 `--old-file` 不得为空（`--new-file` 可为空）。
- `expand --out DEST` 另存仅允许新目标，且不接受 `--backup`（原地覆盖支持 `--backup` 并统一复用 `_rotate_bak`）；`--dry-run --backup` 只展示备份计划而不创建或轮换 `.bak`。
- `itemids --suggest` 无建议时 `stdout` 仅输出 `[]`，说明文案移至 `stderr`；`--name` 与 `--suggest` 互斥，`--fix` 依赖 `--suggest`，`--dups-only` 仅用于文本分组报告。
- `params --list-fields` 与页面文件及 `--module-root`/`--upstream`/`--strict` 互斥；显式指定的 `--controls` 不可读时返回 `rc=2`（不再静默回退返回 0）。
- `schema` 中具体类型、`--list`、`--tree` 三选一互斥；`--skeleton` 和 `--observed` 仅用于具体类型。
- `patch --ops` 与 `new --from-json` 读取时拒绝重复 JSON 键（`rc=2` 并指出文件及重复键名；`--ops` 同时支持数组和单个操作对象）；`create` 字段仅接受布尔值。
- 开发自测移除 `--profile` 与 `--write-baselines`：完整门禁改为 `python scripts/selftest.py --require-all`，基线维护改为独立脚本 `python tests/write_baselines.py`（加 `--write` 才实际写入）。`--list-blocks`/`--only`/`--fast` 互斥，`--jobs` 限正整数，人工 `--only BLOCK --result FILE` 仅额外导出 JSON 而不再改变基线检查与退出码（内部 worker 走隐藏 `--worker` 标记）。

**主要内部整理**：

- `scripts/wb_xwl/` 按职责拆为 21 个功能模块（加 `__init__.py` 共 22 个 `.py` 文件：`cli`/`options`/`files`/`codec`/`tree`/`controls`/`js`/`style`/`slots`/`itemids`/`check`/`writing`/`patch`/`editing`/`folders`/`diffguard`/`sqlrefs`/`inspect_fields`/`beforeload`/`requests_xwl`/`params`），`cli.py` 在分发阶段按需懒加载命令模块，并把 `params.py` 的 `cmd_params` 拆为独立职责函数。
- `scripts/xwl.py` 保留 `BrokenPipeError` 保护（下游提前关闭管道时按 `0` 退出），选中命令子模块缺失时报安装不完整并返回 `rc=2`（不回退外部副本）。
- 开发自测拆出 `tests/runner/`（`blocks.py`/`reporting.py`/`execution.py`）、`tests/support/`（`runtime.py`/`guards.py`/`fixtures.py`）与 `tests/selftest_suites/docs_suite.py`，全部 12 个既有套件去除反向加载与 `globals()` 复制，文档守卫与 `@_cap` 改为纯静态扫描。
- `tests/task_acceptance_fixtures/sample-task-data/` 新增可跟踪脱敏夹具 JSON，`contract_validator.py` 改从真实 `build_parser()` 与显式 `BLOCK_IDS` 读权威集合，空集合/缺件显式判红。

**回归修复**：

- `release/scripts/release.py` 收紧无 Git 依赖正则，不再仅凭 `$rc -eq 1` 误跳过普通退出码断言。
- `tools/testing/injection/injection-cases/b1-baseline-off-verbatim.json` 改用 `{WS}`/`{REPO}` 占位符，由 `inject_runner.py` 指向当前工作区比较器与被注入副本。

---

## [1.12.1] - 2026-12-23

写前可读性门禁默认收紧（patch）：`patch` 与 `new` 的 `--style-check` 默认由 `warn` 改为 `error`，净新增可读性违规在写盘前拒绝（`rc=1`、目标与 `.bak` 不动）；`edit` 保持默认 `warn`，`check` 保持按需启用且不计入十项。

**升级须知**：旧自动化脚本如需维持仅告警，必须显式加 `--style-check warn`；需要跳过扫描加 `--style-check off`。`edit` 默认 `warn` 不变。

- `patch`（含 `set` 与 `strReplace`）与 `new`（含 `--from-json`）无开关调用默认 `error` 拒写净新增可读性违规，目标与 `.bak` 字节不动；显式 `--style-check warn` 放行写盘并告警，`--style-check off` 跳过扫描并留 `[note]`。
- `_style_gate` 汇总行按 `mode` 区分提示：`warn` 档提示 `--style-check error`，`error` 档提示逃生开关 `--style-check warn`，消除已拒写时文案自相矛盾。
- 自检补齐无开关 CLI `patch`（含 `strReplace`）与 `new --from-json` 默认拒写、显式 `warn`/`off` 放行与 `edit` 默认 `warn` 反向守护；`--help` 行数实测无变化。

## [1.12.0] - 2026-12-23

编辑与命令行摩擦治理（minor）：新增 `strReplace` 局部字符串替换 op、`schema` 自动探测 `controls.json`、`paths --json` 与更精确的路径/缺键报错；单文件既有行为与冻结基线兼容。

- `patch` 新增 `strReplace`：对已存在的字符串字段做非重叠局部替换；`old` 非空、`new` 可为 `""`、`expect` 默认 `1`（正整数或 `"all"`），`old==new` 幂等；精确匹配不做隐式换行改写，归一后可命中会在报错中提示换行差异。
- `schema` 的 `--controls` 可省略：从当前目录向上与向下有限探测，目录遍历预算 2,000、深度 5；命中唯一一份时提示走 stderr，多 webapp 冲突或超预算返回 `rc=2` 并提示显式指定；`--observed` 缺省推导仅在可确认语料根时生效。
- `paths` 新增 `--json`：输出 `file` 与 `items`，每项含字段类别、类型、itemId、长度、原路径、唯一时的 `@` 路径、重名计数与预览；无可编辑字段时仍输出合法 JSON 并保持 `rc=1`。
- `patch` 的路径解析与缺必填字段（`value` / `old` / `new`）统一为中文模板报错：指出失败段、段值与容器类型，保留 `@itemId` 重名候选清单与改名建议，不冒裸异常类名。
- 文档补充 PowerShell 单行调用范式与 `strReplace` / `edit` 职责边界；新增扫描 `SKILL.md` 围栏块内 PowerShell 反引号续行的静态断言。
- 自检并行派发（`--jobs>1`）汇总 worker 的块内断言失败：任一失败时父进程逐条打印 `[FAIL]` 并返回 `rc=1`，不再输出裸 `=== selftest ALL OK`；`--require-all` 保持块内断言失败优先于协议错的退出码语义。

## [1.11.0] - 2026-12-22

增加代码可读性检查，报告单行多语句、压缩行、单行复杂 SQL 和无花括号分支。写入命令按字段比较净新增违规，检查命令支持按需扫描。

`patch`、`new`、`edit` 默认提示本次新增的可读性问题，`error` 拒写，`off` 跳过并留痕；`check` 按需使用 `warn` 或 `error`。

## [1.10.3] - 2026-12-02

XWL 字符串内裸控制字符解析修复（patch）：无新子命令或参数。

- `check` 的 ④ 在续行换算后检查第一个实际对象，字符串内裸 **CR / LF / CRLF / NUL** 从
  `warn / rc=0` 改为解析失败 `rc=1`，诊断包含控制字符类型、**续行换算后的规范化坐标**和修复动作。
- `edit` 的预演与实写候选共用同一公共判定。候选含裸控制字符时 `rc=2`，拒绝发生在备份轮换和写入之前，
  目标、已有 `.bak` 与轮换副本均保持原字节。
- 裸 Tab、JSON 转义、合法反斜杠续行、尾随逗号、宽容键值，以及合法首对象后的忽略尾部保持不变。
- **修复方法**：删除字符串内的多余空行；要保留换行时，在每行末写反斜杠续行，或改用
  `\n` / `\r` / `\u0000` 转义。已有坏源仍可用 `edit` 修复。

## [1.10.2] - 2026-11-26

交付收口（patch）：**变 1 处**。`patch` 与 `new --from-json` 的 `--slot-check` 默认由 `warn` 改为 `error`，要保留旧行为加 `--slot-check warn`。只覆盖这两条写前检查，不覆盖 `edit` / `expand`，`check` ⑪ 不变。
- 随包样板 `ops-set-store-url.json` 的 Grid 直接 store 使用槽位名 `store`，空页样板在默认 `error` 下仍可跑通。
- 记录坐标键不足以按上下文收窄 ⑨，`checkOnly` 没有注册定义，设计器落点仍待项目侧核对。不改 ⑨ 检查器。
- 说明新文件用 `new` 与生成后的结构校验；无基线时 `diffguard` 给出跳过提示。
- 说明 SQL 整行删改走 `patch` 改 `configs.sql`，`edit` 不提供续行开关。
- 说明 `patch` 预演的大 diff 先区分对象树变更与格式重排。
- 清单补页面交付闭环，复用既有 `folders` 条件；部署、菜单和数据库仍由项目侧处理。
- 补直接父级断言与 `dump` 对照，以及 `insertKey` 定点插入和相邻键复核。
- 补工程外逐字节快照、事件与父级寻址、执行入口记录，以及「路径 + 问题种类」对照。

## [1.10.1] - 2026-11-25

页面运行与 SQL 交付指引（patch）：**无对外能力变化**。无新子命令、新参数、判定、退出码或文件副作用。

- 补充空字符串 `text` / `value` 进入 `ExtControl.processConfigs` 与 `charAt(0)` 路径的风险、静态 `check` 的证据边界和正常对照。
- 补充窗口 `app._X` 模板键、`initialize` / `finalize` 时序、改名或删除后的 `app.X` / `app._X` / `app.get()` / `app["X"]` 引用复核。
- 补充单选字典 combo 的 `keyName` 最小写法，区分字典身份、业务键、提交值与显示值；说明 `pickList`、URL store 与异步空初始数据的实际展开和回填核对。
- 将分页、业务 Top N、自管分页、`totalSql` 与二次切页规则收敛到 `sql-fragments.md`，其他文档只保留指针；补充当前应用模块根、SQL 别名和查询投影核对。
- `layout.md` 区分 Grid 内 `summary` 与同一 `border` 父层的独立汇总；`js-api.md` 补充查询生效值、失败、旧响应晚到、按钮状态、`Wb.prompt` 原始输入和按模块核对的选择窗口短例。

## [1.10.0] - 2026-11-25

固定槽位、重复供给与多行查询（minor）。

- `grid`、`tree`、`propertygrid` 的固定槽位统一按父上下文识别。双 Grid 可各有一套 `store/tbar/columns`，同父级重复供给、错名槽位与同 Grid 完全重复列或重复列 `itemId` 由 ⑪ 提示。`itemids` 与任务级验收器复用同一判据；合法固定槽位不再生成改名建议，自主命名控件仍按原注册键规则处理。
- `patch` 与 `new --from-json` 新增 `--slot-check warn|error`，默认 `warn`。写前比较实际父对象身份与问题数量，只拦截本次新增问题；`error` 在目标与备份写入前返回 `1`，预演与实写同判。诊断保留 `@父/@槽位` 短名，并增加 `children[下标]` 完整结构路径以区分同名父对象。`new --from-json` 从输出位置发现 `controls.json`。
- `schema tree --skeleton` 改为 `treestore(store)`；双 Grid 示例分别通过父级路径追加列。布局文档补充 Grid 与 Panel 的 `dockedItems` 多行结构、两行字段的同次 `params`、边框、自然高度与字段宽度指导。
- 文档同步 ⑪ 的槽位供给、重复列和写前门禁口径；`edit` / `expand` 仍不新增槽位门禁，`check --strict` 仍只升级 ⑪。

## [1.9.3] - 2026-11-24

提交面内部编号清理（patch）：无新子命令或参数，命令参数、退出码、公开 JSON 形状与文件副作用不变。

- 活跃运行源码、公开文档与测试中的内部事项号、评审/案例号、轮次/批次号、版本化 helper 和用户输出内部短号改为行为名称。
- 文档守卫改用 `docs.<domain>.<rule>` 语义 ID；基线、登记表和现有断言同步，业务控件值、技术名、用户寻址和历史记录保持不变。
- 新增单一防回流守卫。版本化机器名从 SKILL 版本、metadata 当前版本与历史、CHANGELOG 动态派生；活跃提交面命中内部身份即失败。

## [1.9.2] - 2026-11-23

现役口径冲突统一修复（patch）：无新子命令或参数。

- 运行契约按命令和阶段收敛：`check` 的文件级 BOM、缺失、不可读为 `rc=1`；`patch/edit/expand` 的 BOM 或读取失败为 `rc=2`；坏 `--controls` 总码为 2 且 ⑪ 照常执行。`check --strict`、`params --strict`、`sqlrefs` 的边界分别说明。
- `params --list-fields` 对显式坏或缺失 `--controls` 在 stderr 给出降级说明，stdout 清单、单次读取与 `rc=0` 保持；`folders` 增加直接父索引检查，缺父索引默认只提示。
- `params` 支持已取证的 `app.<grid>.store.load/reload` 静态关联；事件 JS 引用过滤字符串、模板文字与注释，非标识符重名理由改用 `app.get(...)`／方括号访问。
- `events --outdir` 只在写入成功后宣称覆盖；`expand` 仅在忠实模式下承诺设计器布局，并报告候选与源文本是否逐字节相同。
- README 与 walkthrough 改为可执行的中性示例：按钮真实位于 `grid → toolbar → button`，querybar 使用内联本地 store，表格补齐四列与匹配 column。

