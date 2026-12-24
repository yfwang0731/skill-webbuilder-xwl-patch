# -*- coding: utf-8 -*-
"""写前判定门禁、非设计器拒写、槽位写门禁与写后复检。"""
from __future__ import annotations

import argparse
import difflib
import json
import os

from wb_xwl.check import _scan_cfg_types, cmd_check
from wb_xwl.codec import (
    _finite_float,
    _load_obj_quiet,
    _reject_nonfinite,
    loader_normalize,
    loader_text,
)
from wb_xwl.js import _js_verdicts
from wb_xwl.slots import _analyze_slots_impl
from wb_xwl.tree import _event_labels, _event_map

_CFG_WARN_LIST_MAX = 8

def _cfg_nonstr_warn_line(obj) -> str:
    """写盘后自检用：本次写入的对象含 `configs` 非字符串值 ⇒ 一行 `[warn]` **正文**；否则空串。

    ⛔ **不进 rc、不改值、不阻断写盘** —— 只做"可见性"：`check` 的 ⑩ 会把这种写法判 FAIL
    （加载器按 String 取值），而 `_post_check` 有意不判 ⑩（判了会让存量坏文件突然无法 `patch`）。
    两件事叠在一起时用户会看到"patch rc=0、紧接着 check rc=1" ⇒ 这条 warn 就是那个缺口的说明。
    ⚠️ **`configs` 全为字符串时返回空串** —— 正常文件的 stdout 必须**逐字节不变**（既有承诺）。
    """
    if not isinstance(obj, dict):
        return ""
    hits, _n_nodes = _scan_cfg_types(obj)
    if not hits:
        return ""
    shown = ["%s.%s" % (h[1] or "?", h[2]) for h in hits[:_CFG_WARN_LIST_MAX]]
    more = "…" if len(hits) > len(shown) else ""
    return ("本次写入含 %d 处 configs 非字符串值（%s%s）：check 的 ⑩ 会判 FAIL，请改成字符串"
            % (len(hits), ", ".join(shown), more))

def _wide_kinds(text: str) -> str:
    """归因：这个文件**靠宽容面的哪几类写法**才读得动（**只用于拒写文案**，⛔ 不参与"是否需要"的判定）。

    做法：把 `loader_normalize` 归一**前后**的文本做字符级 diff，按差异形态归类 ——
    所以它同样**是结果判据**（没被改动过的文本不会凭空出现在归因里）：
      · `'` → `"`：单引号键／值；
      · 插入 `"` 且该 token 后面是 `:` ⇒ 未引号键；否则 ⇒ 未引号值；
      · 归一后**第一个对象之后还有内容** ⇒ 相邻贪婪 `{...}{...}`（加载器只取第一个）。
    归不出类时返回"未归类"，⛔ 不编一个好看的名字。

    ⚠️ **两个踩过的坑**（都会把归因归错类／数错数量，而拒写本身照样生效 ⇒ 只有文案在骗人）：
      1. **token 终止集必须含 `,`**。原集合是 `" \\t\\r\\n:}]"` —— 漏了逗号 ⇒ 扫
         `{"title":abc,"iconCls":"x"}` 里那个未引号值 `abc` 时会**越过逗号一路吃到下个键的 `:`**，
         于是把「未引号**值**」误报成「未引号**键**」（实测：`未引号键 ×2`）。同理补上 `[`／`{`
         （它们出现在 token 之后只可能来自坏输入，但"扫飞"这个错误性质与逗号完全相同）。
      2. **只数「开引号」那一次插入**。归一给一个未引号 token 补的是**一对**引号 ⇒ 字符级 diff 里
         是**两次** insert 操作；两次都按"插入 `\"`"数 ⇒ 每个 token 被数两遍（实测 `×2`）。
         开引号与闭引号靠**左侧字符**分辨：左侧是分隔符（`{ [ : , 空白` 或串首）⇒ 开引号；
         左侧是 token 的末字符 ⇒ 闭引号，跳过。
    """
    src = loader_text(text)
    try:
        dst = loader_normalize(src)
    except Exception:  # noqa: BLE001
        return "未归类"
    n_sq = n_key = n_val = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, src, dst, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        old, new = src[i1:i2], dst[j1:j2]
        if old == "'" and new == '"':
            n_sq += 1
        elif not old and new == '"':
            # 只数「开引号」：闭引号那一次插入的左侧是 token 的**末字符**（非分隔符）⇒ 跳过，
            # 否则每个未引号 token 会被数成两处（见 docstring ⚠️ 第 2 条）。
            _pv = src[i1 - 1] if i1 > 0 else "{"      # 串首视同分隔符（裸 token 文档）
            if _pv not in " \t\r\n:,[{":
                continue
            j = i1
            # 终止集必须含 `,`（见 docstring ⚠️ 第 1 条）；`]`/`}` 是原有的，`[`/`{` 一并收口。
            while j < len(src) and src[j] not in " \t\r\n:,}]{}[":
                j += 1
            k = j
            while k < len(src) and src[k] in " \t\r\n":
                k += 1
            if k < len(src) and src[k] == ":":
                n_key += 1
            else:
                n_val += 1
    labels = []
    if n_sq:
        labels.append("单引号键／值 ×%d" % n_sq)
    if n_key:
        labels.append("未引号键 ×%d" % n_key)
    if n_val:
        labels.append("未引号值 ×%d" % n_val)
    # 相邻贪婪 `{...}{...}`：归一后第一个对象之后仍有内容
    pos = dst.find("{")
    if pos >= 0:
        try:
            end = json.JSONDecoder(strict=False, parse_constant=_reject_nonfinite,
                                   parse_float=_finite_float).raw_decode(
                dst[pos:])[1]
            if dst[pos + end:].strip():
                labels.append("相邻贪婪 `{...}{...}`（只取第一个）")
        except Exception:  # noqa: BLE001
            pass
    return "、".join(labels) if labels else "未归类"

def _reject_non_designer(cmd_name: str, path: str, text: str) -> int:
    """写盘命令对「只有宽容面能读」的文件**拒写**：`[FAIL]` ＋ `rc=2`，目标文件一个字节都不动。

    文案必须点明三件事（否则用户会以为工具坏了）：
      ① 这文件用了**非设计器产物**的写法，并**点名是哪几类**；
      ② 为什么拒 —— `patch`／`expand` 会**整份重建**，写回等于按设计器格式重排，
         `git diff` 会被格式变更淹掉、真正改动反而看不见；
      ③ 两条出路 —— 用文本级的 `xwl.py edit`，或先手工补引号再用本命令。
    """
    print("[FAIL] 拒绝写盘：`%s` 用了**非设计器产物**的写法（%s）"
          % (os.path.basename(path), _wide_kinds(text)))
    print("       为什么拒：`%s` 是**整份重建**（解析 → 按设计器算法重排 → 写回）；"
          "对这些写法写回等于**顺带把格式全改了**" % cmd_name)
    print("       ⇒ `git diff` 会被格式变更淹掉，真正的改动反而看不出来。")
    print("       两条出路：")
    print("         ① 用 `xwl.py edit`（**文本级**替换，本版已支持这类写法，不会重排文件）；")
    print("         ② 先手工把键／值补上双引号（变成设计器产物写法），再用 `%s`。" % cmd_name)
    print("       ⚠️ 该文件**没有**被写入（md5 不变）。")
    return 2

def _prewrite_gate(orig_obj, cand_obj, node_exe, no_js, bad_events=None):
    """写盘前 ⑥。返回 `(verdict, notes)`，`verdict ∈ {write, reject2, reject1}`。

    ⑥-a（`--no-js` 或 node 找不到）⇒ `write` ＋ 一条 `[note]`（原因二选一）。
    ⑥-b（探针报 error）⇒ `reject2`，不并入「既有失败」。
    文件级：一个不能合法保留的失败 ⇒ `reject1`。
    """
    notes: list[str] = []
    # 撞名说明与执行器无关：它是「两个不同结构体渲染成同一串」这个**身份事实**。
    #   ⇒ 必须在两条提前返回**之前**算，否则 `--no-js` / 无 node 时这条提示会整条消失。
    cand = _event_map(cand_obj)
    labels: dict = {}
    if cand is not None:
        labels, clashes = _event_labels(list(cand))
        for line in clashes:
            notes.append("[note] " + line)
    if no_js:
        notes.append("[note] ⑥ 事件 JS 未执行：显式 --no-js")
        return "write", notes
    if node_exe is None:
        notes.append("[note] ⑥ 事件 JS 未执行：Node 不可用")
        return "write", notes

    if cand is None:
        notes.append("[FAIL] ⑥ 无法证明是既有失败：候选事件身份冲突")
        return "reject1", notes
    orig = _event_map(orig_obj)          # orig_obj is None ⇒ None（身份不可证，不因此拒写）

    bad_new = []
    bad_old = []
    unprovable = []
    _keys = list(cand)
    _verdicts = _js_verdicts(node_exe, [cand[k] for k in _keys])
    for key, verdict in zip(_keys, _verdicts):
        code = cand[key]
        if verdict == "ok":
            continue
        if bad_events is not None and verdict.startswith("bad:"):
            bad_events.add(key)
        label = labels.get(key, str(key))
        head = verdict.split(":", 1)[-1].splitlines()[0] if ":" in verdict else verdict
        if verdict.startswith("error:"):
            notes.append(
                "[FAIL] ⑥ 未能执行（node 调用失败：%s）；要跳过请显式 --no-js" % (head or label))
            return "reject2", notes
        # bad
        old = None if orig is None else orig.get(key, _MISSING)
        if orig is None or old is _MISSING:
            unprovable.append("%s %s" % (label, head))
        elif old == code:
            bad_old.append("%s %s" % (label, head))
        else:
            bad_new.append("%s %s" % (label, head))

    if unprovable:
        notes.append("[FAIL] ⑥ 无法证明是既有失败：" + "；".join(unprovable))
        return "reject1", notes
    if bad_new:
        notes.append("[FAIL] ⑥ 新增或改过的事件语法失败：" + "；".join(bad_new))
        return "reject1", notes
    if bad_old:
        notes.append("[FAIL] 已写入；该失败为既有：" + "；".join(bad_old))
    return "write", notes

_MISSING = object()

def _slot_gate_snapshot(obj, controls_path=None):
    """保留问题父对象引用及种类计数；删除父后引用仍存活，避免 id 复用误放行。"""
    return [{"kind": issue["kind"], "parent": issue.get("_parent"),
             "message": issue["message"]}
            for issue in _analyze_slots_impl(obj, controls_path)["issues"]]

def _slot_gate_new_issues(snapshot, obj, controls_path=None):
    current = _analyze_slots_impl(obj, controls_path)["issues"]
    seen = {}
    added = []
    for issue in current:
        token = (issue["kind"], id(issue.get("_parent")))
        seen[token] = seen.get(token, 0) + 1
        baseline_count = sum(
            1 for old in snapshot
            if old["kind"] == issue["kind"]
            and old["parent"] is issue.get("_parent"))
        if seen[token] > baseline_count:
            added.append(issue)
    return added, current

def _slot_write_gate(snapshot, obj, controls_path, mode, quiet_clean=False):
    """写前槽位门禁：默认与 error 拒绝本次新增；显式 warn 只报告。"""
    mode = mode or "error"
    added, current = _slot_gate_new_issues(snapshot, obj, controls_path)
    lines = []
    if added:
        marker = "[FAIL] ⑪" if mode == "error" else "[warn] ⑪"
        shown = []
        for issue in added:
            message = issue["message"]
            if message not in shown:
                shown.append(message)
                lines.append(marker + " " + message)
        if mode == "error":
            return 1, lines
        return 0, lines
    if current:
        shown = []
        for issue in current:
            if issue["message"] not in shown:
                shown.append(issue["message"])
                lines.append("[warn] ⑪ 既有槽位问题：" + issue["message"])
    if not current and not quiet_clean:
        lines.append("[ok]   ⑪ 写前槽位检查通过（无新增问题）")
    return 0, lines

def _emit_post_detail(detail) -> None:
    """写后 ⑥ 的汇报。只认 `detail` 里的结构化事实，不靠 rc 反推、不再跑 node。"""
    if not isinstance(detail, dict):
        return
    js = detail.get("js") or {}
    state = js.get("state")
    if state == "error":
        ev = "；".join(js.get("events") or []) or "（未点名事件）"
        print("[FAIL] 已写入；写后校验未完成（node 调用失败：%s）" % ev)
    elif state == "syntax":
        ev = "；".join(js.get("events") or []) or "（未点名事件）"
        print("[FAIL] 已写入；写后校验失败：%s" % ev)

def _post_check(file: str, args, obj=None, detail=None) -> int:
    """写盘后的**格式**自检 —— 只回答「这次改动有没有破坏格式」。

    **判定面 = ①–⑥**（BOM / 换行 / 续行空白 / 解析 / 末行 / 事件 JS）—— 越过 ①–⑥ 的都不进这里：
    · 注册键重名（第 ⑦ 项）是**文件既有的质量属性**，不是本次改动造成的；
    · 加载链完整性（第 ⑧ 项）是**只提示**项、本来就不进 rc；
    · `configs` 值类型（第 ⑩ 项）是**文件既有的内容属性**（写盘只搬字节、不改值），
      且它对存量判 FAIL ⇒ 若在这里判，会让**本来能写盘**的坏文件突然 `patch` 失败（行为突变）。
    · 错槽位（第 ⑪ 项）只在 `check` 出现，不进写盘后自检。
    若把 ⑦/⑧/⑩/⑪ 一并判定，会出现"写盘成功却返回非 0"的误导。故这里只传 ①–⑥（`checks`）。

    ⭐ 唯一的 ⑩ 相关输出是**一条 `[warn]`**（`_cfg_nonstr_warn_line`）：本次写入的对象若含
      `configs` 非字符串值 ⇒ 明说"check 的 ⑩ 会判 FAIL"。⛔ 不进 rc、⛔ 不改值、⛔ 不阻断写盘；
      `configs` 全为字符串时**一行都不打**（正常文件 stdout 逐字节不变）。

    `obj` —— 调用方手上**已解析**的对象（`patch` / `expand` / `new` 都传）：省一次读盘解析。
      不传（如 `edit` 只改文本层、手上没有对象）⇒ 由 `_load_obj_quiet` 读回自检写完的文件；
      读不回来也不影响 rc（`cmd_check` 已经就"读不动/解析不了"给出 `[FAIL]`）。
    """
    print("--- 自动校验（本次改动是否破坏格式）---")
    _no_js = getattr(args, "no_js", False)
    ns = argparse.Namespace(files=[file], node=getattr(args, "node", None),
                            no_js=_no_js, no_itemid=True,
                            checks={1, 2, 3, 4, 5} | ({6} if not _no_js else set()))
    if detail is not None:
        ns.js_detail = detail
    rc = cmd_check(ns)
    if detail is not None and "rc" not in detail:
        detail["rc"] = rc
    _w_obj = obj if obj is not None else _load_obj_quiet(file)
    _w_line = _cfg_nonstr_warn_line(_w_obj)
    if _w_line:
        print("[warn] " + _w_line)
    print("提示：注册键重名不在本步判定范围；要连它一起体检，跑 "
          "`xwl.py itemids %s`" % os.path.basename(file))
    return rc

