# webbuilder-xwl-patch

处理 **WebBuilder（wb）平台 `.xwl` 定义文件**的 Agent Skill。默认用结构级 `patch` 改写 `.xwl`，避免手工改文本层；写盘前执行等价比对与可解析校验（**前提：候选**通过校验；`edit` 走文本层，候选解析不通过即未写入并返回 `rc=2`）。正常改动时 **diff 只含**本次变更，显式 `--indent`/`--eol` 等**能主动触发的重排**或非规范源规整会扩大 diff。

> **适用范围**：仅限 WebBuilder `.xwl` 的格式、编辑、校验与抽取。不含菜单注册（`WB_MENU`）、模块打包、`target/` 部署副本同步；不适用于其他低代码平台、`.vue` 或普通 `.json`。

## 安装与升级

```bash
npx skills add yfwang0731/skill-webbuilder-xwl-patch --skill webbuilder-xwl-patch -g -a codex
```

WorkBuddy 等 CLI 未列出的客户端请手工将 `webbuilder-xwl-patch/` 放到 `~/.workbuddy/skills/<name>`。升级、卸载与环境细节见 [`references/distribution.md`](references/distribution.md)。不要往安装目录写 ops、业务 `.xwl`、备份或临时夹具。

## 快速上手（Bash 与 PowerShell）

Bash：

```bash
export SKILL_ROOT="$HOME/.agents/skills/webbuilder-xwl-patch" TMP_DIR="$HOME/tmp-xwl-demo"
mkdir -p "$TMP_DIR" && cd "$TMP_DIR" && python "$SKILL_ROOT/scripts/xwl.py" new page.xwl --kind page --title "示例页"
python "$SKILL_ROOT/scripts/xwl.py" patch page.xwl --ops "$SKILL_ROOT/examples/ops-add-button.json" --dry-run
python "$SKILL_ROOT/scripts/xwl.py" patch page.xwl --ops "$SKILL_ROOT/examples/ops-add-button.json" --backup
python "$SKILL_ROOT/scripts/xwl.py" check page.xwl --slot-check error
```

PowerShell（单行命令）：

```powershell
$env:SKILL_ROOT = "$HOME\.agents\skills\webbuilder-xwl-patch"; $env:TMP_DIR = "$HOME\tmp-xwl-demo"; New-Item -ItemType Directory -Force -Path $env:TMP_DIR | Out-Null; Set-Location $env:TMP_DIR
python "$env:SKILL_ROOT/scripts/xwl.py" new page.xwl --kind page --title "示例页"
python "$env:SKILL_ROOT/scripts/xwl.py" patch page.xwl --ops "$env:SKILL_ROOT/examples/ops-add-button.json" --dry-run
python "$env:SKILL_ROOT/scripts/xwl.py" patch page.xwl --ops "$env:SKILL_ROOT/examples/ops-add-button.json" --backup
python "$env:SKILL_ROOT/scripts/xwl.py" check page.xwl --slot-check error
```

`check` 默认执行十项校验；显式传 `--controls` 时，另校 `configs` 键（⑨）与内联 `[js]`（不计入这十项）。

`patch` 使用 `@itemId` 寻址（`op` 支持 `set` / `insertKey` / `insert` / `append` / `delete` / `strReplace`）。保留槽位用准确路径、父级范围或 `@名字#N` 消歧并保留原名；普通非槽位重名才考虑改名或限定范围。完整实操见 [`references/walkthrough.md`](references/walkthrough.md)，最小示例（含拒写修复）见 [`examples/README.md`](examples/README.md)。

## 失败读法与命令入口

- 行首标记：`[ok]` 通过，`[warn]` 提示，`[note]` 未执行或边界说明，`[FAIL]` 失败。
- 退出码：`0` 通过，`1` 内容校验或查询结果问题，`2` 用法、输入、写盘、备份或显式资源错误。
- 常见报错：新建键默认拒绝 ⇒ 在 op 加 `"create": true` 或传 `--allow-new-key`；重复 JSON 键 ⇒ 去重输入 JSON；安装不完整 ⇒ 补齐 `scripts/wb_xwl/`。
- 子命令全表与退出码矩阵见 [`SKILL.md`](SKILL.md) §4.1、§4.2，参数细则直接查 `python "$SKILL_ROOT/scripts/xwl.py" <子命令> --help`。

## 2.0 升级迁移

| 旧写法 | 2.0 写法 |
|---|---|
| `check <file> --strict` | `check <file> --slot-check error` |
| `folders <file> --register NAME` | `folders <file> --register` |
| `paths <file> --j` / `params <file> --list-fields` | `paths <file> --json` / `params --list-fields` |
| `new <out> --from-json T --kind page` / `expand --out <new> --backup` | 只传 `--from-json T` / 原地 `--backup` 或删 `--backup` |

完整迁移清单见 [`CHANGELOG.md`](CHANGELOG.md)。

## 依赖与许可

- 运行 `xwl.py`：Python 3.9+（纯标准库，零第三方依赖）。
- 事件 JS 语法校验（`check` 第 ⑥ 项）：Node.js 可选（按 `--node` → `NODE_BIN` → `PATH` 定位，缺失时降级提示）。
- `npx skills` 安装或更新：需要 Node + npm。

MIT 许可，全文见 `LICENSE.md`。
