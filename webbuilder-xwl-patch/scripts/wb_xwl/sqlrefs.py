# -*- coding: utf-8 -*-
"""SQL 载体占位符与 setAttribute 供给分析命令。"""
from __future__ import annotations

import os
import re

from wb_xwl.codec import XwlLoadError, load_xwl
from wb_xwl.controls import _find_upward, _read_optional_json
from wb_xwl.js import strip_js_comments
from wb_xwl.tree import iter_nodes

_HASH_RE = re.compile(r"\{#([^}]{1,64})#\}")

_PARAM_RE = re.compile(r"\{\?([^}]{1,64})\?\}")

_SQLREFS_BOUNDARY_NOTE = (
    "[note] 本检查仅作文件内静态供给集合核对；不证明供给调用必经执行、消费前时序、分支或"
    "跨 module 生命周期有效。"
)

_SETATTR_METHOD = "setAttribute"

_BUILTIN_PREFIX = ("sys.", "Str.")

_SQL_TYPE_NAMES = frozenset("""
    BIT TINYINT SMALLINT INTEGER BIGINT FLOAT REAL DOUBLE NUMERIC DECIMAL CHAR VARCHAR
    LONGVARCHAR DATE TIME TIMESTAMP BINARY VARBINARY LONGVARBINARY NULL OTHER JAVA_OBJECT
    DISTINCT STRUCT ARRAY BLOB CLOB REF DATALINK BOOLEAN ROWID NCHAR NVARCHAR LONGNVARCHAR
    NCLOB SQLXML
""".split())

def builtin_prefixes(start_file: str | None = None):
    """框架内置变量前缀白名单 = `wb/system/var.json` 顶层键推导 ∪ 内置兜底。

    返回 `(前缀元组, 读失败)`：`读失败 = (路径, 原因)` 或 `None`。
    `var.json` **三分**处理：
      · **未发现**（可选资源缺席）⇒ 不算失败，只退回内置兜底；
      · **合法字典**（含空字典）⇒ 顶层键并进白名单；
      · **存在但读不出／JSON 坏／顶层不是对象** ⇒ 记录失败（由调用方报告并计入"本次核对不完整"），
        ⛔ 不静默退回内置 —— 那会把"读不到"伪装成"没这个东西"。
    """
    pref = set(_BUILTIN_PREFIX)
    fail = None
    if start_file:
        vp = _find_upward(start_file, os.path.join("system", "var.json"))
        state, data, why = _read_optional_json(vp, "var.json")
        if state == "ok":
            if isinstance(data, dict):
                pref |= {"%s." % k for k in data if isinstance(k, str) and k}
            else:
                fail = (vp, "顶层不是对象（%s）" % type(data).__name__)
        elif state == "failed":
            fail = (vp, why)
    return tuple(sorted(pref)), fail

def strip_sql_type_prefix(name: str, provided) -> str:
    """`{?timestamp.endDate?}` → `endDate`（只在确定是类型前缀时才剥）。

    三条规则都是实测定的：
    ① **只按 36 个 JDBC 类型名剥** —— 不复刻框架源码里"纯数字也算类型"那条分支；
    ② **精确匹配优先**：原名已在 `provided` 里就**不剥**（工程里确实存在带点的参数名），
       否则会出现"剥前缀反而新增 miss"；
    ③ 大小写不敏感（框架是 `equalsIgnoreCase`）。
    """
    if "." not in name or name in provided:
        return name
    head, _sep, tail = name.partition(".")
    if tail and head.upper() in _SQL_TYPE_NAMES:
        return tail
    return name

def _scan_setattr_supply(js: str) -> tuple:
    """从一段 serverScript 里识别字面量 `request.setAttribute('名', …)` 的集合项。

    返回 `(proven, possible)` —— 两个 `set[str]` 形态的集合：
      · `proven`   —— 首参是**字符串字面量**的调用名字集合；
      · `possible` —— 首参**不是字面量**（运行时才定，如 `request.setAttribute(name, …)`）⇒ 只算
                     「可能提供」，**不加入已提供集合**、不抵消外部引用（序2 用户裁定口径）。

    识别规则（四条，见 `_SETATTR_METHOD` 上方注释）：
      ① **剥注释**：先 `strip_js_comments`，注释里的调用不算供给；
      ② **只在代码层**：字符串字面量**内容**里的 `request.setAttribute(...)` 是伪调用，不算
         （词法扫描时处于引号内的文本直接跳过，不做匹配）；
      ③ **限定接收者**：只认 `request` 这一个对象的 `.setAttribute(...)`（`foo.setAttribute`、
         裸 `setAttribute(...)` 都不算）；
      ④ **允许方法与括号间空白**：`request.setAttribute ('名',…)` 也算真实调用。

    ⚠️ 这是**本文件内**集合近似：只识别代码层字面量调用，不证明调用必经执行、消费前时序、
    分支或跨 module 生命周期有效（docstring 与实现同口径，见 `cmd_sqlrefs`）。
    """
    s = strip_js_comments(js)
    proven: set = set()
    possible: set = set()
    i, n = 0, len(s)
    # 接收者前缀的匹配串：`request` ＋ 可选空白 ＋ `.` ＋ 可选空白 ＋ `setAttribute` ＋ 可选空白 ＋ `(`
    _recv_re = re.compile(r"request\s*\.\s*" + _SETATTR_METHOD + r"\s*\(")
    while i < n:
        ch = s[i]
        # 跳过字符串字面量（单／双／反引号），其中的伪调用不识别；引号内转义按 `\\x` 两字符前进。
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if s[i] == "\\":
                    i += 2
                    continue
                if s[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        m = _recv_re.match(s, i)
        if m:
            j = m.end()               # 指向 `(` 之后
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in ("'", '"'):
                # 首参是字面量 ⇒ proven（读到配对的收引号为止）
                q = s[j]
                k = j + 1
                buf = []
                while k < n:
                    if s[k] == "\\" and k + 1 < n:
                        buf.append(s[k + 1])
                        k += 2
                        continue
                    if s[k] == q:
                        break
                    buf.append(s[k])
                    k += 1
                if k < n:              # 收引号存在 ⇒ 是完整字面量
                    proven.add("".join(buf))
                    i = k + 1
                    continue
            # 首参不是字面量（变量／表达式）或字面量不完整 ⇒ 可能提供（名字未知）
            possible.add(True)
            i = m.end()
            continue
        i += 1
    return proven, possible

def cmd_sqlrefs(args) -> int:
    """按本文件内集合近似核对 SQL 引用与 serverScript 的字面量调用。

    - dataprovider.sql / totalSql 里的 `{#name#}` 只与**本文件各 module serverScript** 中字面量
      `request.setAttribute("name", …)` 的名字集合近似比对；这些调用不证明必经执行、先后、
      分支或跨 module 生命周期有效（`{#sys.*#}` / `{#Str.*#}` 是框架内置，不用提供）；
    - `{?name?}` 是绑定参数（由 Query 解析成 PreparedStatement 参数），只做清点；
    - **serverScript 里不允许出现 `{#…#}`**（ServerScript 会直接报错）。
    """
    try:
        text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2

    nodes = list(iter_nodes(obj))
    modules = [(c, p) for t, c, p in nodes if t == "module" and isinstance(c.get("serverScript"), str)]
    dprovs = [(c, p) for t, c, p in nodes if t == "dataprovider"]

    print(f"文件: {args.file}")
    print(f"  module(带 serverScript): {len(modules)}   dataprovider: {len(dprovs)}")

    problems: list[str] = []
    warnings: list[str] = []

    # serverScript 侧
    #   只把**代码层**、接收者为 `request`、首参为**字面量**的
    #   `request.setAttribute('名', …)` 收进本文件静态集合（`provided`）；首参非字面量的调用只算
    #   **可能提供**（`possible`），不进 `provided`、不抵消外部引用。注释／纯字符串里的伪调用、
    #   其他接收者的调用都**不算**供给。
    provided: set[str] = set()
    possible_supply = False
    for cfg, path in modules:
        ss = cfg["serverScript"]
        proven, possible = _scan_setattr_supply(ss)
        provided.update(proven)
        if possible:
            possible_supply = True
        # serverScript 里禁止 `{#…#}`：在**剥注释后的同一口径**上判，避免注释里写示例而误报。
        if "{" + "#" in strip_js_comments(ss):
            problems.append(
                "serverScript 里出现了 `{#…#}`（ServerScript 不支持该写法，"
                "应用 `app.get(param)`；见 controls.ServerScript 的报错原文）"
            )
        _shown = sorted(proven)
        if possible:
            _shown.append("（另有首参非字面量的 setAttribute 调用 ⇒ 仅「可能提供」）")
        print(f"  serverScript @ {'/'.join(str(x) for x in path)}: setAttribute {_shown or '（无）'}")

    # dataprovider 侧
    used: dict[str, int] = {}
    params: dict[str, int] = {}
    for cfg, path in dprovs:
        sqls = {k: cfg[k] for k in ("sql", "totalSql") if isinstance(cfg.get(k), str) and cfg.get(k).strip()}
        if not sqls:
            continue
        print(f"  dataprovider @ {'/'.join(str(x) for x in path)} (itemId={cfg.get('itemId')!r}):")
        for k, s in sqls.items():
            hs = _HASH_RE.findall(s)
            ps = _PARAM_RE.findall(s)
            for h in hs:
                used[h] = used.get(h, 0) + 1
            for p in ps:
                params[p] = params.get(p, 0) + 1
            print(f"    {k}: {len(s)} 字符, {{#…#}} {len(hs)} 处, {{?…?}} {len(ps)} 处")

    # 逐个判定 {#name#}
    # 内置前缀白名单**按本文件所在工程推导**（`wb/system/var.json` 顶层键 ∪ 内置），
    # 而不是拿硬编码的常量 —— 工程自定义命名空间也要认（见 `builtin_prefixes`）。
    # ⭐ 依赖读失败必须留缺口：`var.json` 存在却读不出/结构不合 ⇒ 本入口的「框架内置变量」判定不完整。
    prefixes, _pref_fail = builtin_prefixes(args.file)
    if _pref_fail is not None:
        print(f"  [FAIL] 读依赖失败：{_pref_fail[0]}（{_pref_fail[1]}）—— "
              "「框架内置变量」判定不完整（已按内置兜底继续，但本次核对**未完成**）")
    missing = []
    for name, cnt in sorted(used.items(), key=lambda kv: -kv[1]):
        if name in provided:
            # 输出保留既有稳定文案；其含义是本文件静态集合中命中了该名字，不是运行时证明。
            print(f"  [ok]   {{#{name}#}} × {cnt}  ← serverScript 已提供")
        elif name.startswith(prefixes):
            print(f"  [ok]   {{#{name}#}} × {cnt}  ← 框架内置变量")
        elif "." in name:
            # 带点疑似内置：保持原告警分支，**不升级为 missing**（序2 用户裁定：只修供给证据，
            # 不扩展原应要求供给的名称集合）。
            warnings.append(f"{{#{name}#}} × {cnt} 未在 serverScript 里设置，名字带点（疑似内置变量，请确认）")
        else:
            missing.append(f"{{#{name}#}} × {cnt} 在 dataprovider.sql 里使用，但 serverScript 没有 setAttribute(\"{name}\", …)")

    # 序2：可能供给只列提示、不抵消缺供给（本身不改 rc）。
    if possible_supply:
        warnings.append("serverScript 存在首参非字面量的 `request.setAttribute(…)` 调用 ⇒ 仅「可能提供」，"
                        "不计入已证明供给（不抵消任何引用）")

    for w in warnings:
        print(f"  [warn] {w}")
    for m in missing:
        print(f"  [FAIL] {m}")

    if params:
        top = ", ".join(f"{k}({v})" for k, v in sorted(params.items(), key=lambda kv: -kv[1])[:10])
        print(f"  [info] {{?param?}} 共 {len(params)} 个名字，Top: {top}")

    # 按**适用内容**判空（不是按引用数、也不是按数据库查询零行）。
    #   适用对象 = 非空的 dataprovider.sql / totalSql，或非空的 module.serverScript。
    has_target = bool(used) or bool(params) or any(
        isinstance(c.get("serverScript"), str) and c.get("serverScript").strip() for c, _p in modules
    ) or any(
        isinstance(c.get(k), str) and c.get(k).strip() for c, _p in dprovs for k in ("sql", "totalSql")
    )
    if not has_target:
        print("  [FAIL] 无适用检查内容（无 module.serverScript、也无非空 sql/totalSql）⇒ 无从检查")
        print("=== 结果: FAIL（无适用检查内容）")
        return 1

    if problems:
        # 序3：problems 必须**逐条**具体打印（不只汇总 FAIL）。
        for p in problems:
            print(f"  [FAIL] {p}")

    # 适用内容与可用诊断均已输出；在统一结果汇总前只提示一次。
    print(_SQLREFS_BOUNDARY_NOTE)

    if problems:
        print("=== 结果: FAIL")
        return 1
    if missing:
        print("=== 结果: FAIL")
        return 1
    # 依赖读失败（默认与 `--strict` 同为"不能检查完"⇒ 2）；已确认内容失败（problems/missing/无适用内容）
    #   的优先级更高，已在上面以 1 返回并已逐条列出读取失败。
    if _pref_fail is not None:
        print("=== 结果: FAIL（检查未完成：依赖读不出）")
        return 2
    print("=== 结果: OK" + ("（有警告）" if warnings else ""))
    return 0

def strip_sql_comments(sql: str, *, block_spacing="") -> str:
    """去掉 SQL 的 `--` / `#` 行注释与 `/* */` 块注释（**引号内不动**）—— SQL 注释剥离用。

    `block_spacing="space"` 用空格分隔相邻 token，`"lines"` 额外保留块注释中的换行，供诊断定位。

    ⚠️ **为什么不能直接复用 `strip_js_comments`**（SQL 注释剥离验证实测）：
      `strip_js_comments` 是**面向 JS** 的剥离器 —— 它认 `//` 行注释，**不认** SQL 的 `--` 行注释；
      而 SQL 里的 `//` **不是**注释（可能是 `'jdbc:mysql://…'` 一类串里的 `//`）⇒ 口径不对。
      实测：对 `"select a -- {?x?}\\nfrom t"`，`strip_js_comments` **原样返回**（`{?x?}` 仍在）
      ⇒ 反例不通过 ⇒ **改设计**：SQL 侧走本函数（剥 `--` / `#`），JS 侧（`serverScript`）仍走
      `strip_js_comments`。
    ⚠️ 引号保护**保留**（正例）：`'http://h/a'` 一类串里的 `//` 不被误切。
    ⚠️ **`#` 是 MySQL 行注释**（本后端确为 MySQL）—— 从 `#` 到行尾整段剥除（引号内不动）。
      ⛔ **不剥会导致误报**：`# {?x?}` 一类被注释掉的引用会残留 `{?x?}` ⇒ 被 `find_sql_refs`
      当成真实引用计入。
    ⚠️ SQL 模板定界符保护：**`{#…#}` 是模板定界符、不是注释** ⇒ 遇 `{#` 先**整块保留**（跳到配对的 `#}`）、
      再走 `#` 行注释分支。⛔ 否则 `select {#cols#} … {?real?}` 同行里的 `{?real?}` 会被吞
      ⇒ `params` 假阴性（本条修的就是「同行 `{#…#}` 在 `{?…?}` **之前**」这一形态）。
    ⚠️ 本函数**自实现** `/* */` 块注释（SQL 标准块注释、**不嵌套**）——⛔ **不再委托
      `strip_js_comments`**：那是 **JS 口径**，会把 `//` 也当行注释切掉（SQL 里 `//` 不是注释）
      ⇒ 委托等于把 JS 语义偷带进 SQL、口径不纯。
    """
    out: list[str] = []
    i, n, quote = 0, len(sql), None
    while i < n:
        ch = sql[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(sql[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "{" and i + 1 < n and sql[i + 1] == "#":
            # SQL 模板定界符保护：平台 SQL ＝ MySQL **＋ `{#…#}` 模板语法** —— 此处 `#` 是**定界符、不是注释**
            #   ⇒ 整个 `{# … #}` **原样保留**。⛔ 不保护的话 `#` 会被当行注释、**吞掉同行其后的
            #   `{?名?}`** ⇒ `params` 假阴性（漏报绑定参数）。未闭合 `{#` ⇒ 余下原样（不吞）。
            _j = sql.find("#}", i + 2)
            if _j < 0:
                out.append(sql[i:])
                break
            out.append(sql[i:_j + 2])
            i = _j + 2
            continue
        if ch == "#":
            # MySQL `#` 行注释：从 `#` 到行尾（不含换行，换行保留 ⇒ 原样交给后续按行处理）。
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            # SQL 标准块注释 `/* … */`（**不嵌套**）——自实现，与 JS 口径解耦。
            start = i
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            if block_spacing:
                out.append(" ")
                if block_spacing == "lines":
                    out.append("\n" * sql.count("\n", start, i))
            continue
        out.append(ch)
        i += 1
    return "".join(out)

