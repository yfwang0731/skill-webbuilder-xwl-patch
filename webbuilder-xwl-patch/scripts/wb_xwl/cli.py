# -*- coding: utf-8 -*-
"""命令注册、参数解析、帮助与按需懒加载分发。

子命令（15 个）：
  check   <file...>                              十项校验：8 项判定 + 2 项默认只提示（⑧ 加载链完整性 / ⑪ 槽位供给与重复列；⑪ --slot-check error 升级）
  new     <out.xwl> [--kind page|sql]            从零生成 xwl（内置设计器骨架）
  patch   <file> --ops ops.json                  结构级编辑（改对象 → 按设计器规则重建）
  edit    <file> --old-file O --new-file N       文本级安全替换（锚点按目标换行归一、断言出现次数、拍平多行时警示）
  expand  <file> [--safe]                        单行源 → 设计器同款多行（写盘前语义等价比对）
  diffguard <path...> [--strict]                 相对 git 基线检测「多行内容被压平」
  paths   <file>                                 列出 sql / serverScript / url 等字段位置
  params  <page.xwl>                             核对「页面 → store → SQL」的传参链路
  itemids <file>                                 注册键重名报告（分级 + 候选清单 + 建议改名）
  sqlrefs <file>                                 校验 {#名字#} 与 serverScript 是否自洽
  folders <path> [--register]                    folder.json（导航树索引）一致性检查 / 登记
  schema  [<type>] --controls <…controls.json>   查控件注册表（合法 configs / events / 骨架）
  dump    <file>                                 按加载器规则解析后美化输出
  sql     <file>                                 抽取 SQL 文本（正确反转义）
  events  <file> [--outdir DIR]                  抽取事件 JS 到文件
"""
from __future__ import annotations

import argparse
import importlib
import os
import sys

from wb_xwl.options import (
    add_controls_option,
    add_eol_option,
    add_indent_option,
    add_js_options,
    add_slot_option,
    add_style_option,
    check_deprecated_and_raw_conflicts,
)

_COMMAND_MAP: dict[str, tuple[str, str]] = {
    "check": ("wb_xwl.check", "cmd_check"),
    "diffguard": ("wb_xwl.diffguard", "cmd_diffguard"),
    "dump": ("wb_xwl.inspect_fields", "cmd_dump"),
    "edit": ("wb_xwl.editing", "cmd_edit"),
    "events": ("wb_xwl.inspect_fields", "cmd_events"),
    "expand": ("wb_xwl.editing", "cmd_expand"),
    "folders": ("wb_xwl.folders", "cmd_folders"),
    "itemids": ("wb_xwl.itemids", "cmd_itemids"),
    "new": ("wb_xwl.editing", "cmd_new"),
    "params": ("wb_xwl.params", "cmd_params"),
    "patch": ("wb_xwl.patch", "cmd_patch"),
    "paths": ("wb_xwl.inspect_fields", "cmd_paths"),
    "schema": ("wb_xwl.inspect_fields", "cmd_schema"),
    "sql": ("wb_xwl.inspect_fields", "cmd_sql"),
    "sqlrefs": ("wb_xwl.sqlrefs", "cmd_sqlrefs"),
}


def _dispatch(args) -> int:
    mod_name, fn_name = _COMMAND_MAP[args.cmd]
    try:
        mod = importlib.import_module(mod_name)
    except ModuleNotFoundError as exc:
        missing_name = exc.name or ""
        if missing_name == "wb_xwl" or missing_name.startswith("wb_xwl."):
            pkg_dir = os.path.dirname(os.path.abspath(__file__))
            rel = missing_name.split(".")[1:]
            expected = os.path.join(pkg_dir, *rel) + ".py" if rel else os.path.join(pkg_dir, "__init__.py")
            if not os.path.isfile(expected):
                sys.stderr.write(
                    f"[FAIL] 安装不完整：缺少 {expected}。请重新安装或确认完整复制 scripts/wb_xwl/ 目录。\n"
                )
                return 2
        raise
    fn = getattr(mod, fn_name)
    return fn(args)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="xwl.py",
        description="WebBuilder .xwl 文件处理工具",
        allow_abbrev=False,
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check",
                       allow_abbrev=False,
                       help="十项校验：8 项判定 + 2 项默认只提示（⑧ 加载链 / ⑪ 槽位供给与重复列；"
                            "⑪ --slot-check error 升级）；--controls 另校 ⑨")
    c.add_argument("files", nargs="+", help="一个或多个 .xwl 文件")
    add_js_options(c)
    c.add_argument("--no-itemid", action="store_true", help="跳过注册键重名分级检查")
    c.add_argument("--no-cfgtype", action="store_true",
                   help="跳过 ⑩ configs 值类型校验（本项默认即最严档：FAIL、进 rc）")
    add_slot_option(c, default="warn",
                    help_text="⑪ 槽位供给与重复列：warn=默认只警告不进 rc；error=FAIL 并进 rc")
    add_controls_option(c, help_text="设计器控件注册表路径（wb/system/controls.json）；"
                                     "给了才校 configs 键与 configs 内联 [js]（缺省不校、也不自动找）")
    add_style_option(c, default=None, choices=["warn", "error"],
                     help_text="代码可读性检查（warn 提示，error 拒绝违规）")

    e = sub.add_parser("edit", allow_abbrev=False,
                       help="文本级安全替换（锚点按目标换行归一、断言出现次数、拍平多行时警示）")
    e.add_argument("target", help="要就地修改的 .xwl 文件")
    e.add_argument("--old-file", required=True, help="锚点文本文件（要替换掉的那段，不得为空）")
    e.add_argument("--new-file", required=True, help="替换文本文件（替换成的内容，可为空）")
    e.add_argument("--expect", type=int, default=1, help="期望锚点出现次数（正整数，默认 1）")
    e.add_argument("--dry-run", action="store_true",
                   help="不写盘；仍执行锚点断言、锚点/替换文件读取、候选解析、拍平提示"
                        "和事件 JS 写前门禁")
    e.add_argument("--backup", action="store_true", help="写 <target>.bak")
    add_js_options(e)
    add_style_option(e, default="warn", choices=["warn", "error", "off"],
                     help_text="代码可读性检查（warn 提示，error 拒绝违规）")

    pt = sub.add_parser("patch", allow_abbrev=False,
                        help="结构级编辑：改对象 + 按设计器规则整份重建（推荐）。"
                                      "产出**永远是设计器原样**（所以没有 --safe）",
                        formatter_class=argparse.RawDescriptionHelpFormatter,
                        epilog="ops.json 是操作数组，path 是「键 / 数组下标」的列表，六种 op：\n"
                               "  [\n"
                               "    {\"op\": \"set\", \"path\": [\"title\"], \"value\": \"新标题\"},\n"
                               "    {\"op\": \"set\", \"path\": [\"@dataprovider\", \"configs\", \"sql\"],\n"
                               "     \"value\": \"select 1 from dual\"},\n"
                               "    {\"op\": \"insert\", \"path\": [\"children\"], \"index\": 0,\n"
                               "     \"value\": {\"configs\": {\"itemId\": \"firstBtn\"}, \"expanded\": false,\n"
                               "               \"children\": [], \"type\": \"button\"}},\n"
                               "    {\"op\": \"append\", \"path\": [\"children\", 0, \"children\"],\n"
                               "     \"value\": {\"configs\": {\"itemId\": \"newBtn\"}, \"expanded\": false,\n"
                               "               \"children\": [], \"type\": \"button\"}},\n"
                               "    {\"op\": \"delete\", \"path\": [\"children\", 0, \"children\"], \"index\": 3},\n"
                               "    {\"op\": \"insertKey\", \"path\": [\"@panel1\", \"configs\", \"itemId\"],\n"
                               "     \"value\": \"p1\", \"before\": \"hidden\"},\n"
                               "    {\"op\": \"strReplace\", \"path\": [\"@btn1\", \"events\", \"click\"],\n"
                               "     \"old\": \"旧文案\", \"new\": \"新文案\", \"expect\": 1},\n"
                               "    {\"op\": \"set\", \"path\": [\"@panel1\", \"configs\", \"newKey\"],\n"
                               "     \"value\": \"v\", \"create\": true}\n"
                               "  ]\n"
                               "insertKey 把对象键插到指定位置（before/after/index 三选一，缺省末尾）：键已存在则改值并移到该位置，键不存在则建在该位置（自授权，新建的键会以 [note] 列出来可见）。⚠️ 拼块（多条 insertKey）用 before:<固定兄弟>（正序）或 index 递增；⛔ 别共用 after:／同一 index（会逆序）。\n"
                               "strReplace 对已存在的字符串字段做局部替换：old 非空、new 可为 \"\" 删除、expect 缺省 1（正整数或 \"all\"）；old==new 幂等；精确匹配不做 \\r\\n→\\n 改写，归一后可命中会在报错中提示换行差异。\n"
                               "ops 按顺序执行，path 按执行到那一步时的结构解释。\n"
                               "set 到**原本不存在的键**默认被拒绝（rc=2）：要么给该 op 加 \"create\": true（这是逃生开关，逐条放行）、要么命令行加 --allow-new-key（全局放行）；写到已存在的键上不受影响。\n"
                               "\n"
                               "path 里的对象键优先用 @itemId（数组元素仍用下标），重名时不猜顺序：\n"
                               "  [\"@名字#N\"]              点名第 N 个（N 从 1 起）\n"
                               "  [\"@外\", \"@内\", …]          串联 @，后一段只在上一段子树里找\n"
                               "  [\"@名字\", \"children\", 0]     按父子关系只改真正要改的那个")
    pt.add_argument("file", help="要修改的 .xwl 文件")
    pt.add_argument("--ops", required=True,
                    help="ops JSON 文件（数组或单个操作对象，拒绝重复键）：set/insertKey/insert/append/delete/strReplace")
    add_indent_option(pt)
    add_eol_option(pt, choices=["auto", "lf", "crlf"], default="auto",
                   help_text="换行：auto=沿用原文件（只有一种换行就沿用它；混用时只在 CRLF/LF 取多数、"
                             "等量取 CRLF、CR 不投票；无换行回退 lf）；lf / crlf=指定")
    pt.add_argument("--dry-run", action="store_true", help="只显示将产生的 diff，不写入")
    pt.add_argument("--backup", action="store_true", help="写盘前先备份为 <file>.bak")
    pt.add_argument("--allow-new-key", action="store_true",
                    help="这是逃生开关：全局放行新建键，恢复旧行为（不给则新建键默认被拒绝、rc=2）")
    add_slot_option(pt, default="error",
                    help_text="写前 ⑪：warn=告警并继续；error=本次新增即 rc=1（default: error）")
    add_js_options(pt)
    add_style_option(pt, default="error", choices=["warn", "error", "off"],
                     help_text="代码可读性检查（default: error；warn 仅提示放行，off 跳过留痕）")

    pm = sub.add_parser("params", allow_abbrev=False,
                        help="检查「页面 → store → SQL 文件」的传参链路（参数名交叉核对）")
    pm.add_argument("file", nargs="?", help="页面 xwl（配 --list-fields 时可省略）")
    pm.add_argument("--module-root", help="wb/modules 的绝对路径（缺省从文件位置向上找）")
    add_controls_option(pm, help_text="wb/system/controls.json；给了就从注册表推导「取值控件」类型")
    pm.add_argument("--list-fields", action="store_true", help="只打印取值控件类型清单后退出")
    pm.add_argument("--upstream", action="store_true",
                    help="跨页反查（默认关）：扫模块根；候选不并入已证明供给。缺参/悬空 0/1，"
                         "读取失败 2/2，读取失败并存 2/1，仅未核对 0/2（默认/strict）；"
                         "未定位模块根则跳过；上游候选仅供展示")
    pm.add_argument("--strict", action="store_true",
                    help="确缺参或确悬空 rc=1；仅未核对、依赖读取失败 rc=2；"
                         "读取失败与已确认内容失败并存 rc=1。默认缺参只告警，依赖读取失败仍 rc=2")

    pa = sub.add_parser("paths", allow_abbrev=False,
                        help="列出可编辑字段位置（sql / totalSql / serverScript / url），供 patch 用")
    pa.add_argument("file", help="要列出可编辑字段的 .xwl 文件")
    pa.add_argument("--json", action="store_true",
                    help="以 JSON 输出（file 与 items；每项含 field/type/itemId/length/raw_path/at_path/"
                         "dup_count/preview）")

    n = sub.add_parser("new", allow_abbrev=False,
                       help="从零生成一个 xwl 文件（内置设计器骨架，不需要种子文件）")
    n.add_argument("out", help="输出路径；默认拒绝覆盖已存在文件（除非 --force，或改用 patch）")
    n.add_argument("--kind", choices=["page", "sql"], default="page",
                   help="page=独立页面（顶层 + 空 module）；sql=SQL 载体（module→dataprovider）")
    n.add_argument("--from-json", dest="from_json",
                   help="改用这个 JSON 文件的顶层对象（拒绝重复键；与 --kind / --title / --roles 互斥）")
    n.add_argument("--title", default="", help="页面标题（title）")
    n.add_argument("--roles", default=None,
                   help='角色权限，逗号分隔（如 "default" / "default,developer"）；给空串得到 {}')
    add_eol_option(n, choices=["lf", "crlf"], default="lf",
                   help_text="换行：lf=设计器写在服务器上的产物形态（默认）；crlf=Windows 工作区形态"
                             "（new 无 auto —— 新文件没有源可沿用，直接选一种）")
    add_indent_option(n)
    n.add_argument("--force", action="store_true", help="允许覆盖已存在的文件")
    add_slot_option(n, default="error",
                    help_text="写前 ⑪：warn=告警并继续；error=发现问题即 rc=1（default: error）")
    n.add_argument("--dry-run", action="store_true", help="只打印将写入的内容，不写盘")
    add_js_options(n)
    add_style_option(n, default="error", choices=["warn", "error", "off"],
                     help_text="代码可读性检查（default: error；warn 仅提示放行，off 跳过留痕）")

    fld = sub.add_parser("folders", allow_abbrev=False,
                         help="folder.json（设计器导航树索引）一致性检查 / 登记")
    fld.add_argument("path", help=".xwl 文件，或要递归检查的目录")
    fld.add_argument("--register", action="store_true",
                     help="写操作：把具体 .xwl 文件登记到所在目录 folder.json 的 index 末尾（无值开关）")
    fld.add_argument("--dry-run", action="store_true", help="只打印 before/after 与备份计划，不写盘（仅配 --register）")

    ii = sub.add_parser("itemids", allow_abbrev=False,
                        help="注册键重名分级报告（按 normalName||itemId；候选清单 + 建议值），只读",
                        formatter_class=argparse.RawDescriptionHelpFormatter,
                        epilog="常用三个选项（另有 --fix / --controls / --json）：\n"
                               "  --dups-only   只列重名组（长报告时用）\n"
                               "  --name NAME   只看一个名字的全部候选（itemId 或注册键）\n"
                               "  --suggest     生成改名 ops 草稿（需人工确认后再 patch）")
    ii.add_argument("file", help="要检查的 .xwl 文件")
    ii.add_argument("--name", help="只点名一个 itemId 或注册键（normalName||itemId），打印候选清单与建议值")
    ii.add_argument("--dups-only", action="store_true", help="benign 组不展开（长报告时用）")
    ii.add_argument("--suggest", action="store_true", help="输出「改名 ops 草稿」JSON（需人工确认后再 patch）")
    ii.add_argument("--fix", choices=["auto", "normalName", "itemId"], default="auto",
                    help="--suggest 用哪种修法：auto=能补 normalName 就补（默认）")
    add_controls_option(ii, help_text="wb/system/controls.json；缺省从文件位置向上自动找")
    ii.add_argument("--json", action="store_true",
                    help="机器可读输出（groups[] 的 name=注册键，另含 itemIds/registryName）")

    sr = sub.add_parser("sqlrefs", allow_abbrev=False,
                        help="检查 SQL 文件里 serverScript ↔ dataprovider 的引用是否自洽")
    sr.add_argument("file", help="要检查自洽性的 SQL 载体 .xwl 文件")

    dg = sub.add_parser("diffguard", allow_abbrev=False,
                        help="相对 git 基线检测「多行内容被压平」（格式校验查不出的那类损坏）")
    dg.add_argument("targets", nargs="+", metavar="PATH", help=".xwl 文件，或要递归检查的目录（可给多个）")
    dg.add_argument("--rev", default="HEAD", help="比对基线（默认 HEAD；也可给 origin/main 等）")
    dg.add_argument("--strict", action="store_true",
                    help="疑似优先 rc=1；仅检查未完成或全部跳过 rc=2；部分跳过只记 note；"
                         "默认疑似仍只告警（rc=0）")

    sc = sub.add_parser("schema", allow_abbrev=False,
                        help="查设计器控件注册表：某控件合法的 configs / events",
                        formatter_class=argparse.RawDescriptionHelpFormatter,
                        epilog="标准控件节点的键集合只有两种（键序固定）：\n"
                               "  [\"configs\", \"expanded\", \"children\", \"type\"]\n"
                               "  [\"configs\", \"expanded\", \"children\", \"type\", \"events\"]\n"
                               "少写 expanded / children 通常有默认值兜底，但会与设计器产物不一致；\n"
                               "用 --skeleton 生成骨架最稳。itemId 是工具寻址用的（@itemId）；运行时 app.<名> 取的是注册键（normalName||itemId）、必须唯一。\n"
                               "\n"
                               "例：\n"
                               "  xwl.py schema button --controls <工程>/wb/system/controls.json --skeleton")
    sc.add_argument("type", nargs="?", help="控件 id，如 button / grid / store；省略需配 --list")
    add_controls_option(sc, help_text="设计器控件注册表路径（工程里是 wb/system/controls.json）；"
                                      "省略时从 cwd 向上/向下有限探测，命中唯一一份才用、多份冲突拒绝猜测")
    sc.add_argument("--list", action="store_true", help="列出全部控件 id")
    sc.add_argument("--tree", action="store_true", help="按设计器面板分组打印控件树（含库/容器标记）")
    sc.add_argument("--skeleton", action="store_true", help="顺便输出设计器同款最小骨架节点")
    sc.add_argument("--json", action="store_true",
                    help="以 JSON 输出（供工具消费；与 --observed 同用时含实测段）")
    sc.add_argument("--observed", metavar="ROOT", nargs="?", const="__auto__",
                    help="统计该控件类型在语料里**实测**用过的 configs 键＋频次"
                         "（缺省语料根由 --controls 推出；可显式给 ROOT）")

    d = sub.add_parser("dump", allow_abbrev=False,
                       help="按加载器规则解析后美化输出（拿不准嵌套层级时用它核对）")
    d.add_argument("file", help="要解析并美化输出的 .xwl 文件")

    x = sub.add_parser("expand", allow_abbrev=False,
                       help="规范成设计器同款多行形态（解析→按设计器算法重排，含语义等价比对）")
    x.add_argument("file", help="要规范成设计器形态的 .xwl 文件")
    x.add_argument("--out", help="另存到新路径（仅允许新目标；与 --backup 互斥）")
    add_indent_option(x)
    add_eol_option(x, choices=["auto", "lf", "crlf"], default="auto",
                   help_text="换行符：auto=沿用原文件（默认）。只有一种换行就沿用它；混用时只在 CRLF/LF "
                             "取多数、等量取 CRLF（CR 不投票）；连一个换行符都没有时回退 lf。"
                             "lf=设计器写在服务器上的产物形态（换行随服务器而定，Linux 上为 LF）；"
                             "crlf=Windows 工作区形态")
    x.add_argument("--safe", action="store_true",
                   help="安全模式：不动值里的「字面反斜杠 + n」。与默认模式**语义等价**，"
                        "差异只在字节形态 —— 产出与设计器不一致，别用于要提交的文件")
    x.add_argument("--dry-run", action="store_true",
                   help="不写盘，只执行解析、重建和语义等价比对；"
                        "不执行写后复检（含事件 JS）")
    x.add_argument("--backup", action="store_true", help="原地覆盖时写 <file>.bak")
    add_js_options(x)

    s = sub.add_parser("sql", allow_abbrev=False, help="抽取 SQL 文本")
    s.add_argument("file", help="要抽取 SQL 文本的 .xwl 文件")

    v = sub.add_parser("events", allow_abbrev=False, help="抽取事件 JS")
    v.add_argument("file", help="要抽取事件 JS 的 .xwl 文件")
    v.add_argument("--outdir", help="导出目录（缺省则打印到标准输出）")
    return p

def main(argv: list[str] | None = None) -> int:
    from wb_xwl.files import XwlWriteError, ensure_utf8_stdio
    ensure_utf8_stdio()
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    bad_rc = check_deprecated_and_raw_conflicts(raw_argv)
    if bad_rc is not None:
        return bad_rc
    args = build_parser().parse_args(raw_argv)
    if args.cmd == "itemids" and "--fix" in {t.split("=", 1)[0] for t in raw_argv if t.startswith("--")} and not args.suggest:
        sys.stderr.write("[FAIL] --fix 依赖 --suggest\n")
        sys.stderr.write("       请改用：xwl.py itemids <file> --suggest --fix " + str(args.fix) + "\n")
        return 2
    try:
        return _dispatch(args)
    except XwlWriteError as exc:
        # 写盘失败属「前置条件不满足」——给可读提示 + 退出码 2，而不是抛 traceback
        print(f"[FAIL] {exc}")
        print("       可能原因：目标只读 / 所在目录不存在 / 路径过长 / 磁盘只读；")
        print("       若目标正被编辑器或同步工具占用，先关掉再试。")
        return 2

