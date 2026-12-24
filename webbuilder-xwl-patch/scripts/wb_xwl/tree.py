# -*- coding: utf-8 -*-
"""节点遍历、事件/SQL 抽取、路径寻址与节点定位。"""
from __future__ import annotations


def walk(obj):
    """深度遍历 dict/list，产出 (dict, key, value) 与裸值。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield obj, k, v
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)

def collect_events(obj) -> list[tuple[str, str]]:
    """抽取所有 events.<type> 的 JS 代码，返回 [(事件名, JS)]。"""
    out: list[tuple[str, str]] = []
    for _parent, key, value in walk(obj):
        if key == "events" and isinstance(value, dict):
            for ev_name, code in value.items():
                if isinstance(code, str):
                    out.append((str(ev_name), code))
    return out

def _iter_events(obj, path=None):
    """与 `collect_events` 同口径的全树事件扫描，额外带上位置。

    遍历规则逐字对齐 `collect_events`：凡 `key == "events"` 且值为 dict 即收，
    **全树**（含根级、含 `configs` 内部）。产出 `(path, ev_name, code)`：
    `path` 是到达该 `events` 容器的键序列（dict 键原样、list 用下标）。
    ⛔ 不用 `_iter_controls` —— 它跳过 `configs`、只收带字符串 `type` 的节点，比 ⑥ 窄。
    """
    if path is None:
        path = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "events" and isinstance(v, dict):
                for ev_name, code in v.items():
                    if isinstance(code, str):
                        yield list(path), ev_name, code
            yield from _iter_events(v, path + [k])
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_events(v, path + [i])

def _event_map(obj) -> dict | None:
    """事件身份 → 源码。身份是 `(tuple(path), ev_name)`，元素保留原类型。

    同一结构体出现两次 ⇒ 返回 `None`（键冲突，身份不可证，不得据此豁免）。
    `obj is None` ⇒ `None`（原文解析失败，身份不可证）。
    """
    if obj is None:
        return None
    out: dict = {}
    for path, name, code in _iter_events(obj):
        key = (tuple(path), name)
        if key in out:
            return None
        out[key] = code
    return out

def _event_labels(keys) -> tuple:
    """给人看的显示串。两个不同结构体渲染成同一串时加 `#2`／`#3`，并记下冲突说明。"""
    raw = {}
    for key in keys:
        path, name = key
        shown = _fmt_keypath(path) + "#" + str(name)
        raw.setdefault(shown, []).append(key)
    labels = {}
    notes = []
    for shown, group in raw.items():
        if len(group) == 1:
            labels[group[0]] = shown
        else:
            notes.append("两处同名同渲染：%s" % shown)
            for i, key in enumerate(group, 1):
                labels[key] = shown if i == 1 else "%s#%d" % (shown, i)
    return labels, notes

def collect_sql(obj) -> list[tuple[str, str]]:
    """抽取所有键名含 'sql' 的字符串值，返回 [(键名, SQL)]。"""
    out: list[tuple[str, str]] = []
    for _parent, key, value in walk(obj):
        if isinstance(value, str) and "sql" in str(key).lower() and value.strip():
            out.append((str(key), value))
    return out

def _first_control_of_type(o, want: str):
    """在 `o` 的**子树（含自身）**里按文档序找第一个 `type == want` 的控件节点；没有 ⇒ `None`。

    走 `_iter_controls` ⇒ 与 `patch` 的 `@itemId` 寻址**同一口径**（跳过 `configs`、不造幻影控件）。
    """
    if not isinstance(o, dict):
        return None
    for n, t, _cfg, _p, _a, _c, _k in _iter_controls(o):
        if t == want:
            return n
    return None

def _first_descendant_of_type(o, want: str):
    """在 `o` 的**真子孙**（不含自身）里按文档序找第一个 `type == want` 的控件；没有 ⇒ `None`。"""
    if not isinstance(o, dict):
        return None
    for n, t, _cfg, _p, _a, _c, _k in _iter_controls(o):
        if n is o:
            continue
        if t == want:
            return n
    return None

def _main_grid_node(obj):
    """机械识别「页面主 grid」；判不出 ⇒ `None`（调用方须打印「主 grid 未识别，请人工确认」）。

    识别规则（**顺序即优先级**）：
      ① 页内有 `viewport`，且它之下（`_first_descendant_of_type`，**含更深分支**）能取到 `grid`
         ⇒ **取它**；
      ② 否则页内有 `tab` ⇒ 取**第一个 `tab` 之内**（同为后代序）的第一个 `grid`；
      ③ 都没有 ⇒ `None`。

    ⚠️ 为什么 `viewport` 先于 `tab`、且 `tab` 那一支**不再**先找「子 tab」：`tab` 在业务页里
      常是**编辑区的明细签页**（形态 `panelEdit > tab > panel > grid`）。按「第一个 tab ⇒ 其
      首个子 tab ⇒ 首个 grid」取，会把**明细表**当成主列表 —— 实测 `FeeCommVer.xwl` 会被指到
      `gridFeeCommRateF`（编辑签页里的费率明细），而真列表是 `viewport > tab(mainTab) > … >
      gridFeeCommVer`。`viewport` 是页面可视根、主列表必在其内 ⇒ 有 `viewport` 就先信它。
    """
    if not isinstance(obj, dict):
        return None
    vp = _first_control_of_type(obj, "viewport")
    if vp is not None:
        in_vp = _first_descendant_of_type(vp, "grid")
        if in_vp is not None:
            return in_vp
    tab1 = _first_control_of_type(obj, "tab")
    if tab1 is not None:
        return _first_descendant_of_type(tab1, "grid")
    return None

def _iter_controls(obj, path=None, anc=None, container=None, key=None):
    """深度遍历控件节点，产出 `(node, type, configs, path, ancestors, container, key)`。

    ⚠️ **用途边界（与 `iter_nodes` 的分工，别混用）**：
    - **本函数 = 控件树语义**（**跳过 `configs`**）—— 一切"这是不是一个控件 / 它的 itemId
      是什么 / 能不能被 `@itemId` 寻址到"的判断都用它。`patch` 的 `@` 寻址、`itemids`、
      `paths` 都走这条口径。
    - `iter_nodes`（下钻 `configs`）只在**确实需要看 `configs` 内嵌套结构**时用
      （如 `sqlrefs` 找 `serverScript` / `dataprovider`）。
    - ⚠️ **两处的 `path` 必须同源**：`paths` 推荐给 `patch` 的路径若来自另一条口径，
      就会出现"推荐了 `patch` 解不开的路径"。

    `ancestors` 是由外到内的 `[(type, itemId), ...]`（不含自身）——
    这是重名时判断"哪个同名控件才是目标"的关键依据。
    `container` / `key` 是父容器与键（键可能是数组下标），供原地改写。
    """
    if path is None:
        path = []
    if anc is None:
        anc = []
    if isinstance(obj, dict):
        t = obj.get("type")
        if isinstance(t, str):
            cfg = obj.get("configs") if isinstance(obj.get("configs"), dict) else {}
            yield obj, t, cfg, list(path), list(anc), container, key
            anc = anc + [(t, cfg.get("itemId"))]
        for k, v in obj.items():
            # 不深入 `configs` —— 控件只挂在 `children` 下；`configs` 里偶尔会有带 `type` 键的
            # 内联配置对象（实测全项目 128 个），进来就成了"幻影控件"，`@itemId` 可能误指到它。
            if k == "configs":
                continue
            yield from _iter_controls(v, path + [k], anc, obj, k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_controls(v, path + [i], anc, obj, i)

def _find_all_by_itemid(o, name, parent=None, key=None, acc=None):
    """收集子树里所有 `configs.itemId == name` 的节点位置 `(容器, 键)`。"""
    if acc is None:
        acc = []
    for _n, _t, cfg, _p, _a, cont, k in _iter_controls(o):
        if cfg.get("itemId") == name:
            acc.append((cont, k))
    return acc

def itemid_hits(o, name, by: str = "itemid"):
    """节点详情（重名时用来列候选）。

    `by="itemid"`（默认）：匹配 `configs.itemId == name` —— `@itemId` 寻址走它；
    `by="registry"`：匹配**注册键** `normalName || itemId` —— `itemids --name` 走它
    （这样 `--name` 也能用注册键点名，见 `--json` 契约）。
    """
    from wb_xwl.itemids import registry_key
    if by == "registry":
        return [h for h in _iter_controls(o) if registry_key(h[2]) == name]
    return [h for h in _iter_controls(o) if h[2].get("itemId") == name]

def _anc_str(anc) -> str:
    """祖先链 → `panel1 › form1`；没有带 itemId 的祖先时给「顶层」。"""
    named = ["%s[%s]" % (t, i) for t, i in anc if isinstance(i, str) and i]
    return " › ".join(named) if named else "顶层（无带 itemId 的祖先）"

_HINT_KEYS = ("dataIndex", "text", "header", "fieldLabel", "name", "boxLabel",
              "tooltip", "displayField", "value", "url")

def _node_hint(cfg) -> str:
    """挑几个能区分同名节点的短字段，拼成一行提示。"""
    bits = []
    for k in _HINT_KEYS:
        v = cfg.get(k)
        if isinstance(v, str) and v:
            bits.append("%s=%r" % (k, v[:36]))
        if len(bits) >= 3:
            break
    return "  ".join(bits) if bits else "（无可辨识的文本字段）"

def _children_summary(node) -> str:
    """子节点类型摘要（如 `3×column, 1×toolbar`）—— "其下有什么控件"这一线索。"""
    ch = node.get("children") if isinstance(node, dict) else None
    if not isinstance(ch, list):
        return ""
    cnt: dict = {}
    for c in ch:
        k = c.get("type") if isinstance(c, dict) else None
        if isinstance(k, str):
            cnt[k] = cnt.get(k, 0) + 1
    if not cnt:
        return ""
    return ", ".join("%d×%s" % (v, k) for k, v in sorted(cnt.items(), key=lambda x: (-x[1], x[0])))

def _pick_itemid(cur, name, scope_desc="当前范围"):
    """按 itemId 定位唯一节点。

    支持 `名字#N`（N 从 1 起）在重名时点名第 N 个。
    重名且未给序号时**不猜** —— 抛出带「候选清单 + 建议值」的错误，由用户挑。
    """
    from wb_xwl.controls import _IID_INDEX_RE
    from wb_xwl.itemids import ItemIdError, format_itemid_candidates
    from wb_xwl.slots import _SLOT_CTL
    idx = None
    m = _IID_INDEX_RE.match(name)
    if m:
        name, idx = m.group("name"), int(m.group("idx"))
    hits = itemid_hits(cur, name)
    if not hits:
        raise ItemIdError("找不到 configs.itemId == %r 的节点" % name)
    if idx is not None:
        if not 1 <= idx <= len(hits):
            raise ItemIdError("itemId %r 在%s只有 %d 个节点，`#%d` 越界（序号从 1 起）"
                              % (name, scope_desc, len(hits), idx))
        return hits[idx - 1][5], hits[idx - 1][6]
    if len(hits) > 1:
        raise ItemIdError(format_itemid_candidates(
            name, hits, scope_desc,
            all_names={h[2].get("itemId") for h in _iter_controls(cur)
                       if isinstance(h[2].get("itemId"), str)},
            controls_path=_SLOT_CTL))
    return hits[0][5], hits[0][6]

def _step(cur, seg, *, op_index=None, kind=None, seg_index=None):
    """走一段路径；`@itemId` / `@itemId#N` 段在当前范围内按 itemId 定位。

    `ItemIdError` 必须先原样透传（它继承 `KeyError`，重名候选清单与改名建议不能被模板吞掉）；
    普通 `IndexError` / `KeyError` / `TypeError` 转成统一中文模板 `ValueError`。
    """
    from wb_xwl.itemids import ItemIdError
    from wb_xwl.patch import _op_error
    where = ("path 第 %d 段 %r" % (seg_index, seg)) if seg_index is not None else "path 段 %r" % (seg,)
    try:
        if isinstance(seg, str) and seg.startswith("@"):
            loc = _pick_itemid(cur, seg[1:])
            return loc[0][loc[1]]
        if isinstance(cur, (list, tuple)) and (isinstance(seg, bool) or not isinstance(seg, int)):
            raise _op_error(
                op_index, kind,
                "%s 走不下去：当前数组（list，长度 %d）的下标必须是整数，不能用 %r（%s）"
                % (where, len(cur), seg, type(seg).__name__),
                "数组只能用整数下标；字符串/布尔值不能作为下标")
        return cur[seg]
    except ItemIdError:
        raise
    except (IndexError, KeyError, TypeError) as exc:
        if isinstance(exc, KeyError):
            if isinstance(cur, dict):
                detail = "当前对象类型 dict（%d 个键），缺少键 %r" % (len(cur), seg)
            else:
                detail = "当前容器类型 %s，无法按键 %r 取值" % (type(cur).__name__, seg)
        elif isinstance(exc, IndexError):
            if isinstance(cur, (list, tuple)):
                detail = "下标 %r 越界，当前数组长度 %d" % (seg, len(cur))
            else:
                detail = "当前容器类型 %s，无法用下标 %r 取值" % (type(cur).__name__, seg)
        else:
            if isinstance(cur, (list, tuple)):
                detail = ("当前数组（list，长度 %d）的下标必须是整数，不能用 %r（%s）"
                          % (len(cur), seg, type(seg).__name__))
            elif isinstance(cur, dict):
                detail = "当前对象类型 dict（%d 个键），无法用 %r（%s）取值" % (
                    len(cur), seg, type(seg).__name__)
            else:
                detail = "当前容器类型 %s（不是对象或数组），无法继续走 %r" % (type(cur).__name__, seg)
        raise _op_error(op_index, kind, "%s 走不下去：%s" % (where, detail),
                        "path 该段写错，或那一层没有对应的键/下标") from None

def resolve_path(obj, path, *, op_index=None, kind=None):
    """按路径取值。支持 `@itemId` 段 —— 不必知道嵌套层级。"""
    cur = obj
    for seg_index, seg in enumerate(path, 1):
        cur = _step(cur, seg, op_index=op_index, kind=kind, seg_index=seg_index)
    return cur

def resolve_parent(obj, path, *, op_index=None, kind=None):
    """返回 (容器, 键)；键可能是下标。末段是 `@itemId` 时返回该节点所在的容器与键。"""
    cur = obj
    for seg_index, seg in enumerate(path[:-1], 1):
        cur = _step(cur, seg, op_index=op_index, kind=kind, seg_index=seg_index)
    last = path[-1]
    if isinstance(last, str) and last.startswith("@"):
        return _pick_itemid(cur, last[1:])
    return cur, last

def _fmt_keypath(path) -> str:
    """把 path 列表渲染成 `children[0].serverScript` 这种紧凑写法（给 `[warn]` / 报错里的人看）。"""
    out = ""
    for seg in path:
        if isinstance(seg, int):
            out += "[%d]" % seg
        else:
            out += ("." if out else "") + str(seg)
    return out

def _is_new_object_key(parent, key) -> bool:
    """末段是不是「一个尚不存在的对象键」（按**末段单键**粒度）。

    **仅当容器是 dict 且该键缺失**才算新建键；末段是数组下标（容器是 list）**不算** ——
    那走**末段数组下标越界**的判据（加数组元素用 append/insert，本就不是「新建键」）。
    """
    return isinstance(parent, dict) and key not in parent

def _is_container(v) -> bool:
    """`v` 是不是**容器**（对象 / 数组）——容器覆盖守卫用它判「把整个容器覆盖成标量」这种结构损坏。

    标量 = 既不是 `dict` 也不是 `list`（含 `str`/`int`/`float`/`bool`/`None`）。
    """
    return isinstance(v, (dict, list))

def iter_nodes(obj):
    """产出 (type, configs, path) 三元组（**下钻 `configs`**）。

    ⚠️ **用途边界**：它会把 `configs` 里的**内联配置对象**也当成"节点"吐出来 ——
    那些对象**没有 `itemId` / `sql`**（实测全量 1070 个、可编辑字段 0 个），
    对 `patch` 的 `@itemId` 寻址来说它们是**幻影控件**。
    ⇒ 只在确实需要看 `configs` 内嵌套结构时使用（如 `sqlrefs`）；
    一切"控件"判断请用 `_iter_controls`（见其 docstring 的用途边界）。
    """
    def walk(o, path):
        if isinstance(o, dict):
            t = o.get("type")
            if isinstance(t, str):
                yield t, (o.get("configs") if isinstance(o.get("configs"), dict) else {}), path
            for k, v in o.items():
                yield from walk(v, path + [str(k)])
        elif isinstance(o, list):
            for i, v in enumerate(o):
                yield from walk(v, path + [i])

    yield from walk(obj, [])

