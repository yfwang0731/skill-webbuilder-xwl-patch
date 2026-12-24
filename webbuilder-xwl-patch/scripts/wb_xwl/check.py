# -*- coding: utf-8 -*-
"""页面与 SQL 载体综合检查（check 命令）及产物评估。"""
from __future__ import annotations

import json
import os
import re

from wb_xwl.codec import (
    _NOT_UTF8_HINT,
    _preferred_parse_error,
    loader_parse,
    parse_xwl,
)
from wb_xwl.controls import (
    _check_registry_dims,
    _registry_configs,
    _registry_reset,
    controls_source_line,
    discover_controls,
)
from wb_xwl.files import (
    ANY_EOL_RE,
    CRLF,
    decode,
    eol_styles,
)
from wb_xwl.itemids import audit_itemids
from wb_xwl.js import (
    _js_err_head,
    _js_verdicts,
    find_node,
    node_check_many,
    strip_js_comments,
)
from wb_xwl.slots import scan_slot_issues
from wb_xwl.style import _style_gate
from wb_xwl.tree import (
    _event_labels,
    _first_control_of_type,
    _fmt_keypath,
    _iter_controls,
    _iter_events,
    _main_grid_node,
)

def bare_nul_in_strings(text: str) -> int:
    """统计字符串字面量里的裸 NUL（`\x00`），供定点回归使用。

    公共解析现已直接拒绝裸 NUL，`check` 不再走“只告警、仍 rc=0”的分支。
    写成 `\u0000` 的转义不算；真实 NUL 的拒绝边界由 Java 加载器实测确认。
    """
    n = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            elif ch == "\x00":
                n += 1
        elif ch == '"':
            in_str = True
    return n

_TEMPLATE_RE = re.compile(r"#\{")

def _load_chain_issues(obj) -> list:
    """返回「加载链完整性」的问题清单（空 = 无异常）；`obj` 非对象时返回空。"""
    issues: list = []
    if not isinstance(obj, dict):
        return issues
    children = obj.get("children")
    if "children" not in obj:
        issues.append("children 缺失（框架按数组取，缺失即抛）")
    elif not isinstance(children, list):
        issues.append("children 不是数组（期望数组，实为 %s）" % type(children).__name__)
    elif not children:
        issues.append("children 为空数组（框架取 children[0]，下标 0 必须存在）")
    else:
        first = children[0]
        if not isinstance(first, dict):
            issues.append("children[0] 不是对象（框架取 children[0] 为对象，否则即抛）")
        elif "configs" not in first:
            issues.append("children[0].configs 缺失（框架按对象取，缺失即抛）")
        elif not isinstance(first.get("configs"), dict):
            issues.append("children[0].configs 不是对象（期望对象，实为 %s）"
                          % type(first.get("configs")).__name__)
    roles = obj.get("roles")
    if "roles" not in obj:
        issues.append("roles 缺失（框架按对象取，缺失即抛）")
    elif not isinstance(roles, dict):
        issues.append("roles 不是对象（期望对象，实为 %s）" % type(roles).__name__)
    return issues

def _store_load_chain_issues(obj) -> list:
    """返回「数据加载链」问题清单（空 ＝ 有加载通路 / 无 store / `obj` 非对象）。

    判据（⚠️ **取页口径**：`check` 面对**任意** `.xwl`，按**内容级**认页，页内有 `type == "store"` 就查；见 `references/faq.md` ⑧）：
      ① 页内有 `store`，且**没有任何** `configs.autoLoad` ∈ {`True`, `"true"`, `"1"`}；
      ② 且**承载 JS 的字符串**（带 `type` 的节点的 `events.*` 值 ＋ `configs` 字符串值）里
         扫不到 `.load(` / `store.reload(` —— ⚠️ 逐段过 `strip_js_comments`（注释里的不算）；
         ⚠️ 裸 `reload(` 不算（会误命中 `Wb.reload(`）、`Wb.request` 也不算；
      ③ ①② 同时成立 ⇒ 报一条。

    ⚠️ **遍历只走 `children`**（⛔ 不下钻 `configs`）——
       `configs` 里的内联对象会成"幻影控件"（同 `_iter_controls` 的用途边界）。
    """
    issues: list = []
    if not isinstance(obj, dict):
        return issues

    stores: list = []
    chunks: list = []

    def walk(o) -> None:
        if isinstance(o, list):
            for v in o:
                walk(v)
            return
        if not isinstance(o, dict):
            return
        if isinstance(o.get("type"), str):
            if o.get("type") == "store":
                stores.append(o)
            evs = o.get("events")
            if isinstance(evs, dict):
                for v in evs.values():
                    if isinstance(v, str) and v.strip():
                        chunks.append(v)
            cfgs = o.get("configs")
            if isinstance(cfgs, dict):
                for v in cfgs.values():
                    if isinstance(v, str) and v.strip():
                        chunks.append(v)
        walk(o.get("children"))

    walk(obj)
    if not stores:
        return issues
    for st in stores:
        cfg = st.get("configs")
        val = cfg.get("autoLoad") if isinstance(cfg, dict) else None
        # `strip()` 必须与「主 grid 的 store.autoLoad」提示（`_main_grid_autoload_note`）**同口径**：
        #   只 `lower()` 时 `" true "` 会在这里判「无加载通路」、在那边判「命中」⇒ 同一文件同时
        #   得到两条**互相矛盾**的结论（`[warn] ⑧` ＋ `[note] 主 grid … autoLoad`）。
        if val is True or (isinstance(val, str) and val.strip().lower() in ("true", "1")):
            return issues
    scan = "\n".join(strip_js_comments(c) for c in chunks)
    if ".load(" in scan or "store.reload(" in scan:
        return issues
    issues.append(
        "store 无加载通路：%d 个 store 既无 `autoLoad`，页内也扫不到 `.load(` / `store.reload(`"
        " —— 结果表可能永不加载。⚠️ 本项是**负向断言**：窗口内嵌 / 窗口子页（由父页 load）、"
        "运行时动态绑定时不适用，须结合**源页语义**与**引入方式**人工确认" % len(stores)
    )
    return issues

def _scan_cfg_types(obj) -> tuple:
    """⑩：逐节点扫 `configs` 的**值类型**。

    返回 `(hits, n_nodes)`：`hits` ＝ `[(节点路径, itemId, 键, 值展示串, python 类型名)]`
    （空 = 无命中）；`n_nodes` ＝ **实际扫过的 `configs` 为 dict 的节点数**（供 `[ok]` 行的量纲）。
    **纯数据、不打印**。
    · 节点路径 —— 与 `sqlrefs` 的落点同一种写法（`"/".join(str(x) for x in path)`，根为空串）；
    · 值展示串 —— JSON 形态（`300` / `true`）并**截断到 80 字符**（避免 `pickList` 那种大数组刷屏），
      转不出时退 `repr()`；
    · 迭代序 —— `_iter_controls` 的文档序 ＋ `configs` 的插入序 ⇒ 输出确定、可 diff。
    """
    hits: list = []
    n_nodes = 0
    for _n, _t, cfg, path, _anc, _cont, _key in _iter_controls(obj):
        if not isinstance(_n.get("configs"), dict):
            continue          # `configs` 缺失 / 非 dict ⇒ 没有"值类型"可判（口径见上方注释）
        n_nodes += 1
        for k, v in cfg.items():
            if isinstance(v, str):
                continue
            hits.append(("/".join(str(x) for x in path), cfg.get("itemId"), k,
                         _cfg_val_text(v), type(v).__name__))
    return hits, n_nodes

def _cfg_val_text(v, limit: int = 80) -> str:
    """把 `configs` 的非 str 值渲染成**有界**的展示串（供 ⑩ 的明细行）。"""
    try:
        s = json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        s = repr(v)
    return s if len(s) <= limit else s[:limit] + "…"

_MAIN_GRID_UNKNOWN = "主 grid 未识别，请人工确认"

_MAIN_GRID_STORE_NOT_CHILD = ("主 grid 未识别（store 不在主 grid 的直接子节点），请人工确认"
                              "（主 grid `%s` 下无直接子 `store`，深层有 %d 个；"
                              "本次未判 store.autoLoad）")

def _main_grid_autoload_note(obj) -> str:
    """页面主 grid 的子 `store` 用 `autoLoad` 自动加载 ⇒ 返回 `[note]` 正文；否则返回空串。

    ⭐ 本判据有**四种**情形（⛔ 别把它们混成一种）：
      ① **文件里一个 `grid` 都没有** ⇒ **不适用、不打**（片断页 / 数据载体 / SQL 文件，没有"主 grid"
         这个对象 ⇒ 没有 `store.autoLoad` 可判）。⚠️ 这一支**不是**「静默跳过一条可判的缺陷」：
         没有 grid 就没有可判对象。实测该仓 400 份随机抽样里 **337 份没有 grid**，若在这里也报
         一句，note 会在 **84%** 的文件上恒亮、把真命中（12 份）淹掉 —— 与本仓「恒亮 ⇒ 淹没真问题」
         同型，故必须区分；
      ② **有 `grid` 但判不出主 grid** ⇒ 返回 `_MAIN_GRID_UNKNOWN` ＋ 说明（**⛔ 不静默、⛔ 不判红**）；
      ③ **定位到主 grid，但它没有直接子 `store` 而后代里有** ⇒ 返回
         `_MAIN_GRID_STORE_NOT_CHILD`（**⛔ 不静默放过** —— 本轮修的就是「`grid > panel > store`
         完全静默」这条漏报；也⛔ 不下钻判深层 store，理由见该常量的注释）；
      ④ **定位到主 grid 且有直接子 `store`** ⇒ 判**全部**直接子 `store` 的 `autoLoad`
         （**任一**为真即命中；⛔ 只看第一个 —— 多 store 时结论不该取决于文档序）：
         · 都没写 `autoLoad`（或写了假值）⇒ 空串（无从判、也无需提示）；
         · 任一 ∈ `{True, "true", "1"}`（字符串**去首尾空白**后按小写比，与 ⑧ 同一判据）⇒ 一条提示。
    """
    grid = _main_grid_node(obj)
    if grid is None:
        if _first_control_of_type(obj, "grid") is None:
            return ""
        return (_MAIN_GRID_UNKNOWN
                + "（本页有 grid，但按「① `viewport` 下首个 `grid`」"
                  " / 「② 首个 `tab` 之内首个 `grid`」都定位不到主 grid；本次未判 store.autoLoad）")
    # **全部**直接子 store —— 任一 `autoLoad` 命中即算（⛔ 不 break 在第一个）。
    stores: list = []
    kids = grid.get("children")
    if isinstance(kids, list):
        for c in kids:
            if isinstance(c, dict) and c.get("type") == "store":
                stores.append(c)
    if not stores:
        deep = sum(1 for _n, _t, *_rest in _iter_controls(grid) if _t == "store")
        if deep <= 0:
            return ""
        gid = (grid.get("configs") or {}).get("itemId") if isinstance(grid.get("configs"), dict) else None
        return _MAIN_GRID_STORE_NOT_CHILD % (gid or "itemId 未命名", deep)
    hit = False
    for st in stores:
        cfg = st.get("configs")
        val = cfg.get("autoLoad") if isinstance(cfg, dict) else None
        if val is True or (isinstance(val, str) and val.strip().lower() in ("true", "1")):
            hit = True
            break
    if not hit:
        return ""
    gid = (grid.get("configs") or {}).get("itemId") if isinstance(grid.get("configs"), dict) else None
    return ("主 grid（%s）的 store 用了 `autoLoad` 自动加载：初始化加载**不经过**查询条件面板 ⇒ "
            "页面赋的默认查询条件不会被带上、默认筛选形同虚设。规范：主 grid 一律 "
            "`autoLoad:\"false\"`；需要首屏就查 ⇒ 在加载逻辑里先赋默认查询条件、再代码触发"
            "「查询」按钮的点击事件" % (gid or "itemId 未命名"))

_EXEC_STATES = ("通过", "失败", "未完成", "不适用", "未选择")

def artifact_assess(items, *, call_ok, object_ok):
    """把一次成果物检查拆成调用、对象、覆盖三个维度。

    执行状态仍用通过／失败／未完成／不适用／未选择。三个维度可同时成立。
    必需项上的「未选择」是缺口，保持原词，不改成不适用。
    """
    rows = []
    gaps = []
    failed = False
    for it in items:
        state = it["state"]
        if state not in _EXEC_STATES:
            raise ValueError("未知执行状态：%s" % state)
        required = bool(it.get("required"))
        rows.append({"id": it["id"], "state": state, "required": required})
        if state == "失败":
            failed = True
        if required and state != "通过":
            gaps.append(it["id"])
    coverage = "完成" if not gaps else "未完成"
    qualified = _artifact_qualified(bool(call_ok), bool(object_ok), coverage, failed)
    return {
        "call_ok": bool(call_ok),
        "object_ok": bool(object_ok),
        "coverage": coverage,
        "qualified": qualified,
        "items": rows,
        "gaps": gaps,
    }

def _artifact_qualified(call_ok, object_ok, coverage, failed):
    """覆盖未完成时结论不是合格。对象合格不能代替覆盖完成。"""
    if coverage != "完成":
        return False
    return bool(call_ok and object_ok and not failed)

def format_artifact(view) -> str:
    """三个维度各占一行，结论单独一行。"""
    lines = [
        "调用成功：%s" % ("是" if view["call_ok"] else "否"),
        "对象合格：%s" % ("是" if view["object_ok"] else "否"),
        "覆盖完成：%s" % view["coverage"],
        "结论：%s" % ("合格" if view["qualified"] else "不合格"),
    ]
    for row in view["items"]:
        lines.append("执行状态 %s：%s" % (row["id"], row["state"]))
    if view["gaps"]:
        lines.append("必需范围缺口：%s" % "、".join(view["gaps"]))
    return "\n".join(lines)

class ArtifactSnapshots:
    """同一快照只采用一份证据。摘要不变则复用；变了则旧证据作废。"""

    def __init__(self):
        self._saved = {}

    def run(self, key, digest, producer):
        prev = self._saved.get(key)
        if prev is not None and prev[0] == digest:
            view = dict(prev[1])
            view["reuse"] = True
            view["note"] = "同一快照，复用既有证据"
            return view
        view = dict(producer())
        if prev is not None:
            view["reuse"] = False
            view["stale"] = True
            view["note"] = "文件或依赖已变，旧证据失效"
        else:
            view["reuse"] = False
            view["note"] = "本次执行"
        self._saved[key] = (digest, dict(view))
        return view

def js_artifact(*, node_found, js_required, object_ok, call_ok=True):
    """未声明 JS 必需时返回 None，调用方保持原有 check 结论。

    声明必需且 node 缺失时，覆盖为未完成，结论不是合格。
    """
    if not js_required:
        return None
    state = "通过" if node_found else "未完成"
    return artifact_assess(
        [{"id": "js", "state": state, "required": True}],
        call_ok=call_ok,
        object_ok=object_ok,
    )

def cmd_check(args) -> int:
    # 注册表事实源：一次命令上下文只加载一次 —— 入口清身份缓存（跨命令不复用旧缓存）。
    _registry_reset()
    # ⚠️ `no_js` 一律 `getattr(..., False)` 取：本仓惯用「手工 Namespace」（`selftest._run_check`
    #    只带 `{files,node,no_js}`、`_post_check` 自带该键）⇒ 属性缺失时按 False，⛔ 别改回直取。
    no_js = getattr(args, "no_js", False)
    node = find_node(args.node)
    if node is None and not no_js:
        print("[warn] 未找到 node，事件 JS 语法校验被跳过（用 --node 指定，或 --no-js 静音）")

    # `--controls` **取不到注册表 ⇒ 记标志、全部文件照跑，末了 `rc=2`**（⛔ 不再早早 `return`）。
    #   契约：路径不存在 / 读不了 / 不是可解析的 JSON（含"是 JSON 但里面一个控件 type 都没有"）
    #   属**调用方配置错**，⛔ 不是被检文件的内容缺陷 ⇒ 走 `rc=2` 的**用法错**契约（与 `patch --ops`
    #   读不动、`edit --old-file` 指向不存在同一种"参数给错即 rc=2"，⛔ 不新造标记）。
    #   ⚠️ 为什么必须进 rc：原行为只 `[warn]`、不进 rc ⇒ 路径写错时「校验过」**恒真**（假绿）。
    #   ⚠️ **为什么不再早退**（本轮修）：早退会把 `①②③④⑤⑥⑦⑧⑩⑪` 的**逐文件结论整段吞掉**
    #      （实测带 2 个文件时输出从 10 行缩到 3 行、连 `=== check:` 段都没有）—— 用户拿不到
    #      任何"文件本身好不好"的信息，而注册表只影响 ⑨ 与 ⑥-ext 两项。故改为：**只跳过那两项**，
    #      其余照跑；全部跑完后打一行 `[note]` 说明 + `=== 结果: FAIL` + `rc=2`。
    #   ⚠️ ⛔ 这一行**不用 `[FAIL]` 标记**：本仓行首标记是**闭集**（`[ok]/[note]/[warn]/[FAIL]`），
    #      而 `[FAIL]` 一律指「被检**文件**有缺陷」；本条是**调用方把参数给错**（文件本身可能
    #      完全正常）⇒ 用既有语义最贴的 `[note]`（＝不做判定、只告知），免得用户去改文件。
    #      ⛔ 也**不新造标记**（如 `[拒跑]`）：那会新开一个对外文案面、语料面也得跟着长。
    #   ⚠️ 不影响写盘路径：`_post_check` 的 Namespace 没有 `controls` 键（getattr ⇒ None）。
    #   ⚠️ **注册表只读一次**：入口这里解析一次、结果 `_reg` 传给 `_check_registry_dims`
    #      （大注册表不能被重复解析）。
    _controls = getattr(args, "controls", None)
    _reg = None
    _ctl_bad = False
    if _controls:
        _reg = _registry_configs(_controls)
        _ctl_bad = _reg is None

    failed = False
    # ⑨「键不在注册表」的运行级汇总计数（**warn、不进 rc**）—— 跨 `args.files` 累计，
    # 供循环末尾打**一行汇总**（明细随各文件段打印）。
    reg_hits_all = 0
    reg_files_all = 0
    # ⑩「configs 值类型」的运行级汇总计数（**FAIL、进 rc**）—— 同 ⑨ 的形态：明细随各文件段
    # 打印（进 `errors`）、循环末尾打**一行跨文件汇总**。
    cfg_nodes_all = 0
    cfg_hits_all = 0
    cfg_files_all = 0
    # 判定集合（**内部机制、不改 CLI 面貌**）：调用方显式给 `checks` 时优先；没给则由
    # `--no-js` / `--no-itemid` / `--no-cfgtype` 回退到「全量 1–9 与 ⑪」。起因：第 ⑧ 维只该在 `check`
    # 出现、**不进写盘后自检**（`_post_check` 传 1–6）—— 由调用方说"跑哪几项"，而非让 ⑧ 猜"是不是自检"。
    # ⚠️ 第 ⑨ 个编号（`9`）＝ `⑩ configs 值类型`（判据与注册表无关，故 `--controls` 不影响它）。
    # ⚠️ 必须 `getattr(..., None)`：本仓惯用「手工 Namespace」，`selftest` 的 `_run_check`
    #    只带 `{files,node,no_js}`；直接取 `args.checks` 会让十余条 check 断言齐 `AttributeError`。
    checks = getattr(args, "checks", None)
    if checks is None:
        checks = {1, 2, 3, 4, 5, 6, 7, 8, 9, 11}
        if no_js:
            checks.discard(6)
        if getattr(args, "no_itemid", False):
            checks.discard(7)
        if getattr(args, "no_cfgtype", False):
            checks.discard(9)
    for path in args.files:
        print(f"=== check: {path}")
        errors: list[str] = []
        try:
            text, has_bom = decode(path)
        except UnicodeDecodeError as exc:
            # 与 `decode` 的 `XwlLoadError` **同一段**文案（同一个常量）—— 两处必须同源。
            print("  [FAIL] " + _NOT_UTF8_HINT)
            print(f"         （原始错误：{exc}）")
            failed = True
            continue
        except Exception as exc:  # noqa: BLE001
            print(f"  [FAIL] 无法读取: {exc}")
            failed = True
            continue

        # ① BOM
        if has_bom:
            errors.append("① 文件带 UTF-8 BOM（必须无 BOM）")

        # ② 换行：按**风格集合**判 —— 混用（≥2 种）判 FAIL；**纯 CR 降为 [warn]**
        #    （加载器接受 CR，但设计器/仓库从不产出这种形态 ⇒ 值得注意、不算格式错）。
        eol_warns: list[str] = []
        n_crlf = text.count(CRLF)
        bare_lf = text.count("\n") - n_crlf
        bare_cr = text.count("\r") - n_crlf
        styles = eol_styles(text)
        if len(styles) > 1:
            errors.append(
                f"② 换行混用：{n_crlf} 个 CRLF + {bare_lf} 个裸 LF + {bare_cr} 个裸 CR"
                f"（同一文件必须一致）"
            )
        elif styles == {"cr"}:
            eol_warns.append(
                "该文件是 CR 换行（加载器接受，但设计器/仓库从不产出这种形态；改动它会整份 diff）"
            )

        notes: list[str] = []
        # 「单行形态」的判据 = **任何换行都没有** —— 用 `ANY_EOL_RE` 判真·无换行，
        # 而不是只数 `\n`/`\r\n`（那样纯 CR 文件会同时得到「单行形态」note 与纯 CR 提示，自相矛盾）。
        if text.strip() and not ANY_EOL_RE.search(text):
            notes.append(
                "该文件是单行形态（无任何换行）。可用 `xwl.py expand` 转成规范多行；"
                "**不要**把多行文件改成单行。"
            )
        elif styles == {"lf"}:
            notes.append("该文件是 LF 换行（设计器在服务器上的产物形态），合法。")

        lines = ANY_EOL_RE.split(text)

        # ③ 反斜杠 + 空白
        bad_ws = [i + 1 for i, ln in enumerate(lines) if re.search(r"\\[ \t]+$", ln)]
        if bad_ws:
            errors.append(
                f"③ 第 {bad_ws[:10]} 行以「反斜杠+空白」结尾（续行符后不能有空格/Tab）"
            )

        # ⑤ 末行不得以续行符结尾。⚠️（行尾续行符检查）先**剥净尾空**再判 —— `ANY_EOL_RE.split` 对「以换行
        #   结尾」的文本**每多一个尾空行就多切出一个空串** ⇒ **只剥一层仍会漏判**（+1 / +2 尾空行
        #   都不命中）⇒ 改「去掉末尾换行后取最后一段」。
        _txt = text.rstrip("\r\n")
        _last = ANY_EOL_RE.split(_txt)[-1] if _txt else ""
        if _last.endswith("\\"):
            errors.append("⑤ 末行以反斜杠结尾（最后一行不能加续行符）")

        # ④ 加载器等价解析 —— 三类「不能加载」分开说：空文件 / 设计器模板 / 真坏。
        #    三者 rc 都是 1（确实加载不了），但把三句混成一句会让用户误判成"格式错误"，
        #    尤其空文件（尚未建内容）与 dev/template 下的模板（本就不是可加载页面）。
        obj = None
        try:
            obj = parse_xwl(text)
        except Exception as exc:  # noqa: BLE001
            # 宽容面（加载器接受、`json` 拒绝的那几类）由**公共入口** `loader_parse` 负责，
            #   `check`／`params`／`dump` 共用同一份 ⇒ 三条命令不可能再对同一文件给出两套结论。
            #   ⚠️ 一般仍用第一次 `parse_xwl` 的错；只有宽入口命中明确的裸字符串
            #      控制字符异常时才优先保留，避免丢类型、坐标和修复动作。
            #   ⚠️ 这里调的是 `loader_parse`（内部**最后仍交回 `parse_xwl` 取值**）—— 所以把
            #      `parse_xwl` 收严/改坏时，④ 会跟着红，不会被宽容面救活。
            wide_exc = None
            try:
                wide = loader_parse(text)
            except Exception as candidate_exc:  # noqa: BLE001
                wide_exc = candidate_exc
                wide = None
            if wide is not None:
                obj = wide
            elif not text.strip():
                errors.append("④ 这是空文件（尚未建内容），不是格式错误 —— 但它无法被加载器加载")
                notes.append("空文件常**集中出现**、不是均匀形态（多半是脚本只建了文件、"
                             "没填内容）。")
            elif _TEMPLATE_RE.search(text):
                errors.append("④ 疑似设计器模板 / 含模板变量（结构位有 `#{…}`），本就不是可加载页面")
            else:
                shown = _preferred_parse_error(exc, wide_exc)
                errors.append(f"④ 加载器等价解析失败: {shown}")

        bad_events = set()
        # ⑥ 事件 JS 语法
        events: list[tuple[str, str]] = []
        _js_box = getattr(args, "js_detail", None)
        if obj is not None and node and not no_js and 6 in checks:
            if isinstance(_js_box, dict):
                # 写后采集：与写前门禁同一套逐事件判定（拿得到 error/syntax）。
                # 对外错误行仍按 events.<名> 报，集合与判定不变。
                events = [(str(n), c) for _p, n, c in _iter_events(obj)]
                _ev_keys = []
                for _p, name, code in _iter_events(obj):
                    _ev_keys.append((tuple(_p), name))
                _ev_labels, _ev_notes = _event_labels(_ev_keys)
                _ev_rows = list(_iter_events(obj))
                _ev_verdicts = _js_verdicts(node, [code for _p, name, code in _ev_rows])
                for (_p, name, code), verdict in zip(_ev_rows, _ev_verdicts):
                    if verdict == "ok":
                        continue
                    if verdict.startswith("bad:"):
                        bad_events.add((tuple(_p), name))
                    head = verdict.split(":", 1)[-1].splitlines()[0] if ":" in verdict else verdict
                    head = _js_err_head(head) if verdict.startswith("bad:") else head
                    errors.append("⑥ events.%s JS 语法错误: %s" % (name, head or "语法错误"))
                    _st = "error" if verdict.startswith("error:") else "syntax"
                    _slot = _js_box.setdefault("js", {"state": _st, "events": []})
                    if _st == "error":
                        _slot["state"] = "error"
                    _shown = _ev_labels.get((tuple(_p), name), _fmt_keypath(_p) + "#" + str(name))
                    _slot["events"].append("%s %s" % (_shown, head))
            else:
                rows = list(_iter_events(obj))
                events = [(name, code) for _, name, code in rows]
                results = node_check_many(node, [code for _name, code in events])
                for (event_path, name, _code), (ok, err) in zip(rows, results):
                    if not ok:
                        bad_events.add((tuple(event_path), name))
                        head = _js_err_head(err)
                        errors.append(f"⑥ events.{name} JS 语法错误: {head}")

        style_mode = getattr(args, "style_check", None)
        style_rc, style_lines = _style_gate(style_mode, obj, _controls, bad_events=bad_events)
        for line in style_lines:
            print(line)

        # ⑦ 注册键重名（分级）—— 按 `normalName || itemId` 分组；只有「重名 **且** 已被
        #    事件 JS 引用」才算 FAIL（**只两级**：被引用 error / 未被引用 benign）
        itemid_warns: list[str] = []
        itemid_note = ""
        no_itemid = bool(getattr(args, "no_itemid", False))
        ctl_c = None
        if obj is not None and ((not no_itemid and 7 in checks) or 11 in checks):
            ctl_c = discover_controls(path)
        if obj is not None and not no_itemid and 7 in checks:
            rep = audit_itemids(obj, controls_path=ctl_c)
            for _reserved in rep.get("reserved_notes") or []:
                notes.append(_reserved)
            # 注册表来源 —— 与 `itemids` / `params` 逐字同一句（三处复用 controls_source_line）
            print("  " + controls_source_line(ctl_c))
            for m in rep["errors"]:
                errors.append(f"⑦ {m}")
            itemid_warns = rep["warns"]
            n_g = len(rep["groups"])
            if n_g:
                itemid_note = (f"⑦ 注册键重名 {n_g} 组（error {len(rep['errors'])} / "
                               f"benign {rep['n_benign']}）"
                               f" —— 明细: `xwl.py itemids {os.path.basename(path)}`")

        slot_warns: list[str] = []
        if obj is not None and 11 in checks:
            _slot_msgs = scan_slot_issues(obj, ctl_c)
            _slot_mode = getattr(args, "slot_check", None)
            if _slot_mode is None and getattr(args, "strict", False):
                _slot_mode = "error"
            if _slot_mode == "error":
                errors.extend("⑪ " + msg for msg in _slot_msgs)
            else:
                slot_warns = _slot_msgs

        # ⑨ 校 configs 键合法性＋ ⑥ 扩到 configs 内标 [js] 的键
        #    ⚠️ **只在显式给 `--controls` 时跑**（判据来源是注册表）⇒ 默认整段不跑、输出逐字节不变。
        #    ⚠️ 必须落在 `if errors`（下面）**之前**：⑥-ext 的**语法错**是**进 rc** 的判定，
        #       若放在汇总行/⑧ 之后再判，会出现「先打 `-> OK`、再打 `[FAIL] ⑥`」的自相矛盾。
        #       （⑨ 已改 **warn**、本就不再进 rc；它仍在此处算，只为与 ⑥-ext 同源取注册表。）
        reg_show: list[str] = []
        reg_warn: list[str] = []
        # 注册表取不到时（`_ctl_bad`）**只跳过本块**（⑨ 与 ⑥-ext）—— 其余各项照跑，
        # 理由见函数入口那段注释（早退会吞掉逐文件结论）。
        if obj is not None and _controls and _reg is not None:
            _rf, reg_show, reg_warn, _nh = _check_registry_dims(obj, _controls, node, no_js,
                                                              reg=_reg)
            errors.extend(_rf)      # 仅 ⑥-ext（configs 内联 [js] 语法错）进 rc；⑨ 已降为 warn
            if _nh:
                reg_hits_all += _nh
                reg_files_all += 1

        # ⑩ configs 值类型（**FAIL、进 rc**）—— 明细进 `errors`（随 `[FAIL]` 打印），
        #    跨文件的汇总行在循环末尾打（与 ⑨ 的运行级汇总同形态）。
        #    ⚠️ 判据与注册表**无关** ⇒ 给了 `--controls` 也不改结论；`--no-js` 亦无关。
        #    ⚠️ 只判**类型**：`"300px"` 仍是 str ⇒ 不报（判语义会把注释 / 表达式误杀）。
        cfg_n_nodes = 0             # 本文件扫过的 `configs` dict 节点数（供 `[ok]` 行的量纲）
        if obj is not None and 9 in checks:
            _cfg_hits, cfg_n_nodes = _scan_cfg_types(obj)
            if _cfg_hits:
                # 量纲：**节点数按"真有命中的节点"去重**（一个节点多键命中只算 1 个节点），
                # 处数 = 命中条数 —— 与 ⑨ 的「N 个节点」同义，⛔ 别拿"每文件加 1"充节点数。
                cfg_nodes_all += len({h[0] for h in _cfg_hits})
                cfg_hits_all += len(_cfg_hits)
                cfg_files_all += 1
                for _pth, _iid, _ck, _cv, _ct in _cfg_hits:
                    errors.append("⑩ %s %s.%s = %s (%s)"
                                  % (_pth or "<根>", _iid or "?", _ck, _cv, _ct))

        if errors or style_rc:
            for e in errors:
                print(f"  [FAIL] {e}")
            print("  -> FAIL")
            failed = True
        else:
            print("  [ok]   ① BOM  ② 换行一致  ③ 续行空白  ④ 解析  ⑤ 末行结构")
            # ⑥⑦ 无论跑没跑都要留一行 —— 否则通过态下这两项会整段消失，用户只看到
            # `[ok] ①–⑤` 那一行，分不清 ⑥⑦ 是**真跑了**还是**被跳过**；
            # 而且 `--no-js` 与 `--no-js --no-itemid` 的输出会长得一模一样。
            if no_js:
                print("  [note] ⑥ 事件 JS 语法校验：已按 `--no-js` 跳过")
            elif node is None:
                print("  [note] ⑥ 事件 JS 语法校验：未找到 node，已跳过（见上方 warn）")
            elif events:
                print(f"  [ok]   ⑥ {len(events)} 个事件 JS 语法全部通过")
            else:
                print("  [ok]   ⑥ 无 events 节点")
            if no_itemid:
                print("  [note] ⑦ 注册键重名分级：已按 `--no-itemid` 跳过")
            elif itemid_note:
                print("  [ok]   " + itemid_note)
            else:
                print("  [ok]   ⑦ 无重名")
            for _ln in reg_show:
                print("  " + _ln)
            # ⑩ 与 ⑥⑦ 同一条纪律：**通过态也要留一行** —— 否则"跑了且干净"与"根本没跑"
            #   在输出上无法区分（`--no-cfgtype` 静音后更是完全一样）。
            #   ⚠️ 判据用 `args.no_cfgtype` 而**不是** `9 in checks`：写盘后自检
            #      （`_post_check`）传的是 `checks={1..6}`、根本没带这个开关 ⇒ 若按 `9 in checks`
            #      判，`patch` 的输出会凭空多出一行（正常文件 stdout 必须逐字节不变）。
            if getattr(args, "no_cfgtype", False):
                print("  [note] ⑩ configs 值类型：已按 `--no-cfgtype` 跳过")
            elif 9 in checks and obj is not None:
                print(f"  [ok]   ⑩ configs 值类型：{cfg_n_nodes} 个节点、0 个非字符串值")
            print("  -> OK")
        for w in eol_warns:
            print(f"  [warn] {w}")
        for w in itemid_warns:
            print(f"  [warn] {w}")
        for w in slot_warns:
            print(f"  [warn] ⑪ {w}")
        for w in reg_warn:
            print(f"  [warn] {w}")
        for n in notes:
            print(f"  [note] {n}")
        # ⑧ 加载链完整性（**只提示、不进 rc**）—— 判据见 `_load_chain_issues`（结构位三条）
        #    ＋ `_store_load_chain_issues`（数据加载链；同为 warn、不进 rc）。
        #    ⚠️ 必须打在 `if errors … else …`（916–939）**之外**：④ 失败（`obj is None`）时
        #       也要留一行"因解析失败跳过"，塞进 `else` 会让 FAIL 时 ⑧ 消失。
        if 8 in checks:
            if obj is None:
                print("  [note] ⑧ 加载链完整性：因解析失败跳过")
            else:
                _chain = _load_chain_issues(obj) + _store_load_chain_issues(obj)
                if _chain:
                    for _cw in _chain:
                        print(f"  [warn] ⑧ 加载链完整性：{_cw}")
                else:
                    print("  [note] ⑧ 加载链完整性：无异常")

        # 主 grid 的 `store.autoLoad` 提示（**无编号、`[note]`、不进 rc**；判据见
        # `_main_grid_autoload_note`）。位置与 ⑧ 并列、同在 `if errors … else …` **之外**
        # ⇒ 文件本身 FAIL 时这句照样打得出来。
        # ⚠️ 闸写的是 `8 in checks`，但 **本项不属于 ⑧**：只是**借用 ⑧ 的闸**来复用本仓已有的
        #     「只在 `check` 出现、不进写盘后自检」机制 —— `_post_check` 传 `checks={1..6}`
        #     是它**不进写盘路径的唯一原因**（⛔ 别把 `8` 改成 `9`：那会被 `--no-cfgtype` 顺带关掉；
        #     也⛔ 别改成无条件执行：那会给 `patch` 的输出加行＝行为突变）。
        # ⚠️ ⛔ 不受 `--no-cfgtype` 管：那个开关的名字与射程都是 `configs` **值类型**（⑩），
        #     与自动加载语义无关 ⇒ 本项**常开、只 note**（有意不为它单设开关：它不进 rc，
        #     静音需求可用 `grep -v '\[note\]'` 满足）。
        if 8 in checks and obj is not None:
            _mg_note = _main_grid_autoload_note(obj)
            if _mg_note:
                print(f"  [note] {_mg_note}")

    # ⑨「键不在注册表」的**运行级一行汇总**（warn、不进 rc）—— 明细已随各文件段打印。
    #    独立成行是为便于人读（一次 `check` 可能带多个文件 ⇒ 需要跨文件总数）。
    if reg_hits_all:
        print(f"  [warn] ⑨ configs 键不在注册表：{reg_hits_all} 个节点（涉及 {reg_files_all} 个文件）"
              " —— 明细见上方各文件段")
    # ⑩「configs 值类型」的**运行级一行汇总**（FAIL、进 rc）—— 明细已随各文件段打 `[FAIL]`。
    #    量纲与 ⑨ 对齐（"N 个节点（涉及 M 个文件）"），并额外给**处数**：一个节点可能多键命中。
    if cfg_hits_all:
        print(f"  [FAIL] ⑩ configs 值类型：{cfg_nodes_all} 个节点 / {cfg_hits_all} 处"
              f"（涉及 {cfg_files_all} 个文件） —— 明细见上方各文件段")
    # `--controls` 取不到的**运行级说明**（`[note]`、但**进 rc=2**：属调用方用法错）。
    #   打在**全部文件跑完之后** —— 上面 ①②③④⑤⑥⑦⑧⑩⑪ 的逐文件结论已经完整产出，
    #   这句只解释"为什么没有 ⑨ / ⑥-ext"以及"为什么 rc=2"。
    if _ctl_bad:
        print("  [note] --controls 取不到控件注册表: %s"
              "（这属**调用方配置错**：路径不存在 / 不可读 / 不是可解析的 JSON；"
              "⛔ 不是被检文件的内容缺陷。①②③④⑤⑥⑦⑧⑩⑪ 已照常判定，⑨ 与 configs 内联 [js] 未校）"
              % _controls)
        failed = True
        print("=== 结果:", "FAIL")
        return 2
    _js_view = js_artifact(
        node_found=node is not None,
        js_required=bool(getattr(args, "js_required", False)),
        object_ok=not failed,
    )
    if _js_view is not None and _js_view["coverage"] != "完成":
        print(format_artifact(_js_view))
        print("=== 结论: 不合格")
        return 1 if failed else 0
    print("=== 结果:", "FAIL" if failed else "ALL OK")
    return 1 if failed else 0

