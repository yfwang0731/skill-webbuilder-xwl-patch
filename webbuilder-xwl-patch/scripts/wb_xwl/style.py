# -*- coding: utf-8 -*-
"""JS/SQL 可读性扫描、基线比较与写前可读性门禁。"""
from __future__ import annotations

import re

from wb_xwl.controls import _registry_configs
from wb_xwl.sqlrefs import strip_sql_comments
from wb_xwl.tree import _fmt_keypath, _iter_controls, _iter_events

def _style_tokens(code):
    """Return significant tokens with source offsets and balanced group links."""
    tokens, links, stack = [], {}, []
    expression_operators = set(
        "+ - * / % ** & | ^ ~ < > <= >= << >> >>> == === != !== = ! ? : , ; ( [ { "
        "+= -= *= /= %= **= &= |= ^= <<= >>= >>>= && || ?? &&= ||= ??= => ...".split()
    )
    operators = sorted(expression_operators | {"++", "--"}, key=lambda token: (-len(token), token))
    alternatives = "|".join(re.escape(token) for token in operators)
    pattern = re.compile(r"\s+|//[^\n]*|/\*|[A-Za-z_$][\w$]*|\d+(?:\.\d+)?|" + alternatives + r"|.", re.S)

    def quoted(pos):
        delimiter = code[pos]
        pos += 1
        while pos < len(code):
            char = code[pos]
            if char == "\\":
                pos += 2
                continue
            if char == delimiter:
                return pos + 1
            if delimiter == "\x60" and code.startswith("${", pos):
                pos = template_expression(pos + 2)
                continue
            if delimiter != "\x60" and char in "\r\n":
                break
            pos += 1
        raise ValueError("unterminated literal")

    def template_expression(pos):
        depth = 1
        previous = "{"
        while pos < len(code):
            token, end = read(pos, previous)
            if token == "{":
                depth += 1
            elif token == "}":
                depth -= 1
                if depth == 0:
                    return end
            if token:
                previous = token
            pos = end
        raise ValueError("unterminated interpolation")

    regex_prefix = expression_operators | {
        "", "return", "throw", "case", "delete", "void", "typeof", "in", "instanceof",
        "new", "else", "do", "of", "yield", "await",
    }

    def read(pos, previous):
        m = pattern.match(code, pos)
        token, end = m[0], m.end()
        if token.isspace() or token.startswith("//"):
            return "", end
        if token == "/*":
            close = code.find("*/", end)
            if close < 0:
                raise ValueError("unterminated comment")
            return "", close + 2
        if token in ("'", '"', "\x60"):
            return "<literal>", quoted(pos)
        if token in ("/", "/=") and previous in regex_prefix:
            regex = re.match(r"/(?:\\.|\[(?:\\.|[^\\\]\r\n])*\]|[^/\\[\r\n])+/[a-z]*", code[pos:])
            if regex is None:
                raise ValueError("ambiguous slash")
            return "<literal>", pos + regex.end()
        if token in ("/", "/=") and previous in (")", "}"):
            raise ValueError("ambiguous slash")
        return token, end

    try:
        pos, previous = 0, ""
        while pos < len(code):
            token, end = read(pos, previous)
            if token:
                index = len(tokens)
                if token in ("(", "[", "{"):
                    stack.append((token, index))
                elif token in (")", "]", "}"):
                    if not stack or stack[-1][0] != {")": "(", "]": "[", "}": "{"}[token]:
                        return None
                    _, start = stack.pop()
                    links[start] = index
                tokens.append((token, pos, end))
                previous = token
            pos = end
    except (ValueError, RecursionError):
        return None
    return None if stack else (tokens, links)

_STYLE_SQL_CLAUSE = re.compile(r"\b(?:WHERE|JOIN|CASE|GROUP\s+BY|ORDER\s+BY|UNION)\b", re.I)

_STYLE_REPAIRS = {
    "single-line-multi-stmt": "将语句拆行",
    "compressed-line": "拆分压缩行",
    "single-line-complex-sql": "按 SQL 子句拆行",
    "braceless-if": "为分支添加花括号",
}

def _style_sql_clauses(code):
    clean = strip_sql_comments(code, block_spacing="space")
    keywords = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|\{[#?].*?[#?]\}", " ", clean, flags=re.S)
    return keywords, {" ".join(m.upper().split()) for m in _STYLE_SQL_CLAUSE.findall(keywords)}

def _style_scope(words, links, start, end):
    while start < end:
        yield start
        start = links.get(start, start) + 1

def _style_tag_methods(words, links):
    if not words or words[0] != "{" or links.get(0) != len(words) - 1:
        return None
    end = len(words) - 1
    index, methods = 1, []
    while index < end:
        start = index
        if (index + 2 >= end or not re.fullmatch(r"[A-Za-z_$][\w$]*|\d+|<literal>", words[index])
                or words[index + 1] != ":"):
            return None
        value = index + 2
        if words[value:value + 2] == ["function", "("]:
            body = links[value + 1] + 1
            if words[body] != "{":
                return None
            methods.append((start, body, links[body]))
            index = links[body] + 1
        else:
            if words[value] in ("+", "-"):
                value += 1
            if value >= end:
                return None
            if value not in links and not re.fullmatch(r"[A-Za-z_$][\w$]*|\d+(?:\.\d+)?|<literal>", words[value]):
                return None
            index = links.get(value, value) + 1
        if index < end:
            if words[index] != ",":
                return None
            index += 1
    return methods

def style_scan_code(code, kind, *, first_line_inline=False):
    """Return line-local style findings and a flag for uncertain syntax."""
    findings = []
    lines = code.split("\n")

    def line(pos):
        return code.count("\n", 0, pos) + 1

    def add(rule, number, fingerprint, excerpt=None):
        findings.append(dict(rule=rule, line=number, excerpt=(lines[number - 1].strip() if excerpt is None else excerpt)[:80],
                             fp=" ".join(fingerprint.split())))

    if kind == "sql":
        body = strip_sql_comments(code, block_spacing="space").strip()
        keywords, clauses = _style_sql_clauses(body)
        if ("\n" not in body and len(body) >= 160 and clauses
                and re.search(r"\bSELECT\b.*\bFROM\b", keywords, re.I | re.S)):
            layout = strip_sql_comments(code, block_spacing="lines")
            real_sql = layout.lstrip()
            first_line = layout.count("\n", 0, len(layout) - len(real_sql)) + 1
            add("single-line-complex-sql", first_line, keywords, excerpt=real_sql.split("\n", 1)[0].strip())
        return findings, False

    parsed = _style_tokens(code)
    if parsed is None:
        return findings, True
    tokens, links = parsed
    words = [token for token, _, _ in tokens]
    if not words:
        return findings, False
    numbers = [line(start) for _, start, _ in tokens]

    def fragment(indices):
        return " ".join(code[tokens[i][1]:tokens[i][2]] for i in indices)

    if kind == "tag":
        methods = _style_tag_methods(words, links)
        if methods is None:
            return findings, True
        by_line = {}
        for start, body, end in methods:
            number = numbers[start]
            by_line[number] = by_line.get(number, 0) + 1
            nested, _ = style_scan_code(code[tokens[body][2]:tokens[end][1]], "client",
                                        first_line_inline=True)
            for finding in nested:
                finding["line"] += numbers[body] - 1
                findings.append(finding)
        for number, count in by_line.items():
            if count >= 2:
                add("single-line-multi-stmt", number, fragment(i for i, n in enumerate(numbers) if n == number))
        return findings, False

    scopes = [list(_style_scope(words, links, 0, len(words)))]
    scopes.extend(list(_style_scope(words, links, start + 1, end))
                  for start, end in links.items() if words[start] == "{")
    single = "\n" not in code.strip()
    compressed = False
    if single:
        for scope in scopes:
            semi = any(words[i] == ";" for i in scope[:-1])
            blocks = sum(words[i] == "{" and i > 0 and words[i - 1] in (")", "else", "try", "finally", "do")
                         for i in scope)
            bare_block = (words[0] == "{" and links[0] == len(words) - 1
                          and scope and scope[0] == 1 and any(words[i] == ";" for i in scope))
            if semi or blocks >= 2 or bare_block:
                add("single-line-multi-stmt", numbers[0], fragment(range(len(words))))
                compressed = True
                break
    else:
        by_line = {}
        for scope in scopes:
            for i in scope:
                if words[i] == ";":
                    by_line[numbers[i]] = by_line.get(numbers[i], 0) + 1
        for number, count in sorted(by_line.items()):
            if count >= 3 and len(lines[number - 1]) >= 160:
                add("compressed-line", number, fragment(i for i, n in enumerate(numbers) if n == number))

    for i, word in enumerate(words):
        if word not in ("if", "else") or (i and words[i - 1] == "."):
            continue
        after_else = i > 0 and words[i - 1] == "else"
        body = i + 1
        if body >= len(words) or words[body] == ":":
            continue
        if word == "if":
            if words[body] != "(":
                continue
            body = links[body] + 1
        if body >= len(words) or words[body] == "{" or (word == "else" and words[body] == "if"):
            continue
        stop = body
        for j in _style_scope(words, links, body, len(words)):
            if numbers[j] != numbers[body] or words[j] in ("}", "else"):
                break
            stop = links.get(j, j)
            if words[j] == ";":
                break
        if (kind == "client" and word == "if" and not after_else and not compressed
                and words[body] in ("return", "continue", "break")
                and (not first_line_inline or numbers[i] > 1)
                and (not i or numbers[i - 1] < numbers[i])
                and words[stop] == ";" and numbers[i] == numbers[stop]
                and (stop + 1 == len(words)
                     or (numbers[stop + 1] > numbers[stop] and words[stop + 1] != "else"))):
            continue
        start = i - 1 if after_else else i
        # Fingerprint the header and the full first body line, independent of the early-return test.
        body_end = body + 1
        while body_end < len(words) and numbers[body_end] == numbers[body]:
            body_end += 1
        add("braceless-if", numbers[i], fragment(range(start, body_end)))
    return findings, False

def style_collect_fields(obj, controls_path):
    registry = (_registry_configs(controls_path) or {}) if controls_path else {}
    fields = []
    owners = {(): obj}
    for node, typ, configs, path, *_ in _iter_controls(obj):
        owners[tuple(path)] = node
        js = {"renderer", "serverScript", "handler", "validator"} | registry.get(typ, {}).get("js", set())
        for name, value in configs.items():
            if not isinstance(value, str) or not value.strip():
                continue
            if name in ("sql", "totalSql"):
                cls = "sql"
            elif name in js:
                cls = "server" if name == "serverScript" else "client"
            else:
                continue
            fields.append(dict(node=node, path=tuple(path), relative=(), section="configs",
                               field=name, value=value, cls=cls))
    for path, name, value in _iter_events(obj):
        if not value.strip():
            continue
        root = tuple(path)
        while root not in owners:
            root = root[:-1]
        fields.append(dict(node=owners[root], path=tuple(path), relative=tuple(path[len(root):]),
                           section="events", field=name, value=value,
                           cls="tag" if name == "tagEvents" else "client"))
    return fields

def _style_snapshot(obj, controls_path):
    nodes = [(node, tuple(path), cfg.get("itemId")) for node, _, cfg, path, *_ in _iter_controls(obj)]
    if obj is not None and not any(not path for _, path, _ in nodes):
        nodes.insert(0, (obj, (), None))
    return nodes, style_collect_fields(obj, controls_path)

def _style_worsened(old, new, cls):
    if len(re.sub(r"\s", "", new)) - len(re.sub(r"\s", "", old)) >= 20:
        return True
    if cls == "sql":
        return bool(_style_sql_clauses(new)[1] - _style_sql_clauses(old)[1])

    def statements(code):
        parsed = _style_tokens(code)
        if parsed is None:
            return 0
        tokens, links = parsed
        words = [word for word, _, _ in tokens]
        count, start = 0, 0
        block_heads = {"{", "if", "for", "while", "switch", "try", "do", "function", "class"}
        for i in _style_scope(words, links, 0, len(words)):
            token = words[i]
            if token == ";":
                count += 1
                start = i + 1
            elif token == "{" and words[start] in block_heads:
                after = links[i] + 1
                continuation = {"else", "catch", "finally"}
                if words[start] == "do":
                    continuation = {"while"}
                if after == len(words) or words[after] not in continuation:
                    count += 1
                    start = after
        return count + (start < len(words))

    return statements(new) > statements(old)

def _style_gate(mode, obj, controls_path, baseline=None, pairing="identity", bad_events=()):
    from collections import Counter

    if mode is None:
        return 0, []
    if mode == "off":
        return 0, ["[note] style 已按 --style-check off 跳过"]
    if obj is None:
        return 0, []
    nodes, fields = _style_snapshot(obj, controls_path)
    old_nodes, old_fields = baseline or ([], [])
    old_ids = Counter(iid for _, _, iid in old_nodes if isinstance(iid, str) and iid)
    new_ids = Counter(iid for _, _, iid in nodes if isinstance(iid, str) and iid)
    by_id = {iid: id(node) for node, _, iid in old_nodes if isinstance(iid, str) and old_ids[iid] == 1}
    by_path = {path: id(node) for node, path, _ in old_nodes}
    old_identity = {id(node) for node, _, _ in old_nodes}
    previous = {(id(f["node"]), f["relative"], f["section"], f["field"]): f["value"] for f in old_fields}
    pairs = {}
    retained = {id(node) for node, _, _ in nodes}
    claimed = {by_id[iid] for _, _, iid in nodes
               if isinstance(iid, str) and new_ids[iid] == 1 and iid in by_id}
    for node, path, iid in nodes:
        key = id(node)
        unique = isinstance(iid, str) and new_ids[iid] == 1 and iid in by_id
        if pairing == "identity" and key in old_identity:
            pairs[key] = key, False
        elif unique and (pairing == "path" or by_id[iid] not in retained):
            pairs[key] = by_id[iid], pairing == "identity"
        elif pairing == "path" and by_path.get(path) not in claimed:
            pairs[key] = by_path.get(path), False

    lines, count = [], 0
    prefix = "[FAIL]" if mode == "error" else "[warn]"
    classes = {"client": "客户端 JS", "tag": "事件对象 JS", "server": "服务端 JS", "sql": "SQL"}
    for field in fields:
        section, name, cls, value = (field[k] for k in ("section", "field", "cls", "value"))
        if section == "events" and (field["path"], name) in bad_events:
            continue
        old_key, exact_only = pairs.get(id(field["node"]), (None, False))
        old = previous.get((old_key, field["relative"], section, name))
        if value == old:
            continue
        issues, _ = style_scan_code(value, cls)
        path = _fmt_keypath(list(field["path"]) + [section, name])
        configs = field["node"].get("configs") if isinstance(field["node"], dict) else None
        iid = configs.get("itemId") if isinstance(configs, dict) else None
        if isinstance(iid, str) and iid:
            path += f" (@{iid})"
        if old is not None and not exact_only and issues:
            before, _ = style_scan_code(old, cls)
            if (any(i["rule"] in ("single-line-multi-stmt", "single-line-complex-sql") for i in before)
                    and "\n" not in old.strip() and "\n" not in value.strip()):
                if not _style_worsened(old, value, cls):
                    lines.append(f"[note] style {path} 既有单行内容微调，建议拆行")
                    continue
            else:
                remaining = Counter((issue["rule"], issue["fp"]) for issue in before)
                added = []
                for issue in issues:
                    fingerprint = issue["rule"], issue["fp"]
                    if remaining[fingerprint]:
                        remaining[fingerprint] -= 1
                    else:
                        added.append(issue)
                if len(added) != len(issues):
                    lines.append(f"[note] style {path} 保留既有可读性问题")
                issues = added
        for issue in issues:
            rule = issue["rule"]
            lines.append(f'{prefix} style({rule}) {classes[cls]} {path} L{issue["line"]} '
                         f'{issue["excerpt"]} → {_STYLE_REPAIRS[rule]}')
            count += 1
    if count:
        hint = ("--style-check warn 降级为告警" if mode == "error"
                else "--style-check error 阻止违规")
        lines.append(f"{prefix} style 汇总：净新增 {count}，可用 {hint}")
    return int(mode == "error" and count > 0), lines

