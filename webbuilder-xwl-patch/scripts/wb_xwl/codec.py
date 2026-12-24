# -*- coding: utf-8 -*-
"""WebBuilder XWL 加载、容错规范化、设计器序列化、等价比较与改写计数。"""
from __future__ import annotations

import collections
import json
import math
import os
import re

from wb_xwl.files import CRLF, XwlWriteError, decode

def loader_text(text: str) -> str:
    """复刻加载器：把「反斜杠 + 真实换行」转成「反斜杠 + 字母 n」。"""
    return re.sub(r"\\(?:\r\n|\r|\n)", r"\\n", text)

def _finite_float(s: str) -> float:
    """`json.loads` 的 `parse_float`：拒绝**溢出**成非有限值的字面量（`1e999` → `inf`）。

    `parse_constant` 只接 `NaN`/`Infinity` 这两个 **token**，接不到字面量溢出。这里与
    `_reject_nonfinite` 同族文案：不是有限浮点 ⇒ `ValueError`，否则原样返回。
    """
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("非有限数值 `%s` 不是合法 xwl（org.json 会把它当字符串，且工具写不回）" % s)
    return v

def _reject_nonfinite(name: str):
    """`json.loads` 的 `parse_constant` 回调：**拒绝** `NaN` / `Infinity` / `-Infinity`。

    Python 的 `json.loads` 默认接受这三个 token（`allow_nan=True`），而它们**不是合法 JSON**：
    工具会把 `NaN` 读成 `float nan`、再用 `repr()` 写出小写 `nan`（非法）⇒ 往返必失败；
    而框架的 `org.json` 把 `NaN` 当**字符串** `"NaN"`（`stringToValue` 只对数字/`-` 开头转数字）
    ⇒ 「工具放行、框架读到另一种类型」。故这里显式抛错，让 `check` ④ 直接判失败（假阴性转真报）。
    """
    raise ValueError("非有限数值 `%s` 不是合法 xwl（org.json 会把它当字符串，且工具写不回）" % name)

def _strip_trailing_commas(t: str) -> str:
    """删掉**字符串之外**的「尾随逗号」（`,` 之后只剩空白、再遇 `}` 或 `]`）。

    起因（为什么要对齐尾随逗号）：加载器是 org.json，它**接受** `{"a":1,}` 这种尾随逗号；
    而 Python 的 `json.loads` 会报 `Illegal trailing comma` ⇒ 若直接拿后者下结论，
    **框架明明能加载**的文件会被 ④ 判 FAIL。「工具比框架还严」会破坏 ④ 的保真承诺
    （④ 只说明解析阶段接受该文本；`patch/expand` 另需可安全整份重建，页面可用性另看结构检查和设计器验收），
    故在解析前先把这类逗号归一掉。

    字符串感知（安全边界）：逐字符扫描，用**未转义**的 `"` 翻转「在字符串内」标志、用 `\\`
    跟踪转义态，**只在字符串外**删逗号 ⇒ `{"s":"a,}"}` 里字符串内的 `,}` 原样保留、取值不变。

    已知未对齐面（本轮**只做尾随逗号**）：加载器还接受单引号键 / 未引号键 / 未引号值 / 相邻的贪婪
    `{...}{...}`（只取第一个）—— 这些**不在本函数**做，由 `loader_normalize` ＋ `loader_parse`
    处理（`check`／`params`／`dump` 共用）；⛔ 本函数只管尾随逗号，别再往里塞别的。
    而 `\\x` 非标准转义**不在任何宽容面之内**：加载器**同样拒绝** ⇒ 工具报 ④ FAIL 是正确的。
    ⚠️ **不等于全等价**：加载器比工具的宽容面更宽（键名含 `-` 的未引号键仍不认），见 `references/faq.md` ④。
    """
    out = []
    in_str = False
    esc = False
    n = len(t)
    for i, c in enumerate(t):
        if in_str:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
            out.append(c)
            continue
        if c == ",":
            j = i + 1
            while j < n and t[j] in " \t\r\n":
                j += 1
            if j < n and t[j] in "}]":
                continue            # 尾随逗号 ⇒ 丢弃（其后只剩空白 + 闭括号）
        out.append(c)
    return "".join(out)

def loader_normalize(t: str) -> str:
    """把加载器（org.json）接受、但 Python `json` 拒绝的形态归一到标准 JSON。

    四类（⛔ 不扩面）：
      · 单引号串（键 / 值）⇒ 双引号串；
      · `{` 或**对象内** `,` 之后「未加引号的标识符紧跟 `:`」⇒ 给该标识符补双引号（**键**）；
      · `:` / `[` / **数组内** `,` 之后的**未引号「值」**（裸 token）⇒ 补双引号；
      · 相邻贪婪 `{...}{...}` —— ⚠️ 本条**不在这里处理**：由 `loader_parse` 用 `raw_decode`
        量出第一个对象的右边界（加载器读到第一个闭括号就收工）。

    字符串感知：字符串内部的 `{` `}` `[` `]` `,` `:` 一律不参与判定（只在串外换引号 / 补引号）。
    ⚠️ **转义原样透传**：`\\x` 这类非标准转义**不修**，交给 `json` 判错 —— 加载器同样拒绝它，
    ⇒ ④ 该 FAIL，这一条是**故意**不宽松的。

    起因（为什么它在解析层、而不是 ④ 的私有函数）：它原名 `_check_wide_normalize`，只被 `check`
    的 ④ 调用 ⇒ 同一份文件 `check` 说"能加载"、`params`／`dump` 说"不能"（**同一事实两套结论**，
    就是本段要修的病）。提成公共层后由 `loader_parse` 统一调用，三条命令共用一份归一化
    ⇒ 结构上不可能再各说一套。
    ⛔ `patch`／`edit`／`expand` **仍走 `parse_xwl`**（`load_xwl` 的 `loader` 开关默认关）——
    把"加载器能读"的文件当成**可安全重排**的对象是另一件事，本段不做。

    ⚠️ **token 面在两处有意不对称**：
      · 键：`[A-Za-z0-9_$.]` —— ⛔ **不含 `-`**：`{ a-b: 1 }` 这类未引号键**仍判 ④ FAIL**
        （加载器接受、工具不认 = **已知能力边界**，见 `references/faq.md` ④）。⛔ 别为了让它过
        而把 `-` 加进**键**的 token 面 —— 那会把"键名拼错"变成"静默补引号"。
      · 值：`[A-Za-z_$][A-Za-z0-9_$.-]*` —— **含 `-`**（值可能是 `abc-def`）；且**必须字母/`_`/`$` 开头**
        ⇒ `85` / `-8.5` / `1e5` 这类合法 JSON 数字**不补引号**。
    裸 token 的判定与 org.json 的 `stringToValue` 对齐：`true`／`false`／`null`（精确匹配）与
    数字原样输出，其余裸 token 一律当**字符串**补引号（`truex` 也会被补 —— 与加载器一致）。
    ⚠️ 已知未覆盖：`-abc` 这种以 `-` 开头但**不是数字**的裸值不补引号（仍判错）；当前语料零实例。
    """
    out: list[str] = []
    i = 0
    n = len(t)
    in_quote = ""
    want = ""                  # "" ＝ 不期待；`key` ＝ 期待键；`val` ＝ 期待值
    stack: list[str] = []      # 容器栈（`obj` / `arr`）—— 决定 `,` 之后是键还是值
    while i < n:
        c = t[i]
        if in_quote:
            if c == "\\":
                out.append(t[i:i + 2])      # 转义对原样透传（`\x` 就此保留，交给 json 判错）
                i += 2
                continue
            if c == in_quote:
                out.append('"')
                in_quote = ""
                i += 1
                continue
            out.append('\\"' if c == '"' else c)   # 单引号串里的裸 `"` 需转义后才能放进双引号串
            i += 1
            continue
        if c == '"' or c == "'":
            in_quote = c
            out.append('"')
            i += 1
            want = ""
            continue
        if c == "{":
            out.append(c)
            stack.append("obj")
            i += 1
            want = "key"
            continue
        if c == "[":
            out.append(c)
            stack.append("arr")
            i += 1
            want = "val"
            continue
        if c == "}" or c == "]":
            if stack:
                stack.pop()
            out.append(c)
            i += 1
            want = ""
            continue
        if c == ",":
            out.append(c)
            i += 1
            # 对象里的 `,` 后面是**键**，数组里的 `,` 后面是**值** —— 靠容器栈分辨
            want = "val" if (stack and stack[-1] == "arr") else "key"
            continue
        if c == ":":
            out.append(c)
            i += 1
            want = "val"
            continue
        # ---- 裸 token（键位 / 值位，两套 token 面）----
        if want == "key" and (c.isalnum() or c in "_$."):
            j = i
            while j < n and (t[j].isalnum() or t[j] in "_$."):
                j += 1
            k = j
            while k < n and t[k] in " \t\r\n":
                k += 1
            if k < n and t[k] == ":":
                out.append('"' + t[i:j] + '"')     # 未引号键 ⇒ 补引号
            else:
                out.append(t[i:j])
            i = j
            want = ""
            continue
        if want == "val" and (c.isalnum() or c in "_$.-"):
            j = i
            while j < n and (t[j].isalnum() or t[j] in "_$.-"):
                j += 1
            tok = t[i:j]
            # ⚠️ `NaN` / `Infinity`（及 `-Infinity`，它以 `-` 开头、下面这条正则本来就不匹配）**不补引号**：
            #   它们是 `_reject_nonfinite` 专门要拒绝的非有限数值 token，属**另一条**既有判断
            #   （"工具放行、框架读到另一种类型"⇒ 假阴性转真报）。本段只补「加载器当字符串读的裸值」，
            #   ⛔ 不顺手改这条；否则 `{"a":NaN}` 会被归一成 `"NaN"`、④ 由红转绿 —— 那是**另一个决定**。
            if (tok in ("true", "false", "null", "NaN", "Infinity")
                    or re.match(r"-?\d", tok)
                    or not re.match(r"[A-Za-z_$][A-Za-z0-9_$.-]*$", tok)):
                out.append(tok)                     # 字面量 / 非有限值 / 数字 / 面外形态 ⇒ 原样
            else:
                out.append('"' + tok + '"')         # 未引号值 ⇒ 补引号（当字符串，与加载器一致）
            i = j
            want = ""
            continue
        if c not in " \t\r\n":
            want = ""
        out.append(c)
        i += 1
    return "".join(out)

def loader_parse(text: str):
    """**按加载器的宽容面**解析 xwl —— `check ④`、`params`、`dump`、上游/观测扫描及
    `edit` 写后提示共用同一套归一化与解析规则。

    与 `parse_xwl` 只差一步：解析前多跑一次 `loader_normalize`。
    ⭐ **取值一律交回 `parse_xwl`**：这里只用 `raw_decode` **量出第一个对象的右边界**
    （相邻贪婪 `{...}{...}` 时加载器读到第一个闭括号就收工），再把 `{` 起的那段前缀原文交给
    `parse_xwl` 重新解析。
    起因（不这么做会漏什么）：若在这里自己 `json.loads` 一遍，"取值"就有了**两份实现**；
    将来有人把 `parse_xwl` 收严（修 bug / 堵漏洞）时，这条宽容入口会变成**第二次机会**、
    把变异**救活** ⇒ 守卫形同虚设。故边界可以在这里量，**取值必须回落公共入口**。

    已知边界（与 ④ 的历史行为一致）：前导内容里含**未配对引号**时，归一化会被那个引号带偏
    ⇒ 仍判解析失败（加载器本身接受）—— 见 `references/faq.md` ④。
    """
    t = _strip_trailing_commas(loader_normalize(loader_text(text)))
    pos = t.find("{")
    if pos < 0:
        raise ValueError("文件里找不到 `{` —— 不是 xwl 内容（空文件或纯文本）")
    end = json.JSONDecoder(strict=False,
                           parse_constant=_reject_nonfinite,
                           parse_float=_finite_float).raw_decode(t[pos:])[1]
    return parse_xwl(t[:pos + end])

def loader_parse_or_none(text: str):
    """`loader_parse` 的**薄包装**：任何异常 ⇒ `None`（**不抛**）。

    ⚠️ 它里面**没有**解析逻辑，只是 try/except —— ⛔ 别在这里补归一化或补解析：
    两份实现一出现，就又回到"同一文件两套结论"的老路。
    `check` 为保留可诊断的宽入口异常，直接调用 `loader_parse`；本包装供只需
    "能不能读"布尔结论的调用方使用。
    """
    try:
        return loader_parse(text)
    except Exception:  # noqa: BLE001
        return None

_STRING_CONTROL_LABELS = {
    "\x00": "裸 NUL",
    "\r\n": "裸 CRLF",
    "\r": "裸 CR",
    "\n": "裸 LF",
}

_STRING_CONTROL_ACTIONS = {
    "裸 NUL": r"请改用 `\u0000` 转义",
    "裸 CR": r"请改用 `\r` 转义",
    "裸 LF": r"请删除该裸换行，或改用 `\n` 转义",
    "裸 CRLF": r"请删除该空行；若要保留换行，请在每行末写反斜杠续行",
}

class XwlBareStringControlError(ValueError):
    """可诊断的裸 CR/LF/CRLF/NUL 错误，供宽容解析回退优先保留。"""

def _preferred_parse_error(strict_error: Exception, wide_error: Exception | None) -> Exception:
    """明确裸字符诊断优先；其余错误继续使用严格入口的首个异常。"""
    if isinstance(wide_error, XwlBareStringControlError):
        return wide_error
    return strict_error

def _normalized_position(text: str, offset: int) -> tuple[int, int]:
    """返回 `loader_text` 换算后文本中的 1-based 行、列。"""
    line = 1
    column = 1
    index = 0
    while index < offset:
        if text.startswith("\r\n", index):
            line += 1
            column = 1
            index += 2
        elif text[index] in "\r\n":
            line += 1
            column = 1
            index += 1
        else:
            column += 1
            index += 1
    return line, column

def _reject_bare_string_controls(t: str, object_start: int) -> None:
    """拒绝第一个实际对象字符串内的裸 CR/LF/CRLF/NUL。

    扫描发生在 `loader_text` 把合法物理续行换算成 `\\n` 之后，且边界只取
    第一个由加载器规则读出的对象。诊断坐标以完整规范化文本为原点，避免把
    前导内容丢掉；该坐标不冒充磁盘物理行号。
    """
    if object_start < 0:
        return
    decoder = json.JSONDecoder(
        strict=False,
        parse_constant=_reject_nonfinite,
        parse_float=_finite_float,
    )
    try:
        _value, relative_end = decoder.raw_decode(t[object_start:])
    except Exception:  # noqa: BLE001
        # 既有解析错误由 json.loads 原样报告；这里只负责给可解析对象补充控制字符诊断。
        return

    in_string = False
    escaped = False
    for relative_index, char in enumerate(t[object_start:object_start + relative_end]):
        if not in_string:
            if char == '"':
                in_string = True
            continue
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"':
            in_string = False
            continue
        kind = _STRING_CONTROL_LABELS.get(char)
        if (
            char == "\r"
            and relative_index + 1 < relative_end
            and t[object_start + relative_index + 1] == "\n"
        ):
            kind = _STRING_CONTROL_LABELS["\r\n"]
        if kind is None:
            continue
        offset = object_start + relative_index
        line, column = _normalized_position(t, offset)
        raise XwlBareStringControlError(
            "字符串内出现%s（规范化坐标：续行换算后第 %d 行第 %d 列）；%s"
            % (kind, line, column, _STRING_CONTROL_ACTIONS[kind])
        )

def parse_xwl(text: str):
    """按加载器规则解析 xwl，并拒绝第一个实际对象字符串内的裸 CR/LF/NUL。

    注意 `strict=False`：加载器用的是 org.json，它**允许字符串里出现裸控制字符**
    中的 Tab，而 Python 的 `json` 默认会报 `Invalid control character`。Java
    边界实测同时确认裸 CR、LF、NUL 会被 org.json 拒绝，故 `parse_xwl` 在解析前
    于公共取值层显式拒绝这三类；合法物理续行先由 `loader_text` 换算，不误拒。

    另注意 `_strip_trailing_commas`：org.json 还**接受尾随逗号**（`{"a":1,}`），
    解析前先按「字符串感知」规则归一掉它，使 ④ 与加载器的宽容面一致（详见该函数）。
    """
    t = _strip_trailing_commas(loader_text(text))
    i = t.find("{")
    if i < 0:
        raise ValueError("文件里找不到 `{` —— 不是 xwl 内容（空文件或纯文本）")
    # ④ 对齐加载器宽容面：org.json 接受尾随逗号 ⇒ 解析前先归一（只删字符串外的尾随逗号）。
    _reject_bare_string_controls(t, i)
    return json.loads(t[i:], strict=False,
                      parse_constant=_reject_nonfinite,
                      parse_float=_finite_float)

_CTRL = {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}

def _quote(s: str) -> str:
    """复刻 org.json 的 quote。

    四条容易被忽略的规则：
      1. 只转义 `"`、`\\` 与 <0x20 的控制符；**非 ASCII 原样保留**（中文不转成 \\uXXXX）。
      2. `</`（斜杠紧跟左尖括号之后）会写成 `\\/` —— org.json 防 `</script>` 的经典行为。
      3. 其余 `/` 不转义。
      4. **孤立代理项（U+D800–U+DFFF）转成 `\\uXXXX`**（见下方注释）。
    """
    out = ['"']
    prev = ""
    for ch in s:
        if ch in ('"', "\\"):
            out.append("\\" + ch)
        elif ch == "/":
            out.append("\\/" if prev == "<" else "/")
        elif ch in _CTRL:
            out.append(_CTRL[ch])
        elif ord(ch) < 0x20 or 0xD800 <= ord(ch) <= 0xDFFF:
            # 孤立代理项：Python 3 的 str 里 astral 字符（如 emoji）**就是一个字符**，
            # 不会拆成代理对 ⇒ 值里出现 U+D800–U+DFFF 必然是**未配对**的。
            # 原样输出的话任何 .encode("utf-8") 都会抛 UnicodeEncodeError；
            # 实测 `patch` 会在打印字节数时就冒 traceback（rc=1，违反 4.1 的承诺）。
            # 转义成 \uXXXX 后：JSON 合法、能被加载器原样读回、语义等价比对仍成立。
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
        prev = ch
    out.append('"')
    return "".join(out)

def _number(v) -> str:
    """复刻 org.json 的 numberToString —— **但整数值浮点保真写出 `.0`**。

    与老版 org.json 的唯一差异：它把 `1.0` 写成 `1`（走 longValue），那会让
    `equivalent(parse_xwl(dumps(obj)), obj)` 判**不一致**（写回后值类型从 float 漂成 int）。
    本工具改为**保留 float 的 `.0`**（含 `0.0` / `2.0` …），让往返等价成立 —— 真实工程里
    **整数值浮点 0 例**（全量 24933 文件零例外），所以改动对外无副作用。
    解析侧拒 token 与溢出；序列化侧再兜一次（防绕过解析的对象）。
    """
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float) and not math.isfinite(v):
        raise XwlWriteError("非有限数值不能写入 xwl：%r" % (v,))
    if isinstance(v, float) and v == 0 and str(v).startswith("-"):
        # 负零：**保留 `-0.0`**（不可折叠成 `-0`/`0`）。虽与下面的 float 分支同效，
        # 但单列出来是为了钉住这条"不可折叠"的语义（与 `0.0` 保真写出的情形同型参照）。
        return "-0.0"
    if isinstance(v, float):
        # repr(float) 天然给出最短的、能唯一读回该值的十进制写法（`1.0` → `"1.0"`、
        # `0.25` → `"0.25"`、`1e20` → `"1e+20"`）；**不再 rstrip 掉 `.0`** —— 那正是**整数值浮点丢掉 `.0`** 的病灶。
        return repr(v)
    return repr(v)

def _value_to_string(v, f: int, ind: int) -> str:
    if isinstance(v, dict):
        return _obj_to_string(v, f, ind)
    if isinstance(v, list):
        return _arr_to_string(v, f, ind)
    if v is None:
        return "null"
    if isinstance(v, (bool, int, float)):
        return _number(v)
    if isinstance(v, str):
        return _quote(v)
    return _quote(str(v))

def _obj_to_string(o, f: int, ind: int) -> str:
    if not o:
        return "{}"
    # 只有一个键 → 不换行；且传 ind（不是 newind），与老版 org.json 一致
    if len(o) == 1:
        k, v = next(iter(o.items()))
        return "{" + _quote(str(k)) + ": " + _value_to_string(v, f, ind) + "}"
    newind = ind + f
    sb = "{"
    for k, v in o.items():
        if len(sb) > 1:
            sb += ","
        sb += "\n" + " " * newind + _quote(str(k)) + ": " + _value_to_string(v, f, newind)
    sb += "\n" + " " * ind
    return sb + "}"

def _arr_to_string(a, f: int, ind: int) -> str:
    if not a:
        return "[]"
    if len(a) == 1:
        return "[" + _value_to_string(a[0], f, ind) + "]"
    newind = ind + f
    sb = "["
    for i, x in enumerate(a):
        if i > 0:
            sb += ","
        sb += "\n" + " " * newind + _value_to_string(x, f, newind)
    sb += "\n" + " " * ind
    return sb + "]"

_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"')

def _reline_string_token(tok: str, eol: str) -> str:
    """把字符串 token 里的 `\\n` 转义换成「反斜杠 + 换行」，其余转义原样保留。

    逐转义对扫描 —— 直接对整段文本 replace 会误伤 `\\\\n`（值是字面反斜杠 + n）。
    事实上 WebBuilder 自己就踩了这个坑（根因与后果见 SKILL.md §2.5），这里做的是**安全版**。
    """
    body = tok[1:-1]
    out = ['"']
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append("\\" + eol if nxt == "n" else c + nxt)
            i += 2
        else:
            out.append(c)
            i += 1
    out.append('"')
    return "".join(out)

def equivalent(a, b) -> bool:
    """**规范化文本**等价判据 —— 比 `==` 严，用来替掉三处写盘前的等价比对。

    为什么不能用 `==`：Python 的 `==` 把 `1`/`1.0`/`True` 视为相等、把 `0`/`-0.0` 视为相等，
    并且**完全忽略 dict 的键序** ⇒ ① 值的**类型漂移**（float↔int、bool↔int）发现不了；
    ② **键序写错发现不了** —— 而"键序与设计器一致"正是本工具的核心卖点
    （`references/anti-patterns.md` 明写"键序写错，产出即与设计器不一致"）。
    `json.dumps(..., ensure_ascii=False)` 恰好**保留键序**，且能区分 `true`/`1`、`1.0`/`1`、`-0.0`/`0`。

    实测爆炸半径 = **0**：全量 24933 个可解析文件「dump → 再解析」往返，**用 `==` 与用
    `json.dumps` 得到的结论完全一致、零例外**（`-0.0` 只出现在合成样本里）⇒ 本判据的定位是
    "**防手写 / 防外部生成**"，不是修真实工程里的现存问题。
    """
    return json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)

def dumps_designer(obj, indent_factor: int = 1, eol: str = CRLF, safe: bool = False) -> str:
    """序列化成 xwl 的多行磁盘形态，与设计器写回（`IDE.updateModule`）一致。

    eol：设计器**写在服务器上**，产物换行 = 那台服务器的 `line.separator`（Linux 上就是 LF）；
    Windows 工作区因为 git `autocrlf` 看到的是 CRLF。默认按 CRLF 输出以贴合 Windows 工作区形态，
    要还原设计器原始产物用 `eol="\\n"`。

    两个模式**语义等价**（往返解析实测全部等价），**差异只在字节形态**：
    safe=False（默认）：复刻设计器的写回规则 —— 值里那处「字面反斜杠 + n」会被改写成
      「反斜杠 + 换行」（同一段文本的另一种写法，加载器还原回同一个值）。
      产出与设计器**逐字节一致**，要提交就用它。
    safe=True：逐转义对处理，值里那处保持原样，人读更直观；但产出与设计器**不一致**。

    两个模式都**语义无损**（往返解析后键序与值都不变）；选哪个**按"给谁看"决定** ——
    要提交 / 给设计器继续编辑就用默认（产出与设计器**逐字节相同**），只想人读一遍才用 `safe=True`。
    """
    t = _value_to_string(obj, indent_factor, 0)
    if safe:
        parts: list[str] = []
        pos = 0
        for m in _STRING_RE.finditer(t):
            parts.append(t[pos:m.start()].replace("\n", eol))   # 引号外：结构换行
            parts.append(_reline_string_token(m.group(0), eol))  # 引号内：转义 \n → 反斜杠+换行
            pos = m.end()
        parts.append(t[pos:].replace("\n", eol))
        return "".join(parts)
    # 忠实复刻 IDE.updateModule 的第一步 replaceAll（正则 = 字面反斜杠 + n）
    t = re.sub(r"\\n", lambda m: "\\\n", t)
    if eol != "\n":
        t = t.replace("\n", eol)
    return t  # 设计器不加尾换行

_UESC_RE = re.compile(r"\\u[0-9a-fA-F]{4}")

def _numeric_value_tokens(text: str) -> list[str]:
    """返回有效 xwl 对象正文中的数字值 token，保留原始字面量。

    `parse_xwl` 先按加载器口径确认整份文本有效，再复用同一份
    `loader_text`／`_strip_trailing_commas` 口径读取第一个对象。第二次解码只收集
    `parse_int`／`parse_float` 回调收到的正文 token；字符串键与字符串值不进入回调，
    加载器忽略的前导文本也在对象起点之前排除。
    """
    parse_xwl(text)
    normalized = loader_text(text)
    start = normalized.find("{")
    payload = _strip_trailing_commas(normalized[start:])
    tokens: list[str] = []

    def _keep_int(token: str) -> int:
        int(token)
        tokens.append(token)
        return 0

    def _keep_float(token: str) -> float:
        value = _finite_float(token)
        tokens.append(token)
        return value

    decoder = json.JSONDecoder(
        strict=False,
        parse_constant=_reject_nonfinite,
        parse_int=_keep_int,
        parse_float=_keep_float,
    )
    decoder.raw_decode(payload)
    return tokens

def rewrite_counts(text: str, out: str) -> tuple:
    """估「重排会顺带改写」的三类**处数**：缩进 / `\\uXXXX` 转义 / 数字形态。

    只为一个目的：把「非原样排版」这句泛泛提示**具体化**（给用户一个量级），
    **不追求逐字节等价、也不进任何判定**（`equivalent` 才是判定）。三类各返回一个整数：
      · 缩进   = 两版**行首空白长度不同**的行数（按行号对齐，够用）；
      · `\\uXXXX` = 两版里 `\\uXXXX` 转义**个数之差的绝对值**（被展开或反过来收拢）；
      · 数字形态 = 两版有效对象正文里数字值 token 的**方向性多重集之差**
        （如 `1.0`→`1` 算 1 处）；字符串键/值、字符串内 SQL/JS/转义及前导文本不计。
        结果只是估算，0 仅表示本方向多重集无差异，不证明数字写法或位置未变化。
    """
    la, lb = text.splitlines(), out.splitlines()
    indent = sum(1 for x, y in zip(la, lb)
                 if (len(x) - len(x.lstrip())) != (len(y) - len(y.lstrip())))
    uesc = abs(len(_UESC_RE.findall(text)) - len(_UESC_RE.findall(out)))
    numdiff = sum((collections.Counter(_numeric_value_tokens(text))
                   - collections.Counter(_numeric_value_tokens(out))).values())
    return indent, uesc, numdiff

class XwlLoadError(Exception):
    """读文件 / 解析 xwl 失败 —— 消息面向用户，可直接打印。"""

_NOT_UTF8_HINT = ("不是 UTF-8 文本（xwl 必须是无 BOM 的 UTF-8）。**工具不猜编码** —— "
                  "猜错会写成乱码，而乱码文件本身是合法 UTF-8、会一路放行；"
                  "请另存为 UTF-8 或用 `iconv` 转换后覆盖")

def read_xwl_text(path: str):
    """**只读 + 解码**（不解析），返回 `(text, has_bom)`；失败抛 `XwlLoadError`。

    文本级 `edit` 用它 —— 它必须能处理**已经坏掉**的文件（那正是 `edit` 存在的意义），
    所以这条路径**不做解析**。
    """
    try:
        return decode(path)
    except OSError as exc:
        raise XwlLoadError("无法读取 %s：%s" % (path, exc)) from exc
    except UnicodeDecodeError as exc:
        raise XwlLoadError("%s（原始错误：%s）" % (_NOT_UTF8_HINT, exc)) from exc

def load_xwl(path: str, loader: bool = False):
    """**读 + 解码 + 解析**，返回 `(text, has_bom, obj)`；失败抛 `XwlLoadError`。

    各子命令统一走它，避免把 `FileNotFoundError` / `JSONDecodeError` 冒到顶层变成裸 Traceback。

    `loader=True` ⇒ 走**宽容面** `loader_parse`（多认单引号键／未引号键／未引号值／相邻 `{...}{...}`）。
    它用于 `params`／`dump`、`params --upstream` 与 `schema --observed` 的只读扫描，也用于
    `edit` 写后回读的能力提示；`check ④` 另有同一宽容面的独立入口。`patch`／`expand` 只借
    宽容面识别输入，随后按设计器格式拒写，不会把宽容写法整份重排。
    起因（为什么做成**显式开关**、⛔ 不做成默认）：`load_xwl` 被十几个命令共用 —— 把默认行为切到
    宽容面，等于连带把 `patch`／`edit`／`expand`／`sqlrefs`／`itemids`／`paths` 全切过去；
    而"重排/写回一个文件"与"只读地看它"是两件事：加载器能读**不等于**可以安全重排
    （缩进/转义/数字形态都可能被改写）⇒ 必须逐个命令显式开，写盘路径本段一律不开。

    ⚠️ **报错文案一般保持"第一次 `parse_xwl` 的错"**：宽容面也失败且未命中可诊断的
    裸字符串控制字符时，抛的仍是 strict 那次异常。只有宽入口产生
    `XwlBareStringControlError` 才优先保留它，否则 `dump` 会丢失裸字符类型、
    规范坐标与修复动作；其余历史错误文案保持不变。
    """
    text, has_bom = read_xwl_text(path)
    try:
        return text, has_bom, parse_xwl(text)
    except Exception as exc:  # noqa: BLE001
        if not loader:
            raise XwlLoadError("无法按加载器规则解析 %s：%s" % (os.path.basename(path), exc)) from exc
        try:
            return text, has_bom, loader_parse(text)
        except Exception as wide_exc:  # noqa: BLE001
            shown = _preferred_parse_error(exc, wide_exc)
            cause = wide_exc if shown is wide_exc else exc
            raise XwlLoadError(
                "无法按加载器规则解析 %s：%s" % (os.path.basename(path), shown)
            ) from cause

def _load_obj_quiet(file: str):
    """尽力把文件解析成对象；失败 ⇒ `None`（**静默** —— 调用方只拿它做"顺带提示"，不判对错）。

    ⚠️ 走**宽容面**（`load_xwl(..., loader=True)`）：本函数只给 `_post_check` 的 `edit` 回读用，
    而 `edit` 是**文本级**命令、合法地接受"非设计器产物"写法（单引号键等）——若这里仍用 strict，
    那些文件写入后就读不回来 ⇒ 「本次写入含 `configs` 非字符串值」那条提示会**静默消失**。
    ⛔ 它不参与任何判定（`patch`／`expand` 都显式传 `obj`，不会走到这里）。
    """
    try:
        _text, _has_bom, obj = load_xwl(file, loader=True)
        return obj
    except Exception:  # noqa: BLE001
        return None

def load_xwl_write(path: str):
    """**写盘命令**（`patch`／`expand`）的读入口：先 strict，失败才探宽容面。

    返回 `(text, has_bom, obj, wide)`：
      · `wide=False` —— `parse_xwl` 就能读（**设计器产物**形态）⇒ 与改前**完全同一条路**，
        后续重排/写回的字节一律不变；
      · `wide=True`  —— 只有 `loader_parse` 能读（用了单引号键／未引号键／未引号值／相邻 `{...}{...}`
        这类**非设计器产物**写法）⇒ 调用方**必须拒写**（见 `_reject_non_designer`）；
      · 两边都读不了 ⇒ 抛 `XwlLoadError`，**文案取 strict 那次异常**（与改前逐字一致）。

    起因（不这么做会漏什么）：`patch`／`expand` 是**整份重建**（解析 → 按设计器算法重排 → 写回）。
    若把宽容面直接接进写盘路径，对这类文件"能读"就会变成"能写" ⇒ 写回时**顺带把格式全改了**，
    `git diff` 被格式变更淹掉，真正的改动反而看不见 —— 那正是 diffguard 存在要防的那类事故。
    ⚠️ 判据**按结果**取（先 `parse_xwl` 试成功、失败才 fallback），⛔ 不用正则猜"看起来像单引号键"。
    """
    text, has_bom = read_xwl_text(path)
    try:
        return text, has_bom, parse_xwl(text), False
    except Exception as exc:  # noqa: BLE001
        try:
            obj = loader_parse(text)
        except Exception:  # noqa: BLE001
            raise XwlLoadError("无法按加载器规则解析 %s：%s" % (os.path.basename(path), exc)) from exc
        return text, has_bom, obj, True

