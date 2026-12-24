# -*- coding: utf-8 -*-
"""itemId / normalName 注册键审计、重名建议与 itemids 命令。"""
from __future__ import annotations

import json
import os
import re
import sys

from wb_xwl.codec import XwlLoadError, load_xwl
from wb_xwl.controls import (
    _IID_COL_TYPES,
    _IID_GRID_TYPES,
    _IID_JS_IDENT_RE,
    _registry_configs,
    _registry_reset,
    controls_source_line,
    discover_controls,
    editor_types,
    field_types,
    normalname_types,
)
from wb_xwl.files import cmd_hint
from wb_xwl.requests_xwl import _extract_app_refs
from wb_xwl.slots import (
    _analyze_slots_impl,
    _auto_names_map,
    _parent_info,
    is_reserved_slot,
)
from wb_xwl.tree import (
    _anc_str,
    _children_summary,
    _iter_controls,
    _node_hint,
    collect_events,
    itemid_hits,
)

_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")

def _distinguisher(parent_itemid: str) -> str:
    """取父级 itemId 的"区分段" —— 末个驼峰/下划线段（`gridW`→`W`、`gridUser`→`User`）。"""
    p = parent_itemid
    if "_" in p:
        tail = [x for x in p.split("_") if x]
        return tail[-1] if tail else p
    parts = _CAMEL_RE.findall(p)
    if len(parts) >= 2:
        return parts[-1]
    return p

def suggest_normalname(own, cfg, anc, taken) -> tuple:
    """给一个**缺 normalName** 的节点提建议值。返回 `(建议值, 依据)`。

    沿用项目实测惯例：**原名 + 父级 itemId 的区分段**（`tbar` 在 `gridW`/`grid2`/`gridUser` 下
    分别是 `tbarW` / `tbar2` / `tbarUser`）。
    """
    for _t, pi in reversed(anc):
        if not (isinstance(pi, str) and pi and pi != own):
            continue
        d = _distinguisher(pi)
        # 区分段 == 父级全名（说明没切出片段）→ 用下划线；原名是 DB 字段风格也统一用下划线
        sep = "" if (d != pi and own.upper() != own) else "_"
        for cand in ("%s%s%s" % (own, sep, d), "%s_%s" % (own, pi)):
            if cand != own and cand not in taken:
                return cand, "沿用项目惯例：原名 + 父级 '%s' 的区分段" % pi
    for k in ("dataIndex", "name", "text", "fieldLabel"):
        v = cfg.get(k)
        if isinstance(v, str) and v and _IID_JS_IDENT_RE.match(v):
            for cand in (own + v, "%s_%s" % (own, v)):
                if cand not in taken:
                    return cand, "后缀取自 %s=%r" % (k, v)
    n = 2
    while "%s%d" % (own, n) in taken:
        n += 1
    return "%s%d" % (own, n), "无更好线索，退化为序号"

def registry_key(cfg) -> str | None:
    """节点的**注册键** = `normalName || itemId`（normalName 优先；空串视同缺失）。

    与框架 `if(appScope && (normalName||itemId))` 的注册语义一致 —— 重名判定按它分组。
    两者都缺（含空串）⇒ `None`（该节点不进注册键分组）。
    """
    nn = cfg.get("normalName")
    if isinstance(nn, str) and nn:
        return nn
    iid = cfg.get("itemId")
    if isinstance(iid, str) and iid:
        return iid
    return None

def js_refs_of(obj, filtered: bool = True) -> set:
    """文件内**事件 JS** 里引用到的控件名（`app.X` / `app.get('X')` / `app['X']`）。

    - 先 `strip_js_comments` 剔注释 —— 注释里的 `app.X` 不是引用（否则会误报）。
    - 三种写法都认：`app.X`、`app.get('X')`、`app['X']`（`_APP_REF_BRACKET`）。
    - `filtered=True`（默认）：再滤掉 `_APP_REF_RESERVED` 里的方法名/框架成员。
      判定"某个 itemId 是否被引用"时**应传 `filtered=False`** —— 那个名字既已确认是文件内的
      `itemId`，保留表那层"可能只是方法"的歧义就不存在了（`store` / `add` / `items` / `id`
      都是真实存在的 itemId，滤掉会漏判）。
    """
    per_event = [
        _extract_app_refs(code, filtered=filtered)
        for _name, code in collect_events(obj)
    ]
    return set().union(*per_event) if per_event else set()

def suggest_itemid(own, cfg, anc, taken) -> tuple:
    """给一个重名节点提**建议 itemId**（只建议，不自动改）。返回 `(建议值, 依据)`。

    优先级：父级 itemId 前缀（项目里 `panelCustomRecord_ID` 这类既有命名）
            → 自身可辨识字段 → 序号兜底。
    """
    for _t, pi in reversed(anc):
        if isinstance(pi, str) and pi and pi != own:
            cand = "%s_%s" % (pi, own)
            if cand not in taken:
                return cand, "父级 itemId '%s' 作前缀（项目已有此类命名）" % pi
    for k in ("dataIndex", "name", "text", "fieldLabel"):
        v = cfg.get(k)
        if isinstance(v, str) and v and _IID_JS_IDENT_RE.match(v):
            cand = "%s_%s" % (own, v)
            if cand not in taken:
                return cand, "后缀取自 %s=%r" % (k, v)
    n = 2
    while "%s_%d" % (own, n) in taken:
        n += 1
    return "%s_%d" % (own, n), "无更好线索，退化为序号"

class ItemIdError(KeyError):
    """itemId 定位失败（找不到 / 重名需点名）。

    继承 `KeyError` 以兼容旧调用方的 `except KeyError`；
    `str()` 返回可读原文，不带 `KeyError` 那层引号与 `\\n` 转义。
    """

    def __str__(self) -> str:
        return self.args[0] if self.args else ""

def format_itemid_candidates(name, hits, scope_desc="当前范围", all_names=None,
                              controls_path=None) -> str:
    """重名时输出「候选清单 + 建议值」——把选择权交回给用户，工具不猜顺序。

    命中节点本身是槽位三元组时，不生成「建议改名」。普通重名仍保留该块。
    """
    taken = set(all_names or ())
    taken |= {h[2].get("itemId") for h in hits if isinstance(h[2].get("itemId"), str)}
    lines = [
        "configs.itemId == %r 在%s有 %d 个节点 —— `@%s` 不猜顺序。三种出路：" % (
            name, scope_desc, len(hits), name),
        "  ① 点名第 N 个：`@%s#N`（N 从 1 起）" % name,
        "  ② 点明父级作用域：路径里串联 `@` 段，如 [\"@panel1\", \"@%s\"]（后一段只在上一段子树里找）" % name,
        "  ③ 只改真正要改的那个 —— 由下面的父子关系判断",
        "",
        "候选清单：",
    ]
    sug = []
    auto_map = _auto_names_map(controls_path)
    editor_ty = editor_types(auto_map=auto_map)
    for i, (node, t, cfg, path, anc, _c, _k) in enumerate(hits, 1):
        loc = "[" + ", ".join(json.dumps(x) if isinstance(x, str) else str(x) for x in path) + "]"
        lines.append("  #%d  %-12s 祖先: %s" % (i, t, _anc_str(anc)))
        lines.append("      位置: %s" % loc)
        lines.append("      特征: %s" % (_node_hint(cfg) or "（无）"))
        ch = _children_summary(node)
        lines.append("      其下: %s" % (ch or "（无子控件）"))
        if i > 1:
            parent_type, _parent_item, parent_is_root = _parent_info(anc)
            iid = cfg.get("itemId") if isinstance(cfg.get("itemId"), str) else ""
            if is_reserved_slot(parent_type, t, iid, parent_is_root=parent_is_root,
                                editor_ty=editor_ty, auto_map=auto_map):
                continue
            s, why = suggest_itemid(name, cfg, anc, taken)
            sug.append((i, t, s, why))
            taken.add(s)
    if sug:
        lines.append("")
        lines.append("建议改名（**确认后再改**；改名前先确认该名字没有被 JS 引用）——只动 #2 起，#1 保持原名"
                     "（旧代码里 `app.%s` 若已存在，改 #1 才有风险）：" % name)
        for i, t, s, why in sug:
            lines.append("  #%d %-12s → %-28r 依据: %s" % (i, t, s, why))
        lines.append("")
        lines.append("  若采纳，可写成 ops（改完请跑 `xwl.py itemids` 复核，并同步改 JS 里的引用）：")
        for i, t, s, _w in sug[:3]:
            p = hits[i - 1][3] + ["configs", "itemId"]
            lines.append('    {"op":"set","path":%s,"value":%s}' % (
                "[" + ", ".join(json.dumps(x) if isinstance(x, str) else str(x) for x in p) + "]",
                json.dumps(s, ensure_ascii=False)))
    lines.append("")
    lines.append("全量重名报告（含分级与建议）：" + cmd_hint("itemids <file> --dups-only"))
    return "\n".join(lines)

def audit_itemids(obj, js_refs=None, controls_path=None) -> dict:
    """给文件里每个**注册键** `normalName || itemId` 重建组并定级（**只两级**），给出候选清单与两种修法。

    判据：
      ① 分组键 = **注册键** `normalName || itemId`（normalName 优先、空串视同缺失）——
         各自有唯一 normalName 的同名节点**天然分到不同组**（不再需要"豁免"）。
      ② 节点集纳入「只有 normalName、没有 itemId」的节点。
      ③ 组内 ≥2：该注册键**已被事件 JS 引用 → error**；未被引用 → **benign**（`warn` 级已取消）。

    返回 dict：nodes / js_refs / groups / errors / warns / n_benign
    """
    if js_refs is None:
        js_refs = js_refs_of(obj)
    # 判定"是否被引用"用**未过滤**集合：名字既已确认是文件内的控件名，
    # 就不该再被 `_APP_REF_RESERVED`（为区分方法名而设）滤掉 —— 否则 `store`/`add`/`items`/`id` 会漏判。
    refs_all = js_refs_of(obj, filtered=False)
    nodes = [(n, t, cfg, p, anc) for n, t, cfg, p, anc, _c, _k in _iter_controls(obj)
             if registry_key(cfg) is not None]
    # 去重集合 = 全文件所有 `itemId` ∪ 所有非空 `normalName`（`taken` 换口径）
    taken_all: set = set()
    for _n, _t, _cfg, _p, _a in nodes:
        for _v in (_cfg.get("itemId"), _cfg.get("normalName")):
            if isinstance(_v, str) and _v:
                taken_all.add(_v)
    field_ty = set(field_types(controls_path))
    nn_ty = set(normalname_types(controls_path))
    auto_map = _auto_names_map(controls_path)
    editor_ty = editor_types(auto_map=auto_map)
    slot_rep = _analyze_slots_impl(obj, controls_path)
    slot_state_by_path = {
        tuple(occurrence["path"]): occurrence["state"]
        for occurrence in slot_rep["occurrences"] if occurrence["kind"] == "node"
    }
    state_of = {}
    for item in nodes:
        state = slot_state_by_path.get(tuple(item[3]))
        if state == "ok":
            state_of[id(item)] = "ok"
        elif state in ("wrong", "duplicate"):
            state_of[id(item)] = "bad"
    reserved_notes = list(slot_rep["reserved_notes"])
    by_key_all: dict = {}
    for it in nodes:
        by_key_all.setdefault(registry_key(it[2]), []).append(it)
    by_key = by_key_all

    groups = []
    for name, items in sorted(by_key.items()):
        if len(items) < 2:
            continue
        slot_items = [it for it in items if id(it) in state_of]
        if len(slot_items) == len(items):
            continue
        types = {x[1] for x in items}
        # 运行时模块根级控件有 `app._X` **孪生键**（服务端生成：`app.X = app._X = …`）；
        # `app._X` 抽名会带下划线 ⇒ 只按原名判就**看不见这条引用**，⑦ 会把该判 error 的组判成 benign。
        # 前提：真实控件名以 `_` 开头的情况 = 0（全量实测）⇒ `_名字` 只可能是某控件 `名字` 的配置孪生体；
        # 若将来真出现名为 `_w` 的控件，两种解释会撞，届时再收紧。
        referenced = (name in refs_all) or ("_" + name in refs_all)
        have_nn = [isinstance(x[2].get("normalName"), str) and x[2].get("normalName") for x in items]

        # 措辞按组成分：纯列控件 / 非 JS 标识符 / 纯取值控件 / 含列控件的跨类型 / 其它
        if types <= _IID_COL_TYPES:
            head = "列控件注册键重名（取数走 `<grid>.getSelection(0).data.*`）"
        elif not _IID_JS_IDENT_RE.match(name):
            head = "注册键不是合法 JS 标识符（含中文/空格/点等）"
        elif types <= field_ty:
            miss = [i + 1 for i, x in enumerate(have_nn) if not x]
            head = "字段控件注册键重名、normalName %s" % (
                ("缺失的序号 %s" % miss) if miss else "彼此重复")
        elif types & _IID_COL_TYPES:
            head = ("**跨类型同名冲突**（组内含列控件：%s）—— 列本身可重名，"
                    "但它与另一种控件撞了同一个注册键" % "/".join(sorted(types)))
        else:
            head = "应唯一的类型（按钮/面板/数据承载…）注册键重名"

        if referenced:
            level = "error"
            access = ("app.%s" % name if _IID_JS_IDENT_RE.match(name)
                      else "app.get(%r) / app[%r]" % (name, name))
            reason = (head + "，且该注册键**已被事件 JS 引用**。框架注册键是 `normalName || itemId`、"
                      "是**普通赋值**（后注册的覆盖先注册的），且**任一重复项销毁时会把整个名字删掉**"
                      "（`unregister` 里 `delete`），所以 `%s` 随时可能不是你要的那个" % access)
            short = "注册键重名且被事件 JS 引用 —— `%s` 取值不确定" % access
        else:
            level = "benign"
            reason = head + "，但未被事件 JS 引用 —— 实践中无害（老代码可暂留，新代码宜区分）"
            short = "注册键重名但未被 JS 引用"

        # 修法 A：补/改 `normalName`（只补「缺」的，不动 itemId —— 零破坏）
        fix_nn = []
        if any(not x for x in have_nn):
            taken_nn = set(taken_all)
            for i, it in enumerate(items):
                if id(it) in state_of:
                    continue
                n, t, cfg, p, anc = it
                if isinstance(cfg.get("normalName"), str) and cfg.get("normalName"):
                    continue
                own = cfg.get("itemId") or name
                s, why = suggest_normalname(own, cfg, anc, taken_nn)
                taken_nn.add(s)
                fix_nn.append({"index": i + 1, "type": t, "suggest": s, "why": why,
                               "type_ok": t in nn_ty,
                               "path": p + ["configs", "normalName"]})
        # 修法 B：改 `itemId`（#1 保持原名，动 #2 起；须同步改 JS 里的引用）
        # `taken` = 全文件所有 `itemId` ∪ 所有非空 `normalName` ∪ 本组已建议值
        # 错槽位不生成带前缀的新名，由 ⑪ 直接写应使用的 itemId。
        taken = set(taken_all)
        fix_id = []
        for i, it in enumerate(items):
            if i == 0 or id(it) in state_of:
                continue
            n, t, cfg, p, anc = it
            own = cfg.get("itemId")
            if not (isinstance(own, str) and own):
                continue        # 只有 normalName 的节点没有 itemId 可改
            s, why = suggest_itemid(own, cfg, anc, taken)
            taken.add(s)
            fix_id.append({"index": i + 1, "type": t, "suggest": s, "why": why,
                           "type_ok": True, "path": p + ["configs", "itemId"]})

        groups.append({
            "name": name, "registryName": name, "level": level, "reason": reason,
            "short": short, "count": len(items), "types": sorted(types), "referenced": referenced,
            "itemIds": sorted({x[2].get("itemId") for x in items
                               if isinstance(x[2].get("itemId"), str) and x[2].get("itemId")}),
            "fix_normalname": fix_nn, "fix_itemid": fix_id,
            "nodes": [{"index": i + 1, "type": t, "path": p, "anc": anc,
                       "ancestor": _anc_str(anc), "hint": _node_hint(cfg),
                       "children": _children_summary(n), "normalName": cfg.get("normalName"),
                       "itemId": cfg.get("itemId")}
                      for i, (n, t, cfg, p, anc) in enumerate(items)],
        })

    order = {"error": 0, "warn": 1, "benign": 2}
    groups.sort(key=lambda g: (order[g["level"]], -g["count"], g["name"]))
    fmt = lambda g: "注册键 %r ×%d（%s）：%s" % (g["name"], g["count"], "/".join(g["types"]), g["short"])
    return {
        "nodes": nodes, "js_refs": sorted(js_refs), "groups": groups,
        "errors": [fmt(g) for g in groups if g["level"] == "error"],
        "warns": [fmt(g) for g in groups if g["level"] == "warn"],
        "n_benign": sum(1 for g in groups if g["level"] == "benign"),
        "nn_ty": sorted(nn_ty),
        "reserved_notes": reserved_notes,
        "slot_issues": [{k: v for k, v in issue.items() if k != "_parent"}
                        for issue in slot_rep["issues"]],
    }

def recommend_fixes(rep, mode="auto", skipped=None) -> list:
    """把「建议改名」整理成可 `patch` 的 ops 草稿（**需人工确认**）。

    `mode`：`auto` = 能补 `normalName` 就补（不动 `itemId`，零破坏），否则改 `itemId`；
            `normalName` = 只补 `normalName`；`itemId` = 只改 `itemId`。

    **类型不接受 `normalName` 的项永不写入** —— 那些类型（`array` / `dataprovider` / `query` 等 44 个）
    的 `configs` 里没有这个键，写了就是非法配置。`skipped` 给定时，被跳过的项会追加进去供调用方提示。
    """
    ops: list = []
    for g in rep["groups"]:
        if g["level"] not in ("error", "warn"):
            continue
        nn_ok = [s for s in g.get("fix_normalname", []) if s["type_ok"]]
        nn_bad = [s for s in g.get("fix_normalname", []) if not s["type_ok"]]
        if mode == "normalName":
            if skipped is not None:
                skipped.extend(dict(s, group=g["name"]) for s in nn_bad)
            src = nn_ok
        elif mode == "auto" and nn_ok and not nn_bad:
            src = nn_ok
        else:
            src = g.get("fix_itemid", [])
        for s in src:
            # 生成器产出的建议值一律落在「**可能尚不存在**的键」上（`normalName` / 新 `itemId`）
            # ⇒ 逐条带 `"create": true`，否则会被「新建键需显式放行」的执行契约拒掉
            # （这就是「生成器与执行器脱钩」的检测点：改了执行器、忘了同步生成器，产出就跑不通）。
            ops.append({"op": "set", "path": s["path"], "value": s["suggest"], "create": True})
    return ops

_LEVEL_TAG = {
    "error": "[error] 重名 + 已被 JS 引用 —— 需处理",
    "warn": "[warn]  重名，未被 JS 引用 —— 老代码可留，新代码必须区分",
    "benign": "[ok]    重名在实践中无害",
}

def _print_group(g, lv, show_nodes=True):
    print(f"\n[{lv}] {g['name']!r} ×{g['count']}（{'/'.join(g['types'])}）")
    print(f"    {g['reason']}")
    if show_nodes:
        for nd in g["nodes"]:
            loc = "[" + ", ".join(json.dumps(x) if isinstance(x, str) else str(x)
                                  for x in nd["path"]) + "]"
            nn = nd["normalName"]
            print(f"      #{nd['index']} {nd['type']:<12} 祖先: {nd['ancestor']}")
            print(f"           位置: {loc}")
            print(f"           特征: {nd['hint']}   normalName={nn!r}")
            if nd["children"]:
                print(f"           其下: {nd['children']}")
    if g["fix_normalname"]:
        usable = all(s["type_ok"] for s in g["fix_normalname"])
        head = ("修法 A（推荐）：补 `normalName`，**不动 itemId**，零破坏 —— JS 改用 `app.<normalName>`"
                if usable else
                "修法 A（**本组不可用**：该类型不在注册表的 normalName 白名单里）：补 `normalName`")
        print("    " + head)
        for s in g["fix_normalname"]:
            flag = "" if s["type_ok"] else "  ⚠ 该类型不在注册表的 normalName 白名单里，请先确认"
            print(f"      #{s['index']} {s['type']:<12} normalName → {s['suggest']!r}   依据: {s['why']}{flag}")
    if g["fix_itemid"]:
        print("    修法 B：改 `itemId`（#1 保持原名）—— 须**同步改事件 JS 里对它们的引用**")
        for s in g["fix_itemid"]:
            print(f"      #{s['index']} {s['type']:<12} itemId → {s['suggest']!r}   依据: {s['why']}")

def cmd_itemids(args) -> int:
    """itemId 全量报告：命名规范、重名分级、候选清单与**建议值**。

    **只读** —— 不修改文件。要改，由用户确认后走 `patch`。
    """
    # 注册表事实源：一次命令上下文只加载一次（入口清身份缓存）。
    _registry_reset()
    if args.name and args.suggest:
        print("[FAIL] 参数冲突：--name 不能与 --suggest 同用", file=sys.stderr)
        return 2
    if args.dups_only and (args.json or args.suggest or args.name):
        print("[FAIL] 参数冲突：--dups-only 仅用于文本分组报告，不能与 --json / --suggest / --name 同用", file=sys.stderr)
        return 2
    try:
        text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2

    # 注册表加载可见性（`itemids` 侧）：给了 `--controls` 但**读不动 / 不是注册表** ⇒ ⛔ 不再**静默**回退、
    #   且来源行**不再打印用户给的坏路径**（形态与 `params` 侧同一口径）。
    #   ⚠️ 只改调用方 —— `controls_source_line` 三处复用，⛔ 不动它（否则连带 `check ⑦`）。
    _i_ctl = getattr(args, "controls", None)
    ctl = _i_ctl or discover_controls(args.file)
    _ctl_bad = bool(_i_ctl) and _registry_configs(_i_ctl) is None
    rep = audit_itemids(obj, controls_path=ctl)
    groups = rep["groups"]

    def _emit_reserved(stream):
        for line in rep.get("reserved_notes") or []:
            print("[note] " + line, file=stream)

    def _emit_slot_issues(stream):
        for issue in rep.get("slot_issues") or []:
            print("[warn] ⑪ " + issue["message"], file=stream)
    counts = {lv: sum(1 for g in groups if g["level"] == lv) for lv in ("error", "warn", "benign")}
    names = {registry_key(x[2]) for x in rep["nodes"]}

    if args.name:
        # `--name` **也认注册键**（`normalName || itemId`）—— 命中时下面会点明"这是注册键"
        hits = itemid_hits(obj, args.name, by="registry")
        if not hits:
            if args.json:   # 机器可读路径也要给 JSON，别混纯文本
                print(json.dumps({"error": "not_found", "name": args.name,
                                  "message": "找不到注册键（normalName||itemId）== %r" % args.name},
                                 ensure_ascii=False, indent=2))
            else:
                print(f"[FAIL] 找不到注册键（normalName||itemId）== {args.name!r}")
            return 1
        if args.json:
            # 每条候选若被消费方转成 ops，路径末端多半是「建议的新键」⇒ 带 `"create": true`
            # 供其直接复用（与 `--suggest` 产出同口径），免得转出来的 ops 被执行器拒掉。
            # node 项增 `itemId`（消费方拿它无歧义定位，不依赖 `name` 的语义）。
            print(json.dumps(
                [{"index": i + 1, "type": t, "path": p, "ancestor": _anc_str(anc),
                  "hint": _node_hint(cfg), "children": _children_summary(n),
                  "normalName": cfg.get("normalName"), "itemId": cfg.get("itemId"),
                  "create": True}
                 for i, (n, t, cfg, p, anc, _c, _k) in enumerate(hits)],
                ensure_ascii=False, indent=2))
        else:
            if not itemid_hits(obj, args.name):     # 该名字没有任何节点以它为 itemId ⇒ 它是注册键
                print(f"（{args.name!r} 是**注册键**（normalName||itemId），不是 itemId —— "
                      f"组内 itemId: {sorted({h[2].get('itemId') for h in hits if h[2].get('itemId')})}）")
            print(format_itemid_candidates(args.name, hits, "文件全域", all_names=names,
                                          controls_path=ctl))
        return 0

    if args.suggest:
        skipped: list = []
        ops = recommend_fixes(rep, args.fix, skipped=skipped)
        for s in skipped:
            print("[warn] 跳过 %r 的 #%d %s —— 该类型不接受 `normalName`"
                  "（改用 `--fix itemId` 可改 itemId）" % (s["group"], s["index"], s["type"]),
                  file=sys.stderr)
        _emit_reserved(sys.stderr)
        _emit_slot_issues(sys.stderr)
        if not ops:
            print("[]")
            print("（无需改名：没有 error/warn 组，或选定的修法对本文件不适用）", file=sys.stderr)
            return 0
        print(json.dumps(ops, ensure_ascii=False, indent=2))
        return 0

    if args.json:
        _emit_reserved(sys.stderr)
        _emit_slot_issues(sys.stderr)
        print(json.dumps({k: v for k, v in rep.items() if k not in ("nodes", "reserved_notes")},
                         ensure_ascii=False, indent=2))
        return 0

    print(f"=== itemids: {os.path.basename(args.file)} ===")
    print(f"含注册键的控件 {len(rep['nodes'])} 个 / 去重注册键 {len(names)} 个；"
          f"重名组 {len(groups)} 组 —— error {counts['error']} / benign {counts['benign']}")
    print(f"事件 JS 引用的名字 {len(rep['js_refs'])} 个")
    if _ctl_bad:
        print(f"[warn] 读注册表失败：{_i_ctl}（按**未找到**处理；已回退内置兜底）")
    print(controls_source_line(None if _ctl_bad else ctl))
    _emit_reserved(sys.stdout)
    _emit_slot_issues(sys.stdout)

    cols = [(n, cfg) for n, t, cfg, *_ in rep["nodes"] if t in _IID_COL_TYPES]
    if cols:
        # 列 `itemId` 默认 = 字段名；仅**同页多网格**（字段名可能跨网格重复）才需 `Col` 后缀区分。
        # 单网格页不加后缀属正常，故不按「带后缀若干」报缺口（避免恒现噪声）。
        n_grids = sum(1 for _n, _t, *_ in _iter_controls(obj) if _t in _IID_GRID_TYPES)
        ok = sum(1 for _n, c in cols if re.search(r"(_?[Cc][Oo][Ll])$", str(c.get("itemId") or "")))
        if n_grids >= 2:
            print(f"\n--- 命名规范 ---\n  列控件 itemId {len(cols)} 个，带 `Col` 后缀 {ok} 个"
                  f"（约定：默认＝字段名；同页多网格时才加 `Col` 后缀）")
        else:
            print(f"\n--- 命名规范 ---\n  列控件 itemId {len(cols)} 个"
                  f"（单网格页：列 `itemId` 默认 = 字段名，无需 `Col` 后缀）")

    if not groups:
        print("\n（无重名注册键）")
        return 0

    for lv in ("error", "warn", "benign"):
        if lv == "benign" and args.dups_only:
            continue
        gs = [g for g in groups if g["level"] == lv]
        if not gs:
            continue
        print(f"\n=== {_LEVEL_TAG[lv]}（{len(gs)} 组）===")
        limit = 5 if lv == "benign" else None
        for g in (gs if limit is None else gs[:limit]):
            _print_group(g, lv, show_nodes=(lv != "benign"))
        if limit is not None and len(gs) > limit:
            print(f"\n…（benign 组共 {len(gs)} 组，仅示 {limit} 组；全量用 --json）")

    if counts["error"] or counts["warn"]:
        print("\n--- 下一步 ---")
        print(f"  · 生成改名 ops 草稿：`xwl.py itemids <file> --suggest`"
              f"（默认修法 auto = 能补 normalName 就补，否则改 itemId；可用 --fix 指定）")
        print("  · 草稿**必须人工确认**：尤其修法 B 改 itemId 时，要同步改事件 JS 里的引用。")
        print("  · 只改真正要改的那个：用 `--name <itemId 或注册键>` 看候选清单，"
              "或 ops 里写 `\"@名字#2\"` 点名第 2 个。")
    return 0

