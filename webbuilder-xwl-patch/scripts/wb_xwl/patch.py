# -*- coding: utf-8 -*-
"""patch 操作结构校验、apply_ops 与 patch 命令。"""
from __future__ import annotations

import difflib
import os

from wb_xwl.codec import (
    XwlLoadError,
    dumps_designer,
    equivalent,
    load_xwl_write,
    loader_parse,
    parse_xwl,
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
    eol_name,
    eol_styles,
    load_json_no_dup_keys,
    pick_eol_for_auto,
    read_bytes,
    write_bytes,
    write_text,
)
from wb_xwl.js import find_node
from wb_xwl.slots import _SLOT_CTL
from wb_xwl.style import _style_gate, _style_snapshot
from wb_xwl.tree import (
    _fmt_keypath,
    _is_container,
    _is_new_object_key,
    resolve_parent,
    resolve_path,
)
from wb_xwl.writing import (
    _emit_post_detail,
    _post_check,
    _prewrite_gate,
    _reject_non_designer,
    _slot_gate_snapshot,
    _slot_write_gate,
)

_OP_FIELDS = {
    "set": frozenset({"op", "path", "value", "create"}),
    "insert": frozenset({"op", "path", "index", "value"}),
    "append": frozenset({"op", "path", "value"}),
    "delete": frozenset({"op", "path", "index"}),
    "insertKey": frozenset({"op", "path", "value", "before", "after", "index"}),
    "strReplace": frozenset({"op", "path", "old", "new", "expect"}),
}

def _op_error(index, kind, symptom, cause):
    """op 统一中文报错模板；不改既有 `op[K]`/裸异常口径。"""
    head = "第 %d 个 op（%s）" % (index, kind) if index is not None else "path 解析"
    return ValueError("%s：%s —— %s；用 paths / dump 核对 path" % (head, symptom, cause))

def _check_op_types(ops, unknown=None):
    """`apply_ops` 执行前的入参类型门禁。类型错抛 `ValueError`；未知字段只记 `unknown`。"""
    for i, op in enumerate(ops, 1):
        if not isinstance(op, dict):
            continue
        if op.get("op") == "strReplace" and "create" in op:
            raise _op_error(
                i, "strReplace",
                "`create` 只用于 `set`；`strReplace` 不支持（收到 %r）" % (op.get("create"),),
                "`strReplace` 只改已存在的字符串字段，不接受 `create` 键（含 false）")
        if "create" in op and not isinstance(op["create"], bool):
            raise ValueError("第 %d 个 op：`create` 必须是 true/false，收到 %s"
                             % (i, type(op["create"]).__name__))
        if "index" in op and (isinstance(op["index"], bool) or not isinstance(op["index"], int)):
            raise ValueError("第 %d 个 op：`index` 必须是整数下标，收到 %s"
                             % (i, type(op["index"]).__name__))
        path = op.get("path")
        if path is not None and path != []:
            if not isinstance(path, list):
                raise ValueError("第 %d 个 op：`path` 必须是数组，收到 %s"
                                 % (i, type(path).__name__))
            for seg in path:
                if isinstance(seg, bool) or not isinstance(seg, (str, int)):
                    raise ValueError("第 %d 个 op：`path` 必须是数组，元素只许字符串或整数下标，"
                                     "收到 %s" % (i, type(seg).__name__))
        kind = op.get("op")
        allowed = _OP_FIELDS.get(kind)
        if allowed is not None and unknown is not None:
            for extra in op.keys() - allowed:
                unknown.append("第 %d 个 op：字段 `%s` 不生效（未识别）" % (i, extra))

def apply_ops(obj, ops, created=None, warned=None, allow_new_key=False, inserted=None,
              overwrites=None, unknown=None):
    """按 ops 就地修改对象。

    path 是「键 / 数组下标」列表；**以 `@` 开头的段按 `configs.itemId` 寻址**
    （例：`["@dataprovider", "configs", "sql"]`），所以不用关心嵌套层级。

    op 形态：
      {"op":"set",    "path":[...], "value":...}
      {"op":"set",    "path":[...], "value":..., "create": true}   ← 显式声明「新建键」
      {"op":"insert", "path":[...], "index":n, "value":...}   缺省 index = 末尾
      {"op":"append", "path":[...], "value":...}
      {"op":"delete", "path":[...], "index":n}                给 index 删数组元素；否则删键
      {"op":"insertKey","path":[...],"value":...,
       "before"|"after":"<兄弟键>" | "index":n}               对象键**定位插入/改位**（详见下）
      {"op":"strReplace","path":[...],"old":"...","new":"...","expect":1|"all"}
                                                             已存在字符串字段的局部替换

    `create` 是**逐 op 字段、只挂在 `set` 上**（不是 CLI 开关）：给「原本不存在的对象键」
    写值时用它显式放行；写到已存在的键上它是**幂等保护**（既不报错也不告警）。
    用在 `insertKey`/`insert`/`append`/`delete` 上属**用法错误**，抛 `ValueError`（调用方据此
    返回 rc=2）—— `insertKey` 与加减数组元素**本就不算"新建键"**（op 名即已声明意图）。

    ⚠️ **不带 `create` 的 `set` 新建键默认被拒绝**（抛 `ValueError`，文案直接教两条出路：
    逐条给该 op 加 `"create": true`，或全局加 `--allow-new-key`）。

    `allow_new_key` 是**全局逃生开关**（对应 CLI 的 `--allow-new-key`）：`True` ⇒ 放行不带
    `create` 的新建键（恢复"全允许"）；默认 `False` ⇒ 拒绝。

    `created` / `warned` / `inserted` 是**可选的收集列表**（默认 `None` = 不收集）——调用方传
    列表即可拿到「本次新建了哪些键」（`<path>` 紧凑写法）：
      · `created` ：带 `"create": true` 的新建键；
      · `warned`  ：**不带** `create`、但在 `allow_new_key=True` 下被放行的新建键；
      · `inserted`：`insertKey` **新建**的键（自授权 ⇒ 无 `create`，但**必须可见**，见下）。
      · `overwrites`（容器覆盖守卫）：`set`/`insertKey` **把已存在的容器键**（旧值是 `dict`/`list`）
        覆盖成**标量**（新值不是 `dict`/`list`）的键 —— 这是**结构损坏**级动作 ⇒ 调用方据此打
        `[warn]` 让人看见（⚠️ 只是**加信号**：⛔ 不改 `rc`、⛔ 不改既有 `create`/`--allow-new-key`
        的默认拒绝语义）。
    四者都是**向后兼容的可选关键字**，既有 `apply_ops(obj, ops)` 调用不受影响。

    **`insertKey`（对象键的定位插入/改位）** —— 补 `set` 的缺口：`set`+`create` 只能把
    新键**追加到末尾**（实测键序 `[…, value, itemId]`），而设计器要的是 `itemId→hidden→…`
    （`dumps_designer` **不排序键** ⇒ 插入序直接进产物、与 `equivalent` 的「含键序」比对相关）。
      · `path` 末段 = 要放的**键名**（字符串），`path[:-1]` 指到**父对象**（支持 `@itemId` 段）；
        末段是数组下标 / 父不是对象 ⇒ 抛 `ValueError`（**只管对象**，数组用 `insert`/`append`）。
      · 锚点**三选一、缺省末尾**：`"before":"<现存兄弟键>"`／`"after":"<…>"`／`"index":n`
        （0 起；n==该对象键数 ⇒ 末尾）。
      · 键**已存在** ⇒ 改值 **并移到锚点位置**（"确定性放置"、**幂等**：跑两次结果一致）；
        键**不存在** ⇒ 建在该位置（**自授权**，不要 `create`；新建的键由 `inserted` 收集、可见）。

    越界 / 缺失键等用法错误统一抛 `ValueError`，文案走**统一模板**
    （`第 K 个 op（<kind>）：<现象> —— <可能原因>；用 paths / dump 核对 path`），**不冒裸异常类型名**；
    `insertKey` 的锚点越界 / 兄弟键不存在也走此模板。

    **`strReplace`（局部字符串替换）**：`path` 指向**已存在**的 `str` 字段（不存在或非 `str` 抛
    `ValueError`）；`old` 为非空 `str`、`new` 为 `str`（允许 `""` 删除）；`expect` 缺省 `1`，只接受
    正整数（显式拦截 `bool` / `float` / `<= 0`）或字面量 `"all"`（要求至少命中 1 次），⛔ 禁止
    `expect: 0`。匹配按内存真实文本的 `str.count` / `str.replace` 非重叠单遍语义，**不做隐式
    `\\r\\n → \\n` 改写**；精确匹配失败且归一 `\\r\\n → \\n` 后可命中时，报错会明确提示换行差异。
    `old == new` 且命中次数符合 `expect` 时幂等放行（零改动）；单条失败不改目标字段（CLI
    `cmd_patch` 失败不写盘不动 `.bak`；库调用不承诺回滚前序 op）。
    """
    _check_op_types(ops, unknown)
    for i, op in enumerate(ops, 1):
        if not isinstance(op, dict):
            raise ValueError("第 %d 个 op 不是对象" % i)
        kind = op.get("op")
        path = op.get("path") or []
        if not path:
            raise ValueError("第 %d 个 op 的 path 为空" % i)
        if "create" in op and not isinstance(op["create"], bool):
            raise ValueError("第 %d 个 op：`create` 只接受布尔值（true/false），收到 %r" % (i, op["create"]))
        want_create = bool(op.get("create", False))
        if want_create and kind != "set":
            # ⚠️ 既有 op（insert/append/delete）的报错文案**保持逐字不变**（默认面承重墙）；
            #    `insertKey` 是新 op ⇒ 给它单独的文案（自授权、不需要 create）。
            if kind == "insertKey":
                raise ValueError(
                    "第 %d 个 op：`create` 只用于 `set`；`insertKey` 不支持"
                    "（它自授权定位插入，不需要 `create`）" % i)
            raise ValueError(
                "第 %d 个 op：`create` 只用于 `set`；`insert`/`append`/`delete` 不支持"
                "（加数组元素用 append/insert，本就不算新建键）" % i)
        for _req in {"set": ("value",), "insert": ("value",), "append": ("value",),
                     "insertKey": ("value",), "strReplace": ("old", "new")}.get(kind, ()):
            if _req not in op:
                raise _op_error(i, kind, "缺少必填字段 `%s`" % _req,
                                "%s 必须给出 `%s`" % (kind, _req))
        if kind == "set":
            parent, key = resolve_parent(obj, path, op_index=i, kind=kind)
            if not isinstance(parent, (dict, list)):
                _seg = path[-2] if len(path) >= 2 else path[-1]
                raise _op_error(
                    i, kind,
                    "path 第 %d 段 %r 定位到的容器类型为 %s，不能写入子键 %r"
                    % (max(1, len(path) - 1), _seg, type(parent).__name__, key),
                    "path 只能穿过对象或数组，末段父级必须是对象或数组")
            if _is_new_object_key(parent, key):
                where = _fmt_keypath(path)
                if want_create:
                    if created is not None:
                        created.append(where)
                elif allow_new_key:
                    if warned is not None:
                        warned.append(where)
                else:
                    raise ValueError(
                        "第 %d 个 op（set）：%s 是**新建键**，默认被拒绝 —— 两条出路："
                        "① 给该 op 加 \"create\": true（逐条放行）；"
                        "② 命令行加 --allow-new-key（全局放行）。"
                        "（写到已存在的键上不受影响）" % (i, where))
            if isinstance(parent, list):
                try:
                    idx = int(key)
                except (TypeError, ValueError):
                    raise _op_error(i, kind, "末段 %r 不是合法的数组下标" % (key,),
                                    "数组下标必须是整数（或整数字符串）") from None
                if not 0 <= idx < len(parent):
                    raise ValueError(
                        "第 %d 个 op（set）：下标 %d 越界 —— 数组长度 %d，合法区间 [0, %d]"
                        "；用 paths / dump 核对 path（末段是数组下标，不是对象键）"
                        % (i, idx, len(parent), len(parent) - 1))
                # 容器覆盖守卫：数组下标命中**已存在的容器元素**（`dict`/`list`）而新值是**标量**
                #   ⇒ 与 dict 分支同款结构损坏（把整个容器静默替换成标量）⇒ 收进 `overwrites`
                #   （下标已在上面的越界检查里保证存在 ⇒ 直接读 `parent[idx]` 拿旧值）。
                if (_is_container(parent[idx]) and not _is_container(op["value"])
                        and overwrites is not None):
                    overwrites.append(_fmt_keypath(path))
                parent[idx] = op["value"]
            else:
                # 容器覆盖守卫：末段命中**已存在的容器键**（`configs`/`children` …）而新值是**标量**
                #   ⇒ 既不是"新建键"、也不是普通改键：它会把**整个容器静默替换成标量**（结构损坏）
                #   ⇒ 收进 `overwrites` 供调用方打 `[warn]`（⛔ 只加信号：不改 rc、不改默认拒绝语义）。
                if (key in parent and _is_container(parent[key])
                        and not _is_container(op["value"]) and overwrites is not None):
                    overwrites.append(_fmt_keypath(path))
                parent[key] = op["value"]
        elif kind in ("insert", "append"):
            arr = resolve_path(obj, path, op_index=i, kind=kind)
            if not isinstance(arr, list):
                raise ValueError("第 %d 个 op：path 指向的不是数组" % i)
            if kind == "append":
                arr.append(op["value"])
            else:
                idx = op["index"] if "index" in op else len(arr)
                if not 0 <= idx <= len(arr):
                    raise ValueError(
                        "第 %d 个 op（insert）：下标 %d 越界 —— 数组长度 %d，合法区间 [0, %d]"
                        "；用 paths / dump 核对 path" % (i, idx, len(arr), len(arr)))
                arr.insert(idx, op["value"])
        elif kind == "delete":
            if "index" in op:
                arr = resolve_path(obj, path, op_index=i, kind=kind)
                if not isinstance(arr, list):
                    raise ValueError("第 %d 个 op：path 指向的不是数组" % i)
                idx = op["index"]
                if not 0 <= idx <= len(arr) - 1:
                    raise ValueError(
                        "第 %d 个 op（delete）：下标 %d 越界 —— 数组长度 %d，合法区间 [0, %d]"
                        "；用 paths / dump 核对 path" % (i, idx, len(arr), len(arr) - 1))
                del arr[idx]
            else:
                parent, key = resolve_parent(obj, path, op_index=i, kind=kind)
                if isinstance(parent, list):
                    ok = isinstance(key, int) and -len(parent) <= key < len(parent)
                elif isinstance(parent, dict):
                    ok = key in parent
                else:
                    ok = False
                if not ok:
                    raise ValueError(
                        '第 %d 个 op（delete）：键 "%s" 不存在 —— 无法删除'
                        "；用 paths / dump 核对 path" % (i, _fmt_keypath(path)))
                del parent[key]
        elif kind == "insertKey":
            # 对象键的**定位插入/改位** —— 只管对象；数组用 insert/append。
            parent, key = resolve_parent(obj, path, op_index=i, kind=kind)
            if not isinstance(parent, dict):
                raise ValueError(
                    "第 %d 个 op（insertKey）：path 指向的不是对象 —— 末段须是**键名**、"
                    "其父须是对象（给数组元素请用 insert/append）"
                    "；用 paths / dump 核对 path" % i)
            if not isinstance(key, str):
                raise ValueError(
                    "第 %d 个 op（insertKey）：末段须是**键名**（字符串），实为 %r" % (i, key))
            anchors = [a for a in ("before", "after", "index") if a in op]
            if len(anchors) > 1:
                raise ValueError(
                    "第 %d 个 op（insertKey）：锚点 before/after/index 只能给一个，实给了 %s"
                    "；用 paths / dump 核对" % (i, "/".join(anchors)))
            existed = key in parent
            # 先按「去掉自身」的次序取一份 ⇒ 已存在的键也能**改值并移位**（幂等）。
            items = [(k, v) for (k, v) in parent.items() if k != key]
            order = [k for k, _v in items]
            if "before" in op:
                sib = op["before"]
                if not (isinstance(sib, str) and sib in order):
                    raise ValueError(
                        '第 %d 个 op（insertKey）：before 的兄弟键 %r 不在该对象里'
                        "；用 paths / dump 核对" % (i, sib))
                pos = order.index(sib)
            elif "after" in op:
                sib = op["after"]
                if not (isinstance(sib, str) and sib in order):
                    raise ValueError(
                        '第 %d 个 op（insertKey）：after 的兄弟键 %r 不在该对象里'
                        "；用 paths / dump 核对" % (i, sib))
                pos = order.index(sib) + 1
            elif "index" in op:
                pos = op["index"]
                if not 0 <= pos <= len(order):
                    raise ValueError(
                        "第 %d 个 op（insertKey）：下标 %d 越界 —— 该对象去掉自身后共 %d 个键"
                        "，合法区间 [0, %d]；用 paths / dump 核对 path"
                        % (i, pos, len(order), len(order)))
            else:
                pos = len(order)            # 缺省 = 末尾（与 set+create 的落点一致）
            if not existed and inserted is not None:
                inserted.append(_fmt_keypath(path))
            # 容器覆盖守卫：键**已存在**且旧值是容器、新值是标量 ⇒ 与 `set` 同款结构损坏 ⇒ 收进 `overwrites`
            #   （仍在 `parent.clear()` 之前读 `parent[key]` ⇒ 取到的还是旧值）。
            if (existed and _is_container(parent[key])
                    and not _is_container(op["value"]) and overwrites is not None):
                overwrites.append(_fmt_keypath(path))
            items.insert(pos, (key, op["value"]))
            parent.clear()                  # 就地重建 ⇒ 保持调用方的对象引用不变
            parent.update(items)
        elif kind == "strReplace":
            old = op["old"]
            new = op["new"]
            if not isinstance(old, str) or old == "":
                raise _op_error(i, kind, "`old` 必须是非空字符串，收到 %r" % (old,),
                                "局部替换需要一段非空的待替换文本")
            if not isinstance(new, str):
                raise _op_error(i, kind, "`new` 必须是字符串（可为空串表示删除），收到 %s"
                                % type(new).__name__, "删除请把 `new` 写成空字符串 \"\"")
            expect = op.get("expect", 1)
            expect_all = expect == "all"
            if not expect_all and (isinstance(expect, bool) or not isinstance(expect, int) or expect <= 0):
                raise _op_error(
                    i, kind,
                    "`expect` 只接受正整数或字面量 \"all\"，收到 %r（类型 %s）"
                    % (expect, type(expect).__name__),
                    "bool 不接受（True/False 不是次数）；禁止 expect: 0；"
                    "正整数按命中次数精确匹配，\"all\" 要求至少命中一次")
            parent, key = resolve_parent(obj, path, op_index=i, kind=kind)
            if not isinstance(parent, (dict, list)):
                _seg = path[-2] if len(path) >= 2 else path[-1]
                raise _op_error(
                    i, kind,
                    "path 第 %d 段 %r 定位到的容器类型为 %s，无法读取字段 %r"
                    % (max(1, len(path) - 1), _seg, type(parent).__name__, key),
                    "path 只能穿过对象或数组")
            if isinstance(parent, list):
                try:
                    idx = int(key)
                except (TypeError, ValueError):
                    raise _op_error(i, kind, "末段 %r 不是合法的数组下标" % (key,),
                                    "数组下标必须是整数（或整数字符串）") from None
                if not 0 <= idx < len(parent):
                    raise _op_error(i, kind, "下标 %d 越界，数组长度 %d" % (idx, len(parent)),
                                    "path 末段超出当前数组范围")
                container, key = parent, idx
            else:
                container = parent
                if key not in container:
                    raise _op_error(i, kind, "字段 %s 不存在" % _fmt_keypath(path),
                                    "path 必须指向已存在的字符串字段（strReplace 不新建字段）")
            current = container[key]
            if not isinstance(current, str):
                raise _op_error(
                    i, kind,
                    "字段 %s 的类型是 %s，不是字符串" % (_fmt_keypath(path), type(current).__name__),
                    "strReplace 只接受已存在的字符串字段；非字符串改用 set")
            hits = current.count(old)

            def _newline_hint():
                norm = current.replace("\r\n", "\n").count(old.replace("\r\n", "\n"))
                if norm:
                    return ("；归一 CRLF→LF 后可命中 %d 处 —— 存在换行差异"
                            "（字段与 old 的 CRLF/LF 不一致），strReplace 不做隐式换行改写" % norm)
                return ""

            if expect_all:
                if hits < 1:
                    raise _op_error(
                        i, kind,
                        "`old` 在当前字段命中 0 次（expect: \"all\" 要求至少命中 1 次）%s" % _newline_hint(),
                        "old 与字段真实文本不一致，或该字段根本没有这段内容")
            elif hits != expect:
                raise _op_error(
                    i, kind,
                    "`old` 命中 %d 次，与 expect=%d 不符%s" % (hits, expect, _newline_hint()),
                    "expect 必须等于实际命中次数；多处替换用 --expect 对应的正整数或 \"all\"")
            if old != new:
                container[key] = (current.replace(old, new) if expect_all
                                  else current.replace(old, new, expect))
        else:
            raise ValueError("第 %d 个 op 类型未知: %r" % (i, kind))
    return obj

def cmd_patch(args) -> int:
    """结构级编辑入口。槽位判断与 `itemids` 共用 `_SLOT_CTL`，命令结束即恢复。"""
    global _SLOT_CTL
    prev = _SLOT_CTL
    _SLOT_CTL = discover_controls(args.file) if getattr(args, "file", None) else None
    try:
        return _cmd_patch_locked(args)
    finally:
        _SLOT_CTL = prev

def _cmd_patch_locked(args) -> int:
    """结构级编辑：解析 → 改对象 → 用设计器算法整份重建 → 校验。

    这是「遵循设计器规则、不犯格式错」的正路：
    你不用碰续行符 / 转义 / 空白，全部由序列化器按 IDE.updateModule 的规则产生。
    """
    try:
        # 写盘读入口：strict 先试；只有**宽容面**读得动 ⇒ `wide=True` ⇒ 下面**拒写**
        #   （`patch` 整份重建，写回等于按设计器格式重排 —— 见 `load_xwl_write` 的起因）。
        text, has_bom, obj, _wide = load_xwl_write(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    if _wide:
        return _reject_non_designer("patch", args.file, text)
    if has_bom:
        print("[FAIL] 文件带 BOM；本工具不处理")
        return 2

    eol = _EOL_CHAR[pick_eol_for_auto(text)] if args.eol == "auto" else _EOL_CHAR[args.eol]

    _out0 = dumps_designer(obj, args.indent, eol)
    canonical = text == _out0
    styles = eol_styles(text)
    n_crlf = text.count(CRLF)
    bare_lf = text.count("\n") - n_crlf
    bare_cr = text.count("\r") - n_crlf
    eol_note = ""
    if args.eol == "auto" and not ANY_EOL_RE.search(text):
        # 「源连一个换行符都没有」时 auto 无从沿用 → 回退 LF（与 expand 同一条规则）。
        # 这类文件（紧凑单行源）在 CRLF 工作区里跑完 patch 会变成 LF 文件，必须说清楚。
        eol_note = "（源无换行符，auto 回退 LF）"
    print(f"源文件: {_byte_len(text)} B | 换行={eol_name(eol)}{eol_note} | "
          f"是否设计器原样排版: {'是（重排后与原文逐字节一致，diff 只含本次改动）' if canonical else '否（重排会顺带规整格式）'}")
    if not canonical:
        # 把「非原样排版」具体化 —— 三类改写各给一个整数处数（只提示、不改行为）。
        _ci, _cu, _cn = rewrite_counts(text, _out0)
        print("[note] 本次还会顺带改写：缩进 %d 处 / \\uXXXX 转义 %d 处 / 数字形态 %d 处"
              "（估算；0 仅表示本方向多重集无差异）；建议先 --dry-run 看 diff"
              % (_ci, _cu, _cn))
    if len(styles) > 1:
        # 与 `edit` 对齐：混用换行在源文件里是既有的格式问题，patch 会**静默统一**成一种，
        # 所以这里必须报出来（否则用户只能靠 diff 发现换行被动了）。
        print(f"[warn] 源文件换行混用（{n_crlf} 个 CRLF + {bare_lf} 个裸 LF + {bare_cr} 个裸 CR，"
              f"见 `check` 第 ② 项）：重排后整份统一为 {eol_name(eol)}，diff 会含换行差异")
    if args.indent != 1:
        print(f"[warn] --indent {args.indent} ≠ 设计器缩进（1 个空格）：产出与设计器不一致，"
              f"设计器下次保存会产生整份 diff。除非在做排版复刻实验，否则用默认值")
    if not canonical and not ANY_EOL_RE.search(text):
        print("[warn] 源是紧凑单行形态：重排会把它整份展开成多行（diff 是**整个文件**）。"
              "要把改动压到最小，改用 `edit` 做定点插入")

    try:
        ops = load_json_no_dup_keys(args.ops)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 读 ops 失败: {exc}")
        return 2
    if isinstance(ops, dict):
        ops = [ops]

    slot_baseline = _slot_gate_snapshot(obj, _SLOT_CTL)
    style_mode = getattr(args, "style_check", None)
    style_baseline = _style_snapshot(obj, _SLOT_CTL) if style_mode in ("warn", "error") else None
    created, warned, inserted, overwrites, unknown = [], [], [], [], []
    try:
        apply_ops(obj, ops, created=created, warned=warned, inserted=inserted,
                  overwrites=overwrites, unknown=unknown,
                  allow_new_key=getattr(args, "allow_new_key", False))
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if "\n" in msg:  # 重名报错带候选清单，原样打印
            print("[FAIL] 应用 ops 失败:")
            print(msg)
        else:
            print(f"[FAIL] 应用 ops 失败: {msg}")
        return 2
    print(f"[ok]   已应用 {len(ops)} 个 op")
    if warned:
        # 全局逃生开关 `--allow-new-key` 放行了这批新建键（旧行为）；留一条痕，便于事后追。
        print("[warn] --allow-new-key 已放行 %d 个新建键：%s"
              % (len(warned), ", ".join(warned)))
    if inserted:
        # `insertKey` 的新建键**自授权**（无 `create` 闸门）⇒ 但**必须可见**：手滑能看见、
        # `--dry-run` 也能看见（下面会一并打印 diff）。把"手滑"的代价从闸门换成**可见性**。
        print("[note] `insertKey` 新建键 %d 个：%s" % (len(inserted), ", ".join(inserted)))
    if overwrites:
        # 容器覆盖守卫：把**已存在的容器键**（对象/数组）覆盖成**标量** ⇒ 结构损坏级动作，**必须可见**
        #   （`rc` 不变、也不改默认拒绝语义 —— 这不是"新建键"）。`--dry-run` 同样会打（在下面 return 之前）。
        print("[warn] 有 %d 个 op 把**已存在的容器键**（对象/数组）覆盖成了标量 —— 这是结构损坏级改动，"
              "请确认是本意：%s" % (len(overwrites), ", ".join(overwrites)))
    for _unk in unknown:
        print("[warn] " + _unk)

    out = dumps_designer(obj, args.indent, eol)
    try:
        if not equivalent(parse_xwl(out), obj):
            print("[FAIL] 重建结果语义不一致，已中止（不写文件）")
            return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 重建结果无法解析，已中止: {exc}")
        return 2
    print(f"[ok]   语义等价比对通过（规范化文本：含键序与值类型） | 变更后 {_byte_len(out)} B "
          f"({_byte_len(out) - _byte_len(text):+d})")
    try:
        orig_obj = loader_parse(text)
    except Exception:  # noqa: BLE001
        orig_obj = None
    node_exe = None if getattr(args, "no_js", False) else find_node(getattr(args, "node", None))
    bad_events = set()
    verdict, notes = _prewrite_gate(orig_obj, obj, node_exe, getattr(args, "no_js", False), bad_events)
    if verdict != "write":
        for line in notes:
            print(line)
        return 2 if verdict == "reject2" else 1

    slot_rc, slot_lines = _slot_write_gate(
        slot_baseline, obj, _SLOT_CTL, getattr(args, "slot_check", None))
    for line in slot_lines:
        print(line)
    style_rc, style_lines = _style_gate(style_mode, obj, _SLOT_CTL, style_baseline, bad_events=bad_events)
    for line in style_lines:
        print(line)
    if slot_rc or style_rc:
        return 1

    if args.dry_run:
        import difflib
        if not text.count("\n"):
            # 单行源整份就一行，逐行截断 diff 只会打出一行被截断 200 字符的长串（无信息量）
            # ⇒ 改打**一行摘要**，跳过逐行 diff（判据 = stdout 里 diff 段落行数）。
            print("  （单行源：整份重排为多行，diff = 整个文件）")
        else:
            # 完整 diff 预览：**不再按 40 行截断**（原 `if shown >= 40: print("  ...（略）"); break`）。
            #   起因：`--dry-run` 是「先看 diff 再落盘」的**硬闸门**；截断它 ⇒ 整树 `set` 时
            #   看不到全量 diff ⇒ 闸门形同虚设。放开后 diff 段行数＝全量。
            #   ⚠️ 只改**多行源**这条分支；单行源那条不受影响、仍恰 1 行摘要
            #   （`patch_contract` 5-12 的判据＝「单行源 diff 段落恰 1 行 / 多行源 > 1 行」）。
            a = text.splitlines()
            b = out.splitlines()
            for line in difflib.unified_diff(a, b, "before", "after", lineterm="", n=1):
                if line.startswith(("---", "+++", "@@")):
                    continue
                # 完整 diff 预览：**行宽也不再静默截断**（原 `line[:200]`）—— 与「行数放开」同理：
                #   闸门要能看全量；半行且无 `…` 标记 ＝ **静默失真**。整行原样打印。
                print("  " + line)
        if created:
            # 只列**带 create** 的新建键；不带 create 的那类走上面的 `[warn]` 预告（两条不混）。
            print('[new-key] 本次将新建 %d 个键（带 "create": true）：%s'
                  % (len(created), ", ".join(created)))
        for line in notes:
            shown = line
            if "已写入；该失败为既有" in line:
                shown = line.replace("已写入；该失败为既有", "预计保留该既有失败；未写入", 1)
            print(shown)
        print("[dry-run] 未写入")
        return 0

    if args.backup:
        bak = args.file + ".bak"
        for line in _rotate_bak(args.file, bak):
            print(line)
        write_bytes(bak, read_bytes(args.file))
        print(f"备份 -> {bak}")
    else:
        # 真跑到写盘却没让工具备份 ⇒ 只提醒一句（**只加输出，不改 rc、不改用法**）。
        # 完成态「已直接写盘」在 write_text 成功之后才报；这里只说将要写。
        print("[warn] 未使用 --backup：本次将直接写盘（建议先 --dry-run 看 diff）；"
              "恢复请使用确实存在的操作前副本或本批 before 快照")
    try:
        write_text(args.file, out)
    except XwlWriteError as exc:
        _bak_note = ""
        if args.backup:
            _bak_note = "（.bak 已生成）" if os.path.exists(args.file + ".bak") else "（.bak 未生成）"
        print("[FAIL] 写盘失败：%s%s" % (exc, _bak_note))
        return 2
    print(f"已写入: {args.file}（本次已直接写盘）")
    for line in notes:
        if ("已写入；该失败为既有" in line or line.startswith("[note] ⑥")
                or line.startswith("[note] 两处同名同渲染")):
            print(line)

    detail: dict = {}
    rc = _post_check(args.file, args, obj, detail=detail)   # 传已解析对象：省一次读盘（那条 ⑩ 预告 warn）
    _emit_post_detail(detail)
    return rc

