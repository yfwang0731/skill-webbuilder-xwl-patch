# -*- coding: utf-8 -*-
"""new、edit、expand 候选构造与写入命令。"""
from __future__ import annotations

import collections
import os

from wb_xwl.codec import (
    XwlLoadError,
    dumps_designer,
    equivalent,
    load_xwl_write,
    loader_parse,
    parse_xwl,
    read_xwl_text,
    rewrite_counts,
)
from wb_xwl.controls import discover_controls
from wb_xwl.files import (
    ANY_EOL_RE,
    CRLF,
    XwlWriteError,
    _EOL_CHAR,
    _byte_len,
    _rotate_bak,
    _same_file,
    count_cont,
    eol_name,
    eol_styles,
    load_json_no_dup_keys,
    normalize_eol,
    pick_eol_for_auto,
    read_bytes,
    write_bytes,
    write_text,
)
from wb_xwl.js import _js_verdicts, find_node
from wb_xwl.style import _style_gate, _style_snapshot
from wb_xwl.tree import _event_map
from wb_xwl.writing import (
    _emit_post_detail,
    _post_check,
    _prewrite_gate,
    _reject_non_designer,
    _slot_write_gate,
)

def cmd_edit(args) -> int:
    if args.expect < 1:
        print(f"[FAIL] --expect 必须是正整数（收到 {args.expect}），未写入")
        return 2
    try:
        text, has_bom = read_xwl_text(args.target)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    if has_bom:
        print("[FAIL] 目标文件带 BOM，本工具不处理；请先确认它本来就不该有 BOM")
        return 2

    # 锚点按**目标文件的实际换行**归一化 —— 否则 LF 文件上跨行锚点永远匹配不到
    # （写死 CRLF 时，跨行锚点在 LF 文件上必然失配，而失败信息是误导性的
    #   「锚点出现次数: 0」，会让人以为锚点写错）
    # 只复用 `pick_eol_for_auto` 为锚点和替换片段选择归一风格；不重建整文件，
    # 未命中区域保持原字节。`edit` 不提供 `--eol`。
    styles = eol_styles(text)
    eol = _EOL_CHAR[pick_eol_for_auto(text)]
    if len(styles) > 1:
        n_crlf = text.count(CRLF)
        n_lf = text.count("\n") - n_crlf
        n_cr = text.count("\r") - n_crlf
        print(f"[warn] 目标文件换行混用（{n_crlf} 个 CRLF + {n_lf} 个裸 LF + {n_cr} 个裸 CR）："
              f"锚点按 {eol_name(eol)} 归一化；若匹配不到，先修文件换行（`check` 第 ② 项）")

    # 文件参数读取失败：两个 `--*-file` 的**值**指向不存在（或不可读）的文件时，直接 `open()` ⇒ **裸 traceback**、
    #   `rc=1`；而 `patch --ops`／`new --from-json` 对同族情形是"**可读 `[FAIL]` ＋ `rc=2`**" ⇒ 口径不一。
    #   ⚠️ 缺 **flag** 本就是 argparse `rc=2`（两参数 `required=True`，`xwl.py:5866-5867`）⇒ 本条只管
    #   「**值**指向不存在文件」这一路。形态照 `cmd_patch` 的「读 ops 失败」。
    try:
        with open(args.old_file, "r", encoding="utf-8", newline="") as f:
            old = normalize_eol(f.read(), eol)
        with open(args.new_file, "r", encoding="utf-8", newline="") as f:
            new = normalize_eol(f.read(), eol)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 读锚点/替换文件失败: {exc}")
        return 2
    if not old:
        print("[FAIL] --old-file 锚点不得为空（未写入）；要验证某段不存在请用只读检查")
        return 2

    count = text.count(old)
    print(f"锚点出现次数: {count} (期望 {args.expect})")
    if count != args.expect:
        print("[FAIL] 锚点出现次数与期望不符，未写文件（防止改错位置）")
        return 2

    # 「把多行拍平」是一种**静默**语义损坏：压平后文件仍是合法 JSON，`check` 全绿，
    # 只能靠 git diff 发现。这里手上同时有 old / new 两端，是唯一能主动提示的地方。
    c_old, c_new = count_cont(old), count_cont(new)
    if c_old > c_new:
        print(f"[warn] 锚点里的续行符从 {c_old} 个减到 {c_new} 个 —— 多行内容被拍平，"
              f"换行会丢失（语义已变，`check` 查不出来）")
        print("       若本意是改内容、同时保留换行，请改用结构级 `patch`（不碰文本层）")

    cand_text = text.replace(old, new)
    try:
        cand_obj = loader_parse(cand_text)
    except Exception as exc:  # noqa: BLE001
        print("[FAIL] 候选不可解析: %s" % exc)
        return 2
    try:
        orig_obj = loader_parse(text)
    except Exception:  # noqa: BLE001
        orig_obj = None
    if orig_obj is None:
        print("[note] 原文无法解析、候选已可解析：原有问题无法完整比对；若候选 JS 校验失败且无法证明是既有问题，将拒写并返回 1")
    node_exe = None if getattr(args, "no_js", False) else find_node(getattr(args, "node", None))
    bad_events = set()
    verdict, notes = _prewrite_gate(orig_obj, cand_obj, node_exe, getattr(args, "no_js", False), bad_events)
    if orig_obj is None and verdict == "reject1":
        notes.append("       可先修好事件 JS；确需分步修复时显式加 --no-js（将标记未核对），随后用启用 JS 的 `check` 复查")
    style_mode = getattr(args, "style_check", None)
    if verdict == "write" and style_mode is not None:
        controls = discover_controls(args.target)
        if orig_obj is None and style_mode != "off":
            style_rc, style_lines = 0, ["[note] style 原文件无法解析，已跳过"]
        else:
            baseline = _style_snapshot(orig_obj, controls) if style_mode != "off" else None
            style_rc, style_lines = _style_gate(style_mode, cand_obj, controls, baseline,
                                                pairing="path", bad_events=bad_events)
        for line in style_lines:
            print(line)
        if style_rc:
            return 1
    if args.dry_run:
        for line in notes:
            shown = line
            if verdict == "write" and "已写入；该失败为既有" in line:
                shown = line.replace("已写入；该失败为既有", "预计保留该既有失败；未写入", 1)
            print(shown)
        if verdict == "reject2":
            return 2
        if verdict == "reject1":
            return 1
        if args.backup:
            print(f"[dry-run] 备份计划：{args.target}.bak（预演未创建或轮换备份）")
        print("[dry-run] 未写入。变更后长度:", len(cand_text))
        return 0
    for line in notes:
        if verdict != "write":
            print(line)
    if verdict == "reject2":
        return 2
    if verdict == "reject1":
        return 1

    if args.backup:
        bak = args.target + ".bak"
        for line in _rotate_bak(args.target, bak):
            print(line)
        write_bytes(bak, read_bytes(args.target))
        print(f"备份 -> {bak}")

    try:
        write_text(args.target, cand_text)
    except XwlWriteError as exc:
        print("[FAIL] 写盘失败：%s" % exc)
        return 2
    print(f"已写入: {args.target}")
    for line in notes:
        if ("已写入；该失败为既有" in line or line.startswith("[note] ⑥")
                or line.startswith("[note] 两处同名同渲染")):
            print(line)

    # 立即自检（只判格式；注册键重名见 _post_check 注释）
    # ⚠️ `edit` 只改文本层、手上没有对象 ⇒ **不传** `obj`，由 `_post_check` 读回刚写完的文件
    #    做那条「本次写入含 configs 非字符串值」的提示（读不回来也不影响 rc）。
    detail: dict = {}
    rc = _post_check(args.target, args, detail=detail)
    _emit_post_detail(detail)
    return rc

def cmd_expand(args) -> int:
    """把（通常是单行的）xwl 规范成设计器同款多行形态。

    默认忠实模式的布局算法与 WebBuilder 的 `IDE.updateModule` 一致（换行符按 --eol 决定）。
    `--safe` 或非 1 缩进属于排版实验，不承诺设计器布局。
    """
    dest = args.out or args.file
    same_target = _same_file(dest, args.file)
    if not same_target:
        if args.backup:
            print(f"[FAIL] --out 另存模式不接受 --backup（原文件不会被覆盖；如需备份请原地运行或移除 --backup），未写入")
            return 2
        if os.path.exists(dest):
            print(f"[FAIL] --out 目标已存在：{dest}（另存仅允许新目标，请换新路径；要原地规范请省略 --out），未写入")
            return 2
    try:
        # 写盘读入口：只有**宽容面**读得动 ⇒ `wide=True` ⇒ 拒写（`expand` 同样是整份重建，
        #   "单行源 → 设计器多行"对非设计器产物也会顺带把键/值写法全改掉）。
        text, has_bom, obj, _wide = load_xwl_write(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}（先修格式再转换）")
        return 2
    if _wide:
        return _reject_non_designer("expand", args.file, text)
    if has_bom:
        print("[FAIL] 目标文件带 BOM；本工具不处理，请先确认它本来就不该有 BOM")
        return 2

    # patch/expand 的整文件 EOL：auto = **两层规则**（① 源只有一种风格 → 沿用它（含纯 CR）；② 源 ≥2 种 →
    # 只在 CRLF/LF 取多数、等量取 CRLF、**CR 不投票**；③ 无换行 → 回退 LF）。
    # 这条整文件规则只属于 patch/expand。`edit` 不提供 --eol，只归一锚点/替换片段的内部风格。
    # ⇒ 无换行源回退 LF、这一步**不静默**（patch/expand 在输出里写明选了哪个换行；edit 常规不打印）。
    styles = eol_styles(text)
    if args.eol == "auto":
        eol = _EOL_CHAR[pick_eol_for_auto(text)]
    else:
        eol = _EOL_CHAR[args.eol]
    if args.indent != 1:
        print(f"[warn] --indent {args.indent} ≠ 设计器缩进（1 个空格）：产出与设计器不一致，"
              f"设计器下次保存会产生整份 diff。除非在做排版复刻实验，否则用默认值")
    if args.safe:
        print("[warn] --safe 的产出与设计器不一致（值里那处「字面反斜杠 + n」保持原样）："
              "两个模式**语义等价**、只差字节形态，但设计器下次保存会产生整份 diff —— "
              "只想人读一遍请用 `xwl.py sql` / `events`，别用它覆盖要提交的文件")

    out = dumps_designer(obj, args.indent, eol, safe=args.safe)
    # 换行统计要和 `check` 的 ② 用**同一口径**：`n_lf - n_crlf` 才是"裸 LF"个数。
    # 打成 `LF=text.count("\n")` 会把 CRLF 里的 `\n` 也算进去 ——
    # 一份纯 CRLF 文件会显示成「CRLF=17101, LF=17101」，读者极易误读成"混用了"。
    n_crlf = text.count(CRLF)
    bare_lf = text.count(chr(10)) - n_crlf
    bare_cr = text.count(chr(13)) - n_crlf
    print(f"原文件: {_byte_len(text)} B, CRLF={n_crlf}, 裸LF={bare_lf}, 裸CR={bare_cr}")
    print(f"规范化后: {_byte_len(out)} B, 换行={eol_name(eol)}"
          f"{', 安全模式(--safe)' if args.safe else ''}")
    # 换行混用必须报（与 patch / edit 对齐）—— 重排会把整份统一成一种。
    if len(styles) > 1:
        print(f"[warn] 源文件换行混用（{n_crlf} 个 CRLF + {bare_lf} 个裸 LF + {bare_cr} 个裸 CR，"
              f"见 `check` 第 ② 项）：重排后整份统一为 {eol_name(eol)}，diff 会含换行差异")
    # 把「非原样排版」具体化（只提示、不改行为）—— 三类改写各给一个整数处数。
    if out != text and ANY_EOL_RE.search(text):
        _ci, _cu, _cn = rewrite_counts(text, out)
        print("[note] 本次还会顺带改写：缩进 %d 处 / \\uXXXX 转义 %d 处 / 数字形态 %d 处"
              "（估算；0 仅表示本方向多重集无差异）；建议先 --dry-run 看 diff"
              % (_ci, _cu, _cn))

    # 语义等价比对（**规范化文本**，必须过，否则不写）
    try:
        if not equivalent(parse_xwl(out), obj):
            print("[FAIL] 重新序列化后语义不一致，已中止（不写文件）")
            return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 重新序列化结果无法解析，已中止: {exc}")
        return 2
    print("[ok]   语义等价比对通过（规范化文本一致：含键序与值类型）")

    if args.dry_run:
        if args.backup and same_target:
            print(f"[dry-run] 备份计划：{args.file}.bak（预演未创建或轮换备份）")
        print("[dry-run] 未写入")
        return 0

    # 「同文件」按**路径 + 文件身份**判，不按字符串相等 —— 同一路径里多一段 `./` 仍是同一个文件。
    if args.backup and same_target:
        bak = args.file + ".bak"
        for line in _rotate_bak(args.file, bak):
            print(line)
        write_bytes(bak, read_bytes(args.file))
        print(f"备份 -> {bak}")
    write_text(dest, out)
    print(f"已写入: {dest}")

    rc = _post_check(dest, args, obj)     # 传已解析对象：省一次读盘（用于那条 ⑩ 预告 warn）
    if rc == 0:
        if out == text:
            print("[ok]   候选与源文本逐字节相同（本次未发生重排）。")
        else:
            print("[note] 候选与源文本不同：本次发生了重排或格式变化。")
        if not args.safe and args.indent == 1:
            print("> 当前为忠实模式：排版与设计器 `IDE.updateModule` 一致（org.json toString(1) 布局）。")
    return rc

_PAGE_KEYS = ("hidden", "children", "roles", "title", "iconCls", "inframe", "pageLink")

_PAGE_DEFAULTS = collections.OrderedDict([
    ("hidden", False), ("children", []), ("roles", {}), ("title", ""),
    ("iconCls", ""), ("inframe", False), ("pageLink", ""),
])

_SQL_SERVER_SCRIPT = "var sql = '';\nrequest.setAttribute('sql', sql);"

_SQL_BODY = "select * from WB_MISC\nwhere 1=1\n{#sql#}"

def _page_obj(title: str, roles: dict, children: list):
    """按设计器真实键序构造页面顶层对象。"""
    o = collections.OrderedDict()
    o["hidden"] = False
    o["children"] = children
    o["roles"] = roles
    o["title"] = title
    o["iconCls"] = ""
    o["inframe"] = False
    o["pageLink"] = ""
    return o

def _ctl(ntype: str, configs: dict, expanded: bool = False, children=None):
    """按设计器键序（configs, expanded, children, type）构造控件节点。"""
    n = collections.OrderedDict()
    n["configs"] = configs
    n["expanded"] = expanded
    n["children"] = [] if children is None else children
    n["type"] = ntype
    return n

def skeleton_page(title: str = "", roles: dict | None = None) -> dict:
    """独立页面骨架：顶层 7 把钥匙 + 一个空的 `module` 节点。"""
    return _page_obj(title, {"default": 1} if roles is None else roles,
                     [_ctl("module", {"itemId": "module"})])

def skeleton_sql(title: str = "", roles: dict | None = None) -> dict:
    """SQL 载体骨架：`module(serverScript)` → `dataprovider(sql)`。

    就是被页面用 `store.configs.url = 'm?xwl=…'` 引用的那种文件（惯用路径 `…/xxxSql/queryXxx`）。
    """
    dp = _ctl("dataprovider", collections.OrderedDict([
        ("itemId", "dataprovider"),
        ("sql", _SQL_BODY),
    ]))
    mod = _ctl("module", collections.OrderedDict([
        ("itemId", "module"),
        ("serverScript", _SQL_SERVER_SCRIPT),
    ]), expanded=True, children=[dp])
    return _page_obj(title, {"default": 1} if roles is None else roles, [mod])

def _parse_roles(spec) -> dict:
    """`"default"` → `{"default": 1}`；`""` → `{}`；支持逗号分隔多个角色。"""
    return {n: 1 for n in (x.strip() for x in (spec or "").split(",")) if n}

def _reorder_page_keys(obj: dict):
    """把顶层键按设计器真实键序重排；缺失的页面钥匙按默认值补齐。

    返回 `(new_obj, added_keys, extra_keys)`。
    缺 `inframe` / `pageLink` 这类键时，`check` 依然 ALL OK（格式合法），
    但**设计器/框架的行为会不一致** —— 所以这里显式补齐并回报。
    """
    out = collections.OrderedDict()
    added = []
    for k in _PAGE_KEYS:
        if k in obj:
            out[k] = obj[k]
        else:
            out[k] = _PAGE_DEFAULTS[k]
            added.append(k)
    extra = [k for k in obj if k not in _PAGE_KEYS]     # 非标准顶层键（如 url）原样保留
    for k in extra:
        out[k] = obj[k]
    return out, added, extra

def cmd_new(args) -> int:
    """**从零生成**一个 xwl 文件 —— 不依赖任何「种子文件」。

    为什么要这个子命令：`patch` / `expand` / `check` 的第一步都是**读已有文件**，
    所以「新建」在工具层原本没有入口，只能靠「复制一个文件当种子、再整树重写」。
    而种子是**继承式**的：

      · 顶层没被显式覆盖的键会**静默残留**（种子的 `roles:{"demo":1}` 会带进新页面）；
      · 顶层缺 `inframe` / `pageLink` 的种子（工程里确实存在这类文件）产出的页面
        **缺钥匙而 `check` 不告警**。

    本命令把「设计器真实顶层键序 + 键序齐全」固化成内置骨架，从构造上消掉这两类问题。
    """
    dest = args.out
    if os.path.exists(dest) and not args.force:
        print(f"[FAIL] 目标已存在：{dest}")
        print("       要改已有文件请用 `xwl.py patch`（结构级编辑，diff 最小）；")
        print("       确实要整份覆盖再加 --force。")
        return 2

    added: list = []
    extra: list = []
    if args.from_json:
        if os.path.exists(dest) and _same_file(dest, args.from_json):
            print(f"[FAIL] 输出路径与 --from-json 模板是同一文件：{dest}（拒绝覆盖模板自身，未写入）")
            return 2
        try:
            raw = load_json_no_dup_keys(args.from_json)
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] 读 --from-json 失败: {exc}")
            return 2
        if not isinstance(raw, dict):
            print("[FAIL] --from-json 的顶层必须是对象（xwl 顶层是一棵树，不是数组）")
            return 2
        obj, added, extra = _reorder_page_keys(raw)
        if not isinstance(obj.get("children"), list):
            print("[FAIL] children 必须是数组")
            return 2
        kind = f"from-json({os.path.basename(args.from_json)})"
    else:
        roles = None if args.roles is None else _parse_roles(args.roles)
        obj = (skeleton_sql(args.title, roles) if args.kind == "sql"
               else skeleton_page(args.title, roles))
        kind = args.kind

    eol = "\n" if args.eol == "lf" else CRLF
    eol_name = "LF" if eol == "\n" else "CRLF"
    out = dumps_designer(obj, args.indent, eol)

    # 语义等价比对（**规范化文本**，必须过，否则不写盘）
    try:
        if not equivalent(parse_xwl(out), obj):
            print("[FAIL] 重建结果语义不一致，已中止（不写文件）")
            return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 重建结果无法解析，已中止: {exc}")
        return 2

    top = list(obj.keys())
    print(f"骨架: {kind} | 顶层 {len(top)} 键，键序 = {top}")
    if kind == "sql":
        print("[note] 种子 `sql` 为**示例占位**（表名 `WB_MISC` 非业务表）—— **必须替换**成真实 SQL 后再用。")
    if added:
        print(f"[note] 已按设计器默认值补齐缺失的页面钥匙：{added}")
        print("       缺这些键的文件 `check` 也是 ALL OK（只查格式），但设计器/框架行为会不一致。")
    if extra:
        print(f"[note] 保留了非标准顶层键（原样追加在末尾）：{extra}")
    print(f"[ok]   语义等价比对通过（规范化文本：含键序与值类型） | {_byte_len(out)} B | 换行={eol_name}")
    slot_rc, slot_lines = _slot_write_gate(
        [], obj, discover_controls(dest), getattr(args, "slot_check", None),
        quiet_clean=True)
    for line in slot_lines:
        print(line)
    style_mode = getattr(args, "style_check", None)
    bad_events = set()
    if style_mode in ("warn", "error") and not getattr(args, "no_js", False):
        style_node = find_node(getattr(args, "node", None))
        if style_node:
            events = _event_map(obj) or {}
            results = _js_verdicts(style_node, list(events.values()))
            bad_events = {key for key, result in zip(events, results) if result.startswith("bad:")}
    style_rc, style_lines = _style_gate(style_mode, obj, discover_controls(dest) if style_mode else None,
                                        bad_events=bad_events)
    for line in style_lines:
        print(line)
    if slot_rc or style_rc:
        return 1

    if args.dry_run:
        print("\n--- 将写入的内容 ---")
        print(out)
        print("[dry-run] 未写入")
        return 0

    write_text(dest, out)
    print(f"已写入: {dest}")

    rc = _post_check(dest, args, obj)     # 传已解析对象：省一次读盘（用于那条 ⑩ 预告 warn）
    if rc == 0:
        print("> 新建之后必做：")
        print(f"  1) 设计器导航树里看不到它 → 跑 `xwl.py folders {dest}` 看 folder.json 登记情况")
        print("  2) 若这是 SQL 载体 → 跑 `xwl.py sqlrefs`；若是引用它的页面 → 跑 `xwl.py params`")
        print("  3) 要被用户打开还需在数据库 WB_MENU 里挂菜单（在 xwl 工具范围外）")
        print("  4) 若这是 SQL 载体 → **必须替换**种子 `sql`：表名 `WB_MISC` 是**示例占位、非业务表**")
    return rc

