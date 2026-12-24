# -*- coding: utf-8 -*-
"""beforeload 事件中的参数覆盖、别名与状态机分析。"""
from __future__ import annotations

import re

from wb_xwl.js import strip_js_comments
from wb_xwl.requests_xwl import _matching_brace

def _js_mask_strings(js: str) -> str:
    """把 JS 字符串/模板字面量内容替换为空格（保持长度），供词法定位。"""
    out = list(js)
    i, n = 0, len(js)
    while i < n:
        ch = js[i]
        if ch not in ("'", '"', "`"):
            i += 1
            continue
        quote = ch
        out[i] = " "
        i += 1
        while i < n:
            if js[i] == "\\":
                out[i] = " "
                if i + 1 < n:
                    out[i + 1] = " "
                i += 2
                continue
            if js[i] == quote:
                out[i] = " "
                i += 1
                break
            if js[i] not in "\r\n":
                out[i] = " "
            i += 1
    return "".join(out)

def _matching_paren_back(text: str, close_pos: int) -> int | None:
    """从 `text[close_pos]`（须为 `)`）向前找配对 `(`；不配平返回 None。"""
    if close_pos < 0 or close_pos >= len(text) or text[close_pos] != ")":
        return None
    depth = 0
    for i in range(close_pos, -1, -1):
        ch = text[i]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                return i
    return None

def _nested_function_bodies(masked: str) -> list[tuple[int, int]]:
    """列出未执行嵌套函数（含箭头函数）的函数体范围；IIFE 与整体包装函数除外。"""
    bodies: list[tuple[int, int]] = []
    first = len(masked) - len(masked.lstrip())
    wrapper = None
    _fn = re.match(r"function\s*([A-Za-z_$][\w$]*)?\s*\(", masked[first:])
    _anon_fn = _fn is not None and not _fn.group(1)
    if _anon_fn or re.match(r"\([^)]*\)\s*=>", masked[first:]):
        body = masked.find("{", first)
        if body >= 0:
            end = _matching_brace(masked, body)
            if end is not None and not masked[end + 1:].strip(" \t\r\n;"):
                wrapper = (body, end)

    for match in re.finditer(r"\bfunction\b", masked):
        body = masked.find("{", match.end())
        if body < 0:
            continue
        end = _matching_brace(masked, body)
        if end is None:
            continue
        if wrapper is not None and body == wrapper[0]:
            continue
        if _executed_iife(masked, end):
            continue  # 立即执行的函数体会执行，不按未执行嵌套函数处理
        bodies.append((body, end))

    for match in re.finditer(r"=>\s*\{", masked):
        body = masked.find("{", match.start())
        if body < 0:
            continue
        end = _matching_brace(masked, body)
        if end is None:
            continue
        if wrapper is not None and body == wrapper[0]:
            continue
        if _executed_iife(masked, end):
            continue
        bodies.append((body, end))
    return bodies

def _js_mask_nested_functions(masked: str) -> str:
    """屏蔽未执行的嵌套函数体；整个事件串本身就是函数表达式时保留其函数体。"""
    chars = list(masked)
    for body, end in _nested_function_bodies(masked):
        for k in range(body, end + 1):
            if chars[k] not in "\r\n":
                chars[k] = " "
    return "".join(chars)

def _nested_body_mutates_params(body: str) -> bool:
    """嵌套函数体是否可能出现对 operation.params 的改写（读取不算）。"""
    return bool(
        re.search(r"operation\s*\.\s*params\s*=(?!=|>)", body)
        or re.search(r"operation\s*\.\s*params\s*\.\s*[A-Za-z_$][\w$]*\s*"
                     r"(?:\+|-|\*|/|%|\|\||&&|\?\?)?=(?!=|>)", body)
        or re.search(r"operation\s*\.\s*params\s*\[\s*[^\]]+\]\s*"
                     r"(?:\+|-|\*|/|%|\|\||&&|\?\?)?=(?!=|>)", body)
        or re.search(r"(?:Wb|Ext)\.apply\s*\(\s*operation\s*\.\s*params\b", body)
        or re.search(r"\bdelete\s+operation\s*\.\s*params\b", body)
        or re.search(r"=\s*operation\s*\.\s*params\b(?!\s*[.\[])", body)
    )

def _nearest_open_brace(text: str, pos: int) -> int | None:
    depth = 0
    for i in range(pos - 1, -1, -1):
        ch = text[i]
        if ch == "}":
            depth += 1
        elif ch == "{":
            if depth == 0:
                return i
            depth -= 1
    return None

def _statement_condition(masked: str, pos: int) -> str | None:
    """返回包住 `pos` 的最近 `if/for/while/switch/catch/else` 条件文本。"""
    i = pos - 1
    while i >= 0 and masked[i] in " \t\r\n":
        i -= 1
    if i >= 0 and masked[i] == ")":
        open_pos = _matching_paren_back(masked, i)
        if open_pos is not None:
            pre = masked[:open_pos].rstrip()
            if re.search(r"\b(?:if|for|while|switch|catch)\s*$", pre):
                return masked[open_pos + 1:i].strip()

    block = _nearest_open_brace(masked, pos)
    if block is not None:
        pre = masked[:block].rstrip()
        if re.search(r"\belse\s*$", pre):
            return "else"
        if pre.endswith(")"):
            open_pos = _matching_paren_back(pre, len(pre) - 1)
            if open_pos is not None:
                head = pre[:open_pos].rstrip()
                if re.search(r"\b(?:if|for|while|switch|catch)\s*$", head):
                    return pre[open_pos + 1:-1].strip()

    start = max(masked.rfind(";", 0, pos), masked.rfind("{", 0, pos),
                masked.rfind("}", 0, pos))
    segment = masked[start + 1:pos].strip()
    match = re.match(r"^if\s*\((.*)\)\s*$", segment, re.S)
    if match:
        return match.group(1).strip()
    if re.match(r"^else\b", segment):
        return "else"
    return None

def _guard_never(condition: str | None) -> bool:
    """`operation.params` 在 beforeload 时已由 Store.load 置为 `{}`，假值守卫恒不执行。"""
    if not condition:
        return False
    compact = re.sub(r"\s+", "", condition)
    return compact in {
        "!operation.params",
        "operation.params==null",
        "operation.params===null",
        "operation.params==undefined",
        "operation.params===undefined",
    }

def _read_stmt_expr(js: str, i: int) -> str:
    """从 `js[i]` 读一个赋值右侧表达式：括号配平，遇顶层 `;` / `,` / `}` 停。"""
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
        elif depth == 0 and ch in ";,":
            break
        else:
            buf.append(ch)
        i += 1
    return "".join(buf)

def _split_call_args(text: str, open_pos: int) -> tuple[list[str], int | None]:
    """拆分 `text[open_pos]`（须为 `(`）起的调用实参，返回 (实参文本, 闭合 `)` 偏移)。"""
    if open_pos < 0 or open_pos >= len(text) or text[open_pos] != "(":
        return [], None
    args: list[str] = []
    start = open_pos + 1
    depth = 0
    quote = None
    i = start
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            if ch == ")" and depth == 0:
                args.append(text[start:i].strip())
                return args, i
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    return args, None

def _params_names(aliases=()) -> tuple:
    """possibly-aliased receiver names that refer to `operation`（`operation` 恒在）。"""
    return tuple(["operation"] + sorted(set(aliases) - {"operation"}))

def _params_ref_pattern(aliases=()) -> str:
    names = "|".join(re.escape(name) for name in _params_names(aliases))
    return r"(?<![.\w$])(?:%s)\s*\.\s*params\b" % names

def _is_params_ref(expr: str, aliases=()) -> bool:
    text = expr.strip().rstrip(";").strip()
    names = "|".join(re.escape(name) for name in _params_names(aliases))
    return re.fullmatch(r"(?<![.\w$])(?:%s)\s*\.\s*params" % names, text) is not None

def _collect_operation_aliases(masked: str) -> set[str]:
    """按源码顺序收集整对象接收者别名，支持括号右值与已知简单别名链。"""
    aliases: set[str] = set()
    pattern = (
        r"(?:(?:var|let|const)\s+)?(?<![.\w$])"
        r"([A-Za-z_$][\w$]*)\s*=\s*(\(*)\s*"
        r"([A-Za-z_$][\w$]*)\s*(\)*)\s*(?=[;,\n]|$)")
    for match in re.finditer(pattern, masked):
        name, opens, rhs, closes = match.groups()
        if len(opens) != len(closes) or name == rhs:
            continue
        if name != "operation":
            if rhs == "operation" or rhs in aliases:
                aliases.add(name)
            else:
                aliases.discard(name)
    return aliases

_RECEIVER_SCALAR_RE = re.compile(
    r"(?:true|false|null|undefined|NaN|[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
    r"(?:[eE][-+]?\d+)?)\Z")

def _strip_wrapping_parens(text: str) -> str:
    """去掉完整包住整个表达式的成对圆括号。"""
    text = text.strip()
    while len(text) >= 2 and text[0] == "(" and text[-1] == ")":
        depth = 0
        wrapped = False
        for index, char in enumerate(text):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    wrapped = index == len(text) - 1
                    break
            if depth < 0:
                break
        if not wrapped:
            break
        text = text[1:-1].strip()
    return text

def _skip_rhs_leading_space(masked: str, start: int) -> int:
    """跳过赋值号后的空白（含换行，右值换行书写仍属同一表达式）。"""
    pos = start
    while pos < len(masked) and masked[pos] in " \t\r\n":
        pos += 1
    return pos

def _read_receiver_rhs(masked: str, start: int) -> int:
    """返回赋值右值在 `masked` 中的结束位置（深度 0 的逗号、分号或换行）。"""
    depth = 0
    index = start
    limit = len(masked)
    while index < limit:
        char = masked[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and char in ",;\n":
            break
        index += 1
    return index

def _classify_receiver_rhs(rhs: str, state: dict) -> str:
    """把右值判定为 operation 别名、明确独立对象或来源未知。"""
    text = _strip_wrapping_parens(rhs)
    if not text:
        return "independent"
    if text[0] in "'\"`":
        return "independent"
    if text[0] in "{[":
        return "independent"
    if _RECEIVER_SCALAR_RE.match(text):
        return "independent"
    if re.fullmatch(r"[A-Za-z_$][\w$]*", text):
        if text == "operation" or state.get(text) == "operation":
            return "operation"
        if state.get(text) == "independent":
            return "independent"
    return "unknown"

def _receiver_state_events(masked: str, code: str) -> list:
    """按源码顺序给出局部接收者状态：`operation` / `independent` / `unknown`。

    `masked` 用于定位声明与赋值，`code` 用于判定右值形态（字符串仍可见）。
    无初始化的声明只在名字尚未建立状态时记为未知，后续赋值按源码顺序覆盖。
    """
    raw: list = []
    declared_init_pos: set[int] = set()
    for decl in re.finditer(r"\b(?:var|let|const)\s+", masked):
        pos = decl.end()
        while pos < len(masked):
            name_match = re.match(r"([A-Za-z_$][\w$]*)", masked[pos:])
            if name_match is None:
                break
            name = name_match.group(1)
            name_pos = pos
            pos += len(name)
            while pos < len(masked) and masked[pos] in " \t":
                pos += 1
            if (pos < len(masked) and masked[pos] == "="
                    and masked[pos:pos + 2] not in ("==", "=>")):
                rhs_start = _skip_rhs_leading_space(masked, pos + 1)
                rhs_end = _read_receiver_rhs(masked, rhs_start)
                raw.append((name_pos, name, rhs_start, rhs_end))
                declared_init_pos.add(name_pos)
                pos = rhs_end
                while pos < len(masked) and masked[pos] in " \t":
                    pos += 1
            else:
                raw.append((name_pos, name, None, None))
            if pos < len(masked) and masked[pos] == ",":
                pos += 1
                while pos < len(masked) and masked[pos] in " \t":
                    pos += 1
                continue
            break
    for match in re.finditer(
            r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*=(?!=|>)", masked):
        if match.start() in declared_init_pos:
            continue
        name = match.group(1)
        if name == "operation":
            continue
        rhs_start = _skip_rhs_leading_space(masked, match.end())
        rhs_end = _read_receiver_rhs(masked, rhs_start)
        raw.append((match.start(), name, rhs_start, rhs_end))
    state: dict = {}
    timeline: list = []
    for pos, name, rhs_start, rhs_end in sorted(raw, key=lambda item: item[0]):
        if name == "operation":
            continue
        if rhs_start is None:
            state.setdefault(name, "unknown")
        else:
            state[name] = _classify_receiver_rhs(
                code[rhs_start:rhs_end], state)
        timeline.append((pos, name, state[name]))
    return timeline

def _receiver_state_at(timeline, name: str, pos: int) -> str | None:
    """返回 `pos` 之前最近一次赋给 `name` 的状态；从未局部赋值时为 None。"""
    current = None
    for event_pos, event_name, event_state in timeline:
        if event_pos >= pos:
            break
        if event_name == name:
            current = event_state
    return current

def _uncertain_params_writes(masked: str, code: str,
                             timeline) -> list[tuple[int, str, int]]:
    """未知来源局部接收者整体改写 params 的位置（点式/括号式）。"""
    found: list[tuple[int, str, int]] = []
    patterns = (
        r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\.\s*params\s*=(?!=|>)",
        r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\[\s*(['\"])params\2\s*\]\s*=(?!=|>)",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, code):
            name = match.group(1)
            if masked[match.start()] == " ":
                continue
            if _receiver_state_at(timeline, name, match.start()) != "unknown":
                continue
            found.append((match.start(), name, match.end()))
    return sorted(set(found))

def _beforeload_status(present: set[str], unknown_keys: set[str],
                       residual_unknown: bool, key: str) -> str:
    if key in present:
        return "present"
    if key in unknown_keys or residual_unknown:
        return "unknown"
    return "absent"

def _beforeload_merge(base: tuple[set[str], set[str], bool],
                      branch: tuple[set[str], set[str], bool],
                      ) -> tuple[set[str], set[str], bool]:
    """合并“分支可能执行/不执行”两套逐键状态。"""
    base_present, base_unknown, base_residual = base
    branch_present, branch_unknown, branch_residual = branch
    present = set(base_present) & set(branch_present)
    unknown: set[str] = set()
    for key in (set(base_present) | set(branch_present)
                | set(base_unknown) | set(branch_unknown)):
        if key in present:
            continue
        if (_beforeload_status(base_present, base_unknown, base_residual, key)
                == "absent"
                and _beforeload_status(branch_present, branch_unknown,
                                       branch_residual, key) == "absent"):
            continue
        unknown.add(key)
    return present, unknown, bool(base_residual or branch_residual)

def _canon_params_brackets(code: str, aliases=()) -> str:
    """把 `operation['params']` / `op["params"]` 等长改写为 `operation.params` + 空格。"""
    names = "|".join(re.escape(name) for name in _params_names(aliases))
    pattern = re.compile(
        r"(?<![.\w$])((?:%s))\s*\[\s*(['\"])params\2\s*\]" % names)

    def _repl(match):
        base = match.group(1) + ".params"
        return base + " " * (len(match.group(0)) - len(base))

    return pattern.sub(_repl, code)

def _executed_iife(masked: str, body_end: int) -> bool:
    """函数体后直接 `(` 调用，或 `(function(){…})()` / `(()=>{…})()` 形态。"""
    tail = masked[body_end + 1:].lstrip(" \t\r\n")
    if tail.startswith("("):
        return True
    if tail.startswith(")"):
        return tail[1:].lstrip(" \t\r\n").startswith("(")
    return False

def _object_literal_keys(inner: str) -> list[str]:
    """对象字面量顶层键（支持标识符键与带引号键；跳过嵌套对象/数组/函数体）。"""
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
        prev = i - 1
        while prev >= 0 and inner[prev] in " \t\r\n":
            prev -= 1
        at_member_start = depth == 0 and (prev < 0 or inner[prev] in "{,")
        if at_member_start:
            quoted = re.match(r"(['\"])(.*?)\1\s*:", inner[i:], re.S)
            if quoted:
                keys.append(quoted.group(2))
                i += quoted.end()
                continue
            bare = re.match(r"([A-Za-z_$][\w$]*)\s*:", inner[i:])
            if bare:
                keys.append(bare.group(1))
                i += bare.end()
                continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        i += 1
    return keys

def _js_literal_keys(expr: str) -> set[str] | None:
    """对象字面量的顶层键集合；非纯字面量或含未知展开返回 None。"""
    text = expr.strip().rstrip(";").strip()
    if not text.startswith("{"):
        return None
    end = _matching_brace(text, 0)
    if end is None or text[end + 1:].strip():
        return None
    inner = text[1:end]
    if "..." in inner:
        return None
    if re.search(r"\[\s*[^\]]+\s*\]\s*:", inner):
        return None  # 计算键：键名不是静态字面量
    return set(_object_literal_keys(inner))

def _js_apply_result(expr: str, present: set[str],
                     aliases=()) -> tuple[set[str], bool] | None:
    """`Ext.apply/Wb.apply(...)` 的确定键集合与「旧键是否可能整体丢失」；非 apply 返回 None。

    apply 只写入 object：结果键集合是全部实参键的并集，实参里的未知对象只会追加
    未知键，不会删除已知键。只有结果对象本身不含 `operation.params` 时，旧键才可能
    在整体替换中丢失（此时未知实参才置 unknown）。
    """
    text = expr.strip().rstrip(";").strip()
    match = re.match(r"(?:Ext|Wb)\.apply\s*\(", text)
    if not match:
        return None
    open_pos = text.find("(", match.start())
    args, close_pos = _split_call_args(text, open_pos)
    if close_pos is None:
        return set(), True

    def _arg_keys(arg: str) -> tuple[set[str], bool]:
        literal = _js_literal_keys(arg)
        if literal is not None:
            return literal, False
        if _is_params_ref(arg, aliases):
            return set(present), False
        return set(), True

    if not args:
        return set(), True
    base, base_unknown = _arg_keys(args[0])
    keys = set(base)
    includes_old = _is_params_ref(args[0], aliases)
    has_unknown_arg = base_unknown
    for idx in (1, 2):
        if idx >= len(args):
            continue
        part, part_unknown = _arg_keys(args[idx])
        keys |= part
        has_unknown_arg = has_unknown_arg or part_unknown
        includes_old = includes_old or _is_params_ref(args[idx], aliases)
    if len(args) > 3:
        has_unknown_arg = True
    return keys, bool(has_unknown_arg and not includes_old)

def _eval_beforeload_rhs(rhs: str, present: set[str],
                         aliases=()) -> tuple[set[str], bool, str]:
    """整体赋值右侧的键集合与原因；未知时返回空集合 + unknown。"""
    literal = _js_literal_keys(rhs)
    if literal is not None:
        return set(literal), False, "整体替换 operation.params"
    if _is_params_ref(rhs, aliases):
        return set(present), False, "保留 operation.params 原键"
    if re.match(r"^%s\s*\|\|" % _params_ref_pattern(aliases), rhs):
        return set(present), False, "保留 operation.params 原键（假值回退不执行）"
    applied = _js_apply_result(rhs, present, aliases)
    if applied is not None:
        keys, unknown = applied
        return set(keys), unknown, "按 Ext.apply 方向合并 operation.params"
    return set(), True, "动态整体赋值 operation.params"

def _whole_object_use_mutates(masked: str, start: int, end: int) -> bool:
    """判断整对象 `operation.params` 是否被别名保存或传给未建语义的辅助函数。"""
    before = masked[:start].rstrip()
    after = masked[end:].lstrip()
    if not after:
        return False
    prev = before[-1:] if before else ""
    nxt = after[:1]
    if prev == "=" and nxt in ";,)":
        if len(before) >= 2 and before[-2] in "=!<>":
            return False
        return True
    if prev in "(," and nxt in "),;":
        match = re.search(r"([A-Za-z_$][\w$]*)\s*\($", before)
        if match and match.group(1) in {"if", "while", "switch", "for", "catch", "with"}:
            return False
        return True
    return False

def _covering_apply_call(masked: str, code: str, pos: int):
    """返回包住 `pos` 的最近 `Ext.apply/Wb.apply(...)`：`(起点, 实参, 闭合括号)`。"""
    last = None
    for cand in re.finditer(r"(?<![.\w$])(?:Ext|Wb)\.apply\s*\(", masked[:pos]):
        last = cand
    if last is None:
        return None
    open_pos = masked.find("(", last.start())
    args, close_pos = _split_call_args(code, open_pos)
    if close_pos is None or close_pos < pos:
        return None
    return last.start(), args, close_pos

def _beforeload_param_effect(js: str, initial: set[str]) -> tuple[set[str], set[str], bool, list[str]]:
    """按源码顺序计算直属 beforeload 后的逐键状态。

    返回 `(确定保留的键, 确定未核对的键, 其余键是否未知, 原因)`：
    不在前两项的键，第三项为假时是确定缺失，为真时是未核对。
    `initial` 是事件前由 store 静态 params、调用 params 与 out 已证明的键。
    """
    code = strip_js_comments(js or "")
    aliases = _collect_operation_aliases(_js_mask_strings(code))
    code = _canon_params_brackets(code, aliases)
    strings_masked = _js_mask_strings(code)
    nested_mutates = any(
        _nested_body_mutates_params(strings_masked[start:end + 1])
        for start, end in _nested_function_bodies(strings_masked))
    masked = _js_mask_nested_functions(strings_masked)
    timeline = _receiver_state_events(masked, _js_mask_nested_functions(code))
    present = set(initial)
    unknown_keys: set[str] = set()
    residual_unknown = False
    notes: list[str] = []
    skip_until = -1
    events: list[tuple[int, str, object]] = [
        (match.start(), "ref", match)
        for match in re.finditer(_params_ref_pattern(aliases), masked)
    ]
    events += [(pos, "uncertain", (name, rhs_start))
               for pos, name, rhs_start in _uncertain_params_writes(
                   masked, _js_mask_nested_functions(code), timeline)]
    events.sort(key=lambda item: item[0])

    for pos, kind, payload in events:
        if pos < skip_until:
            continue
        if kind == "uncertain":
            name, rhs_start = payload
            rhs = _read_stmt_expr(code, rhs_start).strip()
            present = set()
            unknown_keys = set()
            residual_unknown = True
            notes.append(
                "直属 beforeload 对未识别接收者 %s 整体改写 params，键集合未核对"
                % name)
            skip_until = rhs_start + len(rhs)
            continue
        match = payload
        receiver_match = re.match(
            r"([A-Za-z_$][\w$]*)\s*\.\s*params\b", masked[pos:])
        receiver = receiver_match.group(1) if receiver_match else "operation"
        if receiver != "operation":
            receiver_state = _receiver_state_at(timeline, receiver, pos)
            if receiver_state != "operation":
                if receiver_state == "unknown":
                    present = set()
                    unknown_keys = set()
                    residual_unknown = True
                    notes.append(
                        "直属 beforeload 出现未识别接收者 %s 的 params 引用，"
                        "键集合未核对" % receiver)
                continue
        rest = masked[match.end():]
        rest_code = code[match.end():]

        # delete operation.params.K / operation.params['K']：确定性移除
        if re.search(r"\bdelete\s*$", masked[:pos]):
            condition = _statement_condition(masked, pos)
            del_dot = re.match(r"\s*\.\s*([A-Za-z_$][\w$]*)", rest)
            del_bracket = re.match(r"\s*\[\s*(['\"])(.*?)\1\s*\]", rest_code, re.S)
            del_key = del_dot.group(1) if del_dot else (del_bracket.group(2) if del_bracket else None)
            if del_key is None:
                # 动态 delete 只能删除键，不能新增；已存在的键都可能被删。
                unknown_keys |= present
                present = set()
                notes.append("直属 beforeload 的动态 delete，键集合未核对")
            elif condition is not None and not _guard_never(condition):
                present, unknown_keys, residual_unknown = _beforeload_merge(
                    (present, unknown_keys, residual_unknown),
                    (present - {del_key}, unknown_keys - {del_key},
                     residual_unknown))
                notes.append("直属 beforeload 的条件删除固定键 %s，未核对" % del_key)
            else:
                present.discard(del_key)
                unknown_keys.discard(del_key)
                notes.append("直属 beforeload 删除固定键 %s" % del_key)
            semi = masked.find(";", match.end())
            skip_until = semi + 1 if semi >= 0 else len(masked)
            continue

        # 独立调用 Wb.apply(operation.params, ...) / Ext.apply(...)：
        # 只有第一实参是 params 时才原地合并；结果丢弃的 `Ext.apply({}, ...)` 不改键。
        covering = _covering_apply_call(masked, code, pos)
        if covering is not None:
            _call_start, args, close_pos = covering
            if close_pos is None:
                present = set()
                unknown_keys = set()
                residual_unknown = True
                notes.append("直属 beforeload 的 Ext.apply 调用不完整，键集合未核对")
                continue
            condition = _statement_condition(masked, pos)
            if condition is not None and _guard_never(condition):
                notes.append("直属 beforeload 的 !operation.params 守卫分支不执行")
            else:
                target_is_params = bool(args) and _is_params_ref(args[0], aliases)
                if target_is_params:
                    new_present = set(present)
                    unknown_arg = False
                    for idx in (1, 2):
                        if idx >= len(args):
                            continue
                        literal = _js_literal_keys(args[idx])
                        if literal is not None:
                            new_present |= literal
                        elif _is_params_ref(args[idx], aliases):
                            continue
                        else:
                            # apply 只追加/覆盖键，不删除已有键；未知实参追加的键未核对。
                            unknown_arg = True
                    applied = (new_present, unknown_keys - new_present,
                               residual_unknown or unknown_arg)
                    if condition is not None:
                        present, unknown_keys, residual_unknown = _beforeload_merge(
                            (present, unknown_keys, residual_unknown), applied)
                        notes.append("直属 beforeload 的条件 Ext.apply 合并，键集合未核对")
                    else:
                        present, unknown_keys, residual_unknown = applied
                        notes.append("直属 beforeload 按 Ext.apply 方向合并固定键")
                        if unknown_arg:
                            notes.append("直属 beforeload 的未知实参只追加未知键，已有键保留")
                else:
                    notes.append("直属 beforeload 的 Ext.apply 结果未写回 operation.params")
            skip_until = close_pos + 1
            continue

        # 整体赋值 operation.params = ...
        assign = re.match(r"\s*=(?!=|>)", rest)
        if assign:
            rhs_start = match.end() + assign.end()
            rhs = _read_stmt_expr(code, rhs_start).strip()
            condition = _statement_condition(masked, pos)
            if condition is not None and _guard_never(condition):
                notes.append("直属 beforeload 的 !operation.params 守卫分支不执行")
                skip_until = rhs_start + len(rhs)
                continue
            new_present, rhs_unknown, reason = _eval_beforeload_rhs(rhs, present, aliases)
            if reason.startswith("整体替换"):
                applied = (set(new_present), set(), False)
            elif reason.startswith("保留 operation.params 原键"):
                applied = (set(present), set(unknown_keys), residual_unknown)
            elif reason.startswith("按 Ext.apply"):
                applied = (set(new_present), set(unknown_keys) - set(new_present),
                           residual_unknown or rhs_unknown)
            else:
                applied = (set(), set(), True)
            if condition is not None:
                present, unknown_keys, residual_unknown = _beforeload_merge(
                    (present, unknown_keys, residual_unknown), applied)
                notes.append("直属 beforeload 的条件整体/动态赋值，键集合未核对")
            else:
                present, unknown_keys, residual_unknown = applied
                notes.append("直属 beforeload %s" % reason)
            skip_until = rhs_start + len(rhs)
            continue

        # 固定键：operation.params.K = ... / operation.params['K'] = ...
        dot_key = re.match(
            r"\s*\.\s*([A-Za-z_$][\w$]*)\s*(?:\+|-|\*|/|%|\|\||&&|\?\?)?=(?!=|>)", rest)
        if dot_key:
            key = dot_key.group(1)
            condition = _statement_condition(masked, pos)
            if condition is not None and _guard_never(condition):
                notes.append("直属 beforeload 的 !operation.params 守卫分支不执行")
            elif condition is not None:
                present, unknown_keys, residual_unknown = _beforeload_merge(
                    (present, unknown_keys, residual_unknown),
                    (present | {key}, unknown_keys - {key}, residual_unknown))
                notes.append("直属 beforeload 的条件固定键 %s，未核对" % key)
            else:
                present.add(key)
                unknown_keys.discard(key)
                notes.append("直属 beforeload 追加固定键 %s" % key)
            rhs_start = match.end() + dot_key.end()
            rhs = _read_stmt_expr(code, rhs_start).strip()
            skip_until = rhs_start + len(rhs)
            continue

        bracket_key = re.match(
            r"\s*\[\s*(['\"])(.*?)\1\s*\]\s*(?:\+|-|\*|/|%|\|\||&&|\?\?)?=(?!=|>)",
            rest_code, re.S)
        if bracket_key:
            key = bracket_key.group(2)
            condition = _statement_condition(masked, pos)
            if condition is not None and _guard_never(condition):
                notes.append("直属 beforeload 的 !operation.params 守卫分支不执行")
            elif condition is not None:
                present, unknown_keys, residual_unknown = _beforeload_merge(
                    (present, unknown_keys, residual_unknown),
                    (present | {key}, unknown_keys - {key}, residual_unknown))
                notes.append("直属 beforeload 的条件固定键 %s，未核对" % key)
            else:
                present.add(key)
                unknown_keys.discard(key)
                notes.append("直属 beforeload 追加固定键 %s" % key)
            rhs_start = match.end() + bracket_key.end()
            rhs = _read_stmt_expr(code, rhs_start).strip()
            skip_until = rhs_start + len(rhs)
            continue

        dynamic_key = re.match(r"\s*\[\s*[^'\"\]]+\s*\]\s*=(?!=|>)", rest)
        if dynamic_key:
            # 动态键赋值只能新增/覆盖键，不能删除已有键。
            residual_unknown = True
            notes.append("直属 beforeload 的动态键赋值，键集合未核对")
            rhs_start = match.end() + dynamic_key.end()
            rhs = _read_stmt_expr(code, rhs_start).strip()
            skip_until = rhs_start + len(rhs)
            continue

        compound = re.match(r"\s*(?:\+|-|\*|/|%|\|\||&&|\?\?)=(?!=|>)", rest)
        if compound:
            present = set()
            unknown_keys = set()
            residual_unknown = True
            notes.append("直属 beforeload 对 operation.params 的整体复合赋值，键集合未核对")
            continue

        if _whole_object_use_mutates(masked, pos, match.end()):
            present = set()
            unknown_keys = set()
            residual_unknown = True
            notes.append("直属 beforeload 将 operation.params 传给未建语义的辅助函数/别名，键集合未核对")

    # 去重但保持首次出现顺序
    seen: set[str] = set()
    unique_notes = [note for note in notes if not (note in seen or seen.add(note))]
    if nested_mutates:
        present = set()
        unknown_keys = set()
        residual_unknown = True
        unique_notes.append("直属 beforeload 的嵌套函数可能改写 operation.params，键集合未核对")
    return present, unknown_keys, residual_unknown, unique_notes

