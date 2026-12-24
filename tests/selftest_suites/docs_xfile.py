# -*- coding: utf-8 -*-
"""跨文件一致性、目录顺序、围栏输出与实测数字禁令守卫。"""
from __future__ import annotations

import json
import os
import re

from tests.support.runtime import (
    SKILL_ROOT,
    run as _run,
)
from tests.support.guards import (
    cap as _cap,
)
from tests.selftest_suites.docs_common import (
    HERE,
    _SPLIT_CARRIERS,
    _SPLIT_POINTERS,
    _cn,
    _fence_mask,
    _fence_ph,
    _fn,
    _load_contract_scanner,
    _pt_cn,
    _pt_file,
    _pt_jie,
    _pt_num,
    _pt_tail,
    _trows,
    _vn,
    doc_names,
    generic,
    link,
    marks,
    mref,
    ok_head,
    paths,
    rx_env,
    skip_env,
)
from tests.selftest_suites.docs_contract import _doc_guard_powershell_single_line, _entry_form_problems

_MEASURE_COUNT_NUM = r"\d(?:[\d,_，]|\s+(?=\d))*(?:\.\d+)?"

_MEASURE_COUNT_LINK = (
    r"(?:共计|合计|总计|总数(?:为|是|共|合计|总计|达到|有)?|"
    r"总量(?:为|是|共|合计|总计|达到|有)?|数量(?:为|是|共|合计|总计|达到|有)?|"
    r"数(?:为|是|共)?|页数(?:为|是|共|合计|总计|达到|有)?|共有?|累计|"
    r"量|达到|为|是|等于|is|was|has|have|约(?:为|有)?|有|总|"
    r"count(?:ed)?(?:\s*(?:is|was|equals?))?|total|contains?|equals?)"
)

_MEASURE_COUNT_APPROX = r"(?:约|大约|about)"

_MEASURE_COUNT_RELATION = r"(?:为|是|有|达到|is|was|equals?|has|have)"

_MEASURE_COUNT_OBJECT = (
    r"(?:"
    r"\.?xwl\s*(?:(?:文件|页面|页|页数|样本|对象|files?|pages?|samples?)"
    r"(?:\s*(?:文件|页面|页|页数|样本|对象|files?|pages?|samples?))*"
    r"|(?:数量|总数|总量|数|count|total))"
    r"|(?:语料|文件|页面|页|页数|样本|对象|资源)"
    r"(?:\s*(?:数量|总数|总量|数|页数))?"
    r"\s*[（(【\[]?\s*\.?xwl\s*[）)】\]]?"
    r")"
)

_MEASURE_SIZE_UNIT = r"(?:[KMGTP]i?B|(?:千|兆|吉|太|拍)字节)"

_MEASURE_SIZE_BASE_UNIT = r"(?:bytes?|b|(?<![千兆吉太拍])字节)"

_MEASURE_SIZE_BASE_CONTEXT = (
    r"(?:(?:样本|文件|数据)大小|缓存(?:大小|占用|容量)|内存容量|"
    r"归档(?:大小|容量|体积)|(?:磁盘|存储)(?:大小|容量|占用)|"
    r"大小|容量|占用|体积)"
)

_MEASURE_SIZE_VALUE = _MEASURE_COUNT_NUM

_MEASURE_SIZE_DESC = r"(?:大小|容量|体积|占用|尺寸|数值|size|capacity)"

_MEASURE_SIZE_LINK = r"(?:为|是|有|达到|is|was|equals|:|：|=|~|≈)"

_MEASURE_DURATION_BASE_UNIT = r"(?:ms|毫秒|s|秒|sec(?:ond)?s?|min(?:ute)?s?|分钟)"

_MEASURE_DURATION_HOUR_UNIT = r"(?:h|hrs?|hours?|小时|钟头)"

_MEASURE_DURATION_UNIT = (
    r"(?:" + _MEASURE_DURATION_BASE_UNIT + r"|" + _MEASURE_DURATION_HOUR_UNIT + r")"
)

_MEASURE_DURATION_CUE = (
    r"(?:耗时|用时|执行时间|运行时间|花费(?:时间)?|花了|"
    r"took|elapsed|duration|time)"
)

_MEASURE_PATTERNS = (
    ("语料文件数", re.compile(
        r"(?<![A-Za-z0-9_.])" + _MEASURE_COUNT_NUM
        + r"\s*(?:(?:万|萬|千|仟|k)\s*)?(?:个|份)?\s*\.?xwl"
        + r"(?![A-Za-z0-9_]|\.\w)", re.I)),
    ("语料文件数", re.compile(
        r"(?<![A-Za-z0-9_.])(?P<reverse_count>"
        + _MEASURE_COUNT_OBJECT
        + r"\s*[,，:：]?\s*" + _MEASURE_COUNT_LINK
        + r"\s*[,，:：]?\s*(?:" + _MEASURE_COUNT_APPROX + r"\s*)?"
        + r"(?:" + _MEASURE_COUNT_RELATION + r"\s*)?"
        + r"[:：]?\s*" + _MEASURE_COUNT_NUM
        + r"\s*(?:(?:万|萬|千|仟|k)\s*)?"
        + r"(?:个|份|页|items?|files?|pages?|samples?)?)"
        + r"(?![A-Za-z0-9_]|\.\w)", re.I)),
    ("样本大小", re.compile(
        r"(?<![A-Za-z0-9_.])\d+(?:\.\d+)?\s*" + _MEASURE_SIZE_UNIT
        + r"(?![A-Za-z])",
        re.I)),
    ("样本大小", re.compile(
        _MEASURE_SIZE_BASE_CONTEXT
        + r"\s*(?:为|是|=|:|：)?\s*(?P<base_size_forward>"
        + _MEASURE_SIZE_VALUE + r"\s*"
        + _MEASURE_SIZE_BASE_UNIT + r")(?![A-Za-z0-9_])", re.I)),
    ("样本大小", re.compile(
        r"(?<![A-Za-z0-9_.])(?P<reverse_size>" + _MEASURE_SIZE_UNIT
        + r"\s*[,，]?\s*(?:" + _MEASURE_SIZE_DESC
        + r"\s*(?:约|大约)?\s*(?:" + _MEASURE_SIZE_LINK + r")?\s*"
        + _MEASURE_SIZE_VALUE
        + r"|(?:约|大约)?\s*" + _MEASURE_SIZE_LINK + r"\s*"
        + _MEASURE_SIZE_VALUE + r"))(?![A-Za-z])", re.I)),
    ("样本大小", re.compile(
        r"(?<![A-Za-z0-9_.])(?P<base_size_reverse>"
        + _MEASURE_SIZE_BASE_UNIT + r"(?![A-Za-z0-9_])\s*[,，]?\s*"
        + _MEASURE_SIZE_DESC + r"\s*(?:约|大约)?\s*(?:"
        + _MEASURE_SIZE_LINK + r")?\s*" + _MEASURE_SIZE_VALUE
        + r")(?![A-Za-z])", re.I)),
    ("命令耗时", re.compile(
        r"(?<![A-Za-z0-9_.])(?:\d+(?:\.\d+)?\s+"
        + _MEASURE_DURATION_BASE_UNIT
        + r"|\d+\.\d+\s*" + _MEASURE_DURATION_BASE_UNIT + r")(?![A-Za-z])",
        re.I)),
    ("命令耗时", re.compile(
        _MEASURE_DURATION_CUE
        + r"\s*(?:数值|时间|时长|值)?\s*(?:约|大约)?\s*(?:"
        + _MEASURE_SIZE_LINK + r")?\s*(?P<context_token>\d+(?:\.\d+)?\s*"
        + _MEASURE_DURATION_UNIT + r")(?![A-Za-z])"
        + r"|(?<![A-Za-z0-9_.])(?P<suffix_token>\d+(?:\.\d+)?\s*"
        + _MEASURE_DURATION_UNIT + r")(?![A-Za-z])\s*(?:的)?\s*"
        + _MEASURE_DURATION_CUE,
        re.I)),
    ("命令耗时", re.compile(
        r"(?<![A-Za-z0-9_.])(?P<reverse_duration>"
        + _MEASURE_DURATION_UNIT + r"\s*(?:的)?\s*"
        + _MEASURE_DURATION_CUE + r"\s*(?:约|大约)?\s*(?:"
        + _MEASURE_SIZE_LINK + r")?\s*\d+(?:\.\d+)?)(?![A-Za-z])",
        re.I)),
)

_MEASURE_REQUIRED = (
    "webbuilder-xwl-patch/SKILL.md",
    "webbuilder-xwl-patch/README.md",
    "webbuilder-xwl-patch/metadata.json",
    "webbuilder-xwl-patch/scripts/xwl.py",
    "webbuilder-xwl-patch/test-prompts.json",
    "scripts/selftest.py",
    "tests/baseline.json",
    "tests/selftest_suites/__init__.py",
    ".github/workflows/selftest.yml",
)

def _json_update_history_lines(text):
    """返回 `metadata.json` 的 `update_history` 值覆盖行号（1-based）。"""
    _key = '"update_history"'
    _kp = text.find(_key)
    if _kp < 0:
        return set()
    _start = text.find("[", _kp + len(_key))
    if _start < 0:
        return set()
    try:
        _, _size = json.JSONDecoder().raw_decode(text[_start:])
    except ValueError:
        return set()
    _first = text.count("\n", 0, _start) + 1
    _last = text.count("\n", 0, _start + _size) + 1
    return set(range(_first, _last + 1))

def _measurement_tokens(rel, text):
    """在给定文本里找三类禁写实测数字；返回 `(行号, 类别, token, 原行)`。"""
    _rel = rel.replace("\\", "/")
    if _rel == "webbuilder-xwl-patch/CHANGELOG.md":
        return []
    if _rel == "webbuilder-xwl-patch/CHANGELOG-archive.md":
        return []
    if _rel == "tests/baseline.json":
        return []
    if (_rel.startswith("webbuilder-xwl-patch/references/measured-data")
            and _rel.endswith(".md")):
        return []
    _skip = _json_update_history_lines(text) if _rel == "webbuilder-xwl-patch/metadata.json" else set()
    _hits = []
    for _ln, _line in enumerate(text.splitlines(), 1):
        if _ln in _skip:
            continue
        _seen = set()
        for _label, _rx in _MEASURE_PATTERNS:
            for _match in _rx.finditer(_line):
                _named = [v for v in _match.groupdict().values() if v]
                _tok = _named[0] if _named else _match.group(0)
                if _label == "样本大小" and re.sub(r"\s+", "", _tok).upper() == "1MB":
                    continue
                if (_label, _tok) in _seen:
                    continue
                _seen.add((_label, _tok))
                _hits.append((_ln, _label, _tok, _line.strip()))
    return _hits

def _measurement_regression_failures():
    """docs.claims.no_unscoped_measurements 的持久语法回归面。

    覆盖三类数字的正反分支：语料计数与对象的大小写、量词、分隔与量级；
    样本大小的空格/紧排、十进制/二进制单位别名与常见中文字节单位；命令
    耗时的空格/紧排、秒/毫秒/分钟/小时别名，以及对象、单位、线索与数值
    的两种先后语序。另钉住四类豁免、
    metadata 历史段边界、能力边界和普通常量，防止扩展语法时误伤。
    """
    _rel = "webbuilder-xwl-patch/references/probe.rst"
    _positive = (
        ("count-quantifier", "共纳入 " + str(713) + " 份 .xw" + "l 页面",
         ("语料文件数",)),
        ("count-upper", "覆盖 24," + str(986) + " 个XW" + "L 文件",
         ("语料文件数",)),
        ("count-tight", "当前语料为" + str(713) + "份.xw" + "l页面",
         ("语料文件数",)),
        ("count-underscore", "样本 1_" + str(234) + " 份.XW" + "L",
         ("语料文件数",)),
        ("count-space-group", "样本 23 " + str(451) + " 个 xw" + "l",
         ("语料文件数",)),
        ("count-wan", "样本 1." + str(8) + "万.xw" + "l",
         ("语料文件数",)),
        ("count-object-quantity",
         "页面数量（.xw" + "l）为 " + str(7) + " " + str(409) + " 份",
         ("语料文件数",)),
        ("count-object-magnitude",
         "本批 xw" + "l 样本约有 " + str(6) + "k 份",
         ("语料文件数",)),
        ("count-object-punctuation",
         ".XW" + "L 文件数量：" + str(713) + " 个",
         ("语料文件数",)),
        ("count-object-case-space",
         "Xw" + "L 页面样本合计 24," + str(986),
         ("语料文件数",)),
        ("count-object-english",
         "XW" + "L count is 1_" + str(234) + " files",
         ("语料文件数",)),
        ("count-link-approx-relation",
         "XW" + "L 页面合计约为 " + str(843) + " 份",
         ("语料文件数",)),
        ("count-object-punctuation-combo",
         "页面数量（.xw" + "l）：合计约 " + str(7) + " " + str(409) + " 份",
         ("语料文件数",)),
        ("count-english-about",
         "XW" + "L pages count is about 1," + str(24),
         ("语料文件数",)),
        ("size-lower", "缓存 " + str(5) + " g" + "b",
         ("样本大小",)),
        ("size-tight", "缓存" + str(5) + "gi" + "b",
         ("样本大小",)),
        ("size-decimal-alias", "样本 " + str(2) + "." + str(3) + " Ti" + "B",
         ("样本大小",)),
        ("size-chinese-megabyte",
         "缓存占用 " + str(640) + " 兆字节",
         ("样本大小",)),
        ("size-chinese-gigabyte-tight",
         "样本大小" + str(5) + "吉字节",
         ("样本大小",)),
        ("size-base-forward",
         "样本大小 " + str(512) + " B",
         ("样本大小",)),
        ("size-base-forward-word",
         "缓存占用 " + str(1) + "." + str(5) + " byte",
         ("样本大小",)),
        ("size-base-reverse",
         "bytes 大小是 " + str(640),
         ("样本大小",)),
        ("size-base-compact",
         "样本大小为" + str(512) + "B",
         ("样本大小",)),
        ("duration-compact-prefix", "耗时" + str(7) + "s",
         ("命令耗时",)),
        ("duration-compact-suffix", str(7) + "s 的耗时",
         ("命令耗时",)),
        ("duration-minute", "运行时间=" + str(2) + "分钟",
         ("命令耗时",)),
        ("duration-min-alias", "time: " + str(2) + "min",
         ("命令耗时",)),
        ("duration-ms", "took " + str(850) + "ms",
         ("命令耗时",)),
        ("duration-decimal", "duration=" + str(2) + "." + str(5) + "s",
         ("命令耗时",)),
        ("duration-hour-decimal",
         "基准运行耗时 " + str(1) + "." + str(5) + " 小时",
         ("命令耗时",)),
        ("duration-hour-english",
         "benchmark took " + str(2) + " hours",
         ("命令耗时",)),
        ("duration-hour-compact",
         "单次运行耗时 " + str(3) + "h",
         ("命令耗时",)),
        ("duration-value-link",
         "耗时数值是 " + str(7) + "s",
         ("命令耗时",)),
        ("duration-value-unit-context",
         str(1) + "." + str(25) + "钟头用时",
         ("命令耗时",)),
        ("count-reverse", "XW" + "L 页面共计 " + str(843) + " 份",
         ("语料文件数",)),
        ("count-reverse-upper", "xw" + "l 文件合计 24," + str(986) + " 个",
         ("语料文件数",)),
        ("count-reverse-mixed-case", "Xw" + "L页面总数为" + str(713),
         ("语料文件数",)),
        ("count-reverse-magnitude",
         "XW" + "L 文件累计 2." + str(5) + " 万份",
         ("语料文件数",)),
        ("count-reverse-punctuation",
         ".XW" + "L 页面量：" + str(843) + "份",
         ("语料文件数",)),
        ("count-reverse-english",
         "XW" + "L pages total 1," + str(234),
         ("语料文件数",)),
        ("size-reverse", "G" + "B 大小是 " + str(3) + "." + str(5),
         ("样本大小",)),
        ("size-reverse-lower", "g" + "b 容量约为 " + str(5),
         ("样本大小",)),
        ("size-reverse-punctuation", "M" + "B大小：" + str(2) + "." + str(5),
         ("样本大小",)),
        ("size-reverse-direct", "Ti" + "B 占用 " + str(4),
         ("样本大小",)),
        ("size-reverse-prefix",
         "单位 G" + "B，大小是 " + str(3) + "." + str(5),
         ("样本大小",)),
        ("size-reverse-colon", "G" + "B：" + str(3) + "." + str(5),
         ("样本大小",)),
        ("size-reverse-english",
         "G" + "B capacity is " + str(3) + "." + str(5),
         ("样本大小",)),
        ("duration-reverse", "sec" + "onds 用时 3." + str(25),
         ("命令耗时",)),
        ("duration-reverse-ms", "m" + "s耗时" + str(8),
         ("命令耗时",)),
        ("duration-reverse-minute", "分钟用时为" + str(2),
         ("命令耗时",)),
        ("duration-reverse-min", "m" + "in took 2." + str(5),
         ("命令耗时",)),
        ("duration-reverse-elapsed", "s elapsed: " + str(3),
         ("命令耗时",)),
        ("duration-reverse-de", "秒 的 耗时 " + str(7),
         ("命令耗时",)),
    )
    _negative = (
        ("guard-label", "块 " + str(17) + "s 缺起因"),
        ("timeout-constant", "timeout=" + str(7) + "s"),
        ("python-version", "Python " + str(3) + "." + str(9) + "+"),
        ("size-boundary", str(1) + " MB 以上未验证"),
        ("file-name", "文件名为 a.xw" + "l"),
        ("ordinary-label", "guard " + str(17) + "b 不是统计"),
        ("count-reverse-not-count",
         "XW" + "L 格式适合 " + str(3) + " 个场景"),
        ("count-reverse-version",
         "XW" + "L 页面版本是 " + str(843)),
        ("count-bare-xwl-unrelated",
         "XW" + "L 有 " + str(3) + " 个命令"),
        ("count-batch-xwl-unrelated",
         "本批 xw" + "l 有 " + str(3) + " 个命令"),
        ("size-unit-only", "G" + "B 字段说明"),
        ("size-boundary-word", "G" + "B 大小为能力边界"),
        ("size-base-block-lower", "块 " + str(17) + "b 缺起因"),
        ("size-base-block-upper", "块 " + str(17) + "B 缺起因"),
        ("size-base-file-name", "file-" + str(512) + "B.log"),
        ("size-base-variable", "变量 sample" + str(512) + "B"),
        ("size-base-field-word", "bytes 字段名"),
        ("size-base-no-value", "样本大小字段名不含值"),
        ("size-base-unrelated-context",
         "单行样本保持单行）；" + str(11) + " B"),
        ("size-base-js-binding", "var b = " + str(2)),
        ("size-base-js-field", "b: " + str(2)),
        ("duration-unit-only", "sec" + "onds 字段名"),
    )
    _failures = []
    for _name, _text, _want in _positive:
        _got = tuple(hit[1] for hit in _measurement_tokens(_rel, _text))
        if _got != _want:
            _failures.append("%s：期望 %r，实际 %r" % (_name, _want, _got))
    for _name, _text in _negative:
        _got = tuple(hit[1] for hit in _measurement_tokens(_rel, _text))
        if _got:
            _failures.append("%s：合法反例误命中 %r" % (_name, _got))

    _all = " / ".join((
        str(713) + " 份 .xw" + "l",
        str(5) + " g" + "b",
        "耗时" + str(7) + "s",
        "XW" + "L 页面共计 " + str(843) + " 份",
        "XW" + "L 页面合计约为 " + str(843) + " 份",
        "页面数量（.xw" + "l）为 " + str(7) + " " + str(409) + " 份",
        "G" + "B 大小是 " + str(3) + "." + str(5),
        "样本大小 " + str(512) + " B",
        "缓存占用 " + str(640) + " 兆字节",
        "sec" + "onds 用时 3." + str(25),
        "benchmark took " + str(2) + " hours",
    ))
    for _name, _exempt_rel in (
        ("changelog", "webbuilder-xwl-patch/CHANGELOG.md"),
        ("baseline", "tests/baseline.json"),
        ("measured-data", "webbuilder-xwl-patch/references/measured-data.md"),
    ):
        if _measurement_tokens(_exempt_rel, _all):
            _failures.append("%s：豁免面误命中" % _name)
    _history = (
        '{\n  "update_history": [\n    {"summary": "'
        + _all
        + '"}\n  ]\n}\n'
    )
    if _measurement_tokens("webbuilder-xwl-patch/metadata.json", _history):
        _failures.append("metadata.update_history：豁免面误命中")
    _outside = _measurement_tokens(
        "webbuilder-xwl-patch/metadata.json", '{"summary": "' + _all + '"}'
    )
    if {hit[1] for hit in _outside} != {
            "语料文件数", "样本大小", "命令耗时"}:
        _failures.append("metadata 历史段外：三类 token 未完整命中")
    return _failures

def _measurement_scan_paths(root):
    """数字禁令扫描面：分发包全树、主自检、tests 与 CI workflow。

    候选按文件身份枚举，不按扩展名白名单；`.git` 与编译缓存目录只是目录遍历排除。
    """
    _repo = os.path.dirname(HERE)
    _roots = (
        root,
        os.path.join(_repo, "tests"),
        os.path.join(_repo, ".github", "workflows"),
    )
    _paths = []
    for _root in _roots:
        for _dp, _dns, _fns in os.walk(_root):
            _dns[:] = [_d for _d in _dns if _d not in (".git", "__pycache__")]
            for _fn in _fns:
                _p = os.path.join(_dp, _fn)
                _paths.append(_p)
    _paths.append(os.path.join(HERE, "selftest.py"))
    return sorted(set(_paths))

def _measurement_expected_paths(root):
    """用独立目录遍历生成 docs.claims.no_unscoped_measurements 应有的完整候选集合（不按扩展名筛选）。"""
    _repo = os.path.dirname(HERE)
    _roots = (
        os.path.abspath(root),
        os.path.join(_repo, "tests"),
        os.path.join(_repo, ".github", "workflows"),
    )
    _paths = []

    def _walk(directory):
        try:
            _entries = list(os.scandir(directory))
        except OSError:
            return
        for _entry in _entries:
            try:
                if _entry.is_dir(follow_symlinks=False):
                    if _entry.name not in (".git", "__pycache__"):
                        _walk(_entry.path)
                elif _entry.is_file(follow_symlinks=False):
                    _paths.append(os.path.abspath(_entry.path))
            except OSError:
                continue

    for _scan_root in _roots:
        _walk(_scan_root)
    _paths.append(os.path.join(HERE, "selftest.py"))
    return {os.path.normcase(os.path.abspath(path)) for path in _paths}

def _measurement_coverage(root):
    """比较独立预期集合、实际扫描集合与最小必需文件；返回问题列表。"""
    _repo = os.path.dirname(HERE)
    _expected = _measurement_expected_paths(root)
    _actual = {
        os.path.normcase(os.path.abspath(path))
        for path in _measurement_scan_paths(root)
    }
    _required = {
        os.path.normcase(os.path.abspath(os.path.join(_repo, rel)))
        for rel in _MEASURE_REQUIRED
    }
    _issues = []
    if not _actual:
        _issues.append("实际扫描集合为空")
    if not _expected:
        _issues.append("独立预期集合为空")
    _missing_required = sorted(_required - _actual)
    _missing_expected = sorted(_expected - _actual)
    _unexpected = sorted(_actual - _expected)
    if _missing_required:
        _issues.append("缺最小必需文件：%s" % "、".join(
            os.path.relpath(path, _repo).replace(os.sep, "/") for path in _missing_required))
    if _missing_expected:
        _issues.append("实际扫描漏件：%s" % "、".join(
            os.path.relpath(path, _repo).replace(os.sep, "/") for path in _missing_expected))
    if _unexpected:
        _issues.append("实际扫描越界：%s" % "、".join(
            os.path.relpath(path, _repo).replace(os.sep, "/") for path in _unexpected))
    return _issues

def _measurement_hits(root):
    """返回 `(扫描文件数, 命中列表, 扫描面问题)`；命中项绑定仓库相对路径。"""
    _repo = os.path.dirname(HERE)
    _paths = _measurement_scan_paths(root)
    _hits = []
    for _path in _paths:
        _rel = os.path.relpath(_path, _repo).replace(os.sep, "/")
        try:
            with open(_path, "r", encoding="utf-8", newline="") as _fh:
                _text = _fh.read()
        except (OSError, UnicodeDecodeError) as _exc:
            _hits.append((_rel, 0, "读取失败", type(_exc).__name__, str(_exc)))
            continue
        for _ln, _label, _tok, _line in _measurement_tokens(_rel, _text):
            _hits.append((_rel, _ln, _label, _tok, _line))
    return len(_paths), _hits, _measurement_coverage(root)

def _region_after_anchor(_lines, _anchor, _lvl):
    """返回 `(区间行, 命中标题的层号)`；找不到返回 `(None, None)`。

    区间取命中标题行到「下一个**层号 ≤ 本标题**的标题」之间的行（不含标题行）。

    匹配是**包含**（`_anchor` 出现在标题文本里），不是前缀：锚点已改成去编号的语义关键词，
    要在改前（带编号）与改后（重编号）两种标题里都能命中。层级仍按命中标题自身的层号计。

    围栏内的标题行不算命中。同层命中超过一次也返回 `(None, None)`：命中第一个就返回
    只能挡住异层，挡不住同层多命中。
    """
    _mask = _fence_mask(_lines)
    _hits = []
    for _k, _l in enumerate(_lines):
        if _mask[_k]:
            continue
        _hm0 = re.match(r"^(#{1,6}) (.*)$", _l)
        if _hm0 and _anchor in _hm0.group(2):
            _hits.append((_k, len(_hm0.group(1))))
    if len(_hits) != 1:
        return None, None
    _k, _own = _hits[0]
    # 层级取**命中标题自身**的层号，不取调用方传入的 `_lvl`：锚点已是关键词，
    # 标题写了几个 `#` 只有命中那一行知道。`_lvl` 保留在签名里是为了不改调用处。
    _out = []
    _fen = 0
    for _j in range(_k + 1, len(_lines)):
        _cur = _lines[_j]
        if _cur.strip().startswith("```"):
            _fen += 1
        elif _fen % 2 == 0:
            _hm = re.match(r"^(#{1,6}) ", _cur)
            if _hm and len(_hm.group(1)) <= _own:
                break
        _out.append(_cur)
    return _out, _own

def _pt_heads(_ls):
    return "\n".join(_x for _x in _ls if re.match(r"^#{1,6}\s", _x))

def _pt_norm(_t):
    return re.sub(r"\s+", "", _t).replace("`", "")

def _toc_link(_t):
    _m = re.search(r"\[(.+?)\]\(#([^)]+)\)", _t)
    return _m

def _toc_key(_t):
    _s = _t.strip().replace("`", "")
    _s = re.sub(r"[*_~]", "", _s).lower()
    _s = re.sub(r"[^\w\s\u4e00-\u9fff-]", "", _s)
    return re.sub(r"[-]", "", _s).replace(" ", "")

_TOC_HEAD_EXEMPT = {
    ("references/anti-patterns.md", "速查"),
    ("references/anti-patterns.md", "只记三条的话"),
    ("references/measured-data.md", "主题文件索引"),
    ("references/walkthrough.md", "一句话回顾"),
}

_TOC_REQUIRED = frozenset({
    "references/anti-patterns.md",
    "references/controls.md",
    "references/faq.md",
    "references/js-api.md",
    "references/measured-data.md",
    "references/sql-fragments.md",
    "references/walkthrough.md",
})

@_cap
def _doc_guard_xfile_pt(docs, doc_fail, real_out):
    """docs.navigation.cross_file_sections 跨文件节号指针可解析 ＋ docs.navigation.toc_order_and_completeness 目录顺序一致 ＋ docs.outputs.fenced_runtime_match 围栏输出文案符实。"""
    # guard: docs.navigation.cross_file_sections 跨文件节号指针必须指向**真实存在**的小节（③ 引用漂移）。
    #   起因：文档里「见某 references/*.md 的 §九 / §3.3 / 紧贴文件名的「小节名」」这类指针，
    #     有**两类一直没人守** —— `第N节`（**中文数字**）与紧贴文件名的「小节名」；而 `§N.M` 由
    #     另一条引用守卫守、`§N`／`§中文数字` 由本函数另一条「节号」臂守（那两条都不跳围栏）。
    #     没人守的那两类一旦目标小节被改名 / 搬走 / 删掉，指针就成了**死指针**（指向空气）。
    #   判据：只看**文件与小节标记落在同一格 / 同一句**的指针（同句 = 按 。；！？ 切、同格 = 按表格 | 切）；
    #     小节标记 = `§N` / `§N.M` / `§中文数字` / `第N节` / **紧贴文件名**的「小节名」。
    #     ⚠️ `第N章` **不算** —— 那是 SKILL 自身章号：首页「怎么用」索引表把「第五/六/八/九章」
    #       与同一行的 references 文件名并列，不加这条会把 SKILL 自己的章号误当成指针目标（实测误报 3–4 条）。
    #   围栏内也纳入（不再跳过代码围栏块）：代码围栏块里同样会写跨文件指针（示例命令、片段引用）。
    #     ⚠️ 前提如实化（两树对照实测）：`§N.M` 由另一条引用守卫守、`§N`／`§中文数字` 由本函数「节号」臂守
    #       （两条都与围栏无关）⇒ 本臂的**净增只有两处**：`第N节`（**只认中文数字**，阿拉伯写法不触发）
    #       与紧贴文件名的「小节名」。实测（副本对照跑）围栏内指针误报面为 0 ⇒ 直接纳入、**不加任何豁免**。
    #     ⚠️ 别照搬 `[:16]` 前缀法 —— 那是 `docs.outputs.inline_runtime_match`（SKILL.md 行内反引号承诺文案，比对真跑语料）的判法；
    #       围栏臂「围栏块输出文案符实」比的是整串。本守卫判「节号存在性」，不是同一个面。
    #   现状全绿（**含围栏内指针在内**全部解析）⇒ 纯**防回归**。
    #   ⚠️ **围栏四面分工表**（四条与「围栏」沾边的守卫，互不替代；改任一条先核那张表）
    #     已**移出函数体**（bounded_guard_function_split 减负）⇒ 见模块级常量 `_FENCE_FOUR_ARM_DIVISION`（本文件 `_check_docs` 之前）。
    _pt_base = {k.split("/")[-1]: k for k in docs}
    for _nm, _ls in docs.items():
        if _nm == "CHANGELOG.md":
            continue
        _mask12 = _fence_mask(_ls)
        for _i, _l in enumerate(_ls, 1):
            if _mask12[_i - 1]:
                continue
            _segs = _l.split("|") if _l.strip().startswith("|") else re.split(r"[。；！？]", _l)
            for _seg in _segs:
                _fils = [(_m.start(), _m.end(), _m.group(1))
                         for _m in _pt_file.finditer(_seg) if _m.group(1) in _pt_base]
                if not _fils:
                    continue
                _dsg = []
                for _m in _pt_num.finditer(_seg):
                    _dsg.append((_m.start(), _m.end(), "num", _m.group(1)))
                for _m in _pt_cn.finditer(_seg):
                    _dsg.append((_m.start(), _m.end(), "cn", _m.group(1)))
                for _m in _pt_jie.finditer(_seg):
                    _dsg.append((_m.start(), _m.end(), "cn", _m.group(1)))
                for _ds, _de, _kind, _tok in _dsg:
                    _fx = min(_fils, key=lambda _f: min(abs(_ds - _f[1]), abs(_f[0] - _de)))
                    _tg = _pt_base[_fx[2]]
                    _hs = _pt_heads(docs[_tg])
                    if _kind == "num":
                        _hit = re.search(r"^#{1,6}\s*" + re.escape(_tok) + r"(?:[.\s、）)]|$)", _hs, re.M)
                        _sy = "§"
                    else:
                        _hit = re.search(r"^#{1,6}\s*" + re.escape(_tok) + r"(?:[、.\s]|$)", _hs, re.M)
                        _sy = "§"
                    if not _hit:
                        doc_fail.append("docs.navigation.cross_file_sections %s:%d 跨文件指针「%s %s%s」在目标文件 %s 里没有对应小节"
                                        "（按标题文本匹配，不许按行号）" % (_nm, _i, _fx[2], _sy, _tok, _fx[2]))
            # 紧贴文件名的「小节名」指针：整行扫描（句读会把「…？」里的标题切断，故不按句切）
            for _fm in _pt_file.finditer(_l):
                if _fm.group(1) not in _pt_base:
                    continue
                _tm = _pt_tail.match(_l[_fm.end():])
                if _tm and _pt_norm(_tm.group(1)) not in _pt_norm("\n".join(docs[_pt_base[_fm.group(1)]])):
                    doc_fail.append("docs.navigation.cross_file_sections %s:%d 跨文件指针「%s「%s」」在目标文件 %s 里找不到"
                                    % (_nm, _i, _fm.group(1), _tm.group(1)[:20], _fm.group(1)))

    # guard: docs.navigation.toc_order_and_completeness 结构顺序（④）：目录条目顺序与实际小节顺序一致。
    #   ⚠️「标题不跳级」由 docs.format.markdown_shape 按同一判据守，此处不再重复（曾作冗余双保险，会让**一处缺陷报两行**）。
    #   目录：带 `## 目录` 的文件，TOC 条目（`- [label](#anchor)`）必须**逐个**对得上正文小节
    #     （锚点按标题 slug **前缀**匹配 —— 标签可缩写），且顺序与正文出现顺序**单调一致**。
    #   现状全绿（带目录文件里每个目录项都能解析、且顺序单调）⇒ 纯**防回归**。
    #     起因：章节被搬动后，目录条目顺序若与正文不一致，读者按目录跳会到错处；此臂只作防回归（现状全绿）。
    for _nm, _ls in docs.items():
        _ti = next((_k for _k, _l in enumerate(_ls) if re.match(r"^##\s*目录\s*$", _l)), None)
        if _ti is None:
            # ⭐「该有目录却没有」两臂（**一处缺陷只报一行**）：
            #   ① 登记表里点名要有的文件 ⇒ 直接判"整份文件的目录没了"（这条兜"标题 ＋ 条目一起删"，
            #     另一种臂兜不住：段没了就无从"由条目反推"）；
            #   ② 未登记的 ⇒ 看"目录条目还在、标题没了"这个结构特征。
            #   起因（不这么做会漏什么）：下面三臂（锚点解析／顺序单调／完整性）**都从这个 `_ti` 出发**
            #     ⇒ 标题一改名就同时 `continue`，实测改名后 `rc=0`、`FAIL 0`（整族**静默失效**）。
            if _nm in _TOC_REQUIRED:
                doc_fail.append("docs.navigation.toc_order_and_completeness %s **登记为必须有目录**，却找不到 `## 目录` 标题"
                                "（标题被改名／整块删掉了）—— 本族各臂都靠它定位，缺了会整族静默失效"
                                % _nm)
                continue
            # 判据：连续 ≥3 条「`- [label](#anchor)`」是目录条目的**结构特征**（与标题怎么写无关）⇒
            #   有这种段却没有 `## 目录` 标题，就是标题被改坏了。⛔ 不逐个追近义写法
            #   （`## 目 录`／`## 目录表`／`## 索引`）：条目段在、标题不对即红，改名成什么都不影响判定。
            _run = _mx = 0
            for _l2 in _ls:
                if re.match(r"^\s*[-*]\s*\[[^\]]+\]\(#[^)]+\)", _l2):
                    _run += 1
                    _mx = max(_mx, _run)
                else:
                    _run = 0
            if _mx >= 3:
                doc_fail.append("docs.navigation.toc_order_and_completeness %s 有 %d 条连续的目录条目（`- [x](#y)`）却找不到 `## 目录` 标题"
                                "—— 标题被改名／删掉了？（锚点解析／顺序／完整性三臂都靠它定位，"
                                "缺了会整族静默失效）" % (_nm, _mx))
            continue
        _j = _ti + 1
        _toc = []
        while _j < len(_ls) and not re.match(r"^#", _ls[_j]):
            if _ls[_j].strip():
                _toc.append(_ls[_j])
            _j += 1
        _mask13 = _fence_mask(_ls)
        _body = [_toc_key(_hm.group(1)) for _hm in
                 (re.match(r"^#{1,6}\s*(.+?)\s*$", _x) for _k, _x in enumerate(_ls[_j:])
                  if not _mask13[_j + _k]) if _hm]
        _idxs = []
        for _t in _toc:
            _m = _toc_link(_t)
            if not _m:
                continue
            _anch = _toc_key(_m.group(2))
            _cand = [_bi for _bi, _s in enumerate(_body) if _s.startswith(_anch)]
            if not _cand:
                doc_fail.append("docs.navigation.toc_order_and_completeness %s 目录条目「%s」的锚点 #%s 在正文找不到对应小节"
                                % (_nm, _m.group(1)[:24], _m.group(2)[:40]))
            else:
                _idxs.append(_cand[0])
        if any(_idxs[_z] >= _idxs[_z + 1] for _z in range(len(_idxs) - 1)):
            doc_fail.append("docs.navigation.toc_order_and_completeness %s 目录条目顺序与正文小节顺序不一致" % _nm)

        # 目录完整性（**与 docs.navigation.toc_order_and_completeness 同族、⛔ 不新开编号**）：带 `## 目录` 的文件里，每个 `##` 级小节
        #   必须有**至少一条**目录项命中它。
        #   起因（不这么做会漏什么）：`docs.navigation.toc_order_and_completeness` 只 `for _t in _toc` 遍历**已存在**的条目 ⇒ 条目被**删掉**
        #     时没有可遍历对象、无从判红（实测：删掉一条目录项后 `--only docs` 与**全量 13 块**均
        #     `rc=0`、`[FAIL] 0`）⇒ 本臂补的正是"条目缺失"这一面。
        #   ⛔ **顺序仍归 docs.navigation.toc_order_and_completeness**：此处只判"有没有／重复几条"，不复判单调（重复判会让一处缺陷报两行）。
        #   ⚠️ **本臂无独立守卫编号** ⇒「把这段整块删掉」**不会被块名基线抓到** —— 属**已知盲区**。
        #     不开 `toc_completeness_integration` 的理由：块名基线要求"基线外新块名须在 `CHANGELOG.md` 被独立提及"，
        #     而未发布的批不许写版本段 ⇒ 开号会当场撞红。这是**制度互斥、不是漏做**。
        #   ⚠️ 覆盖面**只到 `##` 级**：`###` 及更深的子标题**不进目录也不判**（本仓的目录只索引到二级）；
        #     另有一处**已知盲区**：新增一份带 `## 目录` 的文件时，本臂**不知道**它里面哪些小节是
        #     "有意不进目录"的 ⇒ 会当缺失判红，需人工确认后再决定是否补豁免（⛔ 别据此说"已全覆盖"）。
        #   ⭐ **配对方式：按锚点解析结果（`_idxs`）判，⛔ 不按 TOC 标签的前导整数判** ——
        #     标签**允许缩写**（`- [\`Wb.request\`](#1-wbrequest)` 就是合法写法，去掉后半句也不算错），
        #     按整数配对会把这种合法写法判成"第 1 节没有目录条目"（假红）；而且 `3.1` 这类**子条目**
        #     的前导整数是 3，会跟 `## 3.` 撞车（假重复）。⇒ 只认"这个正文小节有没有被某条目录项命中"。
        _tc_num_bi = []
        _tc_k = -1
        for _tco, _tcx in enumerate(_ls[_j:]):
            if _mask13[_j + _tco]:
                continue
            _tch = re.match(r"^#{1,6}\s*(.+?)\s*$", _tcx)
            if not _tch:
                continue
            _tc_k += 1                      # 与 `_body` 同一构造顺序 ⇒ 下标一一对应
            if re.match(r"^##\s", _tcx):    # 二级标题（`###` 起不匹配：`##` 后须紧跟空白）
                _tc_num_bi.append((_tc_k, _tch.group(1)))
        for _tcbi, _tctitle in _tc_num_bi:
            # 一次性豁免清单：**标题有意不进目录**的小节，逐条写全（文件 ＋ 标题逐字，锚点式）。
            #   ⛔ 不建"免目录登记机制" —— 那等于写死名单（与"⛔ 不许退化成写死的名单"那条明令相撞），
            #     且每条都要人填，与"制度靠人记"同病 ⇒ 只豁免现网这几处，⛔ 不预留扩充机制。
            if any(_nm == _ef and _tctitle.startswith(_ep) for _ef, _ep in _TOC_HEAD_EXEMPT):
                continue
            _tcc = _idxs.count(_tcbi)
            if _tcc == 0:
                doc_fail.append("docs.navigation.toc_order_and_completeness %s 小节「%s」**没有目录条目**（每个 `##` 级小节须至少一条；"
                                "若是有意不进目录，请登记到模块级 `_TOC_HEAD_EXEMPT`）"
                                % (_nm, _tctitle[:28]))
            elif _tcc > 1:
                doc_fail.append("docs.navigation.toc_order_and_completeness %s 小节「%s」的目录条目**重复 %d 条**"
                                % (_nm, _tctitle[:28], _tcc))

    # 豁免存在性自校验：每条前缀必须命中目标文件里**恰好一个** `##` 标题。
    #   0 个 ⇒ 标题改了、这条豁免已经对不上（静默失效）；≥2 个 ⇒ 前缀太泛，会放过不该放的标题。
    for _ef, _ep in sorted(_TOC_HEAD_EXEMPT):
        _els = docs.get(_ef)
        if _els is None:
            doc_fail.append("docs.navigation.toc_order_and_completeness 豁免条目 %s「%s」的目标文件读不到 —— 改名了？" % (_ef, _ep))
            continue
        _emask = _fence_mask(_els)
        _ehits = [(_ei, _el[3:].strip()) for _ei, _el in enumerate(_els, 1)
                  if _el.startswith("## ") and not _emask[_ei - 1]
                  and _el[3:].strip().startswith(_ep)]
        if len(_ehits) == 0:
            doc_fail.append("docs.navigation.toc_order_and_completeness 豁免条目 %s「%s」失效，标题改了？（前缀一个 `##` 都对不上）"
                            % (_ef, _ep))
        elif len(_ehits) >= 2:
            doc_fail.append("docs.navigation.toc_order_and_completeness 豁免条目 %s「%s」前缀太泛，收紧（命中 %d 个 `##`：%s）"
                            % (_ef, _ep, len(_ehits),
                               "、".join(_et[:20] for _en, _et in _ehits)))

    # 「有目录就必须登记」：精确 `^## 目录$` 的文件若不在 `_TOC_REQUIRED` 里 ⇒ 判红。
    #   ⛔ 用精确匹配，不用前缀 —— `## 目录结构` 不是目录节（README.md 就是这种）。
    #   现网精确 7 份与表内 7 份对齐，所以这条上线后现网 0 红；证据靠注入，不靠这次绿。
    for _tn, _tls in docs.items():
        if _tn == "CHANGELOG.md":
            continue
        if any(re.match(r"^##\s*目录\s*$", _tl) for _tl in _tls) and _tn not in _TOC_REQUIRED:
            doc_fail.append("docs.navigation.toc_order_and_completeness %s 有目录但未登记 `_TOC_REQUIRED`（新增文件请登记）" % _tn)

    # 登记表自校验：登记了却读不到的 ⇒ 报红（⛔ 不许静默跳过）。**没有它**，文件一改名，
    #   `_TOC_REQUIRED` 就悄悄变成一条什么都管不着的死条目 —— 而"少判一份"不会有任何症状。
    _toc_absent = sorted(_TOC_REQUIRED - set(docs))
    if _toc_absent:
        doc_fail.append("docs.navigation.toc_order_and_completeness 目录登记表里有读不到的文件：%s —— 改名了？（⛔ 别把死条目留在表里）"
                        % _toc_absent)

    # guard: docs.outputs.fenced_runtime_match 把 docs.outputs.inline_runtime_match 扩到**围栏块**：围栏里以 `[note]/[warn]/[FAIL]/[ok]` 开头的**示例输出**，
    #   其文案**整串**也必须在工具**真跑出来的输出**里找得到（oracle 同 docs.outputs.inline_runtime_match：来自 `_real_out_corpus()`）。
    #   扫描面 = `docs` 的围栏块（**含**全部正文 md，**不含 `CHANGELOG.md`** —— 它是历史记录，
    #     按写入时的事实记，与全族其它臂的"历史豁免"口径一致；**也不含 `examples/README.md`**）。
    #     ⚠️ **跳 `CHANGELOG.md`**：本臂若**无**该跳过 ⇒ CHANGELOG 的历史围栏输出会按**当前** `xwl.py`
    #       校验（历史文案早于现实现的即被误判）。现围栏内标签行实测为 0 ⇒ 属**潜伏误报源**，非现网红。
    #     ⚠️ 不纳入 `examples/README.md` 是**有意**的：该文件里有**运行期 f-string 拼出来**的示意输出
    #       （模板形如 `（{why}）—— {stat}`、在 `xwl.py` 一带），其**整串在真实输出里也拼不出来** ⇒
    #       纳入会**误报**（QA 实测：那一行在真跑语料里找不到、而同文件别的 tag 行找得到）。
    #   起因：docs.outputs.inline_runtime_match 只扫 SKILL 的**行内反引号**、且不扫 faq.md ⇒ 写在 ``` 块里的输出文案对它
    #     **零覆盖**（绿但空）⇒ 本臂补上"围栏块"这一面。
    #   误报控制：围栏示例可能是**示意**（占位符 `<path>` / `…` / `%s` / `%d`）⇒ 含这类占位符的行
    #     **跳过**（不判），避免把"示例"当成"承诺文案"。实测：3 条围栏输出行，1 条含占位符被跳过、
    #     2 条被检查且都在真实输出里 ⇒ 全绿（这档 = 加白名单）。
    #   ⚠️ 边界（⛔ 臂归属别串）：本臂比的是**整串** —— `_nf` 是"去标签后抹掉空白"的整串，本文件对
    #     它不切片（判据形如 `_vn_body not in _real_vn`，两侧都过 `_vn`）；`[:16]` **不属本臂**，
    #     它属 `docs.outputs.inline_runtime_match` 的行内反引号臂。⇒ 本臂**验不了运行期拼接**出来的文案 —— 拼接结果在真跑
    #     语料里没有字面**整串**，所以这类**不是漏扫、是扫了会错**（故排除）。
    _real_vn = _vn(real_out)      # 抹一次就够：⛔ 别放进逐行循环里重复抹（纯浪费，且容易改错一侧）
    for _nm, _ls in docs.items():
        if _nm == "CHANGELOG.md":       # 历史记录：按写入时的事实记，不按当前 xwl.py 校验
            continue
        _fence = 0
        for _i, _l in enumerate(_ls, 1):
            if _l.strip().startswith("```"):
                _fence += 1
                continue
            if _fence % 2 == 0:
                continue
            _st = _l.strip()
            _tag = next((_t for _t in ("[note]", "[warn]", "[FAIL]", "[ok]") if _st.startswith(_t)), None)
            if not _tag:
                continue
            _body2 = _st[len(_tag):].strip()
            if _fence_ph.search(_body2):
                continue
            _nf = re.sub(r"\s+", "", _body2)
            if len(_nf) < 8:
                continue
            _vn_body = _vn(_nf)
            # ⚠️ **抹完只剩可变段**的行验不了：`[note] position9876543` 抹后是 `[note]«V»`，
            #   而「[note]«V»」这种串在语料里必然存在 ⇒ 恒真。这种行**判红**（"该写实词"），
            #   ⛔ 不许用"整句都是 0x??/position N"来占位 —— 那等于把一行免检。
            if len(_vn_body.replace("«V»", "")) < 8:
                doc_fail.append("docs.outputs.fenced_runtime_match %s:%d 围栏输出行抹掉可变段后只剩 %d 个字 —— "
                                "这一行验不了（占位把判据掏空了），请写实词"
                                % (_nm, _i, len(_vn_body.replace("«V»", ""))))
            elif _vn_body not in _real_vn:
                doc_fail.append("docs.outputs.fenced_runtime_match %s:%d 围栏块输出文案 `%s…` 在工具的**真实输出**里找不到"
                                "（若确为工具会打印的新文案，请在 `_real_out_corpus()` 里补一次真实调用）"
                                % (_nm, _i, (_tag + _body2)[:34]))

    # 行号锚点四形：现值面一律 0 命中（本函数第 4 臂，与 docs.navigation.cross_file_sections／docs.navigation.toc_order_and_completeness／docs.outputs.fenced_runtime_match 同族）。
    #   起因（不这么做会漏什么）：行号随平台版本漂移、且**本机不可复核**（同一工程不同版本
    #     行号必不相同）⇒ 本仓早把它列为「已证伪的维护手段」，却一直只是**说法** —— 没有任何
    #     一条判据管它，于是现值面残留 4 处行号 ＋ 2 处「行号取自样本工程版本」的免责句。
    #   ⭐ 面切（最重要的一条）：**只扫现值面**，⛔ 不扫 `plan/`／`rules/` —— 那两面是**历史记录**，
    #     改它等于改写那一刻的结论。判据是「同一个数字，位置决定它是现值还是历史」。
    #   ⚠️ `doc_names` 的扫描面**含 `CHANGELOG.md`**（历史面，实测四形 **6 行 / 8 处**）⇒ 必须**显式排除**，
    #     否则守卫上线即红。⛔ 别把这条排除删掉"求干净"。
    #   ⚠️ 已知盲区：`examples/README.md` 有 1 处四形命中，而它**不在** `doc_names` 里 ⇒ 本臂不扫
    #     （示例说明允许写形态示例）；⛔ 别据此说"全仓 0 命中"。
    #   ⚠️ **本臂无独立守卫编号**（并入 `docs.sections.index_contract` 家族、不开 `toc_completeness_integration`）⇒「把这段整块删掉」**不会被
    #     块名基线抓到**（块名基线只认 `# 17<字母>` 块头，本臂挂在 `_doc_guard_xfile_pt` 体内）。
    #     不开号的理由是制度互斥：基线外新块名须在 `CHANGELOG.md` 被独立提及，而未发布的批不许写
    #     版本段 ⇒ 开号当场撞红。⇒ 这是**已知盲区、不是漏做**；翻掉它要等发布批连带开号。
    #   第 3 形取**5 类扩展名**（`js|py|md|json|xwl`）：只禁恰好撞见的那一种 ＝ 下一个人写 `.py:`
    #     就静默通过。⚠️ `.sql`／`.ts`／无扩展名**不在面内**（扩到全扩展名会与 `a.com:8080` 的
    #     host:port 撞车）⇒ ⛔ 别读成"任何 文件:行号 都禁"。
    #   ⚠️ 第 3 形的**唯一已知误伤**：URL 带端口（`https://a.com/x.js:8080`，匹配文本以 `//` 开头）
    #     ⇒ 含 `//` 的匹配直接放过（真正的行号引用不会含 `//`）。
    _ln4 = (
        ("裸行号 `:N`", re.compile(r"`:[0-9]{1,5}`")),
        ("`L` 编号", re.compile(r"`L[0-9]{1,4}`")),
        ("文件:行号", re.compile(r"[A-Za-z0-9_./-]+\.(?:js|py|md|json|xwl):[0-9]+")),
        ("中文「第 N 行」", re.compile(r"第\s*[0-9]+\s*行")),
    )
    for _nm4, _ls4 in docs.items():
        if _nm4 == "CHANGELOG.md":     # 历史记录：按写入时的事实记，不按现值面判
            continue
        for _i4, _l4 in enumerate(_ls4, 1):
            for _lab4, _rx4 in _ln4:
                _m4 = _rx4.search(_l4)
                if _m4:
                    # ⚠️ 第 3 形的**唯一已知误伤**：URL 带端口（`https://a.com/x.js:8080`）会被
                    #   `文件:行号` 形命中（匹配文本以 `//` 开头）。URL 与"行号锚点"是两回事 ⇒
                    #   含 `//` 的匹配直接放过（真正的行号引用不会含 `//`）。
                    if "//" in _m4.group(0):
                        continue
                    doc_fail.append("行号锚点（%s）%s:%d 出现 `%s` —— 现值面不写行号"
                                    "（行号随平台版本漂移、本机不可复核）；要定位就写**符号名**"
                                    % (_lab4, _nm4, _i4, _m4.group(0)))

@_cap
def _docs_xfile_consistency(root: str, tmp: str, node, failures: list[str]) -> tuple[dict, list[str]]:
    """`_check_docs` 的第 1 段（机械切分，判据文本逐字未改）。

    段内通过 `_S` 共享状态：**读**的先取、**写**的末了写回 —— 拆函数不改变语义，
    也不改变任何一条判据的文本（只多了一层状态搬运）。
    """

    # ---- 17. 文档一致性守卫（跨文件）----
    # 这几类缺陷人眼复核必漏（实测：一轮评审发现的 4 个缺陷里 3 个是"改了这处忘了那处"），所以机械扫。
    doc_fail: list[str] = []
    # 扫描面清单已**移出函数体**（bounded_guard_function_split 有界下沉）⇒ 见模块级常量 `doc_names`（本文件 `_check_docs` 之前）。
    docs: dict = {}
    for nm in doc_names:
        fp = os.path.join(root, nm.replace("/", os.sep))
        # 读不出必须**报红**、不算「没命中」：`PermissionError` 非 `FileNotFoundError`，非 UTF-8 ⇒ `UnicodeDecodeError`（`ValueError` 子类、非 `OSError`）。
        try:
            with open(fp, "r", encoding="utf-8", newline="") as fh:
                docs[nm] = fh.read().splitlines()
        except (OSError, UnicodeDecodeError) as _exc:
            doc_fail.append("文档守卫：读不出 %s（%s: %s）—— 报错，不算「没命中」"
                            % (nm, type(_exc).__name__, _exc))

    # guard: docs.heading.no_emoji emoji 不得进标题
    # 起因：**样式一致性** —— 标题一律纯文本（emoji 只进正文 blockquote）；**非正确性缺陷**。
    #   本仓**无出处**（守卫清账裁定「保留、标无出处」），且**不做迁移** ⇒ 保留机械守卫。
    #   ⚠️ 2026-10-19 复核：接替方（工作区 `doc_lint.py`）**尚无**「标题禁 emoji」规则
    #     （`grep emoji` 命中 0）⇒ 在它落地之前**不得撤本块**，否则该约束完全无守卫。
    for nm, ls in docs.items():
        for i, l in enumerate(ls, 1):
            if l.startswith("#") and any(ch in l for ch in ("⚠", "❗", "✅", "❌")):
                doc_fail.append("%s:%d 标题里混入 emoji" % (nm, i))

    # guard: docs.tables.no_duplicate_rows **任意两份文档**之间不得有逐字重复的表格行（同一张表不该在两处各写一遍）。
    #     原来只比 README↔SKILL —— 实测 SKILL↔faq 也会重复（退出码表就是这么漏掉的）。
    #     起因：只比 README↔SKILL 会漏掉其余文档对之间的重复（退出码表就因 SKILL↔faq 重复而漏检）—— 不扩到任意两文档，同一张表两处各写一遍发现不了。
    # guard_logic_consolidation 迁入：判定逻辑已迁入 `contract_scanner.guard_dup_table_rows`（`_trows` 由本文件注入保单一真源）。
    _scanner_duplicate_rows = _load_contract_scanner()
    if _scanner_duplicate_rows is None:
        doc_fail.append("docs.tables.no_duplicate_rows 表格重复守卫跑不起来：contract_scanner 加载失败 —— 报错，不算通过")
    else:
        doc_fail.extend(_scanner_duplicate_rows.guard_dup_table_rows(docs, trows=_trows))

    # guard: docs.references.sections_resolve 「§N.M」/「见 N.M」引用必须可解析 —— **本文件与跨文件都查**。
    #     原来含 `.md` 的行整行跳过 ⇒ 跨文件引用无人管：把 §五/§四 外移时漏掉两处
    #     （SKILL.md 还指向语义已变的小节、measured-data 指向已搬走的 §5.6）。
    #     判定：以该引用**左侧最近的文档名**为归属；没有则归属本文件。
    #     起因：含 `.md` 的行若整行跳过，跨文件引用就没人管 —— 外移章节后 SKILL.md 指向语义已变的小节、measured-data 指向已搬走的小节，都发现不了。
    _heads = {k: "\n".join(l for l in v if l.startswith("#")) for k, v in docs.items()}
    _base = {k: k.split("/")[-1] for k in docs}
    for nm, ls in docs.items():
        # CHANGELOG 是**历史记录**：里面的 `§5.5`→`§5.6` 是**写入时**的编号，不按当前结构校验
        # （否则每次重排章节都得回头改历史，而历史本来就该原样留着）。
        if nm == "CHANGELOG.md":
            continue
        for i, l in enumerate(ls, 1):
            for m in re.finditer(r"§(\d)\.(\d)|见\s*\*{0,2}(\d)\.(\d)", l):
                g = m.groups()
                a, b = (g[0], g[1]) if g[0] else (g[2], g[3])
                tgt = nm
                near = list(_fn.finditer(l[: m.start()]))
                if near:
                    cand = [k for k, v in _base.items() if v == near[-1].group(1)]
                    if cand:
                        tgt = cand[0]
                if ("### %s.%s" % (a, b)) not in _heads.get(tgt, ""):
                    doc_fail.append("%s:%d 引用 %s §%s.%s，但该文件没有这个编号小节"
                                    % (nm, i, _base.get(tgt, tgt), a, b))

    # guard: docs.references.chapters_resolve 「第 N 章」「第 N 步」也要能解析 —— 原来完全没查这一类引用。
    #     只在**能确定归属 SKILL.md** 时判：本文件是 SKILL，或该行里出现了 SKILL.md。
    #     references 里不带文档名的「第 N 步」多指该文件自己的步骤（如 walkthrough 的教程步骤），不判。
    #     起因：完全不查「第 N 章」「第 N 步」这类引用时，章/步被改名或搬走后就成了死指针、无人发现。
    _sk_lab = set()
    for _l in docs.get("SKILL.md", []):
        _m = re.match(r"^##\s*([" + _cn + r"]+)、", _l)
        if _m:
            _sk_lab.add(_m.group(1))
        _m = re.match(r"^###\s*第\s*(\d)\s*步", _l)
        if _m:
            _sk_lab.add("第" + _m.group(1) + "步")
    for nm, ls in docs.items():
        if nm == "CHANGELOG.md":
            continue
        for i, l in enumerate(ls, 1):
            if nm != "SKILL.md" and "SKILL.md" not in l:
                continue
            for _m in re.finditer(r"第\s*([" + _cn + r"]+)\s*章", l):
                if _m.group(1) not in _sk_lab:
                    doc_fail.append("%s:%d 引用「第%s章」但 SKILL.md 没有该章" % (nm, i, _m.group(1)))
            for _m in re.finditer(r"第\s*(\d)\s*步", l):
                if ("第" + _m.group(1) + "步") not in _sk_lab:
                    doc_fail.append("%s:%d 引用「第%s步」但 SKILL.md 没有该步" % (nm, i, _m.group(1)))

    # guard: docs.content.no_project_paths 去项目化：文档与工具里不得出现任何具体工程的路径（skill 是通用资产）
    # 判据用**结构**而不是业务名黑名单 —— 后者等于把业务名又写进代码里。
    #   · `m?xwl=` 后面必须是占位符（`<…>` / `…`），只有框架端点 `common/` 例外；
    #   · 出现的 `.xwl` 路径若是**多段**且不含占位符标记、又不属于平台自带目录，即视为真实业务路径。
    #     起因：skill 是通用资产 —— 文档或工具里一旦写进具体工程路径／本机盘符路径，就等于绑定某个环境，别人照抄即错。
    # 有界下沉：正则组（`mref` / `paths` / `ok_head` / `generic` / `rx_env` / `skip_env` / `marks`）已移出函数体 ⇒ 见模块级同名常量。
    for nm, ls in docs.items():
        for i, l in enumerate(ls, 1):
            for m in mref.finditer(l):
                g = m.group(1)
                if not (g.startswith("common/") or g.lower().startswith("xxx")):
                    doc_fail.append("%s:%d `m?xwl=%s` 不是占位符（换成 <模块>/… 写法）"
                                    % (nm, i, g[:40]))
            if not skip_env.search(l):
                for _m in rx_env.finditer(l):
                    doc_fail.append("%s:%d 出现**本机路径** `%s`（环境信息，换成通用描述）"
                                    % (nm, i, _m.group(0)))
            if marks.search(l):     # 该行已用占位符 / 示意名写法，路径无须再查
                continue
            for m in paths.finditer(l):
                s = m.group(0)
                if "/" in s:
                    if not ok_head.match(s.split("/")[0]):
                        doc_fail.append("%s:%d 出现业务路径 `%s`"
                                        "（首段应是 `dev` / `examples` / `common` / `…` / `<…>` / `xxx` 这类通用段）"
                                        % (nm, i, s))
                elif not generic.match(s):
                    doc_fail.append("%s:%d 出现单段 `.xwl` 名 `%s`（不是通用示例名）" % (nm, i, s))
    with open(os.path.join(SKILL_ROOT, "scripts", "xwl.py"), "r", encoding="utf-8") as fh:
        for i, l in enumerate(fh.read().splitlines(), 1):
            for m in mref.finditer(l):
                g = m.group(1)
                if not (g.startswith("common/") or g.lower().startswith("xxx")):
                    doc_fail.append("scripts/xwl.py:%d `m?xwl=%s` 不是占位符" % (i, g[:40]))
            if not skip_env.search(l):
                for _m in rx_env.finditer(l):
                    doc_fail.append("scripts/xwl.py:%d 出现**本机路径** `%s`"
                                    "（环境信息，换成通用描述）" % (i, _m.group(0)))
            if marks.search(l):
                continue
            for m in paths.finditer(l):
                s = m.group(0)
                if "/" in s and not ok_head.match(s.split("/")[0]):
                    doc_fail.append("scripts/xwl.py:%d 出现业务路径 `%s`" % (i, s))

    # guard: docs.links.local_targets_exist 文档里指向本地文件的 Markdown 链接必须真的存在
    # 起因：把 FAQ / 自检清单外移到 references/ 时，最容易出现的就是"SKILL.md 指了、
    # 文件却没建 / 后来改名字了"—— 这类断链人眼扫不出来，机械查一下。
    for nm, ls in docs.items():
        base = os.path.dirname(os.path.join(root, nm.replace("/", os.sep)))
        for i, l in enumerate(ls, 1):
            for m in link.finditer(l):
                tgt = os.path.normpath(os.path.join(base, m.group(1)))
                if not os.path.exists(tgt):
                    doc_fail.append("%s:%d 链接指向不存在的文件 -> %s" % (nm, i, m.group(1)))

    # guard: docs.navigation.anti_patterns_entry SKILL.md 必须给出「反模式」的入口
    # 起因：SkillHub 评测的 antiPatternFaq 只给 4.5，理由是"反模式内容散在各章、缺少集中章节"。
    # 内容搬到独立文件后，若主文档没有入口 = 等于没搬，所以钉住。
    if "SKILL.md" in docs:
        if not any("anti-patterns.md" in l for l in docs["SKILL.md"]):
            doc_fail.append("SKILL.md 没有指向 references/anti-patterns.md 的入口")

    # guard: docs.navigation.moved_content_visible **外移点两侧都还在**：主文档留了指针 + 目标文件有承载内容。
    # 起因：把 §五 5.4 / §四 4.1 / §二 2.4 / §七 7.1 的正文搬进 references 后，
    # 任何一侧后来被删或改名，都会变成「主文档说去哪看、去了却没有」—— 这类失义机器可查。
    # ⚠️ 表体已**移出函数体**（bounded_guard_function_split 有界下沉），**后又拆成两张表**（本文件 `_check_docs` 之前）：
    #    `_SPLIT_POINTERS`（指针表）管「主文档该锚点小节里有指向目标文件的指针」，
    #    `_SPLIT_CARRIERS`（承载词表）管「目标文件里这些词还在」。两张表各管一件，互不牵连
    #    （原 `_splits` 一表同时管两件事，主文档一改结构就一起碎）。
    # 断言①-机理（为什么把「全文 contains」收成「锚点小节区间 contains」）：`_dst` **恒**出现在
    #   `SKILL.md` 开头「怎么用」那张参考材料索引表里 ⇒ 只看「全文 contains」时这条臂**恒真**
    #   （等于没有）；收成「锚点小节的区间内 contains」后，才真能发现"该外移点处的局部指针被删"。
    # 残留盲区（**如实**）：区间 contains 仍**只**证明「该文件名出现在该小节」，
    #   **不**证明"该处就是那条指针"（区间内可能恰有别的 `references/` 引用）；
    #   要精确到"指针句"须逐条记句文本 ⇒ 会与措辞漂移持续摩擦，故不做。
    # 删掉它的代价：退回「全文 contains」⇒ 任一局部指针被删也**不红**，
    #   真正还在守的只剩 ②（承载词那半），而 ② 只证"词还在"、不证"语义还在"。
    # 有界下沉：`_region_after_anchor`（纯助手）已移出函数体 ⇒ 见模块级同名函数。
    # 锚点是**去编号的语义关键词**，按「标题包含关键词」匹配（见 `_region_after_anchor`）；
    # 截断仍用命中标题自身的层号。表里记的层号 `_lvl_noted` 必须与命中标题的 `#` 个数一致，
    # 不一致就判红（防锚点关键词命中了错误层级的标题而无人察觉）。

    for _lab, _src, _dst, _anchor, _lvl_noted in _SPLIT_POINTERS:
        _src_lines = docs.get(_src, [])
        _src_mask = _fence_mask(_src_lines)
        _n_hits = sum(
            1 for _k, _l in enumerate(_src_lines)
            if not _src_mask[_k]
            and (_hm := re.match(r"^(#{1,6}) (.*)$", _l))
            and _anchor in _hm.group(2))
        _region, _hit_lvl = _region_after_anchor(_src_lines, _anchor, _lvl_noted)
        if _n_hits > 1:
            doc_fail.append(
                "外移点「%s」：锚点「%s」在 %s 里同层命中 %d 次 —— 唯一性被打破，层号判红兜不住"
                % (_lab, _anchor, _src, _n_hits))
        elif _region is None:
            doc_fail.append(
                "外移点「%s」：锚点「%s」在 %s 里找不到 —— 这是**锚点问题**（锚点行被改或删），不是缺指针"
                % (_lab, _anchor, _src))
        else:
            if _lvl_noted != _hit_lvl:
                doc_fail.append(
                    "外移点「%s」：锚点「%s」记的层号是 %d，命中标题实际是 %d 个 #"
                    % (_lab, _anchor, _lvl_noted, _hit_lvl))
            if _dst not in "\n".join(_region):
                doc_fail.append(
                    "外移点「%s」：%s 的锚点小节「%s」区间内没有指向 %s 的指针"
                    % (_lab, _src, _anchor, _dst))
    for _lab, _dst, _keys in _SPLIT_CARRIERS:
        _body = "\n".join(docs.get(_dst, []))
        _miss = [k for k in _keys if k not in _body]
        if _miss:
            doc_fail.append("外移点「%s」：%s 里找不到承载内容 %s" % (_lab, _dst, _miss))

    # guard: docs.format.markdown_shape 文档格式：表格列数一致 / 标题不跳级 / 代码块闭合 / 无行尾空白 / 末尾有换行。
    #     起因：外移与重排章节时最容易留下这五类瑕疵，而且人眼扫不出来。
    #     ⚠️ 本号另有一处（管 test-prompts 覆盖率：每个子命令至少被一条 prompt 提到）—— 见本文件 `_uncovered` 那段（grep `_uncovered`）。
    for nm, _lines in docs.items():
        _cur = None
        _fence = 0
        _prev = 0
        for i, l in enumerate(_lines, 1):
            s = l.strip()
            if s.startswith("```"):
                _fence += 1
            if s.startswith("|") and s.endswith("|"):
                _body = s.replace("\\|", "\x00")
                _nc = _body.count("|") - 1
                if set(_body) <= set("|-: "):
                    _cur = _nc
                elif _cur is not None and _nc != _cur:
                    doc_fail.append("%s:%d 表格本行 %d 格、表头 %d 格（表格会渲染错）" % (nm, i, _nc, _cur))
            else:
                _cur = None
            if _fence % 2 == 0 and re.match(r"^#{1,6} ", l):
                _lv = len(l) - len(l.lstrip("#"))
                if _prev and _lv > _prev + 1:
                    doc_fail.append("%s:%d 标题跳级（%s→%s）" % (nm, i, "#" * _prev, "#" * _lv))
                _prev = _lv
            if l != l.rstrip():
                doc_fail.append("%s:%d 行尾有多余空白" % (nm, i))
        if _fence % 2:
            doc_fail.append("%s 代码块未闭合（``` 出现 %d 次）" % (nm, _fence))
        try:
            with open(os.path.join(root, nm.replace("/", os.sep)), "rb") as _fh:
                if not _fh.read().endswith(b"\n"):
                    doc_fail.append("%s 末尾没有换行" % nm)
        except (OSError, UnicodeError):
            continue
    doc_fail.extend(_doc_guard_powershell_single_line(docs))

    # guard: docs.claims.declared_counts_match 文档自称的数字必须与实际一致 —— 外移/增删内容后最容易过期的一类。
    #     只按**具体句式**精确核对，不用「N 条」这类粗匹配（那会把反模式条数套到清单上）。
    #     ⚠️ 本号另有一处（管 metadata.json 打包元数据一致性）—— 见本文件 `_mdp` 那段（grep `_mdp`）。
    #     起因：外移或增删内容后，自称数字（FAQ／清单／反模式／prompt 条数）最容易过期，读者会照错数走。
    import json as _json
    _txt = {k: "\n".join(v) for k, v in docs.items()}
    _real = {
        "faq": len(re.findall(r"^\*\*Q：", _txt.get("references/faq.md", ""), re.M)),
        "ck": len(re.findall(r"- \[ \]", _txt.get("references/checklist.md", ""))),
        "ap": len(re.findall(r"^### ", _txt.get("references/anti-patterns.md", ""), re.M)),
    }
    try:
        with open(os.path.join(root, "test-prompts.json"), "r", encoding="utf-8") as _fh:
            _real["tp"] = len(_json.loads(_fh.read()))
    except (OSError, UnicodeError, ValueError) as _exc:
        _real["tp"] = 0
        doc_fail.append("test-prompts.json 读不了或不是合法 JSON：%s" % _exc)
    _sk_txt = _txt.get("SKILL.md", "")
    _rm_txt = _txt.get("README.md", "")
    _claims = []
    for _m in re.finditer(r"\*\*(\d+)\s*条\*\*高频问题", _sk_txt):
        _claims.append(("SKILL §八 FAQ 条数", int(_m.group(1)), _real["faq"]))
    for _m in re.finditer(r"faq\.md\s+#\s*(\d+)\s*条", _rm_txt):
        _claims.append(("README 的 FAQ 条数", int(_m.group(1)), _real["faq"]))
    # faq.md 自身的「**N 条按四组归类**」声明（本文件第 5 行）—— 起因：`faq.md` 首段的
    # 归类总数曾写「24 条」而正文实计 25 条，旧 docs.claims.declared_counts_match 只核 SKILL「**25 条**高频问题」与
    # README「faq.md # N 条」（README 该句常缺=惰性），**faq.md 自身这句无守卫** ⇒ 陈旧数不红。
    # 行首锚 `(?m)^`：只认行首独立成句的声明，行内夹带的「见 **30 条按四组归类** 说明」不计入
    # （否则负例(ii) 无法自洽）。实计侧见 `_real["faq"]`（`^\*\*Q：` 计数）。
    for _m in re.finditer(r"(?m)^\*\*(\d+)\s*条按四组归类\*\*",
                          _txt.get("references/faq.md", "")):
        _claims.append(("FAQ 首段「按四组归类」条数", int(_m.group(1)), _real["faq"]))
    for _m in re.finditer(r"\*\*(\d+)\s*项\*\*清单", _sk_txt):
        _claims.append(("SKILL §九 清单项数", int(_m.group(1)), _real["ck"]))
    for _m in re.finditer(r"checklist\.md\s+#\s*(\d+)\s*项", _rm_txt):
        _claims.append(("README 的清单项数", int(_m.group(1)), _real["ck"]))
    for _m in re.finditer(r"anti-patterns\.md\s+#\s*(\d+)\s*条", _rm_txt):
        _claims.append(("README 的反模式条数", int(_m.group(1)), _real["ap"]))
    for _m in re.finditer(r"test-prompts\.json\s+#\s*(\d+)\s*条", _rm_txt):
        _claims.append(("README 的 prompt 条数", int(_m.group(1)), _real["tp"]))
    # 参考清单里的「清单项数」也要查 —— 正文与参考清单两处会各自漂移
    # （实测漂移一例：正文 §九 改成 30 项，同一文件的参考清单那行还写着 29 项）。
    for _m in re.finditer(r"改完自检清单\*\*：(\d+) 项", _sk_txt):
        _claims.append(("SKILL 参考清单的清单项数", int(_m.group(1)), _real["ck"]))
    for _lab, _got, _exp in _claims:
        if _got != _exp:
            doc_fail.append("自称数字不符：%s 写 %d，实际 %d" % (_lab, _got, _exp))
    # ★ 第 5 类 claim：`check` 的**判定项数**（代码里的判定集合 ↔ 文档里「N 项」的说法）。
    #   起源（不这么做会漏什么）：⑩ 落地时判定项从 8 变 9，文档里 12 处「九项」全靠人工同步 ——
    #     漏一处就是"文档说九项、代码只有八项"，而三种评审法都只看单边、看不出来。
    #   ⛔ **逐句式登记**，不是"整个文件只要有这个词就算"：下面每条形态都写清要匹配的句子，
    #     且**逐处 occurrence 必须被某条形态覆盖**（未被覆盖的 occurrence ⇒ 判红，逼登记）。
    #   数值侧**从代码取**（`checks = {…}` 的集合长度），⛔ 不在这里写死 9。
    # 入口形态（工具两处提示 ＋ 三份文档的调用形态）：见模块级 `_entry_form_problems` 的注释。
    doc_fail.extend(_entry_form_problems(root))
    return docs, doc_fail

