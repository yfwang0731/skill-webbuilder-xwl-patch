# -*- coding: utf-8 -*-
"""自检块实现。由 scripts/selftest.py 按稳定块 ID 调度。"""
from __future__ import annotations

import ast as ast
import collections
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
import traceback
from unittest import mock as _umock

def _load_selftest():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(os.path.dirname(os.path.dirname(here)), "scripts", "selftest.py")
    name = "xwl_selftest_runtime"
    mod = sys.modules.get(name)
    if mod is None:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return mod

_st = _load_selftest()
globals().update({k: getattr(_st, k) for k in dir(_st) if not k.startswith("__")})

# 套件自己的 @_cap。导入 selftest 会带入同名装饰器，必须在导入后重新定义。
_CAP_FN_NAMES = set()


def _cap(fn):
    _CAP_FN_NAMES.add(fn.__name__)
    return fn

def _check_patch_contract(tmp, node, failures, write) -> None:
    """`patch` 的 ops 契约：`create` 开关、数组下标越界、新建键/单行源/未备份三类输出。

    全部是**行为断言**（不是 help 文案断言）：把对应行为改回去，本组立刻红。

    ⚠️ **块头/组号说明**（`#10b②`）：本块原**无**任何 `# ---- N.` 块头。旧编号序列里它夹在
       `§11`（itemids）与 `§12`（subcommands）之间、**没有空槽整数** ⇒ 本块以**块名 `patch_contract`**
       标识，**不新造序号**（硬凑 `§12` 等会与既有号撞号）。守卫块头一律是 `# 17<字母>` 形状，不受影响。
    """
    pc_fail: list[str] = []

    def _md5(p):
        h = hashlib.md5()
        with open(p, "rb") as fh:
            for ch in iter(lambda: fh.read(65536), b""):
                h.update(ch)
        return h.hexdigest()

    def _mkops(name, ops):
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False, indent=1)
        return p

    def _patch(target, ops_name, ops, dry_run=False, backup=False, allow_new_key=False):
        return _run(xwl.cmd_patch, file=target, ops=_mkops(ops_name, ops), indent=1,
                    eol="auto", dry_run=dry_run, backup=backup, node=None, no_js=True,
                    allow_new_key=allow_new_key)

    def _page(extra_top=None, children=None):
        obj = {"hidden": False, "children": [] if children is None else children,
               "roles": {}, "title": "t", "iconCls": "", "inframe": "", "pageLink": ""}
        if extra_top:
            obj.update(extra_top)
        return json.dumps(obj, ensure_ascii=False, indent=1)

    def _ok(num, fails, msg):
        if fails:
            pc_fail.extend("§%s %s" % (num, m) for m in fails)
        else:
            print("[ok]  §%s %s" % (num, msg))

    # ⚠️ 让 "dp" 组**被引用**（error 级）：未被引用的重名是 benign，
    #    而 `recommend_fixes` 只处理 error/warn 组 ⇒ 否则 --suggest 恒空（假绿）。
    dup_children = [{"type": "panel", "configs": {"itemId": "dp"}, "children": []},
                    {"type": "panel", "configs": {"itemId": "dp"}, "children": [],
                     "events": {"click": "app.dp.hide();"}}]

    # ---- 默认拒绝新建键：apply_ops 抛错 + 真跑 rc=2、[FAIL] 直接教两条出路 ----
    f1 = []
    try:
        xwl.apply_ops({"title": "t"}, [{"op": "set", "path": ["nk"], "value": "v"}],
                      created=[], warned=[])
        f1.append("apply_ops 默认未拒新建键（应 ValueError）")
    except ValueError as exc:
        s1 = str(exc)
        if '"create": true' not in s1 or "--allow-new-key" not in s1:
            f1.append("apply_ops 报错未教两条出路：%s" % s1)
    p1 = write("pc_5_1.xwl", _page())
    rc1, o1 = _patch(p1, "pc_5_1_ops.json", [{"op": "set", "path": ["newTopKey"], "value": "v"}])
    if rc1 != 2:
        f1.append("默认新建键真跑 rc=%d（应 2）" % rc1)
    if "[FAIL]" not in o1 or '"create": true' not in o1 or "--allow-new-key" not in o1:
        f1.append("默认新建键真跑未打 [FAIL] 或未教两条出路:\n%s" % o1)
    if xwl.load_xwl(p1)[2].get("newTopKey") is not None:
        f1.append("被拒的新建键竟然写进了文件")
    _ok("5-1", f1, "set 新建键默认被拒绝（apply_ops ValueError ＋ 真跑 rc=2、[FAIL] 教两条出路、不写盘）")

    # ---- 全局逃生开关 `--allow-new-key` 恢复旧行为（放行 + 留痕 + rc=0）----
    # ⚠️ 这条**直调** `apply_ops(..., allow_new_key=True)`（与 `--strict` 夹具同理，见 `_check_new_guards` ①）：
    #    开关一被改坏就可能抛异常 ⇒ **必须自己兜异常**，否则整块崩、**没有定向 `[FAIL]` 行**、
    #    且同块后续检查全被跳过。`except` 里保持 `t2b` / `w2b` / `f2b` 已初始化 ⇒ 失败落成**定向红行**。
    f2b: list = []
    t2b = {"title": "t", "children": []}
    w2b: list = []
    try:
        xwl.apply_ops(t2b, [{"op": "set", "path": ["newTopKey"], "value": "v"}],
                      created=[], warned=w2b, allow_new_key=True)
    except Exception as exc:  # noqa: BLE001 —— 开关改坏本身就该红，别静默放过
        f2b.append("直调 `apply_ops(..., allow_new_key=True)` 抛异常: %s: %s"
                   % (type(exc).__name__, exc))
    # ⚠️ `patch --help` 的 **options 段**必须**直接**含 `--allow-new-key`（对称于 `_check_new_guards` ① 对 `--strict` 的 help 直断言）。
    #    起因：该选项**只靠 `_help_caps` 的「上限过松」臂间接保护**（cap=47）—— 把选项从 help 里删掉，
    #    只要行数仍落在 [实测, 实测+5] 内，cap 臂就看不见（本项目病根：**新能力靠间接保护**）。故补**直断言**。
    #    ⚠️ **只认 options 段那一行**（以 `--allow-new-key` 起头）；**不能用整篇 `in` 判**：patch 的
    #    **usage 行**与 **epilog** 里也出现该字样 ⇒ 整篇 `in` 会在「选项被删、epilog 尚在」时**假绿**（实测）。
    try:
        _p2b = xwl.build_parser()
        _s2b = next((a for a in _p2b._actions if getattr(a, "choices", None)), None)
        _patch_help2b = _s2b.choices["patch"].format_help() if _s2b is not None else ""
    except Exception as exc:  # noqa: BLE001
        _patch_help2b = ""
        f2b.append("取 `patch --help` 失败: %s: %s" % (type(exc).__name__, exc))
    if not any(ln.lstrip().startswith("--allow-new-key") for ln in _patch_help2b.splitlines()):
        f2b.append("`patch --help` 的 **options 段**里没有 `--allow-new-key`"
                   "（该选项只靠 cap 过松臂间接保护 ⇒ 补直断言）")
    p2b = write("pc_5_1b.xwl", _page())
    rc2b, o2b = _patch(p2b, "pc_5_1b_ops.json",
                       [{"op": "set", "path": ["newTopKey"], "value": "v"}], allow_new_key=True)
    if t2b.get("newTopKey") != "v":
        f2b.append("--allow-new-key 未放行新建键（键没被建）")
    if w2b != ["newTopKey"]:
        f2b.append("warned 未收集被放行的新建键：%r" % w2b)
    if rc2b != 0:
        f2b.append("真跑 rc=%d（应 0）" % rc2b)
    if "--allow-new-key" not in o2b or "已放行" not in o2b:
        f2b.append("真跑未打 --allow-new-key 放行留痕:\n%s" % o2b)
    if xwl.load_xwl(p2b)[2].get("newTopKey") != "v":
        f2b.append("--allow-new-key 真跑没把新键写进文件")
    _ok("5-1b", f2b, "--allow-new-key 逃生开关恢复旧行为：放行新建键、warned 收集、真跑 rc=0 且留痕")

    # ---- `create:true` 放行且无 `[warn]` ----
    t2 = {"title": "t", "children": []}
    w2, c2 = [], []
    xwl.apply_ops(t2, [{"op": "set", "path": ["k2"], "value": "v", "create": True}],
                  created=c2, warned=w2)
    p2 = write("pc_5_2.xwl", _page())
    rc2, o2 = _patch(p2, "pc_5_2_ops.json", [{"op": "set", "path": ["k2"], "value": "v", "create": True}])
    f2 = []
    if t2.get("k2") != "v":
        f2.append("带 create 的键没被建")
    if w2:
        f2.append("带 create 却进了 warned：%r" % w2)
    if c2 != ["k2"]:
        f2.append("created 未收集该键：%r" % c2)
    if rc2 != 0:
        f2.append("真跑 rc=%d（应 0）" % rc2)
    if "[warn] --allow-new-key" in o2:
        f2.append("带 create 却打了新建键预告")
    _ok("5-2", f2, "create:true 放行、created 收集、warned 为空、stdout 不含 [warn] 预告")

    # ---- 已存在键 + `create:true` ⇒ 不报错、不 `[warn]`（幂等保护）----
    t3 = {"title": "t", "children": []}
    w3: list = []
    xwl.apply_ops(t3, [{"op": "set", "path": ["title"], "value": "t2", "create": True}],
                  created=[], warned=w3)
    p3 = write("pc_5_3.xwl", _page())
    rc3, o3 = _patch(p3, "pc_5_3_ops.json",
                     [{"op": "set", "path": ["title"], "value": "t2", "create": True}])
    f3 = []
    if t3.get("title") != "t2":
        f3.append("已存在的键未被改写")
    if w3:
        f3.append("已存在键 + create 误报 [warn]：%r" % w3)
    if rc3 != 0:
        f3.append("真跑 rc=%d（应 0）" % rc3)
    if "[warn] --allow-new-key" in o3:
        f3.append("已存在键 + create 打了新建键预告")
    _ok("5-3", f3, "已存在键 + create:true ⇒ 不报错、不 [warn]、rc=0（幂等保护）")

    # ---- 非 `set` op 带 `create` ⇒ rc=2 ----
    f4 = []
    for k4, op4 in (
            ("insert", {"op": "insert", "path": ["children"], "value": {"type": "panel"}, "create": True}),
            ("append", {"op": "append", "path": ["children"], "value": {"type": "panel"}, "create": True}),
            ("delete", {"op": "delete", "path": ["children"], "create": True})):
        try:
            xwl.apply_ops({"children": []}, [op4])
            f4.append("%s 带 create 未报错（应 ValueError）" % k4)
        except ValueError as exc:
            s4 = str(exc)
            if "`create`" not in s4 or "只用于" not in s4:
                f4.append("%s 的报错文本不含「只用于 set」：%s" % (k4, s4))
    rc4, _o4 = _patch(write("pc_5_4.xwl", _page()), "pc_5_4_ops.json",
                      [{"op": "append", "path": ["children"],
                        "value": {"type": "panel"}, "create": True}])
    if rc4 != 2:
        f4.append("非 set 带 create 时 cmd_patch rc=%d（应 2）" % rc4)
    _ok("5-4", f4, "insert/append/delete 带 create ⇒ ValueError + cmd_patch rc=2")

    # ---- `insert` 下标越界（正、负各一）⇒ rc=2 ----
    f5 = []
    for idx5 in (4, -1):
        try:
            xwl.apply_ops({"children": [1, 2, 3]},
                          [{"op": "insert", "path": ["children"], "index": idx5, "value": 9}])
            f5.append("insert index=%d 未报错" % idx5)
        except ValueError as exc:
            s5 = str(exc)
            if any(w in s5 for w in ("IndexError", "KeyError", "ValueError")):
                f5.append("insert index=%d 冒了裸异常类型名：%s" % (idx5, s5))
            elif "数组长度" not in s5 or "合法区间" not in s5:
                f5.append("insert index=%d 报错缺长度/区间：%s" % (idx5, s5))
    _ok("5-5", f5, "insert 下标越界（+4 / -1）⇒ ValueError 含数组长度与合法区间")

    # ---- `delete` 越界 ⇒ rc=2；`delete` 缺失键 ⇒ rc=2，且不冒裸异常类型名 ----
    f6 = []
    try:
        xwl.apply_ops({"children": [1, 2, 3]}, [{"op": "delete", "path": ["children"], "index": 99}])
        f6.append("delete index=99 未报错")
    except ValueError as exc:
        s6 = str(exc)
        if "合法区间" not in s6:
            f6.append("delete 越界报错缺合法区间：%s" % s6)
        if any(w in s6 for w in ("IndexError", "KeyError", "ValueError")):
            f6.append("delete 越界报错冒了裸异常类型名：%s" % s6)
    try:
        xwl.apply_ops({"children": [{"configs": {"itemId": "a"}}]},
                      [{"op": "delete", "path": ["children", 0, "serverScript"]}])
        f6.append("delete 缺失键未报错")
    except ValueError as exc:
        s6 = str(exc)
        if "不存在" not in s6 or "children[0].serverScript" not in s6:
            f6.append("delete 缺失键报错未点名该键：%s" % s6)
        if any(w in s6 for w in ("IndexError", "KeyError", "ValueError")):
            f6.append("delete 缺失键报错冒了裸异常类型名：%s" % s6)
    rc6, o6 = _patch(write("pc_5_6.xwl", _page(children=[{"type": "panel",
                                                          "configs": {"itemId": "a"},
                                                          "children": []}])),
                     "pc_5_6_ops.json", [{"op": "delete", "path": ["children", 0, "serverScript"]}])
    if rc6 != 2:
        f6.append("delete 缺失键时 cmd_patch rc=%d（应 2）" % rc6)
    if "Traceback" in o6:
        f6.append("delete 缺失键冒了 traceback")
    _ok("5-6", f6, "delete 越界 / 缺失键 ⇒ rc=2，报错不冒裸异常类型名、无 traceback")

    # ---- `--dry-run` 的 `[new-key]` 与 `[warn]` 分列，且不写盘（逃生开关下两条都出现）----
    p7 = write("pc_5_7.xwl", _page())
    m7 = _md5(p7)
    rc7, o7 = _patch(p7, "pc_5_7_ops.json",
                     [{"op": "set", "path": ["kCreate"], "value": "v", "create": True},
                      {"op": "set", "path": ["kWarn"], "value": "v"}], dry_run=True,
                     allow_new_key=True)
    nk = [ln for ln in o7.splitlines() if ln.startswith("[new-key]")]
    wn = [ln for ln in o7.splitlines() if ln.startswith("[warn] --allow-new-key")]
    f7 = []
    if rc7 != 0:
        f7.append("dry-run rc=%d（应 0）" % rc7)
    if len(nk) != 1 or "kCreate" not in nk[0] or "kWarn" in nk[0]:
        f7.append("[new-key] 行应恰 1 条且只列 kCreate：%r" % nk)
    if len(wn) != 1 or "kWarn" not in wn[0] or "kCreate" in wn[0]:
        f7.append("[warn] 行应恰 1 条且只列 kWarn：%r" % wn)
    if _md5(p7) != m7:
        f7.append("--dry-run 竟然写了盘")
    # 同一组 ops 不给 `--allow-new-key` ⇒ 不带 create 的 kWarn 触发默认拒绝（rc=2）
    p7b = write("pc_5_7b.xwl", _page())
    rc7b, _o7b = _patch(p7b, "pc_5_7b_ops.json",
                        [{"op": "set", "path": ["kCreate"], "value": "v", "create": True},
                         {"op": "set", "path": ["kWarn"], "value": "v"}], dry_run=True)
    if rc7b != 2:
        f7.append("dry-run 不给 --allow-new-key 时 rc=%d（应 2）" % rc7b)
    _ok("5-7", f7, "--dry-run 下 [new-key]（只列带 create）与 [warn]（逃生开关放行的那批）分列、"
                   "不写盘；不给开关则 rc=2")

    # ---- `itemids --suggest` 产出逐条带 create:true，且能原样跑通 patch ----
    p8 = write("pc_5_8.xwl", _page(children=dup_children))
    rc8, o8 = _run(xwl.cmd_itemids, file=p8, name=None, dups_only=False, suggest=True,
                   fix="auto", controls=None, json=False)
    f8 = []
    ops8 = None
    if rc8 != 0:
        f8.append("itemids --suggest rc=%d" % rc8)
    else:
        try:
            ops8 = json.loads(o8)
        except ValueError as exc:
            f8.append("--suggest 产出不是合法 JSON：%s" % exc)
    if isinstance(ops8, list):
        if not ops8:
            f8.append("--suggest 未产出 ops（缺 warn/error 组？）")
        elif not all(isinstance(x, dict) and x.get("create") is True for x in ops8):
            f8.append("--suggest 产出未逐条带 create:true：%r" % ops8)
        else:
            p8b = write("pc_5_8_patch.xwl", _page(children=dup_children))
            rc8b, o8b = _patch(p8b, "pc_5_8_ops.json", ops8)
            if rc8b != 0:
                f8.append("--suggest 产出真跑 patch rc=%d（应 0 = 生成器/执行器不脱钩）:\n%s"
                          % (rc8b, o8b))
    _ok("5-8", f8, "itemids --suggest 产出逐条带 create:true 且能原样跑通 patch（rc=0）")

    # ---- `itemids --name --json` 产出也带 `create:true` ----
    rc9, o9 = _run(xwl.cmd_itemids, file=p8, name="dp", dups_only=False, suggest=False,
                   fix="auto", controls=None, json=True)
    f9 = []
    if rc9 != 0:
        f9.append("itemids --name --json rc=%d" % rc9)
    else:
        try:
            j9 = json.loads(o9)
        except ValueError as exc:
            f9.append("--name --json 不是合法 JSON：%s" % exc)
            j9 = None
        if isinstance(j9, list):
            if not j9 or not all(isinstance(x, dict) and x.get("create") is True for x in j9):
                f9.append("--name --json 候选未带 create:true：%r" % j9)
    _ok("5-9", f9, "itemids --name --json 每条候选带 create:true")

    # ---- 既有调用不回归（`apply_ops(tree, ops)` 签名兼容 + 已存在键不误报）----
    t10 = {"children": [{"configs": {"itemId": "s", "url": "a"}}]}
    w10: list = []
    xwl.apply_ops(t10, [{"op": "set", "path": ["children", 0, "configs", "url"], "value": "z"}],
                  created=[], warned=w10)
    f10 = []
    if t10["children"][0]["configs"]["url"] != "z":
        f10.append("既有调用（set 已存在键）没改对")
    if w10:
        f10.append("既有调用（set 已存在键）误报新建：%r" % w10)
    _ok("5-10", f10, "既有 apply_ops(tree, ops) 调用不回归（签名兼容 + 已存在键不误报）；"
                     "本文件 586/599/607/620 与 970-987 由前置用例一并覆盖")

    # ---- 真跑且无 --dry-run / --backup ⇒ 恰打一行「没备份」[warn]，rc 不变 ----
    p11 = write("pc_5_11.xwl", _page())
    rc11, o11 = _patch(p11, "pc_5_11_ops.json", [{"op": "set", "path": ["title"], "value": "t2"}])
    l1 = [ln for ln in o11.splitlines() if "未使用 --backup" in ln]
    p11b = write("pc_5_11b.xwl", _page())
    _rcb, ob = _patch(p11b, "pc_5_11b_ops.json", [{"op": "set", "path": ["title"], "value": "t2"}],
                      backup=True)
    p11c = write("pc_5_11c.xwl", _page())
    _rcc, oc = _patch(p11c, "pc_5_11c_ops.json", [{"op": "set", "path": ["title"], "value": "t2"}],
                      dry_run=True)
    f11 = []
    if rc11 != 0 or len(l1) != 1:
        f11.append("真跑无 --backup：rc=%d，该行 %d 条（应 1）" % (rc11, len(l1)))
    if "未使用 --backup" in ob:
        f11.append("带 --backup 却打了「没备份」[warn]")
    if "未使用 --backup" in oc:
        f11.append("--dry-run 却打了「没备份」[warn]")
    _ok("5-11", f11, "真跑且无 --dry-run/--backup ⇒ 恰一行「没备份」[warn]，rc 不变")

    # ---- --dry-run 对单行源打一行摘要；多行源仍逐行 diff ----
    single = ('{"hidden":false,"children":[],"roles":{},"title":"t",'
              '"iconCls":"","inframe":"","pageLink":""}')
    p12s = write("pc_5_12_single.xwl", single)
    rc12s, o12s = _patch(p12s, "pc_5_12s_ops.json",
                         [{"op": "set", "path": ["title"], "value": "T"}], dry_run=True)
    n12s = sum(1 for ln in o12s.splitlines() if ln.startswith("  "))
    p12m = write("pc_5_12_multi.xwl", _page())
    rc12m, o12m = _patch(p12m, "pc_5_12m_ops.json",
                         [{"op": "set", "path": ["title"], "value": "T"}], dry_run=True)
    n12m = sum(1 for ln in o12m.splitlines() if ln.startswith("  "))
    f12 = []
    if rc12s != 0 or rc12m != 0:
        f12.append("dry-run rc=%d/%d（应 0/0）" % (rc12s, rc12m))
    if n12s != 1:
        f12.append("单行源 diff 段落行数 = %d（应 1 = 一行摘要）" % n12s)
    if n12m <= 1:
        f12.append("多行源 diff 段落行数 = %d（应 >1 = 逐行 diff）" % n12m)
    _ok("5-12", f12, "单行源打一行摘要、多行源仍逐行 diff（判据 = diff 段落行数）")

    # ---- `full_diff_preview`：`--dry-run` **不再按 40 行截断** ⇒ 大 diff 也全量（无「（略）」、段落 >40 行）----
    _big = [{"configs": {"itemId": "bb%d" % i, "text": "x"}, "type": "button",
             "expanded": False, "children": []} for i in range(30)]
    _big2 = [{"configs": {"itemId": "bb%d" % i, "text": "y"}, "type": "button",
              "expanded": False, "children": []} for i in range(30)]
    p12b = write("pc_5_12b.xwl", _page(children=_big))
    rc12b, o12b = _patch(p12b, "pc_5_12b_ops.json",
                         [{"op": "set", "path": ["children"], "value": _big2}], dry_run=True)
    _n12b = sum(1 for ln in o12b.splitlines() if ln.startswith("  "))
    # `full_diff_preview`：**行宽也不静默截断** —— 超长单行须**整行**出现在 diff 里（原 `line[:200]` 会砍）。
    _long54 = "L" * 300
    p12c = write("pc_5_12c.xwl", _page())
    rc12c, o12c = _patch(p12c, "pc_5_12c_ops.json",
                         [{"op": "set", "path": ["title"], "value": _long54}], dry_run=True)
    f12b = []
    if rc12b != 0:
        f12b.append("大 diff 的 --dry-run rc=%d（应 0）" % rc12b)
    if "（略）" in o12b:
        f12b.append("`--dry-run` 仍截断 diff（出现「（略）」）—— `full_diff_preview` 未生效")
    if _n12b <= 40:
        f12b.append("大 diff 段落行数 = %d（应 >40 = 未截断）" % _n12b)
    if rc12c != 0:
        f12b.append("超长值 dry-run rc=%d（应 0）" % rc12c)
    if _long54 not in o12c:
        f12b.append("`full_diff_preview`：超长单行（%d 字符）未整行出现 ⇒ 行宽被静默截断" % len(_long54))
    _ok("5-12b", f12b, "`--dry-run` 不截断：大 diff 全量（无「（略）」、段落 >40 行）＋ 超长单行整行出现")

    # ---- `set` 末段数组下标越界 ⇒ rc=2 ----
    f13 = []
    try:
        xwl.apply_ops({"children": [1, 2, 3]}, [{"op": "set", "path": ["children", 99], "value": 0}])
        f13.append("set 末段数组下标越界未报错")
    except ValueError as exc:
        s13 = str(exc)
        if "合法区间" not in s13:
            f13.append("报错缺合法区间：%s" % s13)
        if "IndexError" in s13:
            f13.append("冒了 IndexError 字样：%s" % s13)
    except Exception as exc:  # noqa: BLE001 —— 非 ValueError 即不符契约
        f13.append("抛了非 ValueError：%r" % exc)
    p13 = write("pc_5_13.xwl", _page(children=dup_children))
    rc13, o13 = _patch(p13, "pc_5_13_ops.json",
                       [{"op": "set", "path": ["children", 99], "value": {"type": "panel"}}])
    if rc13 != 2:
        f13.append("cmd_patch rc=%d（应 2）" % rc13)
    if "合法区间" not in o13:
        f13.append("cmd_patch 报错未走 **统一模板**（缺合法区间）:\n%s" % o13)
    _ok("5-13", f13, "set 末段数组下标越界 ⇒ ValueError + rc=2，走 **统一模板**（非裸 IndexError）")

    # ---- 数字形态估算只读有效对象正文的数字值 token，expand/patch 共用同一口径 ----
    numeric_source = (
        "999, 1e2; loader prefix\n"
        "{\n"
        '    "hidden": false,\n'
        '    "children": [],\n'
        '    "roles": {},\n'
        '    "title": "99 1.5 SELECT 2.0",\n'
        '    "iconCls": "1e2",\n'
        '    "inframe": "a (1.0) b",\n'
        '    "pageLink": "",\n'
        '    "numberForms": [1.00, -2.50, 1e2, 3, 3]\n'
        "}\n"
    )
    p14e = write("pc_5_14_expand.xwl", numeric_source)
    rc14e, o14e = _run(xwl.cmd_expand, file=p14e, eol="auto", indent=1, safe=False,
                       dry_run=False, out=None, backup=False, node=None, no_js=True)
    p14p = write("pc_5_14_patch.xwl", numeric_source)
    rc14p, o14p = _patch(p14p, "pc_5_14_ops.json",
                         [{"op": "set", "path": ["title"], "value": "changed"}], dry_run=True)
    f14: list[str] = []
    pat14 = re.compile(
        r"数字形态 (\d+) 处（估算；0 仅表示本方向多重集无差异）")
    for who14, rc14, out14 in (("expand", rc14e, o14e), ("patch", rc14p, o14p)):
        m14 = pat14.search(out14)
        if rc14 != 0:
            f14.append("%s rc=%d（应 0）" % (who14, rc14))
        if not m14:
            f14.append("%s 未给出数字形态估算边界说明" % who14)
        elif int(m14.group(1)) != 3:
            f14.append("%s 数字形态估算 = %s（应 3；字符串与前导文本不得污染）"
                       % (who14, m14.group(1)))
    _ci14, _cu14, _cn14 = xwl.rewrite_counts(
        '{"first": 1, "second": 2}', '{"first": 2, "second": 1}')
    if (_ci14, _cu14, _cn14) != (0, 0, 0):
        f14.append("位置互换的多重集差应为 (0,0,0)，实得 %r" % ((_ci14, _cu14, _cn14),))
    _ok("5-14", f14,
        "expand/patch 数字形态=3：字符串、SQL/JS、转义及前导文本不计数；位置互换方向差=0")

    pc_fail.extend(_check_slot_gate(tmp))
    pc_fail.extend(_check_slot_diagnostic_paths(tmp))
    pc_fail.extend(_check_configs_path_guard(tmp))
    pc_fail.extend(_style_patch_switch_cases(tmp, node))
    pc_fail.extend(_style_patch_isolation_cases(tmp))
    pc_fail.extend(_str_replace_cases(tmp))
    pc_fail.extend(_step_and_missing_key_cases(tmp))
    if pc_fail:
        failures.extend(pc_fail)


def _sty_page(children):
    return {"hidden": False, "children": children, "roles": {}, "title": "t",
            "iconCls": "", "inframe": "", "pageLink": ""}


def _sty_btn(iid, click=None, **cfg):
    node = {"configs": dict({"itemId": iid, "text": iid}, **cfg), "expanded": False,
            "children": [], "type": "button"}
    if click is not None:
        node["events"] = {"click": click}
    return node


def _style_patch_switch_cases(tmp, node):
    """`patch` 写前可读性门禁：开关三档、拒写字节、零额外输出与保守顺序。"""
    fail: list = []
    seq = [0]

    def mk(children):
        seq[0] += 1
        path = os.path.join(tmp, "sty_patch_%d.xwl" % seq[0])
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(xwl.dumps_designer(_sty_page(children), 1, "\n"))
        return path

    def go(path, ops, *flags):
        seq[0] += 1
        opath = os.path.join(tmp, "sty_ops_%d.json" % seq[0])
        with open(opath, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False)
        return _run_cli(["patch", path, "--ops", opath, "--no-js"] + list(flags))

    def sl(out):
        return [ln for ln in out.splitlines() if "style" in ln]

    def warns(out):
        return [ln for ln in out.splitlines() if ln.startswith("[warn] style(")]

    def fails(out):
        return [ln for ln in out.splitlines() if ln.startswith("[FAIL] style(")]

    def set_click(iid, value):
        return [{"op": "set", "path": ["@" + iid, "events", "click"], "value": value}]

    bad_line = "a();b();"
    for style_flags, style_label in (([], "默认 error"), (["--style-check", "error"], "显式 error")):
        for extra in ([], ["--dry-run"]):
            page = mk([_sty_btn("btn1", "ok();")])
            before = open(page, "rb").read()
            rc, out, err = go(page, set_click("btn1", bad_line), "--backup", *style_flags, *extra)
            if (rc != 1 or open(page, "rb").read() != before or os.path.exists(page + ".bak")
                    or len(fails(out)) != 1):
                fail.append("%s（%s）应 rc=1、目标与 .bak 不动、恰 1 条 [FAIL] style：rc=%s %s"
                            % (style_label, extra or "写盘", rc, sl(out)))
                continue
            got = fails(out)
            for need in ("single-line-multi-stmt", "@btn1", "children[0]", "events.click", "L1", "a();b();"):
                if need not in got[0]:
                    fail.append("%s [FAIL] 缺结构化要素 %r：%s" % (style_label, need, got[0]))
            summary = [ln for ln in out.splitlines() if ln.startswith("[FAIL] style 汇总")]
            if (len(summary) != 1 or "净新增 1" not in summary[0]
                    or "--style-check warn" not in summary[0]
                    or "--style-check error" in summary[0]):
                fail.append("%s 汇总行须提示逃生开关 --style-check warn 且不得提示 --style-check error：%s"
                            % (style_label, summary))

    page = mk([_sty_btn("btn1", "ok();")])
    before = open(page, "rb").read()
    rc, out, err = go(page, set_click("btn1", bad_line), "--style-check", "warn", "--dry-run")
    if rc != 0 or open(page, "rb").read() != before or len(warns(out)) != 1:
        fail.append("warn 档 --dry-run 应同判告警、rc=0、不写盘：rc=%s %s" % (rc, sl(out)))
    rc, out, err = go(page, set_click("btn1", bad_line), "--style-check", "warn", "--backup")
    got = warns(out)
    if (rc != 0 or len(got) != 1 or "single-line-multi-stmt" not in got[0]
            or bad_line not in open(page, encoding="utf-8").read()):
        fail.append("warn 逃生档：新增单行多语句应 rc=0、写盘且恰 1 条结构化 [warn]：rc=%s %s"
                    % (rc, sl(out)))
    else:
        for need in ("@btn1", "children[0]", "events.click", "L1", "a();b();"):
            if need not in got[0]:
                fail.append("[warn] 缺结构化要素 %r：%s" % (need, got[0]))
        summary = [ln for ln in out.splitlines() if ln.startswith("[warn] style 汇总")]
        if (len(summary) != 1 or "净新增 1" not in summary[0]
                or "--style-check error" not in summary[0]
                or "--style-check warn" in summary[0]):
            fail.append("warn 档须附一行汇总（净新增计数＋error 提示）：%s" % summary)
    if not os.path.isfile(page + ".bak") or open(page + ".bak", "rb").read() != before:
        fail.append("warn 逃生档 --backup 应保留原始字节")

    page = mk([_sty_btn("btn1", "ok();")])
    rc, out, err = go(page, set_click("btn1", bad_line), "--style-check", "off")
    if (rc != 0 or warns(out) or fails(out)
            or not any(ln.startswith("[note]") and "style" in ln and "off" in ln
                       for ln in out.splitlines())
            or bad_line not in open(page, encoding="utf-8").read()):
        fail.append("off 档应跳过扫描、写盘并留 [note] 痕迹：rc=%s %s" % (rc, sl(out)))

    page = mk([_sty_btn("btn1", "ok();")])
    rc_a, out_a, err_a = go(page, [{"op": "set", "path": ["title"], "value": "t2"}])
    page2 = mk([_sty_btn("btn1", "ok();")])
    rc_b, out_b, err_b = go(page2, [{"op": "set", "path": ["title"], "value": "t2"}],
                            "--style-check", "warn")
    if sl(out_a) or sl(out_b) or err_a or err_b or rc_a or rc_b:
        fail.append("干净 patch 不得有任何 style 输出且 stderr 为空：%s %s %r" % (sl(out_a), sl(out_b), err_a))

    if node:
        page = mk([_sty_btn("btn1", "ok();")])
        before = open(page, "rb").read()
        opath = os.path.join(tmp, "sty_ops_syntax.json")
        with open(opath, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(set_click("btn1", "a();b(;"), fh)
        rc, out, err = _run_cli(["patch", page, "--ops", opath, "--node", node, "--style-check", "error"])
        if rc != 1 or open(page, "rb").read() != before or sl(out):
            fail.append("⑥ 语法错应先于风格判定拒写（rc=1、无 style 行）：rc=%s %s" % (rc, sl(out)))
    return fail


def _style_patch_isolation_cases(tmp):
    """`patch` 增量隔离：未改字段跳过、净新增多重集、恶化判定与双配对适配。"""
    fail: list = []
    seq = [0]

    def mk(children):
        seq[0] += 1
        path = os.path.join(tmp, "sty_iso_%d.xwl" % seq[0])
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(xwl.dumps_designer(_sty_page(children), 1, "\n"))
        return path

    def go(path, ops, *flags):
        seq[0] += 1
        opath = os.path.join(tmp, "sty_iso_ops_%d.json" % seq[0])
        with open(opath, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False)
        return _run_cli(["patch", path, "--ops", opath, "--no-js"] + list(flags))

    def sl(out):
        return [ln for ln in out.splitlines() if "style" in ln]

    def warns(out):
        return [ln for ln in out.splitlines() if ln.startswith("[warn] style(")]

    def set_click(iid, value):
        return [{"op": "set", "path": ["@" + iid, "events", "click"], "value": value}]

    old_multi = "if (a) b();\nfoo();"
    for label, ops in (
        ("改无关字段", [{"op": "set", "path": ["title"], "value": "t3"}]),
        ("前插兄弟", [{"op": "insert", "path": ["children"], "index": 0, "value": _sty_btn("front", "ok();")}]),
        ("删前兄弟", [{"op": "delete", "path": ["children"], "index": 0}]),
        ("整块替换 configs 并改 itemId", [{"op": "set", "path": ["@old1", "configs"],
                                        "value": {"itemId": "renamed", "text": "changed"}}]),
        ("整块替换 events", [{"op": "set", "path": ["@old1", "events"],
                             "value": {"click": old_multi, "dblclick": "ok();"}}]),
        ("整块替换 configs", [{"op": "set", "path": ["@old1", "configs"],
                              "value": {"itemId": "old1", "text": "changed"}}]),
    ):
        p = mk([_sty_btn("keep", "ok();"), _sty_btn("old1", old_multi)])
        rc, out, err = go(p, ops, "--style-check", "warn")
        if rc != 0 or sl(out):
            fail.append("既有违规字段未改（%s）不得有任何 style 输出：rc=%s %s" % (label, rc, sl(out)))

    p = mk([_sty_btn("old1", old_multi)])
    rc, out, err = go(p, set_click("old1", old_multi + "\nif (c) d();"), "--style-check", "warn")
    if rc != 0 or len(warns(out)) != 1 or "braceless-if" not in warns(out)[0] or "净新增 1" not in out:
        fail.append("旧多行字段新增 1 行无括号 if：仅报净新增 1 条：%s" % sl(out))
    p = mk([_sty_btn("old1", old_multi)])
    rc, out, err = go(p, set_click("old1", "if (a) z();\nfoo();"), "--style-check", "warn")
    if len(warns(out)) != 1 or "braceless-if" not in out:
        fail.append("保留 if 头行仅改无括号体行不得放行：%s" % sl(out))
    p = mk([_sty_btn("old1", old_multi)])
    rc, out, err = go(p, set_click("old1", "  if (a)   b();   // 注释\n  foo();"),
                      "--style-check", "warn")
    if warns(out) or rc != 0:
        fail.append("纯重缩进/空白折叠/改注释不得误报：%s" % sl(out))
    p = mk([_sty_btn("old1", "foo();\nif (a) b();")])
    rc, out, err = go(p, set_click("old1", "foo();\nif (a) b();\nif (a) b();"),
                      "--style-check", "warn")
    if len(warns(out)) != 1:
        fail.append("复制新增同类坏行按多重集 +1 仍须报 1 条：%s" % sl(out))

    for label, old_body, new_body, expected in (
        ("追加体行语句", "if (a)\n  x();", "if (a)\n  x(); y();", 1),
        ("改写体行后续语句", "if (a)\n  x(); y();", "if (a)\n  x(); z();", 1),
        ("追加 else 体行语句", "if (a) {\n  ok();\n} else\n  x();",
         "if (a) {\n  ok();\n} else\n  x(); y();", 1),
        ("仅改体行注释和缩进", "if (a)\n  x();", "if (a)\n    x(); // note", 0),
    ):
        target = mk([_sty_btn("body1", old_body)])
        before = xwl.read_bytes(target)
        backup = target + ".bak"
        xwl.write_bytes(backup, b"K1 existing backup")
        rc, out, _ = go(target, set_click("body1", new_body), "--style-check", "error", "--backup")
        if expected:
            ok = (rc == 1 and "[FAIL] style(braceless-if)" in out
                  and xwl.read_bytes(target) == before and xwl.read_bytes(backup) == b"K1 existing backup")
        else:
            ok = (rc == 0 and "[note] style" in out and "[FAIL] style" not in out
                  and xwl.read_bytes(target) != before)
        if not ok:
            fail.append(f"K1 {label} rc={rc}：{sl(out)}")

    old_tag = "{\n  a: function(){x();}, b: function(){y();}\n}"
    btn = _sty_btn("tagger", "ok();")
    btn["events"]["tagEvents"] = old_tag
    ops = [{"op": "set", "path": ["@tagger", "events", "tagEvents"],
            "value": old_tag.replace("y();}", "y();} // c")}]
    rc, out, _ = go(mk([btn]), ops, "--style-check", "error")
    if rc or "[FAIL] style" in out or "[note] style" not in out:
        fail.append("F2 tagEvents 仅改注释应保留既有问题：" + str(sl(out)))
    rc, out, _ = go(mk([_sty_btn("one1", "a();b();")]),
                    set_click("one1", "if(x){a();b();}"), "--style-check", "error")
    if rc or "[FAIL] style" in out or "[note] style" not in out:
        fail.append("F3 增加嵌套块未增加顶层语句：" + str(sl(out)))
    rc, out, _ = go(mk([btn]), [{**ops[0], "value":
                    "{a:function(){x();},b:function(){y();},c:function(){z();}}"}],
                    "--style-check", "warn")
    if rc or len(warns(out)) != 1 or "净新增 1" not in out:
        fail.append("F7 同行三个方法应仅报告一次：" + str(sl(out)))

    one = "a();b();"
    for label, newval, want in (
        ("等长微调", "a();c();", False),
        ("语句增加", "a();b();c();", True),
        ("净增 20 字符", "a();b('" + "x" * 22 + "');", True),
    ):
        p = mk([_sty_btn("one1", one)])
        rc, out, err = go(p, set_click("one1", newval), "--style-check", "warn")
        if bool(warns(out)) != want or rc != 0:
            fail.append("旧单行字段「%s」恶化判定应%s告警：%s" % (label, "有" if want else "无", sl(out)))
        if label == "等长微调" and not any(ln.startswith("[note]") and "style" in ln
                                           for ln in out.splitlines()):
            fail.append("旧单行字段原地微调应留 [note] 建议拆行：%s" % sl(out))
    sql_old = ("SELECT a.ID, CASE WHEN a.X = 1 THEN 'A' ELSE 'B' END AS T, b.NAME FROM TABLE_A a "
               "LEFT JOIN TABLE_B b ON a.ID = b.AID WHERE a.DEL = 0 AND b.ACTIVE_STATUS = 1")
    sql_node = [{"type": "dataprovider", "expanded": False, "children": [],
                 "configs": {"itemId": "dp1", "sql": sql_old}}]
    for label, newval, want in (
        ("SQL 原地微调", sql_old.replace("a.DEL = 0", "a.DEL = 1"), False),
        ("SQL 新增复杂子句", sql_old + " ORDER BY a.ID", True),
    ):
        p = mk(sql_node)
        rc, out, err = go(p, [{"op": "set", "path": ["@dp1", "configs", "sql"], "value": newval}],
                          "--style-check", "warn")
        if bool(warns(out)) != want or (want and "single-line-complex-sql" not in out):
            fail.append("旧单行 SQL「%s」恶化判定应%s告警：%s" % (label, "有" if want else "无", sl(out)))

    p = mk([_sty_btn("old1", old_multi), _sty_btn("tail1", "ok();")])
    rc, out, err = go(p, [{"op": "delete", "path": ["children"], "index": 0},
                          {"op": "append", "path": ["children"], "value": _sty_btn("old1", old_multi)}],
                      "--style-check", "warn")
    if rc != 0 or warns(out):
        fail.append("delete+insert 重建同 itemId 且字段逐字相等应等值兜底：%s" % sl(out))
    p = mk([_sty_btn("old1", old_multi), _sty_btn("tail1", "ok();")])
    rc, out, err = go(p, [{"op": "delete", "path": ["children"], "index": 0},
                          {"op": "append", "path": ["children"],
                           "value": _sty_btn("old1", old_multi + "\nfoo2();")}],
                      "--style-check", "warn")
    if len(warns(out)) != 1:
        fail.append("delete+insert 后字段被改应 fail-closed 按新字段全量判：%s" % sl(out))
    p = mk([_sty_btn("old1", old_multi)])
    rc, out, err = go(p, [{"op": "append", "path": ["children"], "value": _sty_btn("old1x", old_multi)}],
                      "--style-check", "warn")
    if len(warns(out)) != 1:
        fail.append("复制出的新节点（旧节点仍在）应按新节点全量判 1 条：%s" % sl(out))

    code = "if (!a) return;\nfoo();"
    p = mk([_sty_btn("btn1", "ok();")])
    rc, out, err = go(p, set_click("btn1", code), "--style-check", "warn")
    if rc != 0 or warns(out):
        fail.append("客户端独立成行纯单句早退应放行：%s" % sl(out))
    dp = [{"type": "dataprovider", "expanded": False, "children": [],
           "configs": {"itemId": "dp1", "sql": "SELECT 1"}}]
    ops = [{"op": "set", "path": ["@dp1", "configs", "serverScript"], "value": code, "create": True}]
    rc, out, err = go(mk(dp), ops, "--style-check", "warn")
    if len(warns(out)) != 1 or "braceless-if" not in out or "服务端" not in out:
        fail.append("serverScript 零豁免：同样代码应命中 braceless-if：%s" % sl(out))
    rc, out, err = go(mk(dp), ops, "--style-check", "error")
    if rc != 1:
        fail.append("serverScript 无括号 if 在 error 档应拒写 rc=1：rc=%s" % rc)
    return fail


def _check_slot_gate(tmp):
    """段 32：patch 写前槽位三档、无副作用、既有问题移位与父对象身份。"""
    fail = []

    def _ok(label, problems):
        if problems:
            fail.extend("§slot-gate " + item for item in problems)
        else:
            print("[ok]  §slot-gate " + label)

    def _page(children):
        return {"hidden": False, "children": children, "roles": {}, "title": "slot",
                "iconCls": "", "inframe": "", "pageLink": ""}

    def _ctl(typ, item_id, children=None):
        return {"configs": {"itemId": item_id}, "expanded": False,
                "children": [] if children is None else children, "type": typ}

    def _write_page(name, children):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(xwl.dumps_designer(_page(children), 1, CRLF))
        return path

    def _write_ops(name, ops):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False, indent=1)
        return path

    def _md5(path):
        return hashlib.md5(open(path, "rb").read()).hexdigest()

    def _run_patch(path, ops, *, dry_run, backup, slot_check):
        return _run(xwl.cmd_patch, file=path, ops=_write_ops(
                        "slot_%s_%s_%s.json" % (
                            os.path.basename(path).replace(".", "_"), slot_check,
                            "dry" if dry_run else "real"),
                        ops),
                    indent=1, eol="auto", dry_run=dry_run, backup=backup,
                    node=None, no_js=True, allow_new_key=False,
                    slot_check=slot_check)

    bad_append = [{"op": "append", "path": ["@grid1", "children"], "value":
                   _ctl("store", "wrongStore")}]

    for dry in (True, False):
        target = _write_page("slot_default_%s.xwl" % ("dry" if dry else "real"),
                             [_ctl("grid", "grid1", [_ctl("store", "store")])])
        before = open(target, "rb").read()
        md5 = _md5(target)
        rc, out = _run_patch(
            target, bad_append, dry_run=dry, backup=(not dry), slot_check=None)
        label = "预演" if dry else "实写"
        probs = []
        if rc != 1:
            probs.append("default/%s rc=%d（应 1）" % (label, rc))
        if "[FAIL] ⑪" not in out or "wrongStore" not in out or "@grid1" not in out:
            probs.append("default/%s 未给出同路径的 ⑪ FAIL:\n%s" % (label, out))
        if open(target, "rb").read() != before or os.path.exists(target + ".bak"):
            probs.append("default/%s 改动了目标或生成了备份" % label)
        if _md5(target) != md5:
            probs.append("default/%s 目标 MD5 变化" % label)
        _ok("default 档%s拒绝且目标/备份零副作用" % label, probs)

    for dry in (True, False):
        target = _write_page("slot_warn_%s.xwl" % ("dry" if dry else "real"),
                             [_ctl("grid", "grid1", [_ctl("store", "store")])])
        before = open(target, "rb").read()
        md5 = _md5(target)
        rc, out = _run_patch(
            target, bad_append, dry_run=dry, backup=(not dry), slot_check="warn")
        label = "预演" if dry else "实写"
        probs = []
        if rc != 0:
            probs.append("warn/%s rc=%d（应 0）" % (label, rc))
        if "[warn] ⑪" not in out or "wrongStore" not in out or "@grid1" not in out:
            probs.append("warn/%s 未给出同路径的 ⑪ 告警:\n%s" % (label, out))
        if dry:
            if open(target, "rb").read() != before or os.path.exists(target + ".bak"):
                probs.append("warn/预演 改动了目标或生成了备份")
        else:
            if (not os.path.exists(target + ".bak")
                    or open(target + ".bak", "rb").read() != before):
                probs.append("warn/实写 备份不等于原始字节")
            if _md5(target + ".bak") != md5:
                probs.append("warn/实写 备份 MD5 不等于原始 MD5")
        _ok("warn 档%s均告警且写侧合同保持" % label, probs)

    for dry in (True, False):
        target = _write_page("slot_error_%s.xwl" % ("dry" if dry else "real"),
                             [_ctl("grid", "grid1", [_ctl("store", "store")])])
        before = open(target, "rb").read()
        md5 = _md5(target)
        rc, out = _run_patch(target, bad_append, dry_run=dry,
                             backup=False, slot_check="error")
        probs = []
        if rc != 1:
            probs.append("error/%s rc=%d（应 1）" % ("预演" if dry else "实写", rc))
        if "[FAIL] ⑪" not in out or "wrongStore" not in out or "@grid1" not in out:
            probs.append("error/%s 未给出同路径的 ⑪ FAIL:\n%s"
                         % ("预演" if dry else "实写", out))
        if open(target, "rb").read() != before:
            probs.append("error/%s 改动了目标" % ("预演" if dry else "实写"))
        if os.path.exists(target + ".bak"):
            probs.append("error/%s 生成了备份" % ("预演" if dry else "实写"))
        if _md5(target) != md5:
            probs.append("error/%s 目标 MD5 变化" % ("预演" if dry else "实写"))
        _ok("error 档%s拒绝且目标/备份零副作用" % ("预演" if dry else "实写"), probs)

    healthy = _write_page("slot_healthy.xwl", [
        _ctl("grid", "grid1", [
            _ctl("store", "store"), _ctl("toolbar", "tbar"),
            _ctl("array", "columns", [_ctl("column", "col1")]),
        ])])
    before = open(healthy, "rb").read()
    rc, out = _run_patch(healthy, [{"op": "set", "path": ["title"], "value": "ok"}],
                         dry_run=True, backup=False, slot_check="error")
    probs = []
    if rc != 0:
        probs.append("健康候选 rc=%d（应 0）" % rc)
    if "[ok]   ⑪ 写前槽位检查通过（无新增问题）" not in out:
        probs.append("健康候选缺逐字通过行:\n%s" % out)
    if open(healthy, "rb").read() != before:
        probs.append("健康候选预演改动了目标")
    _ok("健康候选显式 error 通过且逐字给通过行", probs)

    shift = _write_page("slot_shift.xwl", [
        _ctl("grid", "grid1", [_ctl("store", "wrongStore")]),
    ])
    rc, out = _run_patch(
        shift, [{"op": "set", "path": ["@wrongStore", "configs", "itemId"],
                 "value": "stillWrong"}],
        dry_run=True, backup=False, slot_check="error")
    probs = []
    if rc != 0 or "[FAIL] ⑪" in out:
        probs.append("既有同类问题移位被误拒：rc=%d\n%s" % (rc, out))
    _ok("既有同类问题在同一父对象内移位允许", probs)

    two_parents = _write_page("slot_two_parents.xwl", [
        _ctl("grid", "gridA", [_ctl("store", "wrongStore")]),
        _ctl("grid", "gridB", [_ctl("store", "wrongStore")]),
    ])
    before = open(two_parents, "rb").read()
    rc, out = _run_patch(two_parents, [
        {"op": "set", "path": ["@gridA", "@wrongStore", "configs", "itemId"], "value": "store"},
        {"op": "append", "path": ["@gridB", "children"], "value": _ctl("store", "wrongStore")},
    ], dry_run=False, backup=True, slot_check="error")
    probs = []
    if rc != 1 or "@gridB" not in out or "[FAIL] ⑪" not in out:
        probs.append("两个同名父节点一处修复另一处新增未拒：rc=%d\n%s" % (rc, out))
    if open(two_parents, "rb").read() != before or os.path.exists(two_parents + ".bak"):
        probs.append("父对象身份负例产生了目标/备份副作用")
    _ok("父对象身份不同处新增拒绝，且保留已删父引用不误放行", probs)
    return fail


def _check_slot_diagnostic_paths(tmp):
    """round 2：同名/多层父的诊断必须同时保留短名与完整结构路径。"""
    fail = []

    def _ok(label, problems):
        if problems:
            fail.extend("§slot-path " + item for item in problems)
        else:
            print("[ok]  §slot-path " + label)

    def _ctl(typ, item_id, children=None):
        return {"configs": {"itemId": item_id}, "expanded": False,
                "children": [] if children is None else children, "type": typ}

    def _page(children):
        return {"hidden": False, "children": children, "roles": {}, "title": "slot-path",
                "iconCls": "", "inframe": "", "pageLink": ""}

    def _write(name, payload):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            if isinstance(payload, str):
                fh.write(payload)
            else:
                fh.write(xwl.dumps_designer(payload, 1, CRLF))
        return path

    def _run_patch(path, ops, *, dry, backup, mode):
        ops_path = _write(os.path.basename(path) + ".%s.%s%s.ops.json" % (
            mode, "dry" if dry else "real", "b" if backup else ""),
            json.dumps(ops, ensure_ascii=False, indent=1))
        return _run(xwl.cmd_patch, file=path, ops=ops_path, indent=1, eol="auto",
                    dry_run=dry, backup=backup, node=None, no_js=True,
                    allow_new_key=False,
                    slot_check=None if mode == "default" else mode)

    full_same = "children[1].children[0].configs.itemId"
    short_same = "@gridSame/@wrongStore"
    same_base = _page([
        _ctl("grid", "gridSame", [_ctl("store", "wrongStore")]),
        _ctl("grid", "gridSame"),
    ])
    same_ops = [
        {"op": "set", "path": ["@gridSame#1", "children", 0, "configs", "itemId"],
         "value": "store"},
        {"op": "append", "path": ["@gridSame#2", "children"],
         "value": _ctl("store", "wrongStore")},
    ]
    for mode in ("default", "warn", "error"):
        for dry in (True, False):
            for backup in (False, True):
                label = "%s/%s/%s" % (mode, "dry" if dry else "real",
                                       "backup" if backup else "no-backup")
                target = _write("slot_path_%s_%s_%s.xwl" % (
                    mode, "dry" if dry else "real", "b" if backup else "n"), same_base)
                before = open(target, "rb").read()
                rc, out = _run_patch(target, same_ops, dry=dry, backup=backup, mode=mode)
                probs = []
                expect_rc = 1 if mode in ("default", "error") else 0
                if rc != expect_rc:
                    probs.append("rc=%d（应 %d）\n%s" % (rc, expect_rc, out))
                marker = "[FAIL] ⑪" if mode in ("default", "error") else "[warn] ⑪"
                if marker not in out:
                    probs.append("缺 %s" % marker)
                if short_same not in out:
                    probs.append("丢短名 %s" % short_same)
                if full_same not in out:
                    probs.append("缺可消歧结构路径 %s" % full_same)
                if (dry or mode in ("default", "error")) and open(target, "rb").read() != before:
                    probs.append("拒绝/预演路径改动了目标")
                if open(target, "rb").read() != before and os.path.exists(target + ".bak"):
                    pass
                expect_bak = (not dry and mode == "warn" and backup)
                if os.path.exists(target + ".bak") != expect_bak:
                    probs.append("备份存在性不符（expect=%r）" % expect_bak)
                elif expect_bak and open(target + ".bak", "rb").read() != before:
                    probs.append("备份字节不等于操作前")
                _ok("同名兄弟父三档矩阵 %s" % label, probs)

    multi_base = _page([
        _ctl("panel", "outer", [
            _ctl("panel", "middle", [_ctl("grid", "gridSame", [
                _ctl("store", "wrongStore"),
            ])]),
            _ctl("panel", "middle2", [_ctl("grid", "gridSame")]),
        ]),
    ])
    multi_ops = [
        {"op": "set", "path": ["@gridSame#1", "children", 0, "configs", "itemId"],
         "value": "store"},
        {"op": "append", "path": ["@gridSame#2", "children"],
         "value": _ctl("store", "wrongStore")},
    ]
    multi = _write("slot_path_multi.xwl", multi_base)
    rc, out = _run_patch(multi, multi_ops, dry=True, backup=False, mode="error")
    multi_path = "children[0].children[1].children[0].children[0].configs.itemId"
    _ok("多层父输出完整 children 下标链", [] if (
        rc == 1 and multi_path in out and short_same in out) else [
            "rc=%d；期望路径=%s\n%s" % (rc, multi_path, out)])

    duplicate_base = _page([
        _ctl("grid", "gridDup", [
            _ctl("store", "wrongStore"),
            _ctl("store", "wrongStore"),
        ]),
    ])
    duplicate = _write("slot_path_duplicate.xwl", duplicate_base)
    rc, out = _run_patch(
        duplicate, [{"op": "set", "path": ["title"], "value": "same"}],
        dry=True, backup=False, mode="warn")
    p0 = "children[0].children[0].configs.itemId"
    p1 = "children[0].children[1].configs.itemId"
    _ok("既有重复供给保留多条完整路径", [] if (
        rc == 0 and p0 in out and p1 in out and "同一直接父级重复供给" in out) else [
            "rc=%d\n%s" % (rc, out)])

    shift_base = _page([
        _ctl("grid", "gridShift", [_ctl("store", "wrongStore")]),
    ])
    shift = _write("slot_path_shift.xwl", shift_base)
    shift_ops = [{"op": "insert", "path": ["children"], "index": 0,
                  "value": _ctl("panel", "inserted")}]
    rc, out = _run_patch(shift, shift_ops, dry=True, backup=False, mode="error")
    shifted_path = "children[1].children[0].configs.itemId"
    _ok("兄弟插入后按同一父对象保留既有问题、输出当前路径", [] if (
        rc == 0 and "[FAIL] ⑪" not in out and shifted_path in out) else [
            "rc=%d；期望当前路径=%s\n%s" % (rc, shifted_path, out)])
    return fail


def _check_configs_path_guard(tmp):
    """configs_path_guard：漏 `configs` 只在同名键已存在或显式放行新建时误写。"""
    fail = []

    def _write(name, obj):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(xwl.dumps_designer(obj, 1, CRLF))
        return path

    def _ops(name, ops):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            json.dump(ops, fh, ensure_ascii=False)
        return path

    obj = {
        "title": "t",
        "children": [{
            "type": "panel",
            "configs": {"itemId": "p", "sql": "CHILD_UNCHANGED"},
            "expanded": False,
            "children": [],
            "sql": "ROOT_OLD",
        }],
    }
    page = _write("configs_path.xwl", obj)
    target = _ops("configs_path_ops.json", [{
        "op": "set", "path": ["children", 0, "sql"], "value": "ROOT_NEW",
    }])
    rc, out = _run(xwl.cmd_patch, file=page, ops=target, indent=1, eol="auto",
                   dry_run=False, backup=True, node=None, no_js=True,
                   allow_new_key=False)
    if rc != 0:
        fail.append("configs_path_guard 同名错层写入应能执行以暴露风险，rc=%r\n%s" % (rc, out))
    _t, _b, got = xwl.load_xwl(page)
    node = got["children"][0]
    if node.get("sql") != "ROOT_NEW" or node["configs"].get("sql") != "CHILD_UNCHANGED":
        fail.append("configs_path_guard 同名错层反例没有写到节点根或污染了 configs.sql")

    missing_page = _write("configs_missing.xwl", obj)
    before = open(missing_page, "rb").read()
    missing_ops = _ops("configs_missing_ops.json", [{
        "op": "set", "path": ["children", 0, "configs", "newKey"], "value": "v",
    }])
    rc, out = _run(xwl.cmd_patch, file=missing_page, ops=missing_ops, indent=1,
                   eol="auto", dry_run=False, backup=False, node=None, no_js=True,
                   allow_new_key=False)
    if rc != 2 or open(missing_page, "rb").read() != before:
        fail.append("configs_path_guard 缺键且未显式放行必须 rc=2 且零写入，rc=%r\n%s"
                    % (rc, out))

    allowed_page = _write("configs_allowed.xwl", obj)
    allowed_ops = _ops("configs_allowed_ops.json", [{
        "op": "set", "path": ["children", 0, "newRoot"], "value": "v",
    }])
    rc, out = _run(xwl.cmd_patch, file=allowed_page, ops=allowed_ops, indent=1,
                   eol="auto", dry_run=False, backup=False, node=None, no_js=True,
                   allow_new_key=True)
    if rc != 0 or "[warn] --allow-new-key 已放行 1 个新建键" not in out:
        fail.append("configs_path_guard --allow-new-key 显式放行新建键应 rc=0 且可见警告，rc=%r\n%s"
                    % (rc, out))

    if fail:
        return fail
    print("[ok]  configs_path_guard 漏 configs：同名目标已存在时误写可见反例、缺键默认拒绝、"
          "显式 --allow-new-key 才放行")
    return []


def _op_template_ok(msg, kind):
    """统一中文模板且不冒裸异常类名。"""
    if not re.match(r"^第 \d+ 个 op（%s）：.+ —— .+；用 paths / dump 核对 path" % re.escape(kind),
                    msg, re.S):
        return False
    return not any(tok in msg for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback"))


def _str_replace_cases(tmp):
    """UX01 `strReplace` 契约（单元 + CLI）与 `bc19` 零新增 stdout/stderr。"""
    fail = []

    def _mkobj():
        return {
            "title": "T-ABC-ABC",
            "children": [
                {"type": "button",
                 "configs": {"itemId": "btn1", "text": "hello world hello",
                             "sql": "select 1", "count": 3},
                 "children": [], "events": {"click": "Wb.warn('旧提示');"}},
                {"type": "panel", "configs": {"itemId": "p1"}, "children": []},
            ],
        }

    want = frozenset({"op", "path", "old", "new", "expect"})
    if xwl._OP_FIELDS.get("strReplace") != want:
        fail.append("_OP_FIELDS['strReplace'] 登记不符：%r" % (xwl._OP_FIELDS.get("strReplace"),))

    def _apply_ok(label, op, getter):
        doc = _mkobj()
        try:
            xwl.apply_ops(doc, [op])
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace %s 抛异常：%s: %s" % (label, type(exc).__name__, exc))
            return
        got = getter(doc)
        if got != {
            "单次": "Wb.warn('新提示');",
            "expect=2": "hi world hi",
            "expect=all": "hi world hi",
            "new=''": "Wb.warn('');",
        }[label]:
            fail.append("strReplace %s 结果不符：%r" % (label, got))

    _apply_ok("单次", {"op": "strReplace", "path": ["@btn1", "events", "click"],
                       "old": "旧提示", "new": "新提示"},
              lambda d: d["children"][0]["events"]["click"])
    _apply_ok("expect=2", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                           "old": "hello", "new": "hi", "expect": 2},
              lambda d: d["children"][0]["configs"]["text"])
    _apply_ok("expect=all", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                             "old": "hello", "new": "hi", "expect": "all"},
              lambda d: d["children"][0]["configs"]["text"])
    _apply_ok("new=''", {"op": "strReplace", "path": ["@btn1", "events", "click"],
                         "old": "旧提示", "new": ""},
              lambda d: d["children"][0]["events"]["click"])

    doc = _mkobj()
    before = json.dumps(doc, ensure_ascii=False, sort_keys=True)
    try:
        xwl.apply_ops(doc, [{"op": "strReplace", "path": ["@btn1", "configs", "text"],
                             "old": "hello", "new": "hello", "expect": 2}])
        if json.dumps(doc, ensure_ascii=False, sort_keys=True) != before:
            fail.append("strReplace old==new 改动了目标字段")
    except Exception as exc:  # noqa: BLE001
        fail.append("strReplace old==new 幂等路径抛异常：%s: %s" % (type(exc).__name__, exc))

    def _expect_err(label, op, obj=None, kind="strReplace", want_words=()):
        target = _mkobj() if obj is None else obj
        snapshot = json.dumps(target, ensure_ascii=False, sort_keys=True)
        try:
            xwl.apply_ops(target, [op])
            fail.append("strReplace %s 应抛 ValueError（未报错）" % label)
            return ""
        except ValueError as exc:
            msg = str(exc)
            if not _op_template_ok(msg, kind):
                fail.append("strReplace %s 报错未走统一模板/含裸异常名：%s" % (label, msg))
            for word in want_words:
                if word not in msg:
                    fail.append("strReplace %s 报错缺 %r：%s" % (label, word, msg))
            if json.dumps(target, ensure_ascii=False, sort_keys=True) != snapshot:
                fail.append("strReplace %s 失败后改动了目标字段" % label)
            return msg
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace %s 抛了非 ValueError：%s: %s" % (label, type(exc).__name__, exc))
            return ""

    _expect_err("expect 不符", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                              "old": "hello", "new": "x", "expect": 1},
                want_words=("2", "expect"))
    for bad_expect in (0, -1, True, 1.0, None, "some", []):
        _expect_err("expect=%r" % (bad_expect,),
                    {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                     "old": "hello", "new": "x", "expect": bad_expect},
                    want_words=("expect",))
    for label_b, obj_b, op_b, shown in (
        ("1 命中字段 + expect=True", {"s": "one"},
         {"op": "strReplace", "path": ["s"], "old": "one", "new": "x", "expect": True}, "True"),
        ("0 命中字段 + expect=False", {"s": "one"},
         {"op": "strReplace", "path": ["s"], "old": "two", "new": "x", "expect": False}, "False"),
    ):
        try:
            xwl.apply_ops(obj_b, [op_b])
            fail.append("strReplace bool 拦截隔离（%s）应抛 ValueError（未报错）" % label_b)
        except ValueError as exc:
            msg_b = str(exc)
            if not _op_template_ok(msg_b, "strReplace"):
                fail.append("strReplace bool 拦截隔离（%s）报错未走统一模板：%s" % (label_b, msg_b))
            if "只接受正整数" not in msg_b or ("收到 %s" % shown) not in msg_b or "bool" not in msg_b.lower():
                fail.append("strReplace bool 拦截隔离（%s）报错未明确类型/正整数限制：%s" % (label_b, msg_b))
            if "与 expect=" in msg_b or "命中 0 次" in msg_b:
                fail.append("strReplace bool 拦截隔离（%s）被当成命中次数不符：%s" % (label_b, msg_b))
            if obj_b.get("s") != "one":
                fail.append("strReplace bool 拦截隔离（%s）失败后改动了目标字段" % label_b)
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace bool 拦截隔离（%s）抛了非 ValueError：%s: %s"
                        % (label_b, type(exc).__name__, exc))
    _expect_err("all 零命中", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                               "old": "没有这段", "new": "x", "expect": "all"})
    _expect_err("old 为空", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                             "old": "", "new": "x"}, want_words=("old",))
    _expect_err("old 非字符串", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                                 "old": 9, "new": "x"}, want_words=("old",))
    _expect_err("new 非字符串", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                                 "old": "hello", "new": None}, want_words=("new",))
    _expect_err("缺 old", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                           "new": "x"}, want_words=("缺少", "old"))
    _expect_err("缺 new", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                           "old": "hello"}, want_words=("缺少", "new"))
    _expect_err("字段不存在", {"op": "strReplace", "path": ["@btn1", "events", "nope"],
                               "old": "x", "new": "y"})
    _expect_err("字段非 str", {"op": "strReplace", "path": ["@btn1", "configs", "count"],
                               "old": "3", "new": "4"})
    for bad_create in (True, False, 0, None, "false"):
        obj_c = {"s": "one"}
        try:
            xwl.apply_ops(obj_c, [{"op": "strReplace", "path": ["s"], "old": "one", "new": "x",
                                   "create": bad_create}])
            fail.append("strReplace 带 create=%r 未报错" % (bad_create,))
        except ValueError as exc:
            msg_c = str(exc)
            if not _op_template_ok(msg_c, "strReplace"):
                fail.append("strReplace 带 create=%r 报错未走统一模板/含裸异常名：%s"
                            % (bad_create, msg_c))
            for word in ("`create`", "只用于", "strReplace"):
                if word not in msg_c:
                    fail.append("strReplace 带 create=%r 报错缺 %r：%s"
                                % (bad_create, word, msg_c))
            if obj_c.get("s") != "one":
                fail.append("strReplace 带 create=%r 失败后改动了目标字段" % (bad_create,))
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace 带 create=%r 抛了非 ValueError：%s: %s"
                        % (bad_create, type(exc).__name__, exc))

    crlf = {"children": [{"type": "panel", "configs": {"itemId": "p", "serverScript": "a\r\nb"},
                          "children": []}]}
    m1 = _expect_err("CRLF 差（字段 CRLF、old LF）",
                     {"op": "strReplace", "path": ["@p", "configs", "serverScript"],
                      "old": "a\nb", "new": "x"}, obj=crlf)
    if "换行" not in m1 or "CRLF" not in m1:
        fail.append("CRLF 差报错未明确提示换行差异：%s" % m1)
    lf = {"children": [{"type": "panel", "configs": {"itemId": "p", "serverScript": "a\nb"},
                        "children": []}]}
    m2 = _expect_err("换行差（字段 LF、old CRLF）",
                     {"op": "strReplace", "path": ["@p", "configs", "serverScript"],
                      "old": "a\r\nb", "new": "x"}, obj=lf)
    if "换行" not in m2 or "CRLF" not in m2:
        fail.append("LF/CRLF 差报错未明确提示换行差异：%s" % m2)
    doc = {"children": [{"type": "panel", "configs": {"itemId": "p", "serverScript": "a\r\nb"},
                         "children": []}]}
    try:
        xwl.apply_ops(doc, [{"op": "strReplace", "path": ["@p", "configs", "serverScript"],
                             "old": "a\r\nb", "new": "x\r\ny"}])
        if doc["children"][0]["configs"]["serverScript"] != "x\r\ny":
            fail.append("strReplace 精确匹配 CRLF 时未保留换行形态：%r"
                        % doc["children"][0]["configs"]["serverScript"])
    except Exception as exc:  # noqa: BLE001
        fail.append("strReplace 精确 CRLF 匹配抛异常：%s: %s" % (type(exc).__name__, exc))

    # ---- CLI：写盘 / 失败不写盘不动 .bak / dry-run / 风格门禁联动 ----
    def _sr_page():
        return {"hidden": False, "children": [
            {"type": "button", "configs": {"itemId": "btn1", "text": "hello world", "sql": "select 1"},
             "children": [], "events": {"click": "app.a();"}},
        ], "roles": {}, "title": "T", "iconCls": "", "inframe": False, "pageLink": ""}

    def _write_page(name):
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(xwl.dumps_designer(_sr_page(), 1, CRLF))
        return p

    def _write_ops(name, ops):
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False, indent=1)
        return p

    def _run_patch_cli(path, ops_path, style_mode=None, dry_run=False, backup=True):
        return _run(xwl.cmd_patch, file=path, ops=ops_path, indent=1, eol="auto",
                    dry_run=dry_run, backup=backup, node=None, no_js=True,
                    allow_new_key=False, style_check=style_mode)

    for label_c, val_c in (("true", True), ("false", False)):
        pc = _write_page("sr_create_%s.xwl" % label_c)
        origc = open(pc, "rb").read()
        opsc = _write_ops("sr_create_%s_ops.json" % label_c, [
            {"op": "strReplace", "path": ["@btn1", "configs", "text"],
             "old": "hello", "new": "x", "create": val_c}])
        rcc, outc = _run_patch_cli(pc, opsc)
        if rcc != 2 or open(pc, "rb").read() != origc or os.path.exists(pc + ".bak"):
            fail.append("strReplace 带 create=%s CLI 应 rc=2 且不写盘不动 .bak（rc=%r）：%s"
                        % (val_c, rcc, outc))
        if "第 1 个 op（strReplace）" not in outc or "`create`" not in outc:
            fail.append("strReplace 带 create=%s CLI 未走统一模板点名：%s" % (val_c, outc))
        if "字段 `create` 不生效" in outc:
            fail.append("strReplace 带 create=%s CLI 仍打未识别字段警告：%s" % (val_c, outc))
        if any(tok in outc for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback")):
            fail.append("strReplace 带 create=%s CLI 冒了裸异常类名：%s" % (val_c, outc))

    p1 = _write_page("sr_ok.xwl")
    orig1 = open(p1, "rb").read()
    ops1 = _write_ops("sr_ok_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "configs", "text"],
         "old": "world", "new": "there"}])
    rc1, out1 = _run_patch_cli(p1, ops1)
    if rc1 != 0:
        fail.append("strReplace CLI rc=%d（应 0）：%s" % (rc1, out1))
    if xwl.load_xwl(p1)[2]["children"][0]["configs"]["text"] != "hello there":
        fail.append("strReplace CLI 未写入目标字段")
    if not os.path.isfile(p1 + ".bak") or open(p1 + ".bak", "rb").read() != orig1:
        fail.append("strReplace --backup 未保留原始字节")

    p2 = _write_page("sr_fail.xwl")
    orig2 = open(p2, "rb").read()
    ops2 = _write_ops("sr_fail_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "app.a();", "new": "app.b();"},
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "不存在", "new": "x"}])
    rc2, out2 = _run_patch_cli(p2, ops2)
    if rc2 != 2:
        fail.append("多 op 链第二条失败 rc=%d（应 2）：%s" % (rc2, out2))
    if open(p2, "rb").read() != orig2:
        fail.append("多 op 链失败后目标文件被改写")
    if os.path.exists(p2 + ".bak"):
        fail.append("多 op 链失败后生成了 .bak")
    if "第 2 个 op（strReplace）" not in out2 or not _op_template_ok(
            out2.split("应用 ops 失败:", 1)[-1].strip(), "strReplace"):
        fail.append("多 op 链失败未点名第 2 个 op 或未走统一模板：%s" % out2)

    p3 = _write_page("sr_dry.xwl")
    orig3 = open(p3, "rb").read()
    ops3 = _write_ops("sr_dry_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "configs", "text"],
         "old": "hello", "new": "bye"}])
    rc3, out3 = _run_patch_cli(p3, ops3, dry_run=True)
    if rc3 != 0 or open(p3, "rb").read() != orig3 or os.path.exists(p3 + ".bak"):
        fail.append("strReplace --dry-run 不应写盘或生成 .bak（rc=%d）：%s" % (rc3, out3))

    p4 = _write_page("sr_style.xwl")
    orig4 = open(p4, "rb").read()
    ops4 = _write_ops("sr_style_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "app.a();", "new": "app.a(); app.b();"}])
    rc4, out4 = _run_patch_cli(p4, ops4, style_mode="error")
    if rc4 != 1 or open(p4, "rb").read() != orig4 or os.path.exists(p4 + ".bak"):
        fail.append("strReplace 引入净新增违规在 --style-check error 下应 rc=1 且不写盘不动 .bak（rc=%d）：%s"
                    % (rc4, out4))
    if "style(single-line-multi-stmt)" not in out4:
        fail.append("strReplace 风格门禁未报告 single-line-multi-stmt：%s" % out4)
    rc5, out5 = _run_patch_cli(p4, ops4, style_mode="warn")
    if rc5 != 0:
        fail.append("strReplace --style-check warn 应 rc=0（实得 %d）：%s" % (rc5, out5))
    if "[warn] style(single-line-multi-stmt)" not in out5:
        fail.append("strReplace --style-check warn 未打 [warn]：%s" % out5)
    if xwl.load_xwl(p4)[2]["children"][0]["events"]["click"] != "app.a(); app.b();":
        fail.append("strReplace --style-check warn 未写入")

    p6 = _write_page("sr_style_default.xwl")
    orig6 = open(p6, "rb").read()
    ops6 = _write_ops("sr_style_default_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "app.a();", "new": "app.a(); app.b();"}])
    rc6, out6, err6 = _run_cli(["patch", p6, "--ops", ops6, "--no-js", "--backup"])
    if (rc6 != 1 or open(p6, "rb").read() != orig6 or os.path.exists(p6 + ".bak")
            or "[FAIL] style(single-line-multi-stmt)" not in out6):
        fail.append("strReplace 无 --style-check 默认 error 应 rc=1、目标与 .bak 不动、打 [FAIL] style：rc=%s %s %s"
                    % (rc6, out6, err6))
    summary6 = [ln for ln in out6.splitlines() if ln.startswith("[FAIL] style 汇总")]
    if (len(summary6) != 1 or "净新增 1" not in summary6[0]
            or "--style-check warn" not in summary6[0]
            or "--style-check error" in summary6[0]):
        fail.append("strReplace 默认 error 汇总行须提示 --style-check warn 且不得提示 --style-check error：%s"
                    % summary6)
    p7 = _write_page("sr_style_warn.xwl")
    orig7 = open(p7, "rb").read()
    ops7 = _write_ops("sr_style_warn_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "app.a();", "new": "app.a(); app.b();"}])
    rc7, out7, err7 = _run_cli(
        ["patch", p7, "--ops", ops7, "--no-js", "--style-check", "warn", "--backup"])
    if (rc7 != 0 or not os.path.isfile(p7 + ".bak")
            or open(p7 + ".bak", "rb").read() != orig7
            or "[warn] style(single-line-multi-stmt)" not in out7):
        fail.append("strReplace 显式 --style-check warn 应 rc=0、写盘并保留 .bak、打 [warn]：rc=%s %s %s"
                    % (rc7, out7, err7))
    summary7 = [ln for ln in out7.splitlines() if ln.startswith("[warn] style 汇总")]
    if len(summary7) != 1 or "净新增 1" not in summary7[0] or "--style-check error" not in summary7[0]:
        fail.append("strReplace 显式 warn 汇总行应提示 --style-check error：%s" % summary7)
    if xwl.load_xwl(p7)[2]["children"][0]["events"]["click"] != "app.a(); app.b();":
        fail.append("strReplace 显式 --style-check warn 未写入")

    # ---- old==new 幂等成功路径对 bc19 冻结基线零新增 stdout/stderr ----
    try:
        _bc19 = _load_suite("bc_contract")
        run_dir = os.path.join(tmp, "sr_bc19")
        os.makedirs(run_dir, exist_ok=True)
        with open(os.path.join(run_dir, "clean.xwl"), "wb") as fh:
            fh.write(_bc19._BC19_CLEAN_BEFORE)
        op_bytes = json.dumps([{"op": "strReplace", "path": ["children", 0, "type"],
                                "old": "module", "new": "module"}],
                              ensure_ascii=False).encode("utf-8") + b"\r\n"
        with open(os.path.join(run_dir, "ops.json"), "wb") as fh:
            fh.write(op_bytes)
        line_break = os.linesep.encode("utf-8")
        old_lines = list(_bc19._BC19_OLD_STDOUT_LINES)
        old_lines[2] = old_lines[2].replace("239 B (+13)", "226 B (+0)")
        expected_lines = old_lines[:3] + [_bc19._BC19_MARKER_LINE] + old_lines[3:]
        expected_stdout = b"".join((line + os.linesep).encode("utf-8") for line in expected_lines)
        env19 = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        proc = _cap_run(
            [sys.executable, "-B", os.path.join(SKILL_ROOT, "scripts", "xwl.py"),
             "patch", "clean.xwl", "--ops", "ops.json", "--backup"],
            cwd=run_dir, timeout=120, env=env19, binary=True)
        if proc.returncode != 0:
            fail.append("strReplace old==new rc=%r（应 0）" % proc.returncode)
        if proc.stderr != b"":
            fail.append("strReplace old==new stderr 应精确为空，实得 %r" % proc.stderr)
        if proc.stdout != expected_stdout:
            fail.append("strReplace old==new stdout 与 bc19 基线不一致：\n实际=%r\n期望=%r"
                        % (proc.stdout, expected_stdout))
        if open(os.path.join(run_dir, "clean.xwl"), "rb").read() != _bc19._BC19_CLEAN_BEFORE:
            fail.append("strReplace old==new 改动了目标文件字节")
        if open(os.path.join(run_dir, "clean.xwl.bak"), "rb").read() != _bc19._BC19_CLEAN_BEFORE:
            fail.append("strReplace old==new 的 .bak 字节与原始不同")
        if line_break != os.linesep.encode("utf-8"):
            fail.append("平台换行构造异常")
    except Exception as exc:  # noqa: BLE001
        fail.append("strReplace bc19 零新增输出用例自身出错：%s: %s" % (type(exc).__name__, exc))

    if not fail:
        print("[ok]  UX01 strReplace：单次/多次/all/空串删除/old==new 幂等/expect 与 create 拒绝/"
              "双向换行差提示/CLI 失败不写盘不动 .bak/风格门禁联动/bc19 零新增 stdout 与 stderr")
    return fail


def _step_and_missing_key_cases(tmp):
    """UX04 `_step` 路径解析与缺必填字段统一中文报错，含 `ItemIdError` 优先透传负例。"""
    fail = []

    def _expect_err(label, obj, op, kind, want_words=()):
        snapshot = json.dumps(obj, ensure_ascii=False, sort_keys=True)
        try:
            xwl.apply_ops(obj, [op])
            fail.append("%s 应抛 ValueError（未报错）" % label)
            return ""
        except ValueError as exc:
            msg = str(exc)
            if not _op_template_ok(msg, kind):
                fail.append("%s 报错未走统一模板/含裸异常名：%s" % (label, msg))
            for word in want_words:
                if word not in msg:
                    fail.append("%s 报错缺 %r：%s" % (label, word, msg))
            if json.dumps(obj, ensure_ascii=False, sort_keys=True) != snapshot:
                fail.append("%s 失败后改动了对象" % label)
            return msg
        except Exception as exc:  # noqa: BLE001
            fail.append("%s 抛了非 ValueError：%s: %s" % (label, type(exc).__name__, exc))
            return ""

    _expect_err("缺中间键", {"a": {"b": 1}},
                {"op": "set", "path": ["a", "zzz", "c"], "value": 1}, "set",
                want_words=("第 2 段", "zzz", "dict", "键"))
    _expect_err("数组下标越界", {"children": [1]},
                {"op": "set", "path": ["children", 5, "x"], "value": 1}, "set",
                want_words=("第 2 段", "5", "数组长度 1"))
    _expect_err("非容器段", {"title": "abc"},
                {"op": "set", "path": ["title", "x", "y"], "value": 1}, "set",
                want_words=("第 2 段", "x", "str"))
    _expect_err("末段父容器非容器", {"title": "abc"},
                {"op": "set", "path": ["title", "x"], "value": 1}, "set",
                want_words=("str", "x"))
    _expect_err("末段数组键非整数", {"children": []},
                {"op": "set", "path": ["children", "abc"], "value": 1}, "set",
                want_words=("abc",))
    _expect_err("list 非整数下标段（字符串）", {"children": [1]},
                {"op": "set", "path": ["children", "x", "y"], "value": 1}, "set",
                want_words=("第 2 段", "x", "数组", "整数", "下标"))
    _expect_err("append 路径缺键", {"children": []},
                {"op": "append", "path": ["nope"], "value": 1}, "append",
                want_words=("第 1 段", "nope"))
    _expect_err("insert 路径越界", {"children": []},
                {"op": "insert", "path": ["children", 3], "value": 1}, "insert",
                want_words=("第 2 段", "3"))
    _expect_err("delete 路径缺中间键", {"a": {}},
                {"op": "delete", "path": ["a", "zzz", "k"]}, "delete",
                want_words=("第 2 段", "zzz"))

    for kind, obj, op in (
        ("set", {"title": "t"}, {"op": "set", "path": ["title"]}),
        ("set", {"title": "t"}, {"op": "set", "path": ["nk"], "create": True}),
        ("insert", {"children": []}, {"op": "insert", "path": ["children"]}),
        ("append", {"children": []}, {"op": "append", "path": ["children"]}),
        ("insertKey", {"title": "t"}, {"op": "insertKey", "path": ["x"]}),
    ):
        _expect_err("%s 缺 value" % kind, json.loads(json.dumps(obj)), op, kind,
                    want_words=("缺少必填字段", "value"))

    dup_obj = {"children": [
        {"type": "panel", "configs": {"itemId": "dup"}, "children": []},
        {"type": "panel", "configs": {"itemId": "dup"}, "children": []},
    ]}

    def _expect_itemid(label, fn):
        try:
            fn()
            fail.append("%s 应抛 ItemIdError（未报错）" % label)
        except xwl.ItemIdError as exc:
            msg = str(exc)
            if "候选清单" not in msg or "不猜顺序" not in msg or "\n" not in msg:
                fail.append("%s ItemIdError 缺多行候选清单：%r" % (label, msg[:200]))
            if "第 1 个 op（" in msg or "用 paths / dump 核对 path" in msg:
                fail.append("%s ItemIdError 被统一模板吞掉：%r" % (label, msg[:200]))
        except Exception as exc:  # noqa: BLE001
            fail.append("%s 被包装成 %s（应原样透传 ItemIdError）：%s"
                        % (label, type(exc).__name__, exc))

    _expect_itemid("apply_ops set @重名",
                   lambda: xwl.apply_ops(json.loads(json.dumps(dup_obj)),
                                         [{"op": "set", "path": ["@dup", "configs", "x"], "value": 1}]))
    _expect_itemid("apply_ops delete 末段 @重名",
                   lambda: xwl.apply_ops(json.loads(json.dumps(dup_obj)),
                                         [{"op": "delete", "path": ["children", "@dup"]}]))
    _expect_itemid("resolve_path @重名",
                   lambda: xwl.resolve_path(json.loads(json.dumps(dup_obj)), ["@dup", "configs"]))
    _expect_itemid("_step @重名",
                   lambda: xwl._step(json.loads(json.dumps(dup_obj)), "@dup"))

    for bad_seg in ("x", True, 1.5):
        try:
            xwl._step([1], bad_seg)
            fail.append("_step([1], %r) 应抛 ValueError（未报错）" % (bad_seg,))
        except ValueError as exc:
            msg_s = str(exc)
            if not all(w in msg_s for w in ("数组", "整数", "下标", "核对 path")):
                fail.append("_step([1], %r) 未准确提示数组整数下标：%s" % (bad_seg, msg_s))
            if "不是对象或数组" in msg_s:
                fail.append("_step([1], %r) 仍误称 list 不是对象或数组：%s" % (bad_seg, msg_s))
            if any(tok in msg_s for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback")):
                fail.append("_step([1], %r) 冒了裸异常类名：%s" % (bad_seg, msg_s))
        except Exception as exc:  # noqa: BLE001
            fail.append("_step([1], %r) 抛了非 ValueError：%s: %s"
                        % (bad_seg, type(exc).__name__, exc))

    # 定向负例：普通 KeyError/IndexError/TypeError 仍转统一模板，不被错误放行
    try:
        xwl.resolve_path({"a": {}}, ["a", "missing"])
    except ValueError as exc:
        if not _op_template_ok(str(exc), "resolve_path") and "核对 path" not in str(exc):
            fail.append("resolve_path 普通缺键未转 ValueError：%s" % exc)
    except Exception as exc:  # noqa: BLE001
        fail.append("resolve_path 普通缺键抛了 %s" % type(exc).__name__)

    def _write_page(name):
        p = os.path.join(tmp, name)
        obj = {"hidden": False, "children": [
            {"type": "panel", "configs": {"itemId": "p"}, "children": []}],
            "roles": {}, "title": "t", "iconCls": "", "inframe": False, "pageLink": ""}
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(xwl.dumps_designer(obj, 1, CRLF))
        return p

    for idx, (kind, op) in enumerate((
        ("set", {"op": "set", "path": ["title"]}),
        ("insert", {"op": "insert", "path": ["children"]}),
        ("append", {"op": "append", "path": ["children"]}),
        ("insertKey", {"op": "insertKey", "path": ["x"]}),
    )):
        p = _write_page("mk_%d.xwl" % idx)
        orig = open(p, "rb").read()
        ops_p = os.path.join(tmp, "mk_%d_ops.json" % idx)
        with open(ops_p, "w", encoding="utf-8", newline="\n") as fh:
            json.dump([op], fh, ensure_ascii=False)
        rc, out = _run(xwl.cmd_patch, file=p, ops=ops_p, indent=1, eol="auto",
                       dry_run=False, backup=True, node=None, no_js=True, allow_new_key=False)
        if rc != 2 or open(p, "rb").read() != orig or os.path.exists(p + ".bak"):
            fail.append("%s 缺 value CLI 应 rc=2 且不写盘不动 .bak（rc=%r）：%s" % (kind, rc, out))
        if "第 1 个 op（%s）" % kind not in out or "缺少必填字段" not in out:
            fail.append("%s 缺 value CLI 未点名 op 与字段：%s" % (kind, out))
        if any(tok in out for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback")):
            fail.append("%s 缺 value CLI 冒了裸异常类名：%s" % (kind, out))

    p_list = _write_page("mk_listseg.xwl")
    orig_list = open(p_list, "rb").read()
    ops_list = os.path.join(tmp, "mk_listseg_ops.json")
    with open(ops_list, "w", encoding="utf-8", newline="\n") as fh:
        json.dump([{"op": "set", "path": ["children", "x", "y"], "value": 1}], fh, ensure_ascii=False)
    rc_l, out_l = _run(xwl.cmd_patch, file=p_list, ops=ops_list, indent=1, eol="auto",
                       dry_run=False, backup=True, node=None, no_js=True, allow_new_key=False)
    if rc_l != 2 or open(p_list, "rb").read() != orig_list or os.path.exists(p_list + ".bak"):
        fail.append("_step 列表非整数下标 CLI 应 rc=2 且不写盘不动 .bak（rc=%r）：%s" % (rc_l, out_l))
    if "（set）" not in out_l or "整数" not in out_l:
        fail.append("_step 列表非整数下标 CLI 报错未走统一模板/未提示整数下标：%s" % out_l)
    if any(tok in out_l for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback")):
        fail.append("_step 列表非整数下标 CLI 冒了裸异常类名：%s" % out_l)

    if not fail:
        print("[ok]  UX04 _step/resolve 报错统一模板（段序/段值/容器）/缺 value 报错/ItemIdError 原样透传优先于包装")
    return fail

