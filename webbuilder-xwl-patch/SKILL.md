---
name: webbuilder-xwl-patch
slug: skill-webbuilder-xwl-patch
displayName: webbuilder-xwl-patch
version: 1.12.1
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

# WebBuilder .xwl 文件处理流程

WebBuilder 的页面与查询定义都写在 `.xwl` 里。它**看起来像 JSON，但不是严格 JSON** ——
磁盘上是「字面反斜杠 + 真实换行」的多行字符串。不懂这一点就去改，**第一刀就会把文件改坏**（运行时解析失败、页面白屏）。
**本 skill 的核心是「不碰文本层」**：用 `xwl.py patch` 做**结构级编辑** —— 你只给出「值 / 子树」，
序列化器按**设计器自己的算法**重建整份文件（续行、转义、缩进、换行全部自动产出）。于是：

- **格式错误在构造上不会发生**（不接触文本层，就没有"改坏格式"这条路）。**前提：候选通过等价比对／可解析校验**；`edit` 走文本层，候选解析不通过即拒写（`rc=2`）。
- 重建算法做过**回放校验**（把算法跑在既有文件上逐字节比对）⇒ 排版复刻正确，重排**不会顺带改动无关内容**，
  **diff 只含这次真正改的内容**（**`--indent`／`--eol` 能主动触发的重排**会扩大 diff；非规范源即使不带参数也会被规整，见 `references/measured-data-designer.md`）；
- 写盘前强制「重新解析后，**规范化文本**与改后对象一致」的等价比对（**含键序与值类型**：`1` 与 `1.0`、
  `true` 与 `1`、`-0.0` 与 `0`、键序不同都算不一致），对不上就中止。

## 适用范围与前提

**这条边界先说清楚：本 skill 只对 WebBuilder（wb）平台的 `.xwl` 文件有效。**
换平台、换格式（别的低代码平台的页面定义、`.vue`、普通 `.json`）工具既读不了、
也不知道那些格式的规则 —— **不要拿它去试**。

| 项 | 边界 |
|---|---|
| **平台** | 仅 WebBuilder（wb）。**其他平台不适用** |
| **对象** | 仅 `.xwl` 文件本身：格式、编辑、校验、抽取。**不含**后端 Java、模块打包、`target/` 部署副本同步、数据库菜单注册（`WB_MENU`） |
| **操作系统** | Windows 与 POSIX（含 macOS）均支持；路径分隔符与换行按各平台惯例处理，跨平台时注意检出/存储形态差异 |
| **环境** | Python 3.9+，**纯标准库零依赖**；`node` 可选，只用于事件 JS 语法校验，找不到时自动降级为提示 |
| **规模** | 可修改范围只受可加载文件与本地资源约束。**工具没有任何文件大小上限**，但**未验证**过 1 MB 以上的文件、或单文件事件段极多的情形。规模样本、采集口径与复算入口只在 `references/measured-data-skeleton.md` §十维护 |
| **能改的前提** | 先确认解析阶段接受该文本（`check` ④）。`patch/expand` 还要求可安全整份重建；`edit` 可走文本级宽容输入。页面可用性另看 ⑧、设计器打开和交互验收 |

> 上表「规模」是能力边界。样本规模、统计口径和复算方法只由
> `references/measured-data*.md` 维护；换工程要按同一方法自行复采。
> 大文件上 `check` 为什么慢、怎么绕开 —— 见
> `references/faq.md`「`check` 慢，或者本机根本没装 `node`？」。

## 怎么用

| 入口 | 怎么进 |
|---|---|
| **① 对话里直接说**（推荐） | 在 Agent 对话中描述任务即可，不必记命令。以下说法都会命中本 skill：<br>「改 xxx.xwl / 加个按钮 / 挂个点击事件 / 改页面上的 SQL / 这个页面白屏了 / 报解析错误 / `app.X` 取不到值 / 新建一个页面或 SQL 文件 / 新建的页面在设计器里找不到 / 把 xwl 里的 SQL 抽出来灌库跑一遍」 |
| **② 命令行直调** | 不经过 Agent、要自己跑或写进脚本时：先设 `SKILL_ROOT`＝本 skill 的**安装目录**（对话场景直接复用触发时提供的 `SKILL.md` 绝对路径即可；`export SKILL_ROOT="$HOME/.agents/skills/webbuilder-xwl-patch"`／PowerShell `$env:SKILL_ROOT="…"`），再 `python "$SKILL_ROOT/scripts/xwl.py" <子命令>`（⛔ 别写裸 `scripts/xwl.py` —— 你的 cwd 是业务工程）；**PowerShell 命令行示例一律单行命令，⛔ 不写反引号续行**；`--help` 看全部子命令；⛔ 别往安装目录写 ops／业务 `.xwl`／备份／临时夹具（会被更新覆盖、且可能是只读） |

**本 skill 不提供 GUI / 菜单入口** —— 它是命令行工具 + Agent 指令集。非技术用户让 Agent 代跑就行。

**这张表兼作参考材料索引**（下表出现的 `.md` 就是本 skill 的全部参考材料，**不必通读，按需查**）：

| 你要做的事 / 想查的材料 | 去哪 |
|---|---|
| 先搞懂 xwl 是什么、有哪些硬规则 | 第一、二章 |
| 动手改（第一次用） | **第三章**，照第 0 → 5 步走 |
| 查子命令 / 退出码 / 环境依赖 | 第四章 |
| 改引用、传参、写 `events` 里的 JS | [`references/js-api.md`](references/js-api.md) |
| 加 / 改窗口（`createInstance`、`closeAction`、`app._X`） | [`references/js-api.md`](references/js-api.md) §5 |
| 页面运行排错：空 `text/value`、`app.X` 改名或实例时序 | [`references/faq.md`](references/faq.md) §二 · [`references/js-api.md`](references/js-api.md) §5 |
| 提交前取 grid 的变更集（新增 / 修改 / 删除） | [`references/js-api.md`](references/js-api.md) §6《`Wb.getModified` —— 取 grid 的变更集（用法约定，非平台契约）》 |
| 改 SQL 片段（`serverScript` ↔ `dataprovider`） | [`references/sql-fragments.md`](references/sql-fragments.md) |
| 分页、业务 Top N、自管分页、`totalSql` 与 SQL 投影 | [`references/sql-fragments.md`](references/sql-fragments.md) §六 |
| 处理注册键重名 / `@itemId#N` 寻址 | [`references/faq.md`](references/faq.md)「附录：itemId 命名规范与重名处置」 |
| 出问题了（按症状查） | 第五章 + [`references/faq.md`](references/faq.md) |
| **动手前**扫一遍"别这么干" | [`references/anti-patterns.md`](references/anti-patterns.md) —— 25 条，标了哪些是**静默**的 |
| **交活前**逐条过 | 第六章 + [`references/checklist.md`](references/checklist.md) —— 42 项 |
| 换控件 / 不知道用哪个 / 该挂哪里 | [`references/controls.md`](references/controls.md) |
| 定布局：面板该多高、列宽与列网格、`region` 拉伸、工具条挂法 | [`references/layout.md`](references/layout.md) |
| 值映射：`keyName` vs `renderer`、多选三路来源、值往返与存储格式 | [`references/value-mapping.md`](references/value-mapping.md) |
| 脚本化生成：什么时候该写脚本、`configs` 归一、双层闸、换行对齐 | [`references/generation.md`](references/generation.md) |
| **HTML → xwl 转写**：默认做法 / 必须回问 / 不预设 | [`references/transcription-defaults.md`](references/transcription-defaults.md) |
| 想看一次完整实操（从零造页面 + SQL 载体） | [`references/walkthrough.md`](references/walkthrough.md) |
| **装到本机 / 升级卸载 / 命令该在哪个 cwd 跑** | [`references/distribution.md`](references/distribution.md) |
| 想跑最小示例（每条命令都真跑过） | [`examples/README.md`](examples/README.md)（示例 `.xwl` 用 `xwl.py new` 现场生成，不在仓库里预置） |
| 数字从哪来（引用次数 / 分布 / 统计口径） | [`references/measured-data.md`](references/measured-data.md) |
| **为什么这么定**（判据依据、踩过的坑、已作废的做法） | [`references/workflow-notes.md`](references/workflow-notes.md) |
| 查 **itemId / normalName 重名**的数据依据 | [`references/measured-data-addressing.md`](references/measured-data-addressing.md) |
| 查**设计器写回 / 控件 / 窗口**的实测 | [`references/measured-data-designer.md`](references/measured-data-designer.md) |
| 查 **SQL 分布 / 判据修正对照数** | [`references/measured-data-criteria.md`](references/measured-data-criteria.md) |
| 查**顶层骨架 / folder.json / 规模耗时** | [`references/measured-data-skeleton.md`](references/measured-data-skeleton.md) |
| 查**判据因果 / 守卫维护 / 豁免面** | [`references/workflow-notes-guards.md`](references/workflow-notes-guards.md) |
| 查**守卫维护 / 豁免 / 自检运行器** | [`references/workflow-notes-guards-maintenance.md`](references/workflow-notes-guards-maintenance.md) |

> `references/anti-patterns.md`、`references/faq.md` 是**查询式规格（规格层）**，不受 8k 约束（8k 只约束记忆类的"按需读一次"成本）；⚠️ 上表拆出的**主题文件属依据层，仍受 ≤8k 约束**（逐件字符数由自检复量）。

**触发场景**（正文里只留这三条，完整触发词见 frontmatter）：读懂或修改任何 `.xwl`
（PC 页面 / 弹窗 / store 数据源 / SQL 定义全是同一套格式）；从零新建页面或 SQL 载体；
判断格式是否合法、加载报错或白屏、要不要压成一行、改动有没有被悄悄压平。

行文约定：`##` 主题，`###` 子主题；列表项以 `**标签**：` 开头；`>` 放警告与补充说明（不放成段的规则正文）。

**维护纪律**：新增内容默认走 `references/` 承载，`SKILL.md` 只留**一行指针**指过去、不在正文里展开（篇幅红线由自检兜底）。
新增或修改守卫时也须同步写／更新其**「起因」备注**（写清不这么做会漏什么），细则见 `references/workflow-notes.md`。

## 一、xwl 是什么（先建立正确心智模型）

**一个 `.xwl` = 一棵 JSON 树**，描述一个"页面 / 资源"。顶层固定是那 7 把页面钥匙
（真实键序见 1.3），`children` 递归挂控件；控件上通常有

- `type` —— 控件类型（window / container / grid / store / button …）；
- `configs` —— 控件配置；**SQL 就在这里**（store 节点的 `configs.sql`，不是顶层键）；
- `events` —— 事件名 → JS 代码字符串（`click` / `change` / `tagEvents` …）。

> 所以"改 SQL"就是改树里某个 `configs.sql`；"改行为"就是改某个 `events.*`。

### 1.1 按用途分两类（**不要按文件结构分** —— 两类结构完全一样）

| 类别 | 说明 | 怎么认 |
|---|---|---|
| **独立页面** | 能由菜单 / `inframe` / 直接 URL 打开 | 一般 `title` + `roles` 齐备，`inframe` / `pageLink` 有值 |
| **被引用的片段** | 不是给人直接打开的页面，而是被别的 xwl 用 `url: 'm?xwl=…'` 加载：store 数据源、子面板、动作片段、SQL 载体 | 被别处引用；典型命名如 `xxxSql/queryXxx`、`.../insert`、`.../delete`、`.../fileUpload` |

**两类的格式规则与处置方式完全相同**，区别只在于：改片段时你要额外确认"谁在用它"。SQL 类片段（`dataprovider` + `serverScript` + `{#…#}` / `{?…?}` 占位符）的写法见 §2.7。引用规则见 `references/js-api.md`「附录：引用通路总表与代码位置」。

### 1.2 控件节点的标准形态

**别凭印象拼节点字段。** 权威来源是设计器自带的控件注册表 `wb/system/controls.json`。
两种键集（**键序固定** `configs, expanded, children, type`，有事件时末尾多 `events`）、
`itemId` 的**唯一性**（工具寻址用 `@itemId`）与「少写 `expanded` / `children` 会**与设计器产物不一致**」见
`references/controls.md` §4.2 典型骨架；查单个控件用 `xwl.py schema --help`。

注册键取 `normalName`（优先），否则取 `itemId`。重名且被事件 JS 真实引用会**静默取不到值**（`error`），未被引用为 `benign`。保留槽位使用准确路径、父级范围或 `@名字#N` 消歧并保留原名；普通非槽位重名才进入限定范围、`#N`、准确路径或改名处置。精确表达式与分类表见 `references/faq.md` 附录，框架机制（`ComponentManager`／`unregister`）见 `references/measured-data-addressing.md` 的 `7.5`。

真实引用按可执行代码区识别：`app.X`、`app.get('X')`、`app['X']`／`app["X"]`；
普通字符串、纯模板文字和注释里的伪引用不计数。

grid 内嵌 tbar、columns、store、features、dockedItems、viewConfig 与列上的 editor 是槽位；跨直接父级可复用，同一直接父级重复供给仍是缺陷。详情见 `references/controls.md` §5.1。

### 1.3 页面顶层骨架（7 把钥匙，键序固定）

顶层是固定的 7 把钥匙，**键序也是固定的**：

```text
hidden, children, roles, title, iconCls, inframe, pageLink
```

**独立页面与被引用的 SQL 载体完全一样**（键集合与顺序都不区分这两类）。
序列化按 dict 插入序输出（老 org.json 的 `json.toString(1)`，见第二章）⇒
**键序写错，产出即与设计器不一致**，下次被设计器保存就会产生额外 diff。

> ⚠️ **缺 `inframe` / `pageLink` 这类键时，`check` 依然 ALL OK** —— 它只查格式，不查"骨架是否齐全"
> （工程里确实存在这种「缺钥匙」的文件，如 `dev/ide/add-file.xwl`）。
> 所以**新建时不要手写顶层键** —— 用 `xwl.py new`（内置了这套键序，见**第三章第 0 步**）。
> 7 把钥匙各自的**取值形态与实测分布**（按你的工程现采计数）见
> `references/measured-data-skeleton.md` §九；历史口径见 `CHANGELOG.md`。

引用三种写法：`m?xwl=<模块相对路径，不带 .xwl>`／注册短名／外部 URL，**外部地址须 `inframe:true`**；写在不同位置（事件／store／列配置／服务端脚本／页面顶层），位置表见 `references/js-api.md`「附录：引用通路总表与代码位置」。

> **要补齐这类「缺钥匙」文件时**：`set` 一个**原本不存在**的顶层键就是**新建键**，该 op 要带 `"create": true`
> （或命令行加 `--allow-new-key` 全局放行；不给则默认拒绝、rc=2 —— 示例与两条出路见 §3.1）。

## 二、格式硬规则与文件形态

### 2.1 硬规则（多行源的磁盘形态）

> 磁盘形态与 5 条硬规则（**无 BOM** / **换行一致** / **续行符 `\`** 后不能有空白 / **末行不加** `\` /
> 值里的 `"` 写成 `\"`、JS 用**单引号**）见 `references/faq.md` §一。
> 续行换算后，第一个实际对象的字符串内若仍有裸 **CR / LF / CRLF / NUL**，公共解析会拒绝并报告
> **规范化坐标**；裸 Tab 与 `\n` / `\r` / `\u0000` 转义仍合法。

### 2.2 单行源 vs 多行源（**决定性规则**）

改之前先判形态（`xwl.py check` 会给出提示）。**两种源的处置完全不同**：
**多行源**（含结构换行）**绝对不能压成一行**，任何理由都不行；
**单行源**（整份紧凑一行）就在一行形态上改，**可以**转成多行、且能做到与设计器逐字节一致。

> 上一句「单行源就在一行形态上改」只说**格式上允许** —— 用 `patch` 改单行源的结果**一定是多行**，
> 想保住单行形态只能走 3.2 的 `edit`（完整说明见 `references/faq.md` §四）。

### 2.3 多行源为什么绝不能压成一行

「压缩」有两种，**只有第一种是对的**：

| 做法 | 替换内容 | JSON 合法？ | 加载后的 JS | 校验能拦住吗 |
|---|---|---|---|---|
| **A 正确** | `\`+换行 → `\n`（两个字符的转义） | ✅ | 换行**保留**，语义等价 | — |
| **B 错误** | `\`+换行 → **直接删除**（"合并行"） | ✅ **依然合法** | 换行**消失**，代码粘连 | ❌ 拦不住（走 `edit` 时会有 `[warn]`） |

> 静默语义损坏的逐条后果、"绝不能压一行"与相对基线判据见 references/anti-patterns.md 第 4 条。

### 2.4 换行与展开

> **单行源可以转成多行，且能做到与设计器逐字节一致**（写回算法 = `IDE.updateModule` 四步，
> 反编译复刻 + 回放校验）。`patch/expand` 执行整文件 EOL，`--eol` 规则为沿用·多数·**回退 LF**。
> `patch` **整份重建**（单行源改完一定是多行）。`edit` 不提供 `--eol`：锚点和替换片段按内部选择的
> 风格归一，未命中区域保持原字节，常规不打印所选风格，混用才告警。
> 详见 `references/faq.md` §四，写回算法与规模占比见
> `references/measured-data-designer.md` §五。

`patch/expand` 的整文件 `auto` 怎么定：**只有一种**换行（全 CRLF / 全 LF / 全 CR）⇒ **沿用它**（含纯 CR）；**混用多种** ⇒ 只在
**CRLF / LF** 取多数（等量取 CRLF）、**裸 CR 不参与投票**；**一个换行符都没有**（紧凑单行源正属此类，样本工程里确有这类文件）⇒ 无从"沿用"、**回退 LF**（计数与采集口径见 `references/measured-data-designer.md`，历史口径见 `CHANGELOG.md`）。

### 2.5 值里的「字面反斜杠 + n」为什么长得别扭

> 「字面反斜杠 + n」的**机制**、**语义无损**（与原文件**逐字节相同**）与**默认 / `--safe`** 的取舍
> （**按"这个文件给谁看"决定**：要提交用默认、只人读用 `--safe`）见
> `references/measured-data-designer.md` §5.2；反例与替代（人读用 `xwl.py sql` / `events`）见
> `references/anti-patterns.md` 第 20 条。

### 2.6 压平检测：`diffguard`（相对 git 基线）

> `diffguard` 的**判据**（精确拼接 / 最长行粗筛 / 相似度档）、漏报面、只认新发生合并的两道闸
> （基线变更行对齐 ＋ 工作区新行）、跳过与退出码、成本与 `--rev` 用法见
> `references/faq.md` §三 与 `references/workflow-notes-guards.md` §二③；
> **它只在 git 仓库里有意义**，且**只扫改动过的文件**，别对整个 `wb/` 跑。提交前该跑一次，见**第三章第 5 步**。

### 2.7 SQL 载体的两级结构

被 store 引用的 SQL 文件是固定的**两级结构**：

```text
(7 把钥匙，键序见 1.3)
└─ type="module"  configs{ itemId, serverScript }  ← 取参数、拼条件
   └─ type="dataprovider"  configs{ itemId, sql, totalSql?, … }  ← 执行 SQL、出数据
```

`serverScript` 只产**条件片段**（`{#x#}` 是**文本替换**，⛔ 别在 `dataprovider` 再写一遍完整 SELECT），其余见 `references/sql-fragments.md`。`params --upstream` **默认关**：开时单根全扫、多两段分组；上游候选不加入已证明供给，不能抵消本页缺参。退出码按默认/strict 为：无问题 `0/0`、确缺参或确悬空 `0/1`、读取失败 `2/2`、读取失败与内容失败并存 `2/1`、仅未核对 `0/2`。strict 为 `1` 时读取未完成仍并列报告；未定位模块根明确提示跳过。零成本与那条 `[note]` 见 `references/faq.md`，口径见 `references/measured-data-criteria.md` 的 `11.3`／`11.4`。

## 三、处理流程

> **先把结论说清楚**：改 xwl **可以完全遵循设计器规则、并且不犯错** —— 只给出「值」，
> 让工具按设计器算法重建文件（第 3 步的 `patch`），你根本不碰文本层。

**改已有文件从第 1 步起；从零造新文件先走第 0 步。**

> **转写（HTML → xwl）的决策归属**：skill 直接拍三件**默认做法** —— ① 不可见参数 ⇒ 用其**语义类型**的控件（`text` / `combo` / `button`）＋ `configs.hidden:"true"` 属性（⛔ **不是** `type:"hidden"`）；② 列表分页 ⇒ **不填 `pageSize`**；③ 必填校验 ⇒ **命令式**写进触发按钮的 `click`。只**回问两件**：真实后台取数（表名 / 字段 / 接口）与页面标题 / 菜单名。产物落点（模块路径 / 页面名）**既不预设、也不回问**，留待使用时提供。⚠️ **同名不同型**：页面**顶层** `hidden` 是 **bool**，控件 **`configs` 级** `hidden` 是**字符串**。详见 `references/transcription-defaults.md`。

### 第 0 步 · 新建文件

```bash
# 先设变量：SKILL_ROOT=本 skill 安装目录（换成你的实际值）；<模块> 换成你的业务模块目录
export SKILL_ROOT="$HOME/.agents/skills/webbuilder-xwl-patch"
# 独立页面：顶层 7 把钥匙 + 一个空 module 节点
python "$SKILL_ROOT/scripts/xwl.py" new wb/modules/<模块>/myPage.xwl --kind page --title "我的页面"
# SQL 载体：module(serverScript) → dataprovider(sql)，被页面用 store.url='m?xwl=…' 引用
python "$SKILL_ROOT/scripts/xwl.py" new wb/modules/<模块>/xxxSql/queryXxx.xwl --kind sql --title "出库单查询"
```

PowerShell 单行版（把 `<安装目录>` 换成你的实际值；⛔ 不写反引号续行）：

```powershell
$env:SKILL_ROOT = "<安装目录>"; python "$env:SKILL_ROOT/scripts/xwl.py" new wb/modules/<模块>/myPage.xwl --kind page --title "我的页面"
```

`new` 内置了 1.3 那套**设计器真实键序**，所以：

- **顶层键不用管** —— 手写时漏掉 `inframe` / `pageLink`，`check` 照样 ALL OK，问题会被静默吞掉；
- **也不要用 `cp` 别的文件再整树重写** —— 种子是**继承式**的：它顶层没被显式覆盖的键会
  **静默残留**（种子的 `roles:{"demo":1}` 会跟着进新页面）。实测证据见
  `references/measured-data-skeleton.md` §九；
- 默认**拒绝覆盖已存在文件**（要覆盖得显式 `--force`；改已有文件应该用 `patch`）；
- `--from-json <obj.json>` 可以喂一个自己拼的顶层对象，它会**按设计器键序重排并补齐缺失的页面钥匙**
  （补齐了哪些会明确回报），且不覆盖你给的 `title` / `roles`。

`new` 成功先看 `rc=0`。工具完成骨架构造、语义等价比对、写盘和自动校验后才打印后续提示；
提示不是固定条数契约。SQL 载体的 `WB_MISC` 占位 SQL 必须替换。

**`new` 之后必做** —— 只把文件写进磁盘是不够的：

页面交付保留四项门槛：`check`、`check --controls`、设计器打开、人工布局交互。SQL 载体以存在性、引用链和 `sqlrefs` 为准。

| # | 做什么 | 怎么验 |
|---|---|---|
| ① | 需要设计器导航树展示或打开编辑时才登记直接父 `folder.json` | `xwl.py folders <file>`；需要时 `--register` |
| ② | SQL 载体验引用自洽 / 页面验传参链路 | `xwl.py sqlrefs` / `xwl.py params` |
| ③ | **在设计器里打开一次，并人工核对布局交互** | `check` 只证文件级静态项，不证页面可用 |

> `folder.json` 的机制与前提（直接父索引检查、`--register` **只认文件路径**、缺 `folder.json` 时不创建）见 references/faq.md §四。
> 想看一次**完整实操**（从零造页面 + SQL 载体，含 `folder.json` 登记与设计器冒烟）见 references/walkthrough.md。

### 第 1 步 · 定位文件

1. 找到目标 `.xwl`。手上只有 `m?xwl=xxx` 这类引用时，**补上 `.xwl`** 再去 `wb/modules/` 下找。
2. 分清这次要改的是**独立页面**还是**被引用的片段 / SQL 载体**（见第一章）——
   影响你改完怎么验证（片段往往没有独立入口，只能靠引用它的页面或直接调 SQL）。
3. 动手前先跑一次 `xwl.py check`：基线本来不合法的话先弄清原因，
   别把既有问题混进这次改动、也别误判成自己改坏的。

### 第 2 步 · 读懂加载机制

`text` 在磁盘上是「反斜杠 + 真实换行」的多行字符串，加载时被还原为 `\n` 转义后按严格 JSON 解析。
④ 只说明解析阶段接受该文本。`patch/expand` 另要求可安全整份重建，`edit` 走文本级宽容输入；
页面可用性还要看 `check` ⑧、设计器打开和交互验收。

### 第 3 步 · 编辑（**默认 `patch`；`edit` 仅例外**）

| 方式 | 命令 | 何时用 |
|---|---|---|
| **结构级 `patch`（默认）** | `xwl.py patch` | **几乎全部改动**：加/删/改控件、挂事件、改配置、换 SQL —— 只提供「对象 / 子树」 |
| 文本级 `edit`（例外） | `xwl.py edit` | 仅当：只改一小段纯文本、且不希望整份文件被重排 |

> 为什么默认是 `patch`：格式（续行 / 转义 / 缩进 / 换行）由序列化器保证，你不接触文本层；
> 且 `--dry-run` 能先看到 diff。**不要**用普通编辑器或通用 Edit 工具直接改 xwl —— 会写成裸 LF。

#### 3.1 结构级 `patch`（默认方式）

`ops.json` 是操作数组，`path` 是「键 / 数组下标」的列表。**节点请用设计器的标准形态**（见 `references/controls.md` §4.2 典型骨架）：

> `ops.json` 的六种 op（`set` / `insertKey` / `insert` / `append` / `delete` / `strReplace`）示例见 `xwl.py patch --help`（`epilog`）。`strReplace` 只改已存在字符串字段的局部文本（`old` 非空、`new` 可为 `""`、`expect` 默认 `1` 或 `"all"`，`old==new` 幂等）；跨字段结构改造走 `patch` 其它 op，非设计器宽容源或非 JSON 文本层修复才用 `edit`。

> `path` 里对象键的 `@itemId` 写法与**不猜顺序**的三种出路（`@名字#N`、串联 `@`）见 `xwl.py patch --help`，重名处置见 1.2 节。

> ⚠️ `paths` **只列** `sql` / `totalSql` / `serverScript` / `url` 四类字段 ——
> **按钮、网格等控件的 `itemId` 不在它的输出里**。要 `patch` 某个 `events.*`（如给按钮改 `click`）时，
> 用 **`xwl.py itemids <file>`** 看重名报告，或直接试跑并接受工具的候选清单报错；处置见 §1.2。

> `paths` / `dump` 的用途与选项见各自的 `--help`（写 `path` 时**别漏 `configs` 一层**）。

> `set` 到一个**原本不存在**的**对象键**（如给缺 `inframe` 的页面补它）就是**新建键**。**这个开关只约束对象键** ——
> 补**数组元素**走 `append` / `insert`，本就不算新建键（`"create"` 挂在这两种 op 上属用法错误）。
> 任意一条 set 可带 `"create": true`：补**原本不存在的键**时用它；写到已存在的键上是幂等保护。
>
> 默认：**`set` 到原本不存在的键会被拒绝（打印 `[FAIL]`、rc=2）**，报错会直接教两条出路 —— **给该 op 加 `"create": true`**（逐条放行）**或命令行加 `--allow-new-key`**（全局放行，两者任一即放行）；写到**已存在的键上不受影响**。

```json
[{"op": "set", "path": ["@panel1", "configs", "newKey"], "value": "v", "create": true}]
```

> 归全局开关 `--allow-new-key` 放行的那批新建键，真跑时在 stdout 打这条痕（`--dry-run` 另把**带 `create`** 的待建键单列一行 `[new-key]`）：

```text
[warn] --allow-new-key 已放行 2 个新建键：@panel1.configs.newKeyA, @panel1.configs.newKeyB
```

1. **能用 `@itemId` 就别手写下标** —— `paths` 给出的 `["@dataprovider","configs","sql"]`
   不受嵌套层数影响，比 `["children",0,"children",0,"configs","sql"]` 稳得多。
   必须手写下标时，先用 `dump` 确认那一层**确实有**那个元素。
   > `paths` 的「原路径」**已经带 `configs` 一层**（`["children",0,"configs","serverScript"]`），照抄即可。
   > 手写时**别漏这一层**。同名目标已存在，或显式通过 `create:true`／`--allow-new-key` 放行新建时，
   > 漏层才可能静默写到节点根；缺键且未放行会按新建键门禁拒绝。
2. 写 `ops.json`（`set` / `insertKey` / `insert` / `append` / `delete` / `strReplace`）。
3. **`--dry-run` 是硬闸门，不是建议** —— **没看过 diff 就不许真跑**。
   工具**不会**替你拦这一步（它没法知道你脑子里确认过没有），所以这条靠自律；
   `--backup` 是**兜底**，不是"跳过 dry-run 的理由"。

```bash
# 先设变量（承接上文）：SKILL_ROOT=安装目录
export SKILL_ROOT="$HOME/.agents/skills/webbuilder-xwl-patch"
# 先看将产生的 diff（不写入）
python "$SKILL_ROOT/scripts/xwl.py" patch <file.xwl> --ops ops.json --dry-run
# 真改（--backup 会先写 <file>.bak）
python "$SKILL_ROOT/scripts/xwl.py" patch <file.xwl> --ops ops.json --backup
```

**写前槽位检查**：`patch` 在目标与备份写入前统一检查 ⑪。默认拒绝本次新增的错名槽位、同父级重复供给或同 Grid 重复列，`rc=1`，不写目标、不建 `.bak`；要保留旧行为才加 `--slot-check warn`。诊断同时给出 `@父/@槽位` 短名和 `children[下标]` 完整结构路径，同名父对象可区分。既有问题只按实际父对象身份和问题数量比较，兄弟移位或同一父级内同类数量不增加时保留。`new --from-json` 使用输出路径发现的 `controls.json` 检查整棵候选，`--dry-run` 与实写同判。

**写入结果按四阶段判断**。不得从命令失败或 `rc` 推断文件未动。

1. 写前拒绝：目标未写，通常也无新 `.bak`。
2. 写盘失败：分别核对目标与 `.bak` 的现有字节。
3. 目标已写入但写后检查失败：目标确实改变，命令可能返回 `1`。
4. 写后检查未完成：例如 node 缺失或 `--no-js`，命令可能返回 `0`，但检查结论不完整。

正常成功时目标已写入且 `rc=0`。任何恢复都使用确实存在的操作前副本。

| 现象 | 原因 | 处理 |
|---|---|---|
| `找不到 …` / 下标越界 | `path` 写错，或那一层没这个元素 | 用 `paths` / `dump` 核对后改 `path`，**别猜** |
| `… itemId == 'x' 有 N 个节点` | `@itemId` 重名，工具不替你猜 | 保留槽位用准确路径、父级范围或 `@名字#N`；普通非槽位重名才考虑限定范围或改名 |
| 等价比对失败 → 中止 | `value` 里有内容重建后，**规范化文本**（含键序与值类型）与原对象不一致 | 检查 `value` 是否混入异常控制字符、数字是否写成 `1.0` 这类会变形的形态；文件**没被动过** |
| 改完 `check` 不通过 | 极少数：`value` 内含异常字符 | 先核对该次 `patch` 实际处于哪个写入阶段，再使用确实存在的操作前副本或本批 before 快照恢复 |

三点须知：

1. **ops 按顺序执行**，`path` 按**执行到那一步时的当前结构**解释 ——
   同一个数组上先 `insert` 再 `delete`，下标要按前一步之后的数组算。
2. **事件 JS / SQL / serverScript 都写普通多行字符串**（`\n` 照常写）—— 序列化器会按设计器规则
   转成续行形态，你不用管。JS 里请用**单引号**。
> 重排的"顺带规整"与 diff 最小化口径见 references/measured-data-designer.md §五；想压小 diff 改用 3.2 的 `edit`（语义相同、只含你改的那一处）。

> 改 **SQL / serverScript** 时，`path` 用 `["@dataprovider","configs","sql"]` 这类写法 —— 见 §2.7。

#### 3.2 文本级 `edit`（例外情况）

用它就得自己守两条硬要求：`newline=''` 保留原换行 + **替换前断言锚点唯一**。

```bash
# SKILL_ROOT 已在上面设好；<file.xwl> 换成真实文件路径
python "$SKILL_ROOT/scripts/xwl.py" edit <file.xwl> --old-file old.txt --new-file new.txt --expect 1 --dry-run
```

CLI 的真实契约是**核对期望次数**：实际出现次数必须等于 `--expect`。普通业务操作默认用
`--expect 1` 并把锚点上下文扩到唯一；明确知道多处相同的受控替换才使用对应的 `--expect N`。
写前候选由公共解析判定；替换后若在字符串内留下裸 CR / LF / CRLF / NUL，命令返回 `rc=2`，
目标和已有备份都不动。已有坏源仍可用 `edit` 去掉多余空行或补成反斜杠续行来修复。

> **两条路都禁止**用普通编辑器 / 通用 Edit 工具直接改 xwl —— 它们会写成裸 LF，破坏格式。

### 第 4 步 · 格式校验（**改完必跑**）

`check` 只做静态、文件级校验，不证页面可用；改完必跑，逐项判据与命令见 references/faq.md「附录：格式校验与页面交付验收」。
页面类交付须过四道验收：`check`、`check --controls`、设计器打开、人工看布局交互；有库时条件追加连库实跑 SQL。
完整的 ①–⑩ 分工、写盘后自动校验边界、回退与脚本两坑一并在该附录，布局判据见 references/layout.md。

### 第 5 步 · 提交前扫一遍（`diffguard`。**只在 git 仓库里有意义**）

第 4 步的十项**只能证明"文件自身格式没坏"**，证不了"没人把多行悄悄压平" —— 压平后文件是**自洽**的。
提交前补这一刀：

```bash
# SKILL_ROOT 已在上面设好；<改过的文件或目录> 换成真实路径
python "$SKILL_ROOT/scripts/xwl.py" diffguard <改过的文件或目录>            # 默认只告警
python "$SKILL_ROOT/scripts/xwl.py" diffguard <改过的文件或目录> --strict    # CI / pre-commit：让它阻塞
```

- **判据、已知边界与退出码都在 `references/faq.md` §三** —— 这里不重复。
- 判据使用**精确、最长行、相似度三档**；主判据是定义级精确拼接，最长行只是粗筛，
  相似度档补充压平同时改内容的形态。三档仍受阈值、覆盖度和预算限制，完整人工复核仍可用于核对语义。
- **没有 git 也没关系**：这一项以 `[note]` 跳过，前四步不受影响。
- CI / pre-commit 里用 `--strict`：疑似优先 `rc=1`；仅检查未完成或全部跳过 `rc=2`；部分跳过只记 `[note]`。给它的路径**尽量只列改过的文件**，
  别每次都把整个 `wb/` 拖一遍（大工程上万个 xwl，没必要）。

## 四、工具

`scripts/xwl.py`（纯标准库，无第三方依赖），共 15 个子命令。

### 4.1 子命令总表

| 子命令 | 作用 |
|---|---|
| `new` | **从零生成** xwl（内置设计器真实键序的骨架），`--kind page\|sql` |
| `patch` | **结构级编辑（默认方式）**：只给值 / 子树，按设计器算法重建整份文件 |
| `edit` | 文本级安全替换（**例外**手段，改一小段文本且不希望整份重排时用） |
| `expand` | 单行源 → 设计器同款多行 |
| `check` | 十项校验：格式五项 + 事件 JS 语法 + **注册键**重名分级 + **`configs` 值类型** + 加载链完整性（只提示）＋ **槽位供给与重复列（⑪，默认只警告）**；**给了 `--controls` 时另校 `configs` 键（⑨）与内联 `[js]`** |
| `diffguard` | **相对 git 基线**检测「多行内容被压平」 |
| `itemids` | 注册键重名报告 + 建议改名（只读） |
| `paths` | 列出 `sql` / `totalSql` / `serverScript` / `url` 四类字段的位置；`--json` 出 `file` 与 `items` 机器可读清单 |
| `params` | 核对「页面 → store → SQL」传参链路（**请求级归属**：一笔供给只给它自己那次请求背书，跨请求不互相顶替；缺来源**默认只告警**、`--strict` 才判失败；`--strict` 下**仅「未核对」**判 `rc=2`、**确缺参/悬空**判 `rc=1`；`--upstream` 追加「谁在调用本页 / 谁引用本载体」扫描，候选不并入已证明供给，反查读取失败按本命令矩阵计入） |
| `sqlrefs` | 按**本文件内集合近似**核对 `{#名字#}` ↔ `serverScript` 字面量调用（只收代码层、接收者为 `request`、首参为字面量的 `request.setAttribute(…)`；首参非字面量只算「可能提供」。`已提供` 表示名字命中本文件静态集合，不证明调用必经执行、先后、分支或跨 module 生命周期有效。**无适用检查内容**——无 `module.serverScript` 且无非空 `sql/totalSql`——判 `rc=1`） |
| `folders` | `folder.json`（设计器导航树索引）一致性检查 / 登记 |
| `schema` | 查设计器控件注册表（合法 `configs` / `events` / 骨架）；`--controls` 可省略，自动探测唯一一份、多 webapp 冲突拒绝猜测 |
| `dump` | 按加载器规则解析后美化输出 |
| `sql` / `events` | 抽取 SQL 文本 / 导出事件 JS |

可选 `--style-check` 不计入这十项。`patch`、`new` 默认 `error`，拒写本次新增的可读性问题（`rc=1`、不写盘），要仅告警或跳过加逃生开关 `--style-check warn` / `off`；`edit` 保持默认 `warn` 提示，`check` 按需启用 `warn` 或 `error`。

> **参数与全部选项看 `--help`**（与实现同源，不会过期）。
> 每个命令各自的**边界与警告**（换行回退、`--indent`、退出码…）写在用到它的那一节，这里不重复。

### 4.2 退出码与输出约定

| 退出码 | 含义 |
|---|---|
| `0` | 成功 |
| `1` | **被检查对象或查询结果有问题**（`check` 的文件级 BOM、缺失、不可读均为 `1`；`patch` 或 `new` 默认发现本次新增槽位问题或可读性问题为 `1`（`--slot-check warn` 只告警；可读性默认 `error` 拒写，`--style-check warn` 仅告警放行、`off` 跳过留痕，`edit` 保持默认 `warn`）；`paths` / `sqlrefs` / `sql` / `events` 没找到目标字段或**无适用检查内容**判 `1`；`folders` 的索引 JSON／结构损坏、或 `index` 确认悬空判 `1`） |
| `2` | **用法或前置条件不满足**（缺必填参数、`edit` 锚点次数不符、`new` 拒绝覆盖；`patch/edit/expand` 的 BOM 或读取失败为 `2`；**`check` 的坏 `--controls` 总码为 `2`**，此时 ①–⑧⑩⑪ 照常执行，仅跳过 ⑨ 与 configs 内联 `[js]`；`patch/edit` 写前 node 调用失败也判 `2`；`params --strict` 仅未核对判 `2`；`diffguard --strict` 检查未完成判 `2`；`folders` 索引读不动判 `2`；`params` / `sqlrefs` 依赖读取失败判 `2`） |

各命令的 strict 边界分别计算：`check --strict` **仅升级 ⑪**；`params` 使用自己的默认/严格矩阵，
且 `--strict` 不改变逐请求的已证明/确缺/未核对归属；sqlrefs 没有 --strict，
内容失败优先 `rc=1`，仅依赖读取失败为 `rc=2`。`diffguard`（疑似压平默认只告警，
`--strict` 下**疑似优先 rc=1**；**仅相似度档预算触顶等检查未完成**时 rc=2，默认档 rc=0 但末行标
`=== 结果: 未完成`；全部跳过才 rc=2，部分跳过只记 `[note]`；非 git 仓库 / 新文件以 `[note]` 跳过；
**完整且无未完成/跳过时末行带「完整通过」**）；`params`（缺来源默认只告警，`--strict` 判失败，
缺来源时打一行 `[note]` 告知怎么改成阻塞；`--strict` 下**确缺参/悬空 rc=1、仅「未核对」rc=2**，两者并存按 rc=1 并同时列出未核对项）。

> **原则：判定变严要喧哗、放松要留痕** —— 收紧必须让调用方**当场**看得见（`[FAIL]` / rc≠0）；
> 放松必须留一条**可查的预告行**（`[note]`），不能悄悄改掉默认行为。
> 退出码与行首标记（`[warn]` **不影响退出码**，"1 与 2"**不是严格二分**）见 references/faq.md §四。

### 4.3 环境依赖与自检

> 环境依赖（**Python 3.9+** / 纯标准库；`node` 可选，按 `--node` → `NODE_BIN` → `PATH` 定位、
> 找不到降级）见本文「适用范围与前提」的环境行与 [`README.md`](README.md)。
> 全部参考材料与示例的索引在**本文开头的「怎么用」表**里（那张表就是索引），此处不重复。

## 五、常见问题（FAQ）

**26 条**高频问题在 `references/faq.md`，按四组归类：① 格式与解析 / ② 命名与引用 /
③ 能不能这么改 / ④ 命令行为（设计器看不到新文件、SQL 抽取报 `1064`、`check` 慢或没装 `node`、脚本 / CI 怎么判断成败等）。

> 出问题**第一站是那份 FAQ**（按症状查）；**动手前**想避开已知的坑，看
> `references/anti-patterns.md`。

## 六、改完的自检清单

**42 项**清单（改已有文件 35 项 + 新建文件 7 项）在 `references/checklist.md` ——
交活前逐条过一遍。按主题分了七组，**与 `references/anti-patterns.md` 的分组对齐**（七组 ↔ 反模式组的对照表在 `references/checklist.md` 开头）。

> 其中最容易跳过、后果最重的三条：① 多行源**绝不能**压成一行（改完用 `diffguard` 精确、
> 最长行、相似度三档提示新发生的压平）；② 真跑 `patch` 带 `--backup`；
> ③ 新建页面必须在设计器里打开，并人工核对布局与交互。
