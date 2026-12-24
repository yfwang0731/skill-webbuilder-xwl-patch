# -*- coding: utf-8 -*-
"""请求归属、传参收集、模块占位符与上游按需扫描。"""
from __future__ import annotations

import os
import re

from wb_xwl.codec import XwlLoadError, load_xwl
from wb_xwl.controls import (
    _APP_REF_BARE,
    _APP_REF_BRACKET,
    _APP_REF_GET,
    _APP_REF_RESERVED,
)
from wb_xwl.js import _js_of, strip_js_comments
from wb_xwl.tree import iter_nodes

_OUT_KEY_RE = re.compile(r"\bout\s*:")

_PARAMS_KEY_RE = re.compile(r"\bparams\s*:")

_GETVALUE_RE = re.compile(r"Wb\.getValue\s*\(")

_CALL_EXPR_RE = re.compile(
    r"(?<![.\w$])((?:Wb\.(?:request|upload|open)|app\.[A-Za-z_$][\w$]*\."
    r"(?:load|reload))|[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*\.(?:load|reload))\s*\(")

_REGISTRY_NAME_FIELDS = ("normalName", "itemId")

_OBJ_KEY_RE = re.compile(r"([A-Za-z_$][\w$]*)\s*:")

_REQ_URL_RE = re.compile(r"url\s*:\s*['\"]([^'\"]*m\?xwl=[^'\"]*)['\"]")

_SKIP_KEYS = {"out", "add", "callback", "scope", "success", "failure", "async",
              "url", "method", "bean", "params", "waitMsg", "timeout", "extraParams"}

def read_expr(js: str, i: int) -> str:
    """从 js[i] 起读一个表达式：括号配平，遇顶层 `,` / `}` 或收尾括号即停。"""
    depth = 0
    buf: list[str] = []
    while i < len(js):
        ch = js[i]
        if ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
            buf.append(ch)
        elif depth == 0 and ch in ",}":
            break
        else:
            buf.append(ch)
        i += 1
    return "".join(buf)

def obj_keys(inner: str) -> list[str]:
    """取对象字面量里的**顶层**键名（跳过字符串与嵌套层）。"""
    keys: list[str] = []
    i, depth, quote = 0, 0, None
    while i < len(inner):
        ch = inner[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0:
            m = _OBJ_KEY_RE.match(inner, i)
            if m:
                k = m.group(1)
                if k not in _SKIP_KEYS:
                    keys.append(k)
                i = m.end()
                continue
        i += 1
    return keys

def _extract_app_refs(expr: str, filtered: bool = True) -> list:
    """按可执行代码区提取 `app` 控件引用，保留出现顺序。

    字符串与模板字面量在匹配前按同长度空格掩码；因此普通字符串里的
    `app.X` 不产生引用，而 `app.get('X')` / `app['X']` 的调用起点仍可识别。
    """
    from wb_xwl.beforeload import _js_mask_strings
    clean = strip_js_comments(expr)
    masked = _js_mask_strings(clean)
    names: list[str] = []
    for regex in (_APP_REF_BARE, _APP_REF_GET, _APP_REF_BRACKET):
        for match in regex.finditer(clean):
            if masked[match.start()] == " ":
                continue
            name = match.group(1)
            if regex is _APP_REF_BARE and name == "get":
                continue
            names.append(name)
    if filtered:
        names = [name for name in names if name not in _APP_REF_RESERVED]
    return names

def _app_refs_in(expr: str) -> list:
    """从一段 JS 表达式里取所有真实 `app` 容器引用（**与 `js_refs_of` 同源**）。

    `params` 侧不再自带正则副本 —— 复用 `js_refs_of` 用的同一批符号，保证
    「`params` 认定被引用的容器」与「`itemids` 认定被引用」对 `app['名']` 的判断一致。
    """
    return _extract_app_refs(expr, filtered=False)

def find_transfers(js: str, field_set) -> list[tuple]:
    """从一段 JS 里提取传参点。

    返回 [(通路, 容器 itemId 列表, 显式参数名列表, 原文片段)]，
    通路 ∈ {"out", "params=Wb.getValue", "params=对象"}。
    （无目标的兼容包装：丢弃 `find_transfers_with_target` 的第 5 元「请求目标」。）
    """
    return [(k, c, ks, raw) for (k, c, ks, raw, *_rest)
            in find_transfers_with_target(js, field_set)]

def _top_level_fields(js: str, span) -> list[tuple[str, str, int]]:
    """列出对象字面量 `span` 顶层的 `(键, 表达式, 键偏移)`，不进入嵌套对象或函数体。"""
    if not span:
        return []
    start, end = span
    fields: list[tuple[str, str, int]] = []
    depth = 0
    i = start + 1
    while i < end:
        ch = js[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < end:
                if js[i] == "\\":
                    i += 2
                    continue
                if js[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            match = _OBJ_KEY_RE.match(js, i)
            if match:
                key = match.group(1)
                fields.append((key, read_expr(js, match.end()).strip(), match.start()))
                i = match.end()
                continue
        i += 1
    return fields

def _object_target(js: str, span) -> str | None:
    """从一个对象字面量顶层的 `url:` 取 `m?xwl=` 目标（去首尾空白；空目标返回 `None`）。"""
    for key, expr, _pos in _top_level_fields(js, span):
        if key != "url":
            continue
        if len(expr) < 2 or expr[0] not in ("'", '"') or expr[-1] != expr[0]:
            return None
        raw = expr[1:-1]
        if "m?xwl=" not in raw:
            return None
        target = raw.split("m?xwl=")[-1].split("&")[0].strip()
        return target or None
    return None

def _call_object_span(js: str, pos: int):
    """取静态调用 `pos`（`(` 之后）的第一个对象字面量实参 `(start, end)`。"""
    index = pos
    while index < len(js) and js[index] in " \t\r\n":
        index += 1
    if index >= len(js) or js[index] != "{":
        return None
    end = _matching_brace(js, index)
    return (index, end) if end is not None else None

def _js_call_kind(js: str, obj_start: int) -> tuple[str | None, str | None]:
    """取静态调用主体的形态与静态目标名；找不到调用主体时返回 ``(None, None)``。"""
    index = obj_start - 1
    while index >= 0 and js[index] in " \t\r\n":
        index -= 1
    if index >= 0 and js[index] == "(":
        index -= 1
        while index >= 0 and js[index] in " \t\r\n":
            index -= 1
    end = index + 1
    while index >= 0 and (js[index].isalnum() or js[index] in "_.$"):
        index -= 1
    chain = js[index + 1:end]
    parts = chain.split(".")
    if (len(parts) >= 4 and parts[-4] == "app" and parts[-2] == "store"
            and parts[-1] in ("load", "reload")):
        return ("grid." + parts[-1], parts[-3])
    if (len(parts) >= 3 and parts[-3] == "app"
            and parts[-1] in ("load", "reload")):
        return (parts[-1], parts[-2])
    if len(parts) >= 2 and parts[-2] == "Wb" and parts[-1] in ("request", "upload", "open"):
        return ("Wb." + parts[-1], None)
    return (None, None)

def _js_call_markers(js: str) -> list[tuple[int, str | None, str | None]]:
    """标记一段 JS 内每个静态调用点，供 ``out`` / ``params`` 按源码位置归请求。"""
    markers = []
    for match in _CALL_EXPR_RE.finditer(js):
        kind, owner = _js_call_kind(js, match.end())
        markers.append((match.end(), kind, owner))
    return markers

def find_transfers_with_target(js: str, field_set) -> list[tuple]:
    """同 `find_transfers`，但第 5 元起附**请求目标与静态调用位置**。

    返回 [(通路, 容器列表, 键列表, 原文, 目标键或 None, 接收者名或 None,
           传参点偏移, 调用形态, 字段位置, 动态 params, 静态调用身份, 调用对象是否写了 url)]。
    供给只从静态调用第一个对象实参的顶层字段解析；嵌套对象、回调体与嵌套函数体不附着外层。
    静态目标明确的空参调用仍产生独立身份，嵌套函数内的真实静态调用也独立列出。
    字符串/模板字面量里的调用标记只当数据，不产生请求身份或供给。
    """
    from wb_xwl.beforeload import _js_mask_strings
    js = strip_js_comments(js)
    masked = _js_mask_strings(js)
    found: list[tuple] = []
    for marker_pos, call_kind, call_owner in _js_call_markers(js):
        if masked[marker_pos] == " ":
            continue  # 起点在字符串/模板字面量内：数据不是调用
        span = _call_object_span(js, marker_pos)
        if span is None:
            continue
        call_target = _object_target(js, span)
        has_url = any(key == "url" for key, _expr, _pos in _top_level_fields(js, span))
        ck_label = call_kind or "静态调用"
        call_identity = (span[0], ck_label, call_owner or None, call_target)
        rows = 0
        for field, expr, _pos in _top_level_fields(js, span):
            if field not in ("out", "params"):
                continue
            dynamic_params = field == "params" and not (
                _GETVALUE_RE.match(expr) or expr.startswith("{"))
            transfer_kind = field if field == "out" else (
                "params=Wb.getValue" if _GETVALUE_RE.match(expr) else
                ("params=对象" if expr.startswith("{") else "params=动态"))
            conts = (_app_refs_in(expr)
                     if field == "out" or _GETVALUE_RE.match(expr) else [])
            keys = obj_keys(expr[1:-1]) if transfer_kind == "params=对象" else []
            if not conts and not keys and not dynamic_params:
                continue
            found.append((transfer_kind, conts, keys, expr, call_target,
                          call_owner or None, span[0], call_kind, None,
                          dynamic_params, call_identity, has_url))
            rows += 1
        if not rows and (call_target is not None or call_owner is not None):
            found.append(("无传参", [], [], "", call_target, call_owner or None,
                          span[0], call_kind, None, False, call_identity, has_url))
    return found

def _matching_brace(js: str, open_pos: int) -> int | None:
    """从 `js[open_pos]`（须为 `{`）起配平括号，返回配对的闭合 `}` 偏移；不配平返回 ``None``。

    跳过字符串字面量里的括号；供"对象开 `{` 已知、只需找闭合 `}`"的场景（如空参调用建占位请求）。
    """
    if open_pos >= len(js) or js[open_pos] != "{":
        return None
    depth = 0
    i, n = open_pos, len(js)
    while i < n:
        ch = js[i]
        if ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n:
                if js[i] == "\\":
                    i += 2
                    continue
                if js[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None

def _collect_name_islands(obj, container, field_set):
    """容器内所有「取值控件」的 itemId（`out:` 收集时它们就是参数名）。"""
    ids = []
    for t, cfg, _p in iter_nodes(container):
        if t in field_set and isinstance(cfg.get("itemId"), str):
            ids.append(cfg["itemId"])
    return ids

_WBOPEN_RE = re.compile(r"\bWb\.open\b")

_URL_KEY_RE = re.compile(r"\burl\s*:")

def _iter_js_strings(obj) -> list:
    """产出对象里全部 JS 文本（每个带 `configs` / `events` 的节点各出若干段）。"""
    out: list = []

    def _walk(o):
        if isinstance(o, dict):
            out.extend(_js_of(o))
            for v in o.values():
                _walk(v)
        elif isinstance(o, list):
            for v in o:
                _walk(v)

    _walk(obj)
    return out

def _page_ref_key(page_file: str, root: str) -> str:
    """本页的 `m?xwl=` 引用键：相对模块根、无扩展名、`/` 分隔、无前导斜杠。

    例：`<root>/agtesth/tstudent.xwl` → `agtesth/tstudent`。
    本页不在根内时退回文件名（去扩展名）。
    """
    try:
        rel = os.path.relpath(os.path.abspath(page_file), os.path.abspath(root))
    except ValueError:  # 跨盘符等 —— 退回文件名
        rel = os.path.basename(page_file)
    rel = rel.replace(os.sep, "/")
    if rel.lower().endswith(".xwl"):
        rel = rel[:-4]
    return rel.lstrip("/")

def _mxwl_target(url: str):
    """从 `m?xwl=xxx&yyy` 取**原样**目标 `xxx`（不做斜杠归一，与 `cmd_params` 主循环同口径）。

    不含 `m?xwl=` 返回 `None`。匹配本页引用键时调用方自行 `lstrip("/")`。
    """
    if "m?xwl=" not in url:
        return None
    return url.split("m?xwl=")[-1].split("&")[0]

def _classify_mxwl_target(tgt: str) -> str:
    """取数 url 完整性：对取数 url 目标键的分类：`placeholder` / `framework` / `dangling`。

    · `placeholder` —— **显式占位**（`<…>` 角括号 / `…` 省略号）：有意待定，**永不判红**；
    · `framework`   —— **框架端点**（首段 `common`）：平台自带、非业务载体；
    · `dangling`    —— 其余**具体键**：盘上若没这个文件 ⇒ **真·悬空**（整条取数链断掉）。
    ⭐ 依据（本仓「去项目化」守卫原文）：「`m?xwl=` 后面必须是占位符（`<…>` / `…`），只有框架端点 `common/` 例外」
    ⇒ 占位 / 框架端点**必须豁免**（否则批量页面对占位写法即大规模误判）。

    ⚠️ **`__MODULE__` 不在这里判**（把它与 `<…>`/`…` 一起折成 `placeholder` 会⇒ 永不判红）：
    它**有可解析的语义**（＝当前页所在模块目录），能解析到真实目录时就该被看见 ——
    故改走 `_resolve_module_placeholder()` 的**两段判**。本函数只留"没有可解析语义"的两类。

    ⚠️ **已知逃逸面**（⛔ 别宣称"占位都查干净了"）：`__MODULE__/x` 这类取数目标在多数执行上下文下
    **不指向真文件**（框架运行期才替换，且替换成什么取决于调用方）；工具只能按
    「**当且仅当**能解析到真实目录时才判悬空」处理，解析不到就退回显式占位。
    """
    if "…" in tgt or "..." in tgt or ("<" in tgt and ">" in tgt):
        return "placeholder"
    if tgt.replace("\\", "/").split("/")[0].lower() == "common":
        return "framework"
    return "dangling"

def _uses_module_placeholder(tgt: str) -> bool:
    """目标键里是否含 `__MODULE__` 段（含即走两段判，见 `_resolve_module_placeholder`）。"""
    return "__MODULE__" in tgt

def _resolve_module_placeholder(root, page_file, tgt, root_state):
    """`__MODULE__` 的**两段判** → `(state, fp, why)`。

    · `("resolved", fp, sub_dir)` —— 能把 `__MODULE__` 换成**真实目录**并据此定位到目标文件
      （`fp` 是否存在由调用方 `os.path.exists` 判：存在 ⇒ 正常载体；不存在 ⇒ **真悬空**，
      与普通 `m?xwl=` 同口径，`--strict` 下 `rc=1`）；
    · `("unresolved", None, why)` —— 解析不到 ⇒ 调用方按**显式占位**（`[note]`）处理，
      `why` 写明"为什么放过"（⛔ 不许只说"占位"不交代原因）。

    语义（本工具的建模，**保守**）：`__MODULE__` ＝ **当前页所在目录**（相对模块根）。
    故 `__MODULE__/x` ⇒ `<root>/<当前页目录>/x.xwl`。
    ⚠️ 这是**推断**、不是框架文档的承诺：真机上 `__MODULE__` 由运行期替换、可能指向调用方模块，
    ⛔ 所以只在"能解析到真实目录"时才敢下"悬空"的结论。

    起因（不这么做会漏什么）：若把 `__MODULE__` 与 `<…>`/`…` 一起折成 `placeholder` ⇒
    `__MODULE__/xxx` 这类目标指向一个**真实存在的模块目录下并不存在的文件**时，
    整条取数链断掉却**永不判红**（`--strict` 也放过）—— 那是个静默面。
    ⛔ 反过来也不行：无条件判悬空会在"没给模块根 / 根给错 / 页不在根下"时**批量冤枉**判红，
    所以必须分成两支、并把"解析不到"的原因打到输出里。

    解析失败的**五种**原因（都会原样回给调用方）：
      ① 没给 `--module-root`（或它不是目录）；② 给了但**不像**模块根（`_module_root_state` ≠ ok）；
      ③ 拿不到当前页路径 / 页不在模块根之下（`..`）；④ `__MODULE__` 不在首段、或其后没有子路径；
      ⑤ `__MODULE__` 之后的段本身是**显式占位**（`<…>`／`…`）⇒ 按占位放过（判据与 `_classify_mxwl_target` 同口径、
         永不判红）—— ⛔ 否则 `<abc>` 在 Windows 下因非法文件名字符**恒**判悬空、把"有意待定"确定性判红。
    """
    if not tgt.startswith("__MODULE__"):
        return "unresolved", None, "`__MODULE__` 不在**首段** ⇒ 无法按「当前页所在模块」定位"
    rest = tgt[len("__MODULE__"):].lstrip("/")
    if not rest:
        return "unresolved", None, "`__MODULE__` 之后没有子路径 ⇒ 定位不到具体文件"
    # `rest` 本身是**显式占位**（判据与 `_classify_mxwl_target` 逐字同口径，⛔ 别自创一套）⇒ 与整键占位同样放过。
    #   不判的话：`__MODULE__/<abc>` 会走到 `resolved`，而 Windows 下 `<`/`>` 是非法文件名字符 ⇒
    #   `os.path.exists` 恒 False ⇒ 必进 `dangling_targets` ⇒ `--strict` 把"有意待定"确定性判红。
    if "…" in rest or "..." in rest or ("<" in rest and ">" in rest):
        return "unresolved", None, (
            "`__MODULE__` 之后的 `%s` 是**显式占位**（`<…>`／`…`）⇒ 有意待定，按占位放过" % rest)
    if not root or not os.path.isdir(root):
        return "unresolved", None, "未定位模块根（没给 `--module-root`，或它不是一个目录）"
    if root_state != "ok":
        return "unresolved", None, "模块根不像模块根：%s" % root
    if not page_file:
        return "unresolved", None, "拿不到当前页路径 ⇒ 无法把 `__MODULE__` 换成它的目录"
    pdir = os.path.dirname(os.path.abspath(page_file))
    sub = os.path.relpath(pdir, os.path.abspath(root))
    if sub.startswith(".."):
        return "unresolved", None, "当前页不在模块根之下（%s）⇒ 无法替换" % pdir
    subdir = os.path.abspath(root) if sub == "." else os.path.join(os.path.abspath(root), sub)
    if not os.path.isdir(subdir):
        return "unresolved", None, "替换后的目录不存在：%s" % subdir
    return "resolved", os.path.join(subdir, rest.replace("/", os.sep) + ".xwl"), subdir

def _module_root_state(root) -> str:
    """模块根校验：`--module-root` 的状态 —— `"missing"`（未给 / 不存在）/ `"suspect"`（存在但**不像**模块根）/ `"ok"`。

    ⚠️ **只用于"避免谎报"**：`"suspect"` 时 `store.url` / `direct` 两处打「**未核对**」＋原因，
    ⛔ **不进取数 url 完整性分类**（否则把"根给错"误报成"载体悬空"⇒ `--strict` 下冤枉判红）。
    判据（**保守**）：目录名为 `modules`，**或**浅层（≤300 个条目）能找到 ≥1 个 `.xwl`。
    ⚠️ 本函数返回 `"missing"` 的两支**在 `params` 路径上不可达**（如实拆分；原「既有实现已覆盖」
      的表述不实 —— `elif not root:` 只覆盖「**没给**」、不覆盖「**给了但路径不可用**」）：
        · **未给**（`root is None`）⇒ 由 `cmd_params` 的 `if not root:` 分支接走（⇒「未定位模块根」）；
        · **给了但不可用**（非目录）⇒ 由 `cmd_params` 开头的**用法错守卫**接走（⇒ `rc=2`）。
      ⟹ `"missing"` 只对**直接调用本函数**可达；⛔ 两个 `return "missing"` 分支**保留**、⛔ 不改行为。
    """
    if not root or not os.path.isdir(root):
        return "missing"
    if os.path.basename(os.path.normpath(root)).lower() == "modules":
        return "ok"
    seen = 0
    for _dp, _dn, _fns in os.walk(root):
        for _f in _fns:
            seen += 1
            if _f.endswith(".xwl"):
                return "ok"
            if seen >= 300:
                return "suspect"
    return "suspect"

def _emit_mxwl_target_notes(args, dangling_targets, placeholder_targets, module_placeholder_notes=None) -> None:
    """取数 url 完整性判失败形态（`--strict` 下才出）：真·悬空取数 url **单列为失败项**。

    · `[warn]` —— 真·悬空取数 url（载体文件不存在）⇒ ⭐ **`--strict` 下判失败（rc=1）**；
      ⚠️ `__MODULE__` **能解析到真实目录**但目标文件不在 ⇒ 也走这一支（与普通 `m?xwl=` 同口径），
      **除非该段（`__MODULE__` 之后的段）本身是显式占位** ⇒ 那样按下一句的 `[note]` 放过、⛔ 不进本支；
    · `[note]` —— 显式占位（`<…>` / `…`），**永不判红**；
    · `[note]`（另一句）—— `__MODULE__` **未落到具体载体**（目录解析不到，**或**其后是显式占位）
      ⇒ 按**显式占位**处理，并逐条写出"为什么放过"（`module_placeholder_notes`：`(目标, 原因)`）。
      起因：只写"占位"而不交代原因，会让读者以为工具"验过了"，实际是"没敢判"。
    ⚠️ 本函数只负责**打印**；把 rc 抬到 1 的是两个出口（末行 ＋ 早返各一处）——
      两个 `return` 路径都调本函数 ⇒ 信号不因分支漏掉（⛔ 但 rc 必须在**出口**处理）。
    """
    if not getattr(args, "strict", False):
        return
    if dangling_targets:
        print("\n  [warn] 取数 url 的载体不存在：%d 处（整条取数链断掉）：%s"
              % (len(dangling_targets), ", ".join(sorted(set(dangling_targets)))))
        print("         ⚠️ `--strict` 下**判失败**（rc=1）；不加 `--strict` 时**本行不打印**（该项只在 `--strict` 下检查），rc 也不变。")
    if placeholder_targets:
        print("\n  [note] 取数 url 为显式占位：%d 处（`<…>` / `…`，有意待定）"
              "⇒ 只提示、**永不判红**：%s"
              % (len(placeholder_targets), ", ".join(sorted(set(placeholder_targets)))))
    if module_placeholder_notes:
        print("\n  [note] 取数 url 为显式占位：%d 处 `__MODULE__` **未落到具体载体 ⇒ 按显式占位处理**"
              "（不是「验过了」，是「没敢判」）：" % len(module_placeholder_notes))
        for _t, _why in module_placeholder_notes:
            print("         · %s —— %s" % (_t, _why))
        print("         ⚠️ 已知逃逸面：`__MODULE__` 在多数执行上下文下由框架运行期替换、不指向真文件；"
              "工具只在**能解析到真实目录**时才判悬空。")

def _is_sql_carrier(obj) -> bool:
    """判定文件是否为 **SQL 载体**（`new --kind sql` 骨架形态）。

    判据（**结构**，与 `cmd_sqlrefs` 同源）：**顶层** `children` 里的**根 `module`**，其**直接子节点**里
    有 `dataprovider`，且**不含** `store` / `grid`（页面/网格的标志）。
    页面即便内嵌网格，其 `dataprovider` 也挂在**网格子树**里、**不是根 `module` 的直接子**；载体的根 `module`
    则**直接**托着 `dataprovider`、且**无** store/grid（见 `skeleton_sql`）。⛔ 不靠路径名 / 引用方判 ——
    载体可能是**孤儿**（无引用可依）。
    ⚠️ **只看顶层、不再全树递归**：递归到子树里的**任意** `module` ⇒ 会把"网格里嵌套的 `module`
       及其子 `dataprovider`"误判成载体（页面**假阳性**、进而把普通页面的 `--upstream` 文案错判成载体口径）
       ⇒ 收窄为**根 `module`**。
    ⚠️ 直接走节点结构（`type` / `children` 在节点层），**不用 `iter_nodes`** —— 后者吐的是 `configs`、没有 `children`。
    """
    if not isinstance(obj, dict):
        return False
    for node in obj.get("children") or []:
        if not isinstance(node, dict) or node.get("type") != "module":
            continue
        kids = node.get("children")
        if not isinstance(kids, list):
            continue
        if any(isinstance(x, dict) and x.get("type") in ("store", "grid") for x in kids):
            continue
        if any(isinstance(x, dict) and x.get("type") == "dataprovider" for x in kids):
            return True
    return False

def _scan_upstream(root: str, page_file: str, field_set, target_key: str | None = None,
                   collect_bare: bool = False) -> dict:
    """扫**单根**，找所有指向目标（默认＝本页）的上游调用（只读、不写盘）。

    `target_key` ＝ 要被反查的引用键（`m?xwl=<target_key>`）；**默认** ＝ 本文件的键
    （`_page_ref_key`）—— 目标为**页面**时即"谁调用本页"，目标为**SQL 载体**时即"谁引用本载体"，
    两者**同一套匹配**（`⛔ 不新增 CLI 参数`）。
    `collect_bare`：命中本键、但该处**既无字面量 `params` 键、也无 `out:`** 时——默认计入 `n_none`（页面口径，
    保持既有输出）；置真时**仍把引用方文件列进 `calls`**（键为空 list）—— 载体常经 `store.configs.url` 这类
    **纯 url 字符串**被引用（`find_transfers` 在该串上取不到键）⇒ 载体口径要把"哪个页面引用了我"列出来。

    返回：`n_files`（扫了多少个 `.xwl`，不含本文件）；`n_ok`／**`n_failed`**（成功解析／读取失败的文件数）
    与 **`failed`**（`[(相对路径, 原因)]`）；`calls` = [(调用方相对路径, 传入键 list)]，
    只含能展开的**字面量** `params` 键；`n_out` / `n_dyn` / `n_none` = 三类“未展开”的处数：
    `out:` 形态 / url 为运行时拼接 / 命中目标但既无字面量键也无 `out:`。
    ⚠️ 读取失败的文件**不静默丢**：计入 `n_failed`／`failed`，调用方据此把"反查覆盖"标**未完成**
    （否则"0 处调用"与"读不出所以没看到"不可区分）。
    """
    page_abs = os.path.abspath(page_file)
    page_key = target_key if target_key is not None else _page_ref_key(page_file, root)
    # 引用键可出现在**任意键**下（`url:` / `file:` / store 的 `url` 字符串…）
    # ⇒ 直接按 `m?xwl=<本页键>` 匹配，并卡右边界，免得把更长的路径前缀误当本页。
    _ref_re = re.compile(r"m\?xwl=" + re.escape(page_key) + r"(?![A-Za-z0-9_.\-/])")
    calls: list = []
    n_files = n_ok = n_failed = n_out = n_dyn = n_none = 0
    failed: list = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            if not fn.lower().endswith(".xwl"):
                continue
            fp = os.path.join(dirpath, fn)
            if os.path.abspath(fp) == page_abs:
                continue
            n_files += 1
            caller_rel = os.path.relpath(fp, root).replace(os.sep, "/")
            try:
                # ⭐ 复用**公共加载入口**（宽容面，与 `params` 本文件同口径）：BOM／单引号键等
                #   宽容写法也能读；失败抛 `XwlLoadError`（不进静默分支）。
                _t, _b, obj = load_xwl(fp, loader=True)
            except XwlLoadError as exc:  # 坏文件不该让整轮反查崩掉，但**必须留缺口**
                n_failed += 1
                failed.append((caller_rel, str(exc)))
                continue
            n_ok += 1
            for js in _iter_js_strings(obj):
                if not _ref_re.search(js):
                    # 页面路径以字面量出现、但 `m?xwl=` 目标被运行时拼出来 ⇒ 计入“未展开·动态”
                    if page_key in js and (_WBOPEN_RE.search(js) or _URL_KEY_RE.search(js)):
                        n_dyn += 1
                    continue
                keys: set = set()
                has_out = False
                for kind, _c, _k, _r in find_transfers(js, field_set):
                    if kind == "params=对象":
                        keys |= set(_k)
                    elif kind == "out":
                        has_out = True
                if keys:
                    calls.append((caller_rel, sorted(keys)))
                elif has_out:
                    n_out += 1
                elif collect_bare:
                    calls.append((caller_rel, []))   # 载体口径：纯 url 命中（无可展开键）也列出引用方
                else:
                    n_none += 1
    return {"n_files": n_files, "n_ok": n_ok, "n_failed": n_failed, "failed": failed,
            "calls": calls, "n_out": n_out, "n_dyn": n_dyn, "n_none": n_none}

def _appearance_url_counts(text: str) -> tuple:
    """全文口径统计 `url:` 的**写法形态**。

    返回 `(字面量含 m?xwl=, 非 m?xwl 字面量, 真变量·表达式)` —— 供载入侧汇总行按**出现级**报数。

    字面量识别**两种开引号**：裸引号（`'` / `"`）与转义引号（`\'` / `\"`，见上方起因注释）。
    """
    n_lit_m = n_lit_other = n_dyn = 0
    for _m in _URL_KEY_RE.finditer(text):
        j = _m.end()
        while j < len(text) and text[j] in " \t":
            j += 1
        if j + 1 < len(text) and text[j] == "\\" and text[j + 1] in "'\"":
            # 转义引号：开 / 收引号都是 `\` + 同一引号（外层 JSON 字符串里的真引号）。
            q = text[j + 1]
            k = j + 2
            while k + 1 < len(text) and not (text[k] == "\\" and text[k + 1] == q):
                k += 1
            body = text[j + 2:k]
        elif j < len(text) and text[j] in "'\"":
            q = text[j]
            k = j + 1
            while k < len(text) and text[k] != q:
                k += 2 if text[k] == "\\" else 1
            body = text[j + 1:k]
        else:
            n_dyn += 1
            continue
        if "m?xwl=" in body:
            n_lit_m += 1
        else:
            n_lit_other += 1
    return n_lit_m, n_lit_other, n_dyn

def _print_params_tail(args, root, text, stores, field_set, target_is_carrier=False):
    """`params` 末尾两段附加输出（只在开了 `--upstream` 时出现）。

    ① 反查分组（目标为**页面** ⇒ `[外部可传入]`；目标为 **SQL 载体** ⇒ `[引用本载体的页面]`）；
    ② 载入侧“未纳入核对”汇总行（**永远是最后一行**）。
    默认关 ⇒ 本函数直接 `return`；调用方输出**逐字不变**，而它只对"无 miss 的页面"成立（有 miss 且未开 `--strict` 时，§4.2 的留痕规则本就多一行 `[note]`；保住 `params` 的量级）。
    ⚠️ 目标是**页面**时，本段输出**逐字节不变**（`_scan_upstream` 目标键参数化、默认 ＝ 本文件键）。
    返回 `_scan_upstream` 的结果（含 `n_ok`／`n_failed`／`failed`，供调用方把「反查覆盖未完成」计入码值）；
    未开 `--upstream` 或定位不到模块根时返回 `None`（此时没有反查，也就没有"未完成"）。
    """
    if not getattr(args, "upstream", False):
        return None
    if not root or not os.path.isdir(root):
        print("\n[note] --upstream：未找到模块根（用 --module-root 指定）⇒ 跳过跨页反查")
        return None
    # 上游目标上下文：目标键**参数化**（默认 ＝ 本文件键）。目标为**页面** ⇒ "谁调用本页"（输出不变）；
    #   目标为 **SQL 载体** ⇒ "谁引用本载体"（`target_is_carrier` 由 `cmd_params` 按结构判出，文案分场景）。
    #   ⛔ 不新增 CLI 参数 —— 载体经"页面 ＋ 载体"成对工作流直接把载体文件传给 `params --upstream`。
    target_key = _page_ref_key(args.file, root)
    info = _scan_upstream(root, args.file, field_set, target_key=target_key,
                          collect_bare=target_is_carrier)
    n_all = len(info["calls"]) + info["n_out"] + info["n_dyn"] + info["n_none"]
    if target_is_carrier:
        print("\n=== [引用本载体的页面] ===")
        print("  本载体被 %d 处引用（列出引用方文件；只展开 `m?xwl=` 命中方，"
              "`out:` 与运行时拼接的 url 只计数、不展开）" % n_all)
        _seen_upstream_targets: set = set()
        for _caller, _keys in info["calls"]:
            if _caller in _seen_upstream_targets:
                continue
            _seen_upstream_targets.add(_caller)
            print("    %s  → 传入键 %s" % (_caller, _keys or "（无字面量键）"))
    else:
        print("\n=== [外部可传入] ===")
        print("  本页被 %d 处上游调用（只展开 `params: {名:值}` 字面量键；"
              "`out:` 与运行时拼接的 url 只计数、不展开）" % n_all)
        for _caller, _keys in info["calls"]:
            print("    %s  → 传入键 %s" % (_caller, _keys))
    print("  [未展开] `out: app.<容器>` %d 处 / 动态 url %d 处 / 命中但无字面量键 %d 处"
          % (info["n_out"], info["n_dyn"], info["n_none"]))
    print("  （扫描范围：本根 %d 个 .xwl；成功解析 %d / 读取失败 %d；本工具只判本根，跨工程引用看不到）"
          % (info["n_files"], info["n_ok"], info["n_failed"]))
    if info["n_failed"]:
        # ⛔ 读不出不等于"没调用"：必须把反查覆盖标**未完成**，并逐条列失败路径（有界展示）。
        print("  [warn] 反查覆盖**未完成**：%d 个文件读不出（`m?xwl=` 是否在里面本工具看不到）——"
              % info["n_failed"])
        for _rel, _why in info["failed"][:10]:
            print("        · %s：%s" % (_rel, _why))
        if len(info["failed"]) > 10:
            print("        ...（另有 %d 个读取失败）" % (len(info["failed"]) - 10))
    # ---- ② 载入侧“未纳入核对”汇总行（最后一行）----
    # 节点级：本页 `store` 里带 `url` 的节点，按“能否在本根解析到文件”分两类。
    # ⚠️ 更细的“同根命中 / 跨工程 / 全根不存在”三分口径需**多根**；运行时只有单根
    #    ⇒ 这里只给本根口径，细口径与量纲示例见 references/measured-data.md。
    n_hit = n_miss = n_other = 0
    for _cfg in stores:
        _url = _cfg.get("url")
        if not isinstance(_url, str):
            continue
        _tgt = _mxwl_target(_url)
        if _tgt is None:
            n_other += 1
            continue
        _fp = os.path.join(root, _tgt.replace("/", os.sep) + ".xwl")
        if os.path.exists(_fp):
            n_hit += 1
        else:
            n_miss += 1
    _n_lit_m, _n_lit_other, _n_dyn_url = _appearance_url_counts(text)
    print("  载入侧未纳入核对 —— 节点级（本页 store.url，单根口径）：同根命中 %d 处 / 本根未找到 %d 处"
          " / 非 m?xwl 的 url %d 处（跨工程 · 全根不存在的三分细口径需多根，见 references/measured-data.md）；"
          "出现级（全文 `url:` 写法）：动态写法 %d 处 / 非 m?xwl 字面量 %d 处"
          % (n_hit, n_miss, n_other, _n_dyn_url, _n_lit_other))
    return info

