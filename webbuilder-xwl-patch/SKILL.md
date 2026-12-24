---
name: webbuilder-xwl-patch
slug: skill-webbuilder-xwl-patch
displayName: webbuilder-xwl-patch
version: 2.0.1
license: MIT
metadata:
  category: development-tools
  tags: [xwl, webbuilder, low-code, sql]
summary: WebBuilder（wb）低代码平台的 .xwl 页面与 SQL 定义文件处理：结构级安全编辑、格式校验与重名分级、页面传参链路核对、相对 git 基线的压平检测。仅适用于 WebBuilder 平台的 .xwl 文件。
description: >-
  WebBuilder（wb）平台 .xwl 页面与 SQL 定义文件的结构级安全编辑。
  触发场景：加删控件、挂改事件、改网格列、改 SQL 片段（@itemId 寻址）、
  查传参链路、处理 itemId 重名、从零新建页面或 SQL、
  新建后 folder.json 未登记在导航树看不到、加载报解析错误或白屏、
  要不要压成一行、确认改动有没有把多行压平、抽取或校验事件 JS、
  判断 .xwl 格式是否合法。
  仅适用于 WebBuilder（wb）平台的 .xwl 与 SQL 片段；
  不是通用 JSON 编辑器，非 wb 工程、Vue、普通 json 不适用。
agent_created: true
---

# WebBuilder .xwl 文件处理导航

处理 WebBuilder（wb）平台的 `.xwl` 页面与 SQL 载体定义文件。优先用 `scripts/xwl.py patch` 做结构级编辑，避免直接手工改文本层；写盘前执行等价比对与可解析校验，常规改动仅变更目标内容（**diff 只含**本次改动；显式传 `--indent`／`--eol` 或遇到非规范源时，整份重建会扩大差异）。

## 适用范围与前提

| 项 | 边界 |
|---|---|
| **平台** | 仅 WebBuilder（wb）。其他低代码平台、`.vue`、普通 `.json` 不适用 |
| **对象** | 仅 `.xwl` 文件本身的格式、编辑、校验、抽取。不含模块打包、`target/` 部署副本同步、数据库菜单注册（`WB_MENU`） |
| **操作系统** | Windows 与 POSIX（含 macOS）均支持；路径分隔符与换行按各平台惯例处理，跨平台时注意检出/存储形态差异 |
| **环境** | Python 3.9+，纯标准库零依赖；`node` 可选，只用于事件 JS 语法校验，找不到时降级为提示 |
| **规模** | 无硬性文件大小上限，未验证过 1 MB 以上或单文件事件段极多的情形；样本口径只在 `references/measured-data-skeleton.md` 维护 |
| **能改的前提** | 先确认解析阶段接受该文本（`check` ④）。`patch/expand` 还要求**可安全整份重建**；`edit` 可走文本级宽容输入。页面可用性另看 ⑧、设计器打开与交互验收 |

## 怎么用

先设 `SKILL_ROOT` 指向安装目录（如 `~/.agents/skills/webbuilder-xwl-patch`），再从业务工程执行 `python "$SKILL_ROOT/scripts/xwl.py" <子命令>`。不要往安装目录写入 ops、业务 `.xwl`、备份或临时夹具。PowerShell 示例一律单行命令。

**安装与升级**见 [`README.md`](README.md) 与 [`references/distribution.md`](references/distribution.md)。

**按场景查参考材料**（下表**兼作参考材料索引**，按需打开，不必通读）：

| 任务场景 | 入口 |
|---|---|
| 加删控件、查标准节点形态与槽位 | [`references/controls.md`](references/controls.md) |
| 定布局、面板高度、列宽与工具条挂法 | [`references/layout.md`](references/layout.md) |
| 改引用、传参、写事件 JS、窗口与 `Wb.getModified` | [`references/js-api.md`](references/js-api.md) |
| 改 SQL 片段、分页与 `totalSql` 投影 | [`references/sql-fragments.md`](references/sql-fragments.md) |
| 值映射、`keyName` vs `renderer` 与多选来源 | [`references/value-mapping.md`](references/value-mapping.md) |
| 脚本化生成、`configs` 归一与换行对齐 | [`references/generation.md`](references/generation.md) |
| HTML → xwl 转写（默认做法、回问项、不预设项） | [`references/transcription-defaults.md`](references/transcription-defaults.md) |
| 完整实操示例（新建页面 + SQL 载体） | [`references/walkthrough.md`](references/walkthrough.md) |
| 最小可跑命令示例 | [`examples/README.md`](examples/README.md) |
| 按症状排错、格式校验附录与 itemId 规范 | 第五章 + [`references/faq.md`](references/faq.md) |
| 动手前避坑（25 条反模式） | [`references/anti-patterns.md`](references/anti-patterns.md) |
| 交活前核对（**42 项**清单） | 第六章 + [`references/checklist.md`](references/checklist.md) |
| 安装、升级、卸载与目录位置 | [`references/distribution.md`](references/distribution.md) |
| 实测统计总览与口径说明 | [`references/measured-data.md`](references/measured-data.md) |
| itemId / normalName 重名实测依据 | [`references/measured-data-addressing.md`](references/measured-data-addressing.md) |
| 设计器写回、控件与窗口实测 | [`references/measured-data-designer.md`](references/measured-data-designer.md) |
| SQL 分布与判据修正对照数 | [`references/measured-data-criteria.md`](references/measured-data-criteria.md) |
| 顶层骨架、`folder.json` 与规模耗时 | [`references/measured-data-skeleton.md`](references/measured-data-skeleton.md) |
| 判据依据与已作废做法 | [`references/workflow-notes.md`](references/workflow-notes.md) |
| 判据因果与压平检测边界 | [`references/workflow-notes-guards.md`](references/workflow-notes-guards.md) |
| 守卫维护、豁免与自检运行器 | [`references/workflow-notes-guards-maintenance.md`](references/workflow-notes-guards-maintenance.md) |

**触发场景**：读懂或修改 `.xwl`、处理 itemId 重名、排查白屏或解析错误、核对传参链路、判断改动有没有压平多行。

## 一、xwl 结构速览

一个 `.xwl` 是一棵类 JSON 树：独立页面与被引用的 SQL 载体格式相同，区别只在是否被 `m?xwl=` 引用。

### 1.2 控件节点的标准形态

控件节点通常含 `configs`、`expanded`、`children`、`type`（有事件时末尾加 `events`），注册键优先取 `normalName`、否则 `itemId`。保留槽位（grid 的 `tbar`/`columns`/`store`/`features`/`dockedItems`/`viewConfig` 与列 `editor`）跨父可复用、同父重复供给为缺陷；标准骨架与重名细则见 [`references/controls.md`](references/controls.md) 与 [`references/faq.md`](references/faq.md)。

### 1.3 页面顶层骨架（7 把钥匙，键序固定）

```text
hidden, children, roles, title, iconCls, inframe, pageLink
```

新建文件统一走 `xwl.py new`（内置键序）；补齐既有文件缺失的顶层键时，op 需带 `"create": true` 或传 `--allow-new-key`。取值分布见 [`references/measured-data-skeleton.md`](references/measured-data-skeleton.md)。

## 二、格式要点与关键边界

### 2.1 硬规则（多行源的磁盘形态）

多行字符串使用字面反斜杠加真实换行；无 BOM、换行一致、续行符后无空白、末行不加续行符、JS 单引号等硬规则见 [`references/faq.md`](references/faq.md) §一。

### 2.3 多行源为什么绝不能压成一行

删去续行符会把多行事件 JS 或 SQL 静默粘连为单行，文件仍可通过解析校验却破坏运行语义；原因、反例与排查见 [`references/faq.md`](references/faq.md) §一、§三 与 [`references/anti-patterns.md`](references/anti-patterns.md)。

### 2.4 换行与展开

`patch/expand` 执行整文件 EOL（`auto` 沿用唯一换行，混用时取 CRLF/LF 多数，无换行回退 LF），且会整份重建；`edit` 不提供 `--eol`，仅替换命中片段并保留其余字节。写回算法、规模占比与 `--eol` 回退依据见 [`references/measured-data-designer.md`](references/measured-data-designer.md) 与 [`references/faq.md`](references/faq.md) §四。

### 2.5 值里的字面反斜杠 + n

序列化器复刻设计器写回规则（`IDE.updateModule`），默认输出与磁盘字节语义一致，`expand --safe` 仅供人读。机制与反例见 [`references/measured-data-designer.md`](references/measured-data-designer.md) 与 [`references/anti-patterns.md`](references/anti-patterns.md)。

### 2.6 压平检测：`diffguard`（相对 git 基线）

多行源被删去续行符后仍可能通过 `check`。`diffguard` 相对 git 基线用**精确、最长行粗筛、相似度三档**提示新发生的压平；判据、漏报面与退出码见 [`references/faq.md`](references/faq.md) §三 与 [`references/workflow-notes-guards.md`](references/workflow-notes-guards.md)。

### 2.7 SQL 载体的两级结构

```text
(7 把钥匙，键序见 1.3)
└─ type="module"  configs{ itemId, serverScript }  ← 取参数、拼条件
   └─ type="dataprovider"  configs{ itemId, sql, totalSql?, … }  ← 执行 SQL、出数据
```

`serverScript` 只产条件片段，详细写法与分页投影见 [`references/sql-fragments.md`](references/sql-fragments.md)。`params --upstream` 默认关，打开后上游候选不并入已证明供给；退出码矩阵见 `xwl.py params --help` 与 [`references/faq.md`](references/faq.md)。

## 三、处理流程

### 第 0 步 · 新建文件

```bash
python "$SKILL_ROOT/scripts/xwl.py" new wb/modules/<模块>/myPage.xwl --kind page --title "我的页面"
python "$SKILL_ROOT/scripts/xwl.py" new wb/modules/<模块>/xxxSql/queryXxx.xwl --kind sql --title "查询"
```

PowerShell 单行版：

```powershell
$env:SKILL_ROOT = "<安装目录>"; python "$env:SKILL_ROOT/scripts/xwl.py" new wb/modules/<模块>/myPage.xwl --kind page --title "我的页面"
```

`new` 默认拒绝覆盖已有文件（覆盖需 `--force`）；`--from-json` 与 `--kind`/`--title`/`--roles` 互斥。SQL 载体需替换占位 SQL。**需要设计器导航树展示或打开编辑**时，再用 `xwl.py folders <file> --register` 登记直接父 `folder.json`（只认文件路径，缺 `folder.json` 时不创建；机制见 [`references/faq.md`](references/faq.md) §四）。完整流程见 [`references/walkthrough.md`](references/walkthrough.md)。

### 第 1 步 · 定位文件

按 `m?xwl=` 路径定位目标 `.xwl`，区分独立页面与被引用片段，先跑 `xwl.py check` 留基线。

### 第 2 步 · 确认加载与形态

**④ 只说明解析阶段接受该文本**。`patch/expand` 另要求**可安全整份重建**，`edit` 走文本级宽容输入；页面可用性还须过 `check` ⑧、设计器打开与人工交互验收。

### 第 3 步 · 编辑（默认 `patch`；`edit` 仅例外）

禁止用普通编辑器或通用文本替换工具直接改 `.xwl`（易破坏 CRLF 或压平多行）。写回规整与 diff 最小化口径见 [`references/measured-data-designer.md`](references/measured-data-designer.md)。

#### 3.1 结构级 `patch`（默认方式）

常用流程是先 `paths`／`itemids` 定位，再写 `ops.json`（支持 `set` / `insertKey` / `insert` / `append` / `delete` / `strReplace`，示例见 `xwl.py patch --help`），先 `--dry-run` 核对 diff，再带 `--backup` 执行：

```bash
python "$SKILL_ROOT/scripts/xwl.py" patch <file.xwl> --ops ops.json --dry-run
python "$SKILL_ROOT/scripts/xwl.py" patch <file.xwl> --ops ops.json --backup
```

- **新建键门禁**：`set` 写不存在的对象键默认未写入并返回 `rc=2`；需在 op 加 `"create": true` 或传 `--allow-new-key`。`paths` 原路径已含 `configs` 层，手写勿漏；同名目标已存在或已显式放行新建时，漏层可能误写节点根。
- **写前槽位与可读性检查**：`patch` 默认检查 ⑪ 与可读性（`--style-check error`），新增问题则未写入、无新 `.bak`、`rc=1`（降级用 `--slot-check warn` / `--style-check warn|off`）。
- **写入结果按四阶段判断**：不得从命令失败或 `rc` 推断文件未动。① 写前拒绝（目标未写）；② 写盘失败（分别核对目标与 `.bak`）；③ **目标已写入但写后检查失败**（目标已变，可能 `rc=1`）；④ 写后检查未完成（如 node 缺失或 `--no-js`，可能 `rc=0` 但结论不完整）。若发生 **node 调用失败**，写前事件检查会中止并报 `rc=2`。任何恢复须使用**确实存在的操作前副本**或本批 **before 快照**。

#### 3.2 文本级 `edit`（例外情况）

仅在需保持未命中字节不变或修复既有坏源时使用，`edit` 按 `--expect` 核对替换次数（普通操作默认 `--expect 1`），候选解析失败则未写入并返回 `rc=2`：

```bash
python "$SKILL_ROOT/scripts/xwl.py" edit <file.xwl> --old-file old.txt --new-file new.txt --expect 1 --dry-run
```

### 第 4 步 · 格式校验（改完必跑）

改完运行 `xwl.py check <file.xwl>`（推荐加 `--controls` 与 `--slot-check error`）。逐项判据与四道交付验收见 [`references/faq.md`](references/faq.md) 附录；布局核对见 [`references/layout.md`](references/layout.md)。

### 第 5 步 · 提交前扫压平（`diffguard`）

```bash
python "$SKILL_ROOT/scripts/xwl.py" diffguard <改过的文件或目录>
python "$SKILL_ROOT/scripts/xwl.py" diffguard <改过的文件或目录> --strict
```

**没有 git 也没关系**：这一项以 `[note]` 跳过，前四步不受影响。CI 中使用 `--strict` 时，疑似压平优先 `rc=1`；仅未完成或全部跳过返回 `rc=2`。判据与边界见 [`references/faq.md`](references/faq.md) §三。

## 四、工具

### 4.1 子命令总表

`scripts/xwl.py`（纯标准库，无第三方依赖），共 15 个子命令。完整参数、选项与示例直接查看 `python "$SKILL_ROOT/scripts/xwl.py" <子命令> --help`：

| 分组 | 子命令 | 用途 |
|---|---|---|
| 创建与编辑 | `new` / `patch` / `edit` / `expand` | 生成骨架 / 结构级编辑（`set` / `insertKey` / `insert` / `append` / `delete` / `strReplace`）/ 文本级例外替换 / 单行转多行 |
| 校验与压平 | `check` / `diffguard` | 十项校验（`--controls` 补 ⑨ 与内联 JS；`--slot-check error` 升级 ⑪）/ 相对 git 基线检压平 |
| 诊断与索引 | `itemids` / `paths` / `params` / `sqlrefs` / `folders` / `schema` | 注册键重名报告 / 字段路径 / 传参链路（`--strict` **不改变逐请求的已证明/确缺/未核对归属**）/ 本文件 SQL 片段核对 / `folder.json` 登记 / 控件注册表查询 |
| 只读抽取 | `dump` / `sql` / `events` | 解析后美化输出 / 抽 SQL / 导出事件 JS |

### 4.2 退出码与输出约定

- `0`：通过或完成。
- `1`：被检查对象或查询结果有问题（如 `check` 的**文件级 BOM、缺失、不可读**、`patch`/`new` 新增槽位或可读性问题、`paths`/`sqlrefs`/`sql`/`events` 无目标或无适用检查内容）。
- `2`：用法或前置条件不满足（如缺必填参数、`edit` 锚点次数不符、`patch/edit/expand` BOM 或读取失败、`check` 坏 `--controls`、写前 **node 调用失败**、`params --strict` 仅未核对、`diffguard --strict` 检查未完成）。

各命令 strict 边界各自计算：`check --slot-check error` 仅升级 ⑪（旧 `check --strict` 返回 `rc=2`）；`sqlrefs 没有 --strict`（内容失败优先 `rc=1`，仅依赖读取失败 `rc=2`）。行首标记与细则见 [`references/faq.md`](references/faq.md) §四。

### 4.3 环境依赖与自检

Python 3.9+ 纯标准库零依赖；`node` 可选（按 `--node` → `NODE_BIN` → `PATH` 定位，缺失时降级提示）。安装与环境细节见 [`README.md`](README.md) 与 [`references/distribution.md`](references/distribution.md)。

## 五、常见问题（FAQ）

**26 条**高频问题在 [`references/faq.md`](references/faq.md)，覆盖格式与解析、命名与引用、修改策略、命令行为与排错；改前常见避坑见 [`references/anti-patterns.md`](references/anti-patterns.md)。

HTML → xwl 转写默认做法与回问项见 [`references/transcription-defaults.md`](references/transcription-defaults.md)（不可见参数用语义控件加 `configs.hidden:"true"`，列表分页不填 `pageSize`，必填校验写进触发按钮 `click`）。

## 六、改完的自检清单

**42 项**清单（改已有文件 35 项 + 新建文件 7 项）在 [`references/checklist.md`](references/checklist.md)，与 [`references/anti-patterns.md`](references/anti-patterns.md) 分组对齐。最易漏三条：① 多行源不压成一行，改完用 `diffguard` 核查；② 真跑 `patch` 带 `--backup`；③ 改完必跑 `check`（页面交付加 `--controls` 并人工打开验收）。
