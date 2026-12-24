# -*- coding: utf-8 -*-
"""文档契约、命令样例、入口形态、版本一致性与独立契约接入。"""
from __future__ import annotations

import contextlib
import io
import os
import re
import shlex
import sys

from tests.support.runtime import (
    DEV_REPO_ROOT,
    SKILL_ROOT,
    STATE,
    gate_note as _gate_note,
)
from tests.support.guards import (
    cap as _cap,
)
from tests.runner.reporting import (
    mark_sub as _mark_sub,
)
from wb_xwl import cli as wb_cli
from wb_xwl import files as wb_files
from tests.selftest_suites.docs_common import (
    HERE,
    _doc_names,
    _fn,
    _git_scan_scope,
)

_PROMPT_CMD_RE = re.compile(
    r'^\s*(?:python3?\s+)?'
    r'(?P<path>"[^"]*xwl\.py"|\'[^\']*xwl\.py\'|(?:\$[^\s"]*|~?[^\s"]*|)[^\s"]*xwl\.py)'
    r'(?P<rest>(?:\s+.*)?)$'
)

_PROMPT_TEMPLATE_MARKS = ("…", "|")

def _prompt_cmd_strip_comment(s):
    """去掉行尾 shell 注释（`#` 前须为行首或空白；引号内的 `#` 不动）。"""
    _q = None
    for _i, _ch in enumerate(s):
        if _q:
            if _ch == _q:
                _q = None
        elif _ch in ("'", '"'):
            _q = _ch
        elif _ch == "#" and (_i == 0 or s[_i - 1].isspace()):
            return s[:_i]
    return s

def _prompt_cmd_prefix_argv(body):
    """模板记法行 ⇒ 可判定的**前缀 argv**（截到第一个模板记号前；`[` 起的可选组整段舍去）。

    ⚠️ 为什么不能直接跳过：`xwl.py check a.xwl --no-such-flag …` 这类**坏样例**一旦带 `…`
    就会被静默放行（实测：只要文档里还有别的合法样例，整体仍绿）⇒ 守卫漏检。
    截断后仍送解析器：`--no-such-flag` 不存在就会红；而 `xwl.py params <page.xwl> [--controls …]`
    截成 `params <page.xwl>` 能过 —— 两边都不冤。
    """
    _cut = len(body)
    for _t in _PROMPT_TEMPLATE_MARKS:
        _i = body.find(_t)
        if 0 <= _i < _cut:
            _cut = _i
    _out = []
    for _tok in body[:_cut].split():
        if _tok.startswith("["):
            break
        _out.append(_tok)
    return _out

def _prompt_cmd_script_path_is_placeholder(path_token):
    """脚本路径 token 是否为**尖括号占位**（`<skill根>/scripts/xwl.py` 之类 ⇒ 照抄必挂）。

    正确写法（`$SKILL_ROOT/scripts/xwl.py`、`$env:SKILL_ROOT/…`、绝对路径、相对 `scripts/xwl.py`）
    都不含 `<`／`>` ⇒ 判绿、不误报。去掉两侧引号后判断。
    """
    _pb = path_token.strip().strip("\"'")
    return ("<" in _pb) or (">" in _pb)

def _doc_prompt_cmds(root):
    """从文档围栏块里抽 `xwl.py <命令> …` 样例。

    返回 `(参与判定的 [(rel,行号,argv 文本)], 模板记法行 [(rel,行号,argv 文本)], 占位路径行 [(rel,行号,路径 token,argv 文本)])`。
    ⚠️ 占位路径行（脚本路径含 `<...>`）**单列一栏**：它们照抄必失败，先于可解析性判红。
    """
    _got, _skip, _ph = [], [], []
    for _rel in [n for n in _doc_names(root) if n != "CHANGELOG.md"]:
        try:
            with open(os.path.join(root, _rel.replace("/", os.sep)), encoding="utf-8") as _fh:
                _lines = _fh.read().splitlines()
        except OSError:
            continue
        _in = False
        _idx = 0
        while _idx < len(_lines):
            _ln = _lines[_idx]
            _no = _idx + 1
            _idx += 1
            if _ln.strip().startswith("```"):
                _in = not _in
                continue
            if not _in:
                continue
            if not _PROMPT_CMD_RE.match(_ln):
                continue
            # ⭐ 续行处理：行尾 `\` ⇒ 与后续物理行拼成**一条逻辑命令**再判
            #   （`python … patch x.xwl \` + `  --ops ops.json` 必须整体喂 argparse，
            #    否则缺 `--ops` 会被误判红 —— 这正是「续行不误报」的要求）。
            _merged = _ln
            while _merged.rstrip().endswith("\\") and _idx < len(_lines):
                _merged = _merged.rstrip()[:-1].rstrip() + " " + _lines[_idx].strip()
                _idx += 1
            _m = _PROMPT_CMD_RE.match(_merged)
            if not _m:
                continue
            _body = _prompt_cmd_strip_comment(_m.group("rest") or "").strip()
            if _body.endswith("\\"):
                _body = _body[:-1].rstrip()
            if not _body:
                continue
            _path = _m.group("path")
            if _prompt_cmd_script_path_is_placeholder(_path):
                _ph.append((_rel, _no, _path.strip().strip("\"'"), _body))
                continue
            if any(_t in _body for _t in _PROMPT_TEMPLATE_MARKS):
                _skip.append((_rel, _no, _body))
                continue
            _got.append((_rel, _no, _body))
    return _got, _skip, _ph

def _doc_prompt_cmd_probe(root):
    """判**每条文档命令样例都能被解析器接住** ⇒ `(FAIL 文案 or None, 判定条数, 模板记法条数)`。"""
    _got, _skip, _ph = _doc_prompt_cmds(root)
    if not (_got or _skip or _ph):
        return ("prompt 命令样例守卫：一条 `xwl.py <命令>` 样例都没抽到 ⇒ 本项无法判定，判红"
                "（抽取面可能已失效：围栏块标记或起头形态变了）", 0, len(_skip))
    # ⭐ 序3：**脚本路径含尖括号占位 ⇒ 照抄必失败**，先于可解析性判红（旧判据在此处是假绿）。
    if _ph:
        _pb = ["%s:%d 脚本路径「%s」含尖括号占位 —— 照抄到 shell 必失败"
               "（PowerShell 报 Invalid argument；POSIX 把 < > 当重定向）⇒ 先设 SKILL_ROOT 变量再引用，"
               "如 `python \"$SKILL_ROOT/scripts/xwl.py\" …`" % (_rel, _no, _path)
               for _rel, _no, _path, _body in _ph]
        return ("prompt 里的命令样例有 %d 条**照抄跑不通**（脚本路径是尖括号占位，不是可执行的真实路径）：%s"
                % (len(_ph), "；".join(_pb[:6])), len(_got), len(_skip))
    try:
        _ap = wb_cli.build_parser()
    except Exception as _exc:  # noqa: BLE001
        return "prompt 命令样例守卫：`build_parser()` 跑不起来：%s" % _exc, len(_got), len(_skip)
    _bad = []
    for _rel, _no, _body in _got:
        try:
            _argv = shlex.split(_body)
        except ValueError as _exc:
            _bad.append("%s:%d 「%s」引号不闭合（%s）" % (_rel, _no, _body, _exc))
            continue
        _err, _out = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stderr(_err), contextlib.redirect_stdout(_out):
                _ap.parse_args(_argv)
        except SystemExit as _exc:
            if _exc.code not in (0, None):     # `--help` 走 `SystemExit(0)`：能跑通，不算红
                _last = (_err.getvalue().strip().splitlines() or ["（解析器没给错因）"])[-1]
                _bad.append("%s:%d 「%s」⇒ %s" % (_rel, _no, _body, _last))
        except Exception as _exc:  # noqa: BLE001
            _bad.append("%s:%d 「%s」⇒ %s: %s" % (_rel, _no, _body, type(_exc).__name__, _exc))
    # ⭐ 模板记法行（`…` / `|`）**不再免检**：截断到第一个记号之前、可选组舍去后仍判一次。
    for _rel, _no, _body in _skip:
        _p_argv = _prompt_cmd_prefix_argv(_body)
        if not _p_argv:
            continue
        _p_err, _p_out = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stderr(_p_err), contextlib.redirect_stdout(_p_out):
                _ap.parse_args(_p_argv)
        except SystemExit as _exc:
            if _exc.code not in (0, None):
                _p_last = (_p_err.getvalue().strip().splitlines() or ["（解析器没给错因）"])[-1]
                _bad.append("%s:%d 「%s」⇒ 截断前缀「%s」被判 %s（模板记法**不等于**可以写错参数）"
                            % (_rel, _no, _body, " ".join(_p_argv), _p_last))
        except Exception as _exc:  # noqa: BLE001
            _bad.append("%s:%d 「%s」⇒ %s: %s" % (_rel, _no, _body, type(_exc).__name__, _exc))
    if _bad:
        return ("prompt 里的命令样例「照抄跑不通」%d/%d 条（文档写的命令必须能被 `xwl.py` 的解析器接住；"
                "改了参数 / 子命令请**同批**改文档）：%s"
                % (len(_bad), len(_got) + len(_skip), "；".join(_bad[:6])), len(_got), len(_skip))
    return None, len(_got), len(_skip)

_SRC_REF_FILES = ("scripts/xwl.py", "scripts/selftest.py")

def _src_ref_abspath(rel: str) -> str:
    """源码行号引用守卫的**按文件分别定根**：`xwl.py` 在运行面 `SKILL_ROOT/scripts/`，
    `selftest.py` 仍在开发树 `HERE`（分发目录重排后两者不同根，⛔ 不能共用一个 root）。"""
    if rel == "scripts/xwl.py":
        return os.path.join(SKILL_ROOT, "scripts", "xwl.py")
    return os.path.join(HERE, "selftest.py")

def _src_line_ref_fails(root: str) -> list[str]:
    """校验 `scripts/` 下两个文件的源码行号引用是否仍指得准（读不出 ⇒ 判红，不算「没命中」）。

    `root` 保留为签名参数（既有调用方传技能根），实际路径由 `_src_ref_abspath` **按文件**定根。
    """
    _f1 = re.compile(r"`([^`\n]{1,80})`\s*[（(]\s*`:(\d+)`")
    _f2 = re.compile(r"([A-Za-z0-9_./\\-]+\.py):(\d+)")
    _src: dict = {}
    for _r in _SRC_REF_FILES:
        try:
            with open(_src_ref_abspath(_r),
                      encoding="utf-8", newline="") as _fh:
                _src[_r] = _fh.read().splitlines()
        except OSError as _exc:
            return ["源码行号引用守卫跑不起来：读不出 %s（%s）—— 报错，不算「没命中」" % (_r, _exc)]
    _bad: list[str] = []
    for _r, _ls in _src.items():
        for _i, _l in enumerate(_ls, 1):
            # 形态①：目标文件 = 本行里该引用**之前**最近的一处 `xxx.py`；一处都没有 ⇒ 本文件（自引用）。
            for _m in _f1.finditer(_l):
                _sym, _n = _m.group(1).strip(), int(_m.group(2))
                _pre = _f2.findall(_l[:_m.start()])
                _tgt = os.path.basename(_pre[-1][0]) if _pre else os.path.basename(_r)
                _tl = _src.get("scripts/" + _tgt)
                if _tl is None:
                    continue                     # 指向本仓其它 .py ⇒ 不在扫描面，无从判定
                _win = _tl[max(0, _n - 2):_n + 1]      # 第 N 行 ±1（0 基切片）
                if _sym and not any(_sym in _x for _x in _win):
                    _seen = _tl[_n - 1] if 1 <= _n <= len(_tl) else "（行号越界）"
                    _bad.append("%s:%d 引用处 → 声称 `%s`（`:%d`），但 %s 第 %d 行是 `%.60s`，"
                                "疑已漂移，请按符号名重定位"
                                % (_r, _i, _sym, _n, _tgt, _n, _seen.strip()))
            # 形态②：`xxx.py:N` ⇒ 只挡越界（内容判不了，强判会假阳性）。
            for _m in _f2.finditer(_l):
                _tgt, _n = os.path.basename(_m.group(1)), int(_m.group(2))
                _tl = _src.get("scripts/" + _tgt)
                if _tl is None:
                    continue
                if not (1 <= _n <= len(_tl)):
                    _bad.append("%s:%d 引用处 → `%s:%d` 越界（该文件只有 %d 行）"
                                % (_r, _i, _tgt, _n, len(_tl)))
    return _bad

_ABSENT_S_PROBE = [False]

_ENTRY_SKIP = ("CHANGELOG.md",)

_ENTRY_OK_RE = re.compile(
    r"""(?:\A|[\s"'])(?:<[^>\n]*>|/|[A-Za-z]:|\$\{[^}\n]*\}|\$[A-Za-z_][A-Za-z0-9_]*(?::[A-Za-z_][A-Za-z0-9_]*)?|%[^%\n]+%)[^"\n]*?/scripts/(?:xwl|selftest)\.py""")

_ENTRY_HEAD_RE = re.compile(
    r"^\$?\s*(?:python[\d.]*|py(?:\s+-[\d.]+)?|uv\s+run(?:\s+python[\d.]*)?)\s+")

def _entry_cmds(line: str) -> list:
    """从一行里抽「以 `python` 家族命令起头的调用原文」（容忍 `$ ` 提示符、`> ` 引用块、行内反引号）。"""
    _t = line.strip()
    if _t.startswith(">"):
        _t = _t.lstrip(">").strip()
    _out = []
    if _ENTRY_HEAD_RE.match(_t):
        _out.append(_t)
    for _m in re.finditer(r"`([^`]+)`", _t):
        _c = _m.group(1).strip()
        if _ENTRY_HEAD_RE.match(_c):
            _out.append(_c)
    return _out

def _entry_prefix_missing(cmd: str) -> bool:
    """命令里的 `scripts/xwl.py` 或 `scripts/selftest.py` 是否**缺路径前缀**。

    `<…>` 占位符／Unix 绝对／盘符绝对／**变量前缀**（`$SKILL_ROOT/…`、`${SKILL_ROOT}/…`、
    `$env:SKILL_ROOT/…`、`%SKILL_ROOT%/…`）都不算缺；只有**裸相对**（无任何路径前缀）才算缺。两条脚本同一条规则。
    ⚠️ 两处归一化缺一即错：① **反斜杠视同 `/`**（Windows 写法；否则 `scripts\\xwl.py` 会被上层的
    "含 `scripts/xwl.py`"过滤整条跳过 ⇒ 判绿）；② **引号包裹必须放行**（`python "<skill根>/scripts/xwl.py"`
    正是文档教人"路径带空格就加引号"时的写法，不放行会假红）。
    """
    _c = cmd.replace("\\", "/")
    if "scripts/xwl.py" not in _c and "scripts/selftest.py" not in _c:
        return False
    return not _ENTRY_OK_RE.search(_c)

def _entry_form_problems(root: str) -> list:
    """入口形态：① `xwl.py` 两处提示的实际打印形态 ② 文档里的 `python …xwl.py` 是否都带路径前缀。"""
    _bad = []
    # ① 静态面：源码里任何 `python [-B] <前缀>scripts/xwl.py` 都必须带前缀（裸形态即旧文案回潮）
    _src_parts = []
    _wb_dir = os.path.join(SKILL_ROOT, "scripts", "wb_xwl")
    try:
        with io.open(os.path.join(SKILL_ROOT, "scripts", "xwl.py"), encoding="utf-8") as _fh:
            _src_parts.append(_fh.read())
        if os.path.isdir(_wb_dir):
            for _fn in sorted(os.listdir(_wb_dir)):
                if _fn.endswith(".py"):
                    with io.open(os.path.join(_wb_dir, _fn), encoding="utf-8") as _fh:
                        _src_parts.append(_fh.read())
        _src = "\n".join(_src_parts)
    except OSError as _exc:
        _bad.append("入口形态：读不出 scripts/xwl.py 或 wb_xwl/*.py（%s）—— 报错，不算「没命中」" % _exc)
        _src = ""
    for _m in re.finditer(r"python\s+(?:-B\s+)?(\S*?)scripts[/\\]xwl\.py", _src):
        if not _m.group(1):
            _bad.append("入口形态 scripts/xwl.py：提示文案仍写**裸相对路径**（`%s`）—— 调用方 cwd 不是"
                        " skill 根，照抄必然找不到脚本；须走 `cmd_hint()` 打成绝对路径"
                        % _m.group(0).strip()[:70])
    # ⚠️ 计数要**排除 `def cmd_hint(` 那一行**：把 `def` 也算进来时，"def ＋ 1 处调用"就能满足 `< 2`，
    #   另一处退回自拼路径不会红（实测计数 3 = 1 个 def ＋ 2 处调用）。
    _hint_calls = len([_l for _l in _src.splitlines()
                       if "cmd_hint(" in _l and not _l.lstrip().startswith("def ")])
    if _src and _hint_calls < 2:
        _bad.append("入口形态 scripts/xwl.py：`cmd_hint(` 的**调用**只有 %d 处（应为 2）—— 两处提示"
                    "（重名报告 / diffguard 重跑）必须都经它拼入口，别各拼一份" % _hint_calls)
    # ② 运行时面：`cmd_hint()` 打出来的实际形态（绝对路径 ＋ `scripts/xwl.py` 尾段 ＋ 可被 shell 切开）
    for _tail in ("itemids <file> --dups-only", "diffguard <文件>"):
        try:
            _h = wb_files.cmd_hint(_tail)
        except AttributeError as _exc:
            _bad.append("入口形态：`xwl.cmd_hint()` 不见了（%s）—— 两处提示改回自拼路径就等于把"
                        "「换 cwd 就粘不上」这个病根带回来" % _exc)
            break
        if "scripts/xwl.py" not in _h:
            _bad.append("入口形态：提示 `%s` 里没有 `scripts/xwl.py` 尾段（入口形态与文档口径脱钩）"
                        % _h[:70])
            continue
        _tok = [t for t in shlex.split(_h) if t.endswith("scripts/xwl.py")]
        if not _tok:
            _bad.append("入口形态：提示 `%s` 切不出脚本路径 —— 引号形态不可粘贴" % _h[:70])
        elif not os.path.isabs(_tok[0]):
            _bad.append("入口形态：提示里的脚本路径不是绝对路径（%s）" % _tok[0])
        elif not os.path.exists(_tok[0]):
            _bad.append("入口形态：提示里的脚本路径在本机不存在（%s）" % _tok[0])
    # ③ 文档面：扫描面 ＝ 文档守卫的扫描面（排除 CHANGELOG）＋ examples/README.md
    _targets = [n for n in _doc_names(root) if n not in _ENTRY_SKIP]
    if "examples/README.md" not in _targets:
        _targets.append("examples/README.md")
    _cnt_all = 0
    for _rel in _targets:
        try:
            with io.open(os.path.join(root, _rel.replace("/", os.sep)), encoding="utf-8") as _fh:
                _ls = _fh.read().splitlines()
        except (OSError, UnicodeDecodeError) as _exc:
            _bad.append("入口形态：读不出 %s（%s: %s）—— 报错，不算「没命中」"
                        % (_rel, type(_exc).__name__, _exc))
            continue
        for _ln, _l in enumerate(_ls):
            for _c in _entry_cmds(_l):
                if "scripts/xwl.py" not in _c and "scripts/selftest.py" not in _c:
                    continue
                _cnt_all += 1
                # 同行 `cd <…> && python …` 的写法放行（cwd 由这一行自己给定，不是"靠环境"）。
                # ⚠️ ⛔ **不做"围栏块里有 cd 行就整块放行"**：那个豁免不校验 cd 目标，块里加一句
                #   `cd /tmp/demo` 就能把整块裸形态放过（仓内就有 `cd /tmp/flatdemo` 这种写法）。
                if re.search(r"\bcd\s+\S+\s*&&", _c):
                    continue
                if _entry_prefix_missing(_c):
                    _bad.append("入口形态 %s:%d `%s` 用了**裸相对路径** —— 调用方 cwd 多半是业务工程，"
                                "须写成 `<skill根>/scripts/xwl.py` 或绝对路径"
                                % (_rel, _ln + 1, _c[:60]))
    # 只有"**全仓一条都抽不到**"才判红：单份文件 0 条是**正常**的（把命令样例下沉到 references/
    #   是预算守卫鼓励的动作，逼每份文件必须有样例会跟它相撞）。
    if not _cnt_all:
        _bad.append("入口形态：全部 %d 份文档里一条 `python …xwl.py` 调用样例都没抽到 ⇒ 本项无法判定，"
                    "判红（抽取面可能已失效：提示符／命令头／反引号形态变了）" % len(_targets))
    return _bad

def _desc_block(fm_text: str) -> str:
    """从 frontmatter 文本里按**行**切出 `description` 折叠块（把缩进行拼起来）。

    ⚠️ 不用正则回溯：若 description 正好是 frontmatter 的**最后一个键**（后面只有 `---`），
       那种「下一行是顶格键」的模式匹配不到 ⇒ 会误报「读不出」。frontmatter 的键一律顶格，
       所以判据就是「往下收到第一个不缩进的非空行」。
    """
    _lines = fm_text.splitlines()
    for _i, _l in enumerate(_lines):
        if _l.strip().startswith("description:"):
            _got: list[str] = []
            for _nxt in _lines[_i + 1:]:
                if not _nxt.strip():
                    continue
                if _nxt[:1] in (" ", "\t"):
                    _got.append(_nxt)
                    continue
                break
            return "\n".join(_got)
    return ""

@_cap
def _docs_contract(root: str, docs: dict, doc_fail: list[str]) -> None:
    """文档契约：该有的句子在，不该有的一句都不能有（命中按**子串出现次数**算）。

    起因：施工单把这几条写成「文档里应有／不应有某句」，但自检里没有对应断言 ——
    把文档改回旧措辞，文档块照样绿，判据只活在纸面上。

    ⚠️ 命中一律用**子串计数**，不用正则判文本：`（）` `*` 这类元字符会把判据带偏。
       只有「从 frontmatter 切出 description 段」那一处用正则 —— 那是**取数**、不是判命中，
       且与既有的 frontmatter 守卫同一个模式（两处口径必须一致）。
    ⚠️ 余量与既有上限是**两条**：那条只管「不超过」，这条管「留出下次可改的空间」。
    """
    _txt = {k: "\n".join(v) for k, v in docs.items()}
    _bad: list[str] = []

    def _cnt(rel, needle):
        """这句在某个文档里出现了几次（文档没被扫到就是 0，由调用方按「必须有」判红）。"""
        return _txt.get(rel, "").count(needle)

    def _zero(rel, needle, why):
        _c = _cnt(rel, needle)
        if _c:
            _bad.append("%s 不该含「%s」（%s），实际命中 %d 次" % (rel, needle, why, _c))

    def _has(rel, needle, why):
        _c = _cnt(rel, needle)
        if _c < 1:
            _bad.append("%s 必须含「%s」（%s），实际命中 %d 次" % (rel, needle, why, _c))

    # 旧措辞清场：这些句子已被更准确的说法取代，退回旧措辞等于把结论说过头。
    _zero("SKILL.md", "拒绝写盘", "该说法已废，改成「未写入」一类的事实描述")
    _zero("references/faq.md", "框架一定能加载", "解析通过只证「能读」，不证框架一定能加载")
    _zero("references/generation.md", "一定是**外部来源**", "把来源一口咬定成外部，是过强断言")
    _zero("references/generation.md", "str() 只写一遍", "该说法已废，改成按类型分别处理")
    _zero("references/generation.md", "所有键都过它", "该说法已废，不是所有键都走同一条路")

    # 承载句不许被删：这几句都被删过一轮，删了就等于不再向读者交代。
    _has("references/generation.md", "≠ 一定是外部来源", "保留「不能一口咬定外部来源」的边界句式")
    _has("SKILL.md", "diff 只含", "改动范围承诺的承载句")
    _has("README.md", "diff 只含", "diff 最小化的承诺要在 README 也在")
    _has("README.md", "前提：候选", "候选先通过的承载句")
    _has("README.md", "能主动触发的重排", "重排可见的承载句")
    _has("SKILL.md", "node 调用失败", "事件校验失败的归类句")
    _has("SKILL.md", "操作前副本", "回退首选操作前副本")
    _has("SKILL.md", "before 快照", "回退可使用本批 before 快照")
    _has("references/generation.md", "分类型", "按类型分别处理的方案名")
    _has("references/generation.md", "cfg_str", "按类型处理的助手名")

    # 独占式表述（把能力说成只有本工具能做）本仓已裁定不用 —— 两个面都要清掉。
    # ⚠️ 这个针**拼接**出来：整词直写会把自己算进 selftest.py 的命中里（自命中）。
    _sole = "唯一能" + "主动"
    _zero("SKILL.md", _sole, "独占式表述已被裁定不用")
    _st_path = os.path.join(HERE, "selftest.py")   # 开发树自扫描（运行面无 selftest.py）
    try:
        with open(_st_path, encoding="utf-8", newline="") as _fh:
            _st_src = _fh.read()
    except OSError as _exc:
        _bad.append("scripts/selftest.py 读不出（%s）—— 报错，不算「没命中」" % _exc)
    else:
        _c = _st_src.count(_sole)
        if _c:
            _bad.append("scripts/selftest.py 不该含「%s」（独占式表述已被裁定不用），实际命中 %d 次"
                        % (_sole, _c))

    # frontmatter 两条：不超过上限 ＋ **余量**（余量这半正是本节要补的）。
    _sk = _txt.get("SKILL.md", "")
    _fm = _sk.split("---")[1] if _sk.startswith("---") else ""
    if not _fm:
        _bad.append("SKILL.md 的 frontmatter 读不出（应前后各一个 `---`）")
    elif len(_fm) > 800:
        _bad.append("SKILL.md 的 frontmatter 已 %d 字符，余量不足 100（护栏 900，要求 ≤800）"
                    % len(_fm))

    # description 段：承诺句不许进触发面，边界句与触发段必须在。
    _dsc = _desc_block(_fm)
    # 自测：description 落在 frontmatter **最后一个键**（后面只有 `---`）时也必须取得出来 ——
    #   若用「下一行是顶格键」的正则，这种形态会误报「读不出」。
    _probe_fm = "name: t\nmetadata:\n  category: x\ndescription: >-\n  第一行\n  第二行\n"
    if _desc_block(_probe_fm) != "  第一行\n  第二行":
        _bad.append("description 截段自测失败：末位键取到 %r（应为两行缩进内容）"
                    % (_desc_block(_probe_fm),))
    if not _dsc:
        _bad.append("SKILL.md 的 description 段读不出（应保持 `description: >-` 折叠块）")
    else:
        for _w in ("等价比对", "格式错误在构造上不会发生", "rc=", "diff 只含"):
            _c = _dsc.count(_w)
            if _c:
                _bad.append("SKILL.md 的 description 段不该含「%s」（承诺不进触发面），"
                            "实际命中 %d 次" % (_w, _c))
        if not ("触发场景" in _dsc or "Trigger phrases" in _dsc):
            _bad.append("SKILL.md 的 description 段必须含「触发场景」或「Trigger phrases」"
                        "（不许只剩一句身份），实际命中 0 次")
        if not ("仅适用" in _dsc or "不适用" in _dsc):
            _bad.append("SKILL.md 的 description 段必须含「仅适用」或「不适用」（边界句），"
                        "实际命中 0 次")

    if _bad:
        doc_fail.extend(_bad)
    else:
        print("[ok]  文档契约：该有的句子都在、不该有的一句没有"
              "（含 frontmatter 余量、description 的触发段与边界句）")

_VER_HEAD_RE = re.compile(r"^##\s*\[(\d+\.\d+\.\d+)\]\s*-\s*(\d{4}-\d{2}-\d{2})\s*$", re.M)

_README_PROCESS_WORDS = ("此" "前", "原" "先", "早" "先", "旧" "实现", "旧" "判据",
                         "原" "判据", "上" "一轮", "上" "一版", "当" "年", "一" "度")

_README_OUTSIDE_PREFIXES = ("release/", "plans/", "ledger/", "artifacts/")

_README_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")

def _doc_guard_version_three(root: str, md: dict) -> list:
    """版本三处机械对账：CHANGELOG 首段 ↔ `metadata.version` ↔ `update_history[0]`。

    判据（全部进 `doc_fail`，可读文案）：
      ① `update_history` 必须是非空 list、首条必须是 dict；
      ② `metadata.update_history[0].version == metadata.version`；
      ③ `CHANGELOG.md` 首个 `## [x.y.z] - YYYY-MM-DD` 段的版本 == `metadata.version`；
      ④ 该段日期 == `update_history[0].date`；
      ⑤ 结构异常（无版本段／`update_history` 非 list／首条非 dict／字段缺失或形态不对）逐项报。
    起因（不这么做会漏什么）：只改 CHANGELOG 新段标题版本、或只改 `update_history[0]` 的
    version/date 漂移时 `--only docs` 仍绿 ⇒ 版本三处缺机械臂；本守卫覆盖此面（验收 §2.4/§5-A 的注入面）。
    返回失败文案列表（空 = 通过）。
    """
    fail: list = []
    hist = md.get("update_history")
    if not isinstance(hist, list) or not hist:
        return ["版本三处：metadata.json 的 `update_history` 缺失或不是非空 list"]
    first = hist[0]
    if not isinstance(first, dict):
        return ["版本三处：metadata.json 的 `update_history[0]` 不是对象（{version,date,summary}）"]
    hver, hdate = first.get("version"), first.get("date")
    if not isinstance(hver, str) or not hver:
        fail.append("版本三处：metadata.json 的 `update_history[0].version` 缺失或不是非空字符串")
    if not isinstance(hdate, str) or not re.match(r"^\d{4}-\d{2}-\d{2}$", hdate):
        fail.append("版本三处：metadata.json 的 `update_history[0].date` 缺失或不是 YYYY-MM-DD")
    mdver = md.get("version")
    if not isinstance(mdver, str) or not mdver:
        fail.append("版本三处：metadata.json 顶层 `version` 缺失或不是非空字符串")
    elif isinstance(hver, str) and hver and mdver != hver:
        fail.append("版本三处：metadata.version=%r 与 update_history[0].version=%r 不一致"
                    % (mdver, hver))
    try:
        with io.open(os.path.join(root, "CHANGELOG.md"), "r", encoding="utf-8", newline="") as _clf:
            _cl = _clf.read()
    except (OSError, UnicodeDecodeError) as _exc:
        return fail + ["版本三处：读不出 CHANGELOG.md（%s: %s）—— 报错，不算通过"
                       % (type(_exc).__name__, _exc)]
    _m = _VER_HEAD_RE.search(_cl)
    if _m is None:
        return fail + ["版本三处：CHANGELOG.md 里找不到首个 `## [x.y.z] - YYYY-MM-DD` 版本段"]
    _cver, _cdate = _m.group(1), _m.group(2)
    if isinstance(mdver, str) and mdver and _cver != mdver:
        fail.append("版本三处：CHANGELOG 首段版本 %s 与 metadata.version %s 不一致"
                    % (_cver, mdver))
    if isinstance(hdate, str) and hdate and _cdate != hdate:
        fail.append("版本三处：CHANGELOG 首段日期 %s 与 update_history[0].date %s 不一致"
                    % (_cdate, hdate))
    return fail

def _doc_guard_root_readme() -> list:
    """仓库根 `README.md` 机械守卫（它**不在** `_check_docs` 的 `root=SKILL_ROOT` 扫描面）。

    判据（全部进 `doc_fail`，可读文案）：
      ① 文件必须存在；② 全文 `ITEM-\\d{4}` 命中 0；③ 过程词闭集命中 0；
      ④ 文档内 Markdown 相对链接的目标须是本仓库内**存在**的路径（外链不校验）；
      ⑤ 不得有指向仓外 `release/`／`plans/`／`ledger/`／`artifacts/` 的链接。
    起因（不这么做会漏什么）：根 README 只作仓库导航、易被注入计划内部编号或仓外指针，
    且它不在文档守卫扫描面 ⇒ `--only docs` 对该文件无覆盖；本守卫补此面（验收 §2.4-F/§5-C 的缺口）。
    返回失败文案列表（空 = 通过）。
    """
    fail: list = []
    repo = os.path.dirname(os.path.abspath(SKILL_ROOT))
    path = os.path.join(repo, "README.md")
    if not os.path.isfile(path):
        return ["仓库根 README：缺少 %s（技能开发仓库的导航入口）" % path]
    try:
        with io.open(path, "r", encoding="utf-8", newline="") as _rf:
            text = _rf.read()
    except (OSError, UnicodeDecodeError) as _exc:
        return ["仓库根 README：读不出（%s: %s）—— 报错，不算通过"
                % (type(_exc).__name__, _exc)]
    for _i, _l in enumerate(text.splitlines(), 1):
        if re.search(r"ITEM-\d{4}", _l):
            fail.append("仓库根 README:%d 出现计划内部编号 ITEM-XXXX：%s"
                        % (_i, _l.strip()[:60]))
        for _w in _README_PROCESS_WORDS:
            if _w in _l:
                fail.append("仓库根 README:%d 出现过程词「%s」：%s"
                            % (_i, _w, _l.strip()[:60]))
    for _m in _README_LINK_RE.finditer(text):
        _tgt = _m.group(1).strip()
        if _tgt.startswith("<") and _tgt.endswith(">"):
            _tgt = _tgt[1:-1]
        if _tgt.startswith(("http://", "https://", "mailto:", "#")):
            continue
        _path = _tgt.split("#", 1)[0]
        if not _path:
            continue
        while _path.startswith("./"):
            _path = _path[2:]
        if any(_path.startswith(_bad) for _bad in _README_OUTSIDE_PREFIXES):
            fail.append("仓库根 README：链接指向仓外对象（不随本仓库分发）：%s" % _tgt)
            continue
        try:
            _abs = os.path.abspath(os.path.join(repo, _path))
            _inside = os.path.commonpath([_abs, repo]) == repo
        except (OSError, ValueError):
            _inside = False
        if not _inside:
            fail.append("仓库根 README：链接越出仓库根：%s" % _tgt)
        elif not os.path.exists(_abs):
            fail.append("仓库根 README：链接目标不存在：%s" % _tgt)
    return fail

def _contract_scan_fails(repo_root):
    """contract_scan_regression 契约扫描/校验接入门禁（§7 / contract_gate_integration）：把「未绑定 / 漂移 / 待登记 + 4.7 十六条」并入判定。

    起因（contract_gate_integration）：独立脚本 `contract_scanner.py` / `contract_validator.py` 此前只报告不判红，
    `--require-all` 的 rc 因此不反映契约判定。本函数把两者并入 docs 块的
    `doc_fail`（进而进 rc）：任一违规即红。

    面与门控：
      - 仅当 `<repo>/skill/contracts/registry.json` 存在时执行（契约登记表不进分发包 ⇒
        隔离安装/分发解包时无此文件，属**不适用**，走 `_gate_note`，不判红）。
      - `repo_root` = `SKILL_ROOT` 的父级（扫描器/校验器按工作区根取 `skill/…`、`ledger/…`）。
    """
    # 严格按运行器所在真实开发仓根定位（兼容任意检出目录名，且绝不误读同级 skill/ 副本）
    skill_repo = str(DEV_REPO_ROOT)
    reg_path = os.path.join(skill_repo, "contracts", "registry.json")
    same_ws = os.path.normcase(os.path.realpath(os.path.join(repo_root, "skill"))) == os.path.normcase(
        os.path.realpath(skill_repo)
    )
    scan_root = repo_root if same_ws else skill_repo
    if not os.path.isfile(reg_path):
        # 若在开发源码仓内（tests/contract_validator.py 存在）却缺失 registry.json ⇒ 显式判红
        if os.path.isfile(os.path.join(skill_repo, "tests", "contract_validator.py")):
            _mark_sub(STATE["SUBCHECKS"], "git.contract_scan", "失败", "开发仓缺少 contracts/registry.json")
            return ["契约扫描：开发仓缺少 contracts/registry.json（必需输入缺失，不得静默跳过）"]
        _mark_sub(STATE["SUBCHECKS"], "git.contract_scan", "不适用", "非工作区/分发面无 contracts/registry.json")
        _gate_note("契约扫描：无 contracts/registry.json（非工作区/分发面）—— 本项不适用")
        return []
    import importlib.util as _ilu
    out = []

    def _load_mod(name, path):
        mod = sys.modules.get(name)
        if mod is None:
            spec = _ilu.spec_from_file_location(name, path)
            mod = _ilu.module_from_spec(spec)
            sys.modules[name] = mod
            spec.loader.exec_module(mod)
        return mod

    tests_dir = os.path.join(os.path.dirname(HERE), "tests")
    try:
        cs = _load_mod("xwl_contract_scanner", os.path.join(tests_dir, "contract_scanner.py"))
        _shipped, _why_git = _git_scan_scope(str(DEV_REPO_ROOT))
        if _shipped is not None:
            _mark_sub(STATE["SUBCHECKS"], "git.contract_scan", "通过", "契约扫描已取得 git 清单")
        elif STATE["REQUIRE_ALL"]:
            _mark_sub(STATE["SUBCHECKS"], "git.contract_scan", "未完成", "契约扫描取不到 git 清单，本次没扫")
        elif STATE["ALLOW_NOGIT"]:
            _mark_sub(STATE["SUBCHECKS"], "git.contract_scan", "未完成", "契约扫描按 --allow-nogit 降级（取不到 git 清单），本次没扫")
        else:
            _mark_sub(STATE["SUBCHECKS"], "git.contract_scan", "失败", "契约扫描取不到 git 清单，默认判红")
        _nogit_cb = None
        if _shipped is None and (STATE["REQUIRE_ALL"] or STATE["ALLOW_NOGIT"]):
            def _nogit_cb(_arm_name):
                if STATE["REQUIRE_ALL"]:
                    print("[note] %s：取不到 `git ls-files` 清单 ⇒ 必需范围未完成" % _arm_name)
                else:
                    print("[note] %s：取不到 `git ls-files` 清单 ⇒ 本次未扫（--allow-nogit 降级）" % _arm_name)
        reg = cs._load_registry(scan_root, skill_root=skill_repo)
        for x in cs.check_scan(scan_root, reg, nogit_mode=_nogit_cb, skill_root=skill_repo):
            out.append("契约扫描：" + x)
    except Exception as _exc:  # noqa
        _mark_sub(STATE["SUBCHECKS"], "git.contract_scan", "失败", "契约扫描异常：%s" % type(_exc).__name__)
        out.append("契约扫描跑不起来（%s: %s）—— 报错，不算通过" % (type(_exc).__name__, _exc))
    try:
        cv = _load_mod("xwl_contract_validator", os.path.join(tests_dir, "contract_validator.py"))
        res, _ = cv.run_all(scan_root, skill_root=skill_repo)
        for jid, vs, st in res:
            if st == "SKIP":
                continue  # 域不适用（如 skill-only 树缺 workspace 数据）⇒ 不判红
            for x in vs:
                out.append("契约校验[%s]：%s" % (jid, x))
    except Exception as _exc:  # noqa
        out.append("契约校验跑不起来（%s: %s）—— 报错，不算通过" % (type(_exc).__name__, _exc))
    return out

_PS_FENCE_LANGS = frozenset({"powershell", "pwsh", "ps", "ps1"})

_PS_FENCE_MARKERS = ("$env:", "PowerShell")

def _doc_guard_powershell_single_line(docs):
    """扫描 `SKILL.md` 围栏块内 PowerShell 示例，行尾反引号续行即违规（不扩写 examples/README.md，
    也不以只合并 POSIX `\\` 续行的 `_doc_prompt_cmds` 代替）。"""
    violations = []

    def _check_block(fence_lang, body, body_start):
        joined = "\n".join(body)
        is_ps = fence_lang.lower() in _PS_FENCE_LANGS or any(m in joined for m in _PS_FENCE_MARKERS)
        if not is_ps:
            return
        for offset, line in enumerate(body):
            if line.rstrip().endswith("`"):
                violations.append(
                    "SKILL.md:%d 围栏块内 PowerShell 示例出现行尾反引号续行（PowerShell 必须单行命令）：%s"
                    % (body_start + offset, line.strip()[:80]))

    lines = docs.get("SKILL.md", [])
    in_fence = False
    fence_lang = ""
    block = []
    block_start = 0
    for idx, line in enumerate(lines, 1):
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_fence:
                in_fence = True
                info = stripped[3:].strip()
                fence_lang = info.split()[0] if info else ""
                block = []
                block_start = idx + 1
            else:
                _check_block(fence_lang, block, block_start)
                in_fence = False
                block = []
            continue
        if in_fence:
            block.append(line)
    if in_fence and block:
        _check_block(fence_lang, block, block_start)
    return violations

