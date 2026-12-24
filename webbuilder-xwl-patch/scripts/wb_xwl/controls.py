# -*- coding: utf-8 -*-
"""控件注册表发现、缓存、配置键/JS 检查与字段类型。"""
from __future__ import annotations

import collections
import json
import os
import re

from wb_xwl.js import _js_err_head, node_check_many
from wb_xwl.slots import _auto_names_map
from wb_xwl.tree import _iter_controls

_CHECK_IMMUTABLE_CFG_KEYS = frozenset({"itemId"})

_REG_LOADS = 0                 # 实际 `json` 解析次数（自检/探针钩子）

_REG_CACHE: dict = {}          # 身份键 → 读取记录

_REG_LAST: dict = {}           # 绝对路径 → 最近一次读取记录（供报告"来源/降级"）

def _registry_reset() -> None:
    """开始一次命令上下文：清空身份缓存（保留累计计数），保证命令间不共享旧缓存。"""
    _REG_CACHE.clear()

def _registry_identity(path: str):
    """`(realpath, mtime_ns, size)` 强身份；路径不存在/不可 stat ⇒ `None`。"""
    try:
        st = os.stat(path)
        return (os.path.normcase(os.path.realpath(path)), st.st_mtime_ns, st.st_size)
    except OSError:
        return None

def _registry_load(controls) -> dict:
    """读注册表（一次上下文内按强身份**只解析一次**），返回读取记录。

    记录字段：`path`（绝对路径）、`identity`、`state ∈ {"absent","ok","failed"}`、
    `why`（失败原因）、`data`（解析出的对象）、`types`/`types_done`（派生缓存）、`loaded_now`。
    `absent`（没给 / 文件不存在）**不是失败**；`failed`（读不动 / JSON 坏）由调用方按各自成功条件解释。
    """
    global _REG_LOADS
    rec_path = os.path.abspath(controls) if controls else ""
    if not controls:
        rec = {"path": "", "identity": None, "state": "absent", "why": None,
               "data": None, "types": None, "types_done": False, "loaded_now": False}
        _REG_LAST[rec_path] = rec
        return rec
    identity = _registry_identity(rec_path)
    if identity is None:
        rec = {"path": rec_path, "identity": None, "state": "absent", "why": None,
               "data": None, "types": None, "types_done": False, "loaded_now": False}
        _REG_LAST[rec_path] = rec
        return rec
    rec = _REG_CACHE.get(identity)
    if rec is not None:
        rec["loaded_now"] = False
        _REG_LAST[rec_path] = rec
        return rec
    _REG_LOADS += 1
    try:
        with open(rec_path, "rb") as fh:
            text = fh.read().decode("utf-8-sig")
        data = json.loads(text)
        rec = {"path": rec_path, "identity": identity, "state": "ok", "why": None,
               "data": data, "types": None, "types_done": False, "loaded_now": True}
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        rec = {"path": rec_path, "identity": identity, "state": "failed",
               "why": "%s: %s" % (type(exc).__name__, exc),
               "data": None, "types": None, "types_done": False, "loaded_now": True}
    _REG_CACHE[identity] = rec
    _REG_LAST[rec_path] = rec
    return rec

def _registry_state(controls) -> dict:
    """返回某路径最近一次读取记录的**副本**（来源路径／身份／状态／原因／本次是否新解析）。"""
    rec = _REG_LAST.get(os.path.abspath(controls) if controls else "")
    if rec is None:
        rec = _registry_load(controls) if controls else None
    if rec is None:
        return {"path": "", "identity": None, "state": "absent", "why": None,
                "loaded_now": False}
    return {k: rec[k] for k in ("path", "identity", "state", "why", "loaded_now")}

def _registry_configs(controls: str):
    """读注册表 → `{type: {"configs": {键…}, "js": {标 [js] 的键}}}`；读不了 / **解析出空** ⇒ `None`。

    ⚠️ **「解析出空」也算取不到**（`{}` / `[]` / `{"foo":1}` 这类"是 JSON 但不是控件注册表"）：
       `cmd_check` 拿到 `None` ⇒ 只跳过 ⑨ / ⑥-ext、其余各项照跑，末了 `rc=2`。若只把"读不了"当
       失败，`--controls` 指到形状不对的文件时 `_registry_configs` 会返回**空 dict** ⇒ ⑨ 一个节点都不校、
       `[ok] ⑨ … 0 个非法键` 照打、rc=0 —— **假绿只是从"路径错"换成了"形状错"**。
    ⚠️ 读取统一走 `_registry_load`（`utf-8-sig`、**一次上下文按强身份只解析一次**，BOM 也能读）；
       本函数只做**派生**（不重复解析），派生结果按身份缓存。
    """
    rec = _registry_load(controls)
    if rec["state"] != "ok":
        return None
    if not rec["types_done"]:
        types: dict = {}

        def walk(o):
            if isinstance(o, dict):
                i = o.get("id")
                if isinstance(i, str) and i not in types:
                    cfg = o.get("configs") if isinstance(o.get("configs"), dict) else {}
                    types[i] = {
                        "configs": set(cfg.keys()),
                        "js": {k for k, v in cfg.items()
                               if isinstance(v, dict) and v.get("type") == "js"},
                    }
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(rec["data"])
        rec["types"] = types or None       # 空 ⇒ `None`（见 docstring 第一条 ⚠️）
        rec["types_done"] = True
    return rec["types"]

def _scan_configs_keys(obj, reg_types):
    """⑨：逐控件节点校 `configs` 键合法性。返回 `(非法键消息, 已校节点数, 未登记类型数)`。"""
    msgs: list = []
    n_nodes = 0
    unknown: set = set()
    for _node, t, cfg, *_ in _iter_controls(obj):
        if t not in reg_types:
            unknown.add(t)          # 注册表覆盖不到 ⇒ 不判（少报不误报）
            continue
        n_nodes += 1
        legal = reg_types[t]["configs"]
        bad = sorted(k for k in cfg if k not in legal and k not in _CHECK_IMMUTABLE_CFG_KEYS)
        if bad:
            msgs.append("⑨ %s 的 configs 键不在注册表：%s" % (t, ", ".join(bad)))
    return msgs, n_nodes, len(unknown)

def _scan_configs_js(obj, reg_types):
    """⑥ 扩展：收集 configs 里注册表标 `[js]` 的键的源码。返回 `[("type.itemId.键", 源码)]`。"""
    job: list = []
    for _node, t, cfg, *_ in _iter_controls(obj):
        if t not in reg_types:
            continue
        # 确定性排序：迭代 **`sorted(...)`**（原为裸 `set`）。`set` 的迭代序随 `PYTHONHASHSEED` 变
        #   （CPython 默认开 str hash 随机化）⇒ 同一节点 **≥2 个坏 `[js]` 键**时，`[FAIL]` 行的
        #   **顺序不确定**，破坏本仓「确定 / 可 diff」命门（多处验收靠逐字节比对）。
        for k in sorted(reg_types[t]["js"]):
            v = cfg.get(k)
            if isinstance(v, str) and v.strip():
                loc = "%s.%s.%s" % (t, cfg.get("itemId") or "?", k)
                job.append((loc, v))
    return job

def _check_registry_dims(obj, controls: str, node, no_js: bool, reg=None):
    """⑨ 校 configs 键合法性＋ ⑥ 扩到 configs 内联 `[js]` 的键。

    返回 `(fail_bodies, show_lines, warn_bodies, n_key_hits)`（**纯数据、不打印**）：
    · `fail_bodies` —— 进 rc 的失败正文（**仅 ⑥-ext 的语法错**；调用方以 `[FAIL] ` 前缀并入 `errors`）；
    · `show_lines` —— 成功/跳过的展示行（含 `[ok]`/`[note]` 标记，调用方原样打印）；
    · `warn_bodies` —— 只告警项（含 ⑨「键不在注册表」**明细**；调用方以 `[warn] ` 前缀打印）；
    · `n_key_hits` —— 本文件 ⑨「键不在注册表」命中的**节点数**（供调用方打**运行级**汇总行）。

    `reg` —— **已解析**的注册表（`_registry_configs` 的返回值）。`cmd_check` 在入口探测时已解析过
       一次，直接传下来 ⇒ **一次 `check` 只读一次注册表**（大注册表实测量级逐次累积，
       原来"探测 + 本函数"各读一次）。⚠️ 不传（`None`）时本函数自己读 —— 供其它调用方直接调，
       语义与从前一致。

    ⚠️ ⑨「键不在注册表」取 **warn（⛔ 不进 rc）** —— 实测存量语料里这类命中**几乎都是
       「注册表未收录的既有键」**（`column.keyNameExp` 576／`array.height/width/x/y` 316／
       平台自身错拼 `text.lableAlign` 240／`check.returnNumber` 只在缺该键的根报 276…），
       若判 FAIL 会**开开关即 466 文件红**，与「警告不应阻断」的稳定性要求**同型** ⇒ 不能取。
       改 warn 后**仍"能被检出"**（warn 也是检出）⇒ 不影响「注册表键校验」的验收意图（"工具能报出来"，
       而非"必须阻塞"）。⚠️ **白名单本轮不做**（降 warn 后误报不再阻塞，紧迫性下降）——
       登记为「将来若要开严格档（进 rc）⇒ 白名单是前置」。
    ⚠️ ⑥-ext（configs 内联 `[js]` 的**语法错**）仍判 **FAIL（进 rc）** —— 那是**真坏**、
       非"未收录"，与 ⑥ 事件 JS 同一类。
    ⚠️ **只在显式给 `--controls` 时由 `cmd_check` 调用** —— 这两条的判据来源是注册表；
       默认（不给 `--controls`）整个函数不跑 ⇒ 输出与判定**逐字节不变**（承重墙）。
    """
    if reg is None:
        reg = _registry_configs(controls)
    if reg is None:
        # 正常路径不可达：`cmd_check` 入口探测到注册表取不到时**只跳过本函数**（照常跑其余各项），
        # 并在全部文件跑完后打 `[note] --controls 取不到控件注册表: …` ＋ `rc=2`。
        # 本分支**保留**只为防**其它调用方**直接调本函数踩空（⛔ 别删、⛔ 别把它改成恒真/静默 ——
        # 静默就是那条假绿的成因；`rc=2` 的契约与入口那处一致：属**调用方用法错**，
        # 不是被检文件的缺陷 ⇒ 只 `[warn]` 一行、不进 `[FAIL]`）。
        return [], [], [f"⑨ 读注册表失败（{controls}），configs 键 / 内联 [js] 校验跳过"], 0
    fails: list = []
    show: list = []
    warns: list = []
    bad_keys, n_nodes, n_unknown = _scan_configs_keys(obj, reg)
    if bad_keys:
        warns.extend(bad_keys)          # 明细（运行级汇总行由调用方打）
    else:
        tail = f"，跳过 {n_unknown} 个未登记类型" if n_unknown else ""
        show.append(f"[ok]   ⑨ configs 键合法性：{n_nodes} 个节点、0 个非法键{tail}")
    job = _scan_configs_js(obj, reg)
    if job:
        if node and not no_js:
            res = node_check_many(node, [code for _loc, code in job])
            js_fail = ["⑥ configs.%s JS 语法错误: %s"
                       % (loc, _js_err_head(err))
                       for (loc, _code), (ok, err) in zip(job, res) if not ok]
            if js_fail:
                fails.extend(js_fail)
            else:
                show.append(f"[ok]   ⑥ configs 内联 [js] {len(job)} 个语法通过")
        else:
            show.append(f"[note] ⑥ configs 内联 [js] {len(job)} 个：已跳过（"
                        + ("`--no-js`" if no_js else "未找到 node") + "）")
    return fails, show, warns, len(bad_keys)

_IID_COL_TYPES = frozenset({"column", "tcolumn"})

_IID_GRID_TYPES = frozenset({"grid", "tgrid"})

_IID_JS_IDENT_RE = re.compile(r"^[A-Za-z_$][\w$]*$")

_IID_INDEX_RE = re.compile(r"^(?P<name>.+)#(?P<idx>\d+)$")

_APP_REF_BARE = re.compile(r"\bapp\.([A-Za-z_$][\w$]*)")

_APP_REF_GET = re.compile(r"""app\.get\(\s*['"]([^'"]+)['"]""")

_APP_REF_BRACKET = re.compile(r"""app\[\s*['"]([^'"]+)['"]\s*\]""")

_APP_REF_RESERVED = frozenset({
    "get", "set", "add", "remove", "insert", "down", "up", "query", "queryBy", "find",
    "fireEvent", "on", "un", "suspendEvents", "resumeEvents", "getId", "getCmp",
    "getViewModel", "getController", "getStore", "getSelection", "getWidget",
    "ownerCt", "items", "store", "el", "body", "id", "is", "callParent",
})

_NORMALNAME_FALLBACK = (
    "axis button buttongroup chart chartlabel check checkgroup colorfield column combo comp "
    "container datamodel dataview date datetime displayfield echart editing feature fieldcontainer "
    "fieldset file form grid hidden htmleditor image item label menu month number panel picker "
    "propertygrid radiogroup series slider store tab tableview taxis tbutton tchart tchartlabel "
    "tcheck tcolumn tcomp tcontainer tdataview tdate tdatetime text textarea tfieldset tfile "
    "tform tgrid thidden timage time tlabel tlist tmenu tnavigate tnlist tnumber toolbar tpanel "
    "tradio tree treestore tscroller tselect tseries tslider tspacer tspinner tstore ttab ttext "
    "ttitlebar ttoggle ttoolbar ttreestore tviewport viewport window"
).split()

def _read_optional_json(path, what: str):
    """可选资源的**三分**读入：`(state, data, why)`，`state ∈ {"absent","ok","failed"}`。

    `absent` ＝ 未发现可选资源（**不是失败**，退回兜底即可）；
    `failed` ＝ 存在但读不动／JSON 解析失败（带人读原因）。
    ⛔ 「没有」不升级为失败、⛔ 「读不出」也不静默当成没有 —— 两种事实都要能传到调用方。
    """
    if not path or not os.path.isfile(path):
        return "absent", None, None
    try:
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return "failed", None, "%s: %s" % (type(exc).__name__, exc)
    return "ok", data, None

def _find_upward(start_file: str, rel: str) -> str | None:
    """从文件位置向上找工程内的 `wb/<rel>`（最多上溯 12 层）。"""
    d = os.path.dirname(os.path.abspath(start_file))
    for _ in range(12):
        for cand in (os.path.join(d, rel), os.path.join(d, "wb", rel)):
            if os.path.isfile(cand):
                return cand
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    return None

def discover_controls(start_file: str) -> str | None:
    """从文件位置向上找设计器控件注册表 `wb/system/controls.json`。"""
    return _find_upward(start_file, os.path.join("system", "controls.json"))

def controls_source_line(ctl: str | None) -> str:
    """注册表来源提示 —— **`itemids` / `params` / `check ⑦` 三处复用同一句**。

    只改一处会让三个入口的措辞漂移（A 组同款陷阱），所以做成一个函数、逐字复用。
    未找到分支：`控件注册表: 未找到（normalName 白名单 = 注册表 ∪ 内置兜底）`。
    """
    return "控件注册表: %s（normalName 白名单 = 注册表 ∪ 内置兜底）" % (ctl or "未找到")

def normalname_types(controls_path: str | None = None) -> tuple:
    """合法接受 `normalName` 的控件类型 = **注册表推导 ∪ 内置兜底**。

    为什么必须并集（与 `field_types` 同构）：只取注册表时，**老工程会整类丢掉**
    实测新注册表有、老工程没有的类型（`month` / `colorfield` / `echart`）
    ⇒ 明明合法的类型被判"不在白名单里"，修法建议跟着错。并集只会**少报**，是安全方向。
    """
    ids: set[str] = set(_NORMALNAME_FALLBACK)
    rec = _registry_load(controls_path)
    if rec["state"] == "ok":
        reg = rec["data"]

        def walk(o):
            if isinstance(o, dict):
                if (isinstance(o.get("id"), str) and isinstance(o.get("configs"), dict)
                        and "normalName" in o["configs"]):
                    ids.add(o["id"])
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(reg)
    return tuple(sorted(ids))

_EDITOR_FALLBACK = frozenset({
    "text", "number", "textarea", "combo", "date", "month", "time", "datetime",
    "file", "check", "radio", "displayfield", "colorfield", "picker",
})

def editor_types(controls_path=None, auto_map=None) -> set:
    """editor 类型 = 内置兜底 ∪ 注册表里父类型 column/tcolumn 的首选名是 editor 的类型。"""
    ids = set(_EDITOR_FALLBACK)
    amap = _auto_names_map(controls_path) if auto_map is None else auto_map
    for cid, names in amap.items():
        for parent, pref in names.items():
            if parent in ("column", "tcolumn") and pref == "editor":
                ids.add(cid)
    return ids

_SCHEMA_SKIP_DIRS = frozenset({".git", "target", "node_modules", "dist", "build"})

_SCHEMA_WALK_DEPTH = 5

_SCHEMA_DIR_BUDGET = 2000

def _schema_controls_candidates(start_dir):
    """为 `schema` 独立探测 `controls.json`（不改 `_find_upward`，不与 var.json 共用）。

    向上：只认 `wb/system/controls.json`，或同父级存在 `modules/` 的 `system/controls.json`；
    向下：深度 ≤ `_SCHEMA_WALK_DEPTH`、`sorted(dirnames)` 保确定性顺序、跳过
    `.git`/`target`/`node_modules`/`dist`/`build`，目录遍历预算 `_SCHEMA_DIR_BUDGET`
    （超限停止并由调用方报需显式 `--controls`）。
    返回 `(candidates, truncated, visited)`：候选为去重后的绝对路径。
    """
    out = []
    seen = set()

    def _add(path):
        ap = os.path.abspath(path)
        key = os.path.normcase(ap)
        if key not in seen:
            seen.add(key)
            out.append(ap)

    root = os.path.abspath(start_dir)
    d = root
    while True:
        cand = os.path.join(d, "wb", "system", "controls.json")
        if os.path.isfile(cand):
            _add(cand)
        sys_cand = os.path.join(d, "system", "controls.json")
        if os.path.isfile(sys_cand) and os.path.isdir(os.path.join(d, "modules")):
            _add(sys_cand)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent

    visited = 0
    truncated = False
    queue = collections.deque([(root, 0)])
    while queue:
        d, depth = queue.popleft()
        visited += 1
        if visited > _SCHEMA_DIR_BUDGET:
            truncated = True
            break
        cand = os.path.join(d, "wb", "system", "controls.json")
        if os.path.isfile(cand):
            _add(cand)
        sys_cand = os.path.join(d, "system", "controls.json")
        if os.path.isfile(sys_cand) and os.path.isdir(os.path.join(d, "modules")):
            _add(sys_cand)
        if depth >= _SCHEMA_WALK_DEPTH:
            continue
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for name in names:
            if name in _SCHEMA_SKIP_DIRS:
                continue
            sub = os.path.join(d, name)
            try:
                if os.path.isdir(sub) and not os.path.islink(sub):
                    queue.append((sub, depth + 1))
            except OSError:
                continue
    return out, truncated, visited

_FIELD_FALLBACK = ("check", "combo", "date", "datetime", "displayfield", "file",
                   "hidden", "htmleditor", "number", "picker", "radio", "text",
                   "textarea", "time")

def field_types(controls_path: str | None = None) -> tuple:
    """取值控件类型集合 = **注册表推导 ∪ 内置兜底**。

    ⚠️ **必须并集，只取注册表会出现「能找到注册表反而更不准」** —— 实测同一页面：
    有注册表 → 页面送出 5 个 / miss 40；用内置兜底 → 32 个 / miss 14。
    根因：那个工程把 `text` 注册成 `Ext.form.field.*` 之外的命名空间
    ⇒ 纯注册表推导会把**最高频的取值控件整类丢掉**，
    容器内 text 控件的 itemId 全部从 `provided` 消失 ⇒ 凭空多出假阳 miss。

    语义论证：这份清单回答的是"**某类型节点出现时算不算取值控件**"，
    而不是"该工程有没有这个控件" ⇒ 某类型不在页面里时清单有没有它对结论毫无影响
    ⇒ **union 无副作用**，而"更宽的清单"只会**少报** miss（安全方向）。
    """
    ids: set[str] = set(_FIELD_FALLBACK)
    rec = _registry_load(controls_path)
    if rec["state"] == "ok":
        reg = rec["data"]

        def walk(o):
            if isinstance(o, dict):
                g = o.get("general")
                if (isinstance(g, dict) and isinstance(g.get("type"), str)
                        and g["type"].startswith("Ext.form.field.")
                        and isinstance(o.get("id"), str)):
                    ids.add(o["id"])
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(reg)
    return tuple(sorted(ids))

