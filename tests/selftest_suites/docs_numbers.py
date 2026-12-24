# -*- coding: utf-8 -*-
"""自称数字、历史跨度残留与表格核对守卫。"""
from __future__ import annotations

import ast
import json
import os
import re

from tests.support.runtime import (
    SKILL_ROOT,
    gate_note as _gate_note,
)
from tests.support.guards import (
    cap as _cap,
)
from tests.selftest_suites.docs_common import _cn2, _fn
from tests.selftest_suites.docs_contract import _doc_guard_root_readme, _doc_guard_version_three, _doc_prompt_cmd_probe

_HIST_LEGAL_CONTENT_RE = (
    re.compile(r"^`:[^`]+`$"),
    re.compile(r"^`L`\+\S+$"),
    re.compile(r"^\| `[^`]+`$"),
)

_HIST_LEGAL_RUNS = {"CHANGELOG": 8, "metadata": 0}

_HIST_FENCE_RE = re.compile(r"^\s*(```|~~~)")

def _hist_span_scan(text):
    """围栏外扫描：返回 `(run2_total, legal_runs, residue_samples)`；残骸 run 数 = 总数 − legal。"""
    total = legal = 0
    samples: list = []
    fence = 0
    for no, line in enumerate(text.splitlines(), 1):
        if _HIST_FENCE_RE.match(line):
            fence += 1
            continue
        if fence % 2 == 1:
            continue
        rs = [(m.start(), m.end() - m.start()) for m in re.finditer(r"`+", line)]
        i = 0
        while i < len(rs):
            s, ln = rs[i]
            if ln != 2:
                i += 1
                continue
            j = i + 1
            while j < len(rs) and rs[j][1] != 2:
                j += 1
            if j >= len(rs):
                total += 1
                samples.append((no, line.strip()[:80]))
                i += 1
                continue
            content = line[s + 2:rs[j][0]].strip()
            total += 2
            if any(rx.match(content) for rx in _HIST_LEGAL_CONTENT_RE):
                legal += 2
            else:
                samples.append((no, content[:40]))
            i = j + 1
    return total, legal, samples

def _doc_guard_hist_span_residue(root: str) -> list:
    """DIST-HIST-SPAN：历史面全文（`CHANGELOG.md` ＋ 归档冻结件 `CHANGELOG-archive.md`）
    ＋ `metadata.update_history[*].summary` 的围栏感知残骸检查。

    只看**围栏外**、反引号 run 长度恰为 2 的 run；白名单见上（内容锚定）。
    **legal 计数按件从内容派生**（根治方案 §6：废硬编码 8）——活层窗口外旧段迁入归档件后，
    两个文件的合法 span 分布会变，写死单文件的常量必误报；判据只看「残骸 run 数＝总数−合法数＝0」，
    不再与固定常量比对（残骸数才是判定语义）。缺 CHANGELOG.md 判红；归档件不存在时按「无旧段」跳过。
    """
    problems: list = []
    # 历史面按件：CHANGELOG.md 必在；CHANGELOG-archive.md 为归档冻结件（活层窗口外的旧版本段）。
    hist_files = [("CHANGELOG.md", True), ("CHANGELOG-archive.md", False)]
    for _rel, _required in hist_files:
        _p = os.path.join(root, _rel)
        if not os.path.exists(_p):
            if _required:
                problems.append("DIST-HIST-SPAN：%s 读不出（文件不存在）" % _rel)
            continue
        try:
            with open(_p, encoding="utf-8", newline="") as f:
                _txt = f.read()
        except OSError as exc:
            problems.append("DIST-HIST-SPAN：%s 读不出（%s）" % (_rel, exc))
            continue
        total, legal, samples = _hist_span_scan(_txt)
        # legal 按件从内容派生（不再与硬编码常量比对）；判据＝残骸 run 数为 0。
        if total - legal:
            problems.append(
                "DIST-HIST-SPAN：%s 有 %d 个空代码 span 残骸 run（围栏外 run=2 总数 %d − "
                "白名单 %d）；行例：%r" % (_rel, total - legal, total, legal, samples[:3]))
    md_path = os.path.join(root, "metadata.json")
    try:
        with open(md_path, encoding="utf-8-sig") as f:
            md = json.load(f)
    except (OSError, ValueError) as exc:
        return problems + ["DIST-HIST-SPAN：metadata.json 读不出/解析失败（%s）" % exc]
    mtotal = mlegal = 0
    msamp: list = []
    for h in md.get("update_history", []):
        sm = h.get("summary", "")
        if not isinstance(sm, str):
            continue
        t, lg, sp = _hist_span_scan(sm)
        mtotal += t
        mlegal += lg
        msamp += [("summary.version=%s" % h.get("version"), c[1]) for c in sp[:2]]
    if mtotal - mlegal:
        problems.append(
            "DIST-HIST-SPAN：metadata.update_history[*].summary 有 %d 个空代码 span 残骸 run；例：%r"
            % (mtotal - mlegal, msamp[:3]))
    return problems

_COUNT_CN = {
    1: "一", 2: "二", 3: "三", 4: "四", 5: "五",
    6: "六", 7: "七", 8: "八", 9: "九", 10: "十",
}

_COUNT_FORMS = (
    (r"`check` 共 \*\*%s项\*\*", "SKILL 的 check 总述"),
    (r"不计入上面%s项", "SKILL 的 --controls 不计入"),
    (r"第 \d+ 步的%s项", "SKILL 的步骤 check 项"),
    (r"%s项校验", "工具与说明里的 check 项校验"),
    (r"%s项分别查什么", "faq 的 check 项分别查什么"),
    (r"不计入这%s项", "faq 的 controls 不计入 check 项"),
    (r"也不计入%s项", "faq 的 controls 也不计入 check 项"),
    (r"上面那张%s项表", "faq 的 check 项表"),
    (r"%s项里哪几项", "faq 的 check 项里哪几项真跑了"),
    (r"默认%s项", "examples 的默认 check 项"),
    (r"%s项全绿", "examples 的 check 项全绿"),
)

_COUNT_DOC_FILES = ("SKILL.md", "README.md", "references/faq.md", "examples/README.md")

_COUNT_PROMPT_TARGETS = (1, 12, 18, 21)

_COUNT_DIAG = "COUNT-DOC-GUARD"

def _count_guard_line(text: str, pos: int) -> int:
    return text[:pos].count("\n") + 1

def _count_guard_issue(slice_id: str, message: str) -> str:
    return "%s [%s] %s" % (_COUNT_DIAG, slice_id, message)

def _count_guard_read(root: str, rel: str):
    path = os.path.join(root, rel.replace("/", os.sep))
    if not os.path.exists(path):
        return None, "文件不存在"
    if not os.path.isfile(path):
        return None, "不是普通文件（读取失败）"
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read(), None
    except (OSError, UnicodeError) as exc:
        return None, "读取失败（%s）" % exc

def _count_guard_slices(root: str):
    """按固定顺序返回数字声明扫描切片与结构错误，不读取任何历史记录字段。"""
    slices = []
    issues = []

    for rel in _COUNT_DOC_FILES:
        text, err = _count_guard_read(root, rel)
        if err:
            issues.append(_count_guard_issue(rel, err))
        elif not text.strip():
            issues.append(_count_guard_issue(rel, "切片为空"))
        else:
            slices.append((rel, text))

    rel = "metadata.json"
    text, err = _count_guard_read(root, rel)
    if err:
        issues.append(_count_guard_issue("metadata.core_capabilities", err))
    else:
        try:
            meta = json.loads(text)
        except ValueError as exc:
            issues.append(_count_guard_issue("metadata.core_capabilities", "JSON 解析失败（%s）" % exc))
        else:
            caps = meta.get("core_capabilities") if isinstance(meta, dict) else None
            if not isinstance(caps, list) or not caps:
                issues.append(_count_guard_issue(
                    "metadata.core_capabilities", "结构为空或不是非空数组"))
            elif not all(isinstance(item, str) for item in caps):
                issues.append(_count_guard_issue(
                    "metadata.core_capabilities", "数组元素必须全为字符串"))
            elif not any(item.strip() for item in caps):
                issues.append(_count_guard_issue(
                    "metadata.core_capabilities", "切片为空"))
            else:
                slices.append(("metadata.core_capabilities", "\n".join(caps)))

    rel = "scripts/wb_xwl/cli.py"
    text, err = _count_guard_read(root, rel)
    if err:
        rel = "scripts/xwl.py"
        text, err = _count_guard_read(root, rel)
    if err:
        issues.append(_count_guard_issue("xwl.py:module-doc", err))
        issues.append(_count_guard_issue("xwl.py:check-help", err))
    else:
        try:
            tree = ast.parse(text)
        except SyntaxError as exc:
            msg = "Python 解析失败（%s）" % exc
            issues.append(_count_guard_issue("xwl.py:module-doc", msg))
            issues.append(_count_guard_issue("xwl.py:check-help", msg))
        else:
            module_doc = ast.get_docstring(tree, clean=False) or ""
            if module_doc.strip():
                slices.append(("xwl.py:module-doc", module_doc))
            else:
                issues.append(_count_guard_issue("xwl.py:module-doc", "模块说明为空"))
            check_calls = []
            for node in ast.walk(tree):
                if not (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_parser"
                    and node.args
                ):
                    continue
                first = node.args[0]
                if isinstance(first, ast.Constant) and first.value == "check":
                    check_calls.append(node)
            if not check_calls:
                issues.append(_count_guard_issue(
                    "xwl.py:check-help", "找不到 add_parser(\"check\", …)"))
            else:
                node = min(check_calls, key=lambda item: getattr(item, "lineno", 0))
                check_help = ast.get_source_segment(text, node) or ""
                if check_help.strip():
                    slices.append(("xwl.py:check-help", check_help))
                else:
                    issues.append(_count_guard_issue(
                        "xwl.py:check-help", "check help 切片为空"))

    rel = "test-prompts.json"
    text, err = _count_guard_read(root, rel)
    if err:
        issues.append(_count_guard_issue("test-prompts.expected", err))
        for target in _COUNT_PROMPT_TARGETS:
            issues.append(_count_guard_issue(
                "test-prompts.expected#%d" % target, err))
    else:
        try:
            prompts = json.loads(text)
        except ValueError as exc:
            issues.append(_count_guard_issue(
                "test-prompts.expected", "JSON 解析失败（%s）" % exc))
            for target in _COUNT_PROMPT_TARGETS:
                issues.append(_count_guard_issue(
                    "test-prompts.expected#%d" % target, "JSON 解析失败"))
        else:
            if not isinstance(prompts, list) or not prompts:
                issues.append(_count_guard_issue(
                    "test-prompts.expected", "结构为空或不是非空数组"))
            else:
                by_id = {}
                expected_values = []
                for item in prompts:
                    if not isinstance(item, dict):
                        continue
                    if isinstance(item.get("id"), int):
                        by_id[item["id"]] = item
                    expected = item.get("expected")
                    if isinstance(expected, str) and expected.strip():
                        expected_values.append(expected)
                if expected_values:
                    slices.append(("test-prompts.expected", "\n".join(expected_values)))
                else:
                    issues.append(_count_guard_issue(
                        "test-prompts.expected", "expected 集合为空"))
                for target in _COUNT_PROMPT_TARGETS:
                    item = by_id.get(target)
                    expected = item.get("expected") if isinstance(item, dict) else None
                    slice_id = "test-prompts.expected#%d" % target
                    if not isinstance(expected, str) or not expected.strip():
                        issues.append(_count_guard_issue(slice_id, "expected 为空或缺失"))
                    else:
                        slices.append((slice_id, expected))
    return slices, issues

def _count_guard_scan(root: str, expected: int):
    """只读扫描已登记句式；错数只在登记形态内识别，不把任意 N 项当总数。"""
    slices, issues = _count_guard_slices(root)
    expected_cn = _COUNT_CN.get(expected, str(expected))
    others = tuple((num, cn) for num, cn in _COUNT_CN.items() if num != expected)
    hits = 0
    for slice_id, text in slices:
        spans = []
        for form, _label in _COUNT_FORMS:
            pattern = form % expected_cn
            for match in re.finditer(pattern, text):
                spans.append((match.start(), match.end()))
                hits += 1
        if not spans:
            issues.append(_count_guard_issue(
                slice_id, "已登记句式零命中（期望「%s项」）" % expected_cn))

        wrong = []
        seen = set()
        for _num, cn in others:
            for form, label in _COUNT_FORMS:
                pattern = form % cn
                for match in re.finditer(pattern, text):
                    key = (match.start(), match.end(), label)
                    if key in seen:
                        continue
                    seen.add(key)
                    wrong.append(
                        "%s:%d「%s」"
                        % (
                            slice_id,
                            _count_guard_line(text, match.start()),
                            text[max(0, match.start() - 16):match.end() + 8].replace("\n", " "),
                        )
                    )
        if wrong:
            issues.append(_count_guard_issue(
                slice_id, "登记句式内出现错数：%s" % "；".join(sorted(wrong)[:8])))

        uncovered = []
        for match in re.finditer(expected_cn + "项", text):
            if not any(start <= match.start() < end for start, end in spans):
                uncovered.append(
                    "%s:%d「%s」"
                    % (
                        slice_id,
                        _count_guard_line(text, match.start()),
                        text[max(0, match.start() - 16):match.end() + 8].replace("\n", " "),
                    )
                )
        if uncovered:
            issues.append(_count_guard_issue(
                slice_id, "出现未登记句式：%s" % "；".join(uncovered[:8])))
    return issues, hits, len(slices)

def _count_guard_expected(root: str):
    text, err = _count_guard_read(root, "scripts/wb_xwl/check.py")
    if err:
        text, err = _count_guard_read(root, "scripts/xwl.py")
    if err:
        return ()
    match = re.search(r"checks = \{([0-9,\s]+)\}", text)
    if not match:
        return ()
    return tuple(
        value for value in match.group(1).replace(" ", "").split(",") if value
    )

def _count_guard_cli(root: str):
    expected = _count_guard_expected(root)
    if expected:
        return _count_guard_scan(root, len(expected))
    slices, issues = _count_guard_slices(root)
    if not any("[xwl.py:module-doc]" in issue for issue in issues):
        issues.append(_count_guard_issue(
            "xwl.py:module-doc", "取不到 checks = {…}，无法确定 check 判定项数"))
    if not any("[xwl.py:check-help]" in issue for issue in issues):
        issues.append(_count_guard_issue(
            "xwl.py:check-help", "取不到 checks = {…}，无法确定 check 判定项数"))
    return issues, 0, len(slices)

@_cap
def _docs_numbers_and_tables(root: str, docs: dict, doc_fail: list[str], *, count_guard_done: bool = True) -> tuple[set, set, bool]:
    """`_check_docs` 的第 2 段（机械切分，判据文本逐字未改）。

    段内通过 `_S` 共享状态：**读**的先取、**写**的末了写回 —— 拆函数不改变语义，
    也不改变任何一条判据的文本（只多了一层状态搬运）。
    """
    # ⚠️ 跨段键一律 `.get(默认)`（双保险：即便将来有人新增一段却忘了在 `_S` 里初始化，也不崩）。
    #    必填键（建 `_S` 时就给的 `doc_fail` / `docs` / `root`）仍**硬取** —— 它们缺席是调用方坏了，
    #    应当当场炸，不是静默用默认值。默认值口径见 `_check_docs` 建 `_S` 处的注释。
    _txt = {k: "\n".join(v) for k, v in docs.items()}
    _sk_txt = _txt.get("SKILL.md", "")
    _base: dict = {}
    _chk_m = None
    _fence = False
    _i = 0
    _j = 0
    _l = ""
    _m = None
    if not count_guard_done:
        if not _chk_m:
            doc_fail.append("自称数字不符：取不到 `checks = {…}` ⇒ 无法核对「N 项」这类说法")
        else:
            _chk_n = len([_x for _x in _chk_m.group(1).replace(" ", "").split(",") if _x])
            _count_issues, _n_hit, _n_slices = _count_guard_scan(root, _chk_n)
            doc_fail.extend(_count_issues)
            if not _count_issues:
                print("[ok]  自称数字（check 判定项数）：代码 %d 项 ↔ %d 个声明切片 %d 处已登记句式，"
                      "逐处覆盖无遗漏（%d 条句式；历史记录段精确豁免）"
                      % (_chk_n, _n_slices, _n_hit, len(_COUNT_FORMS)))

    # 注意：上面那几条针对 **README** 的计数断言（`faq.md # N 条` 等）现在是**惰性**的 ——
    # README 的目录树已不再写各文件的条数（两处维护必然漂移），计数只留在各文件自己 + SKILL。
    # 它们留着是为了"哪天有人把计数写回 README 时立刻查"，不是死代码。

    # guard: docs.prompts.cli_coverage 测试 prompt 的**覆盖度**（比"条数对不对"有用得多）：每个子命令至少要被一条 prompt
    #     提到 —— 否则"新加了命令，但评测语料里没人测它"会一直没人发现。
    #     实测：`diffguard` 会在 prompt 语料里出现 **0 次**（其余 14 个命令都有），
    #     而三种评审方法（darwin / TRACE / 文档审计）**没有一个能看见这件事**。
    #     ⚠️ 本号另有一处（管 文档格式五查：表格列数/标题跳级/代码块闭合/行尾空白/末尾换行）—— 见本文件 `行尾有多余空白`（grep `行尾有多余空白`）。
    #     起因：新加子命令但评测语料里没人测它 ⇒ 无人发现（实测 `diffguard` 在语料里出现 0 次，三种评审法都没看见）。
    try:
        with open(os.path.join(root, "test-prompts.json"), "r", encoding="utf-8") as _fh:
            _tps = json.load(_fh)
        _tp_text = " ".join((str(t.get("prompt", "")) + " " + str(t.get("expected", "")))
                            for t in _tps)
        with open(os.path.join(SKILL_ROOT, "scripts", "xwl.py"), "r", encoding="utf-8") as _fh:
            _allsubs = sorted(set(re.findall(r'sub\.add_parser\(\s*"([a-z]+)"', _fh.read())))
        _uncovered = [_s for _s in _allsubs if _s not in _tp_text]
        if _uncovered:
            doc_fail.append("test-prompts.json 里没有任何 prompt 覆盖这些子命令：%s" % _uncovered)
    except (OSError, ValueError) as _exc:
        doc_fail.append("test-prompts.json 读不了或不是合法 JSON：%s" % _exc)

    # ⭐ 并入本块（docs.prompts.cli_coverage）：**文档里写给用户看的命令样例，照抄必须跑得通**（`doc_command_parseability` 的通用解析式守卫）。
    #     起因：`doc_command_parseability` 裁定「登记为已知无守卫、⛔ 不加窄守卫」（硬编码某个 flag 名属"纸糊式"）——
    #     正解即本臂：逐条喂 `build_parser().parse_args()`，与具体 flag / 子命令清单无关。
    #     抽取面与跳过口径见模块级 `_PROMPT_CMD_RE` 上方注释（**可枚举、不写死文件清单**）。
    #     ⚠️ 与 docs.prompts.cli_coverage 同属一类：**样例/语料必须与命令行接口同步**（那边是 test-prompts 的覆盖度，
    #     这边是文档样例的可解析性）⇒ 故并入、⛔ 不新开块名（新块名会撞 `_DOC_GUARD_BLOCK_BASE`）。
    _pc_bad, _pc_n, _pc_skip = _doc_prompt_cmd_probe(root)
    if _pc_bad:
        doc_fail.append(_pc_bad)
    else:
        print("[ok]  文档命令样例可解析：%d 条 `xwl.py <命令>` 照抄全部能被解析器接住"
              "（另有模板记法 %d 条：`…`／`|` 截到记号前、可选组舍去后**也判过**，不因带省略号就免检）"
              % (_pc_n, _pc_skip))

    # guard: docs.metadata.package_consistency 打包元数据必须与 SKILL.md 一致。`metadata.json` 是**平台与本地评测器读的**打包声明
    #     （TRACE 的 T/R/E 维直接看它），却一直没有守卫 —— 版本号 / name / references 列表
    #     一旦漂移，评测读到的就是错的。而三种评审方法都只看工作树，**看不出这个**。
    #     ⚠️ 本号另有一处（管 文档自称数字）—— 见本文件 `自称数字不符`（grep `自称数字不符`）。
    #     起因：metadata.json 是平台与本地评测器读的打包声明却长期无守卫 —— version／name／references 一旦漂移，评测读到错值，而评审只看工作树、看不出。
    _mdp = os.path.join(root, "metadata.json")
    if not os.path.exists(_mdp):
        doc_fail.append("缺少 metadata.json（SkillHub 打包与平台评测会读它）")
    else:
        try:
            with open(_mdp, "r", encoding="utf-8") as _fh:
                _md = json.load(_fh)
            _skv = re.search(r"^version:\s*(\S+)", _sk_txt, re.M)
            if _skv and _md.get("version") != _skv.group(1):
                doc_fail.append("metadata.json 的 version=%r 与 SKILL.md 的 %r 不一致"
                                % (_md.get("version"), _skv.group(1)))
            _skn = re.search(r"^name:\s*(\S+)", _sk_txt, re.M)
            if _skn and _md.get("name") != _skn.group(1):
                doc_fail.append("metadata.json 的 name=%r 与 SKILL.md 的 %r 不一致"
                                % (_md.get("name"), _skn.group(1)))
            _mdrefs = sorted(os.path.basename(str(x)) for x in (_md.get("references") or []))
            _dkrefs = sorted(f for f in os.listdir(os.path.join(root, "references"))
                             if f.endswith(".md"))
            if _mdrefs != _dkrefs:
                doc_fail.append("metadata.json 的 references 列表与磁盘不一致：声明 %s / 实际 %s"
                                % (_mdrefs, _dkrefs))
            # ⭐ `references` 数组 ↔ `layers` 键集**双向相等** ＋ 数组内不得重复（层归属迁进
            #     metadata.json 后新增的对账臂）。
            #     起因（不这么做会漏什么）：层归属的唯一真源已是 `layers`，但"哪些文件随包发布"仍是
            #     `references` 数组 —— 两处各说一套时**没有单条守卫能同时看到两侧**：`docs.layers.ownership` 按磁盘实际
            #     文件查 `layers`（看不到"数组里还留着一条已删文件"），而上一行只比数组与磁盘（看不到
            #     `layers` 的键）。故在此双面对账。
            #     ⚠️ 覆盖关系（如实登记）：在本守卫集下它**不是唯一命中者** —— 任何一处不一致通常也会
            #       被上一行（数组 vs 磁盘）或 `docs.layers.ownership` 的"多出来的键"打中；本臂的价值是**报错文案直接指向
            #       "两处不一致"**，以及在磁盘列不出文件时仍能对账。
            _mdlay = _md.get("layers")
            if isinstance(_mdlay, dict):
                _lk = {str(_k) for _k in _mdlay}
                _rk = {str(_x) for _x in (_md.get("references") or [])}
                if _lk != _rk:
                    doc_fail.append("metadata.json 的 `layers` 键集与 `references` 数组不一致："
                                    "只在 references 不在 layers：%s ／ 只在 layers 不在 references：%s"
                                    % (sorted(_rk - _lk), sorted(_lk - _rk)))
            _rraw = [str(_x) for _x in (_md.get("references") or [])]
            _rdup = sorted({_x for _x in _rraw if _rraw.count(_x) > 1})
            if _rdup:
                doc_fail.append("metadata.json 的 `references` 数组里有重复项（同一份登记 ≥2 次）：%s" % _rdup)
            # ⭐ 打包声明与变更记录的**措辞对账**（note 级：⛔ 不进 `doc_fail`、⛔ 不改 `rc`）。
            #     起因（现象）：`update_history` 段按历史记录语义整段豁免，于是「同一事实在打包声明的
            #     最新版 summary 与变更记录里措辞不一致」无人发现 —— 最新版 summary 里的某个标识，
            #     在 CHANGELOG 与其余交付物正文里都找不到，读的人无从判断它指代什么。
            #     只提示、不下判：差集非空也可能是包内无法解析的内部标号，须人工确认。
            #     `update_history` 缺失／不是 list／首元素不是 dict／`summary` 缺失 ⇒ 静默跳过。
            _idn_re = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]{1,4}\d{1,3}(?![A-Za-z0-9])|#\d{1,3}")
            _idn_hist = _md.get("update_history")
            _idn_own = set()
            if isinstance(_idn_hist, list) and _idn_hist and isinstance(_idn_hist[0], dict):
                _idn_sum = _idn_hist[0].get("summary")
                if isinstance(_idn_sum, str):
                    _idn_own = set(_idn_re.findall(_idn_sum))
            if _idn_own:
                _idn_pool = set()
                for _idn_t in _txt.values():
                    _idn_pool.update(_idn_re.findall(_idn_t if isinstance(_idn_t, str) else str(_idn_t)))
                try:
                    with open(os.path.join(root, "CHANGELOG.md"), "r", encoding="utf-8") as _idn_fh:
                        _idn_pool.update(_idn_re.findall(_idn_fh.read()))
                except OSError:
                    pass
                _idn_cand = sorted(_idn_own - _idn_pool)
                if _idn_cand:
                    _gate_note("docs.metadata.package_consistency-note 交付物标识一致性：最新版 summary 出现 %d 个别处没有的标识 %s"
                          " ⇒ 可能是包内无法解析的内部标号，须人工确认（不进 rc）"
                          % (len(_idn_cand), "、".join(_idn_cand)))
            # ⭐ 版本三处机械对账：CHANGELOG 首段 ↔ metadata.version ↔ update_history[0]
            doc_fail.extend(_doc_guard_version_three(root, _md))
        except (OSError, ValueError) as _exc:
            doc_fail.append("metadata.json 读不了或不是合法 JSON：%s" % _exc)
    # DIST-HIST-SPAN：历史文档空代码 span 残骸（围栏感知；白名单自校验 8/0）
    doc_fail.extend(_doc_guard_hist_span_residue(root))

    # guard: docs.checklist.delta_counts 清单的「改已有文件 X + 新建文件 Y」拆分须与参考清单实算一致（SKILL.md 内该形态出现 1 处；`finditer` 会核全部命中）
    #     起因：`SKILL.md` 自称的「改已有文件 X ＋ 新建文件 Y」拆分数字与实际参考清单不一致时**无人守**
    _grp2: dict = {}
    _g2 = None
    for _l in _txt.get("references/checklist.md", "").split("\n"):
        if _l.startswith("## "):
            _g2 = _l[3:].strip()
            _grp2[_g2] = 0
        elif _g2 and re.match(r"^- \[ \]", _l):
            _grp2[_g2] += 1
    _new2 = sum(v for k, v in _grp2.items() if "新建" in k)
    _old2 = sum(_grp2.values()) - _new2
    for _m in re.finditer(r"（改已有文件 (\d+)(?: 项)? \+ 新建文件 (\d+)(?: 项)?）", _sk_txt):
        if int(_m.group(1)) != _old2 or int(_m.group(2)) != _new2:
            doc_fail.append("清单拆分不符：SKILL.md 写「%s + %s」，实际「%d + %d」"
                            % (_m.group(1), _m.group(2), _old2, _new2))
    # guard: docs.diffguard.description_matches 判据描述一致性：`diffguard` 的**主判据是定义级**的（工作区某行 == 基线连续多行
    #     去掉续行符后拼接），而「续行符净减少 且 最长行显著变长」只是**粗筛**。
    #     凡把后者**当成判据来陈述**（"判据是…"/"比…"）却不标明"粗筛"的，都是升级判据时
    #     漏改的旧描述 —— 实测漏过 README 工具速查表 / checklist / faq 三处（正文改了、侧翼没跟上）。
    #     注意判据要"窄"：仅仅**提到**「最长行」不算 —— SKILL.md 2.3 有一段专门复盘
    #     "为什么不能只用最长行这一条"，那里提到它是**正确**的（误报就出在这）。
    #     围栏内的**工具真实输出**也要跳过（那里出现"最长行"是统计行原文）。
    #     起因：判据升级时最容易漏改侧翼的描述（实测漏 README 速查表／checklist／faq 三处）—— 正文改了、侧翼没跟上。
    for _nm, _ls in docs.items():
        if _nm == "CHANGELOG.md":
            continue
        _fence = False
        for _i, _l in enumerate(_ls):
            if _l.strip().startswith("```"):
                _fence = not _fence
                continue
            if _fence:
                continue
            _asserts = ("续行符净减少" in _l
                        or ("最长行" in _l and ("判据" in _l or "比" in _l)))
            if _asserts:
                _win = "\n".join(_ls[max(0, _i - 5): _i + 6])
                if "粗筛" not in _win:
                    doc_fail.append("%s:%d 把「续行符净减少 / 最长行」当成判据陈述，"
                                    "却没标明它只是**粗筛**（主判据是定义级的）：%s"
                                    % (_nm, _i + 1, _l.strip()[:60]))
    with open(os.path.join(SKILL_ROOT, "scripts", "xwl.py"), "r", encoding="utf-8") as _fh:
        _subs = set(re.findall(r'sub\.add_parser\(\s*"([a-z]+)"', _fh.read()))
    # 取**第一列**里出现的全部反引号命令名 —— 一行里可以合并几个命令
    # （如 ``| `sql` / `events` | …``），所以不能只认行首那一个。
    _tbl = set()
    for _ln in _sk_txt.splitlines():
        if not _ln.startswith("|") or _ln.count("|") < 2:
            continue
        _cell = _ln.split("|")[1]
        _tbl.update(re.findall(r"`([a-z]+)[^`]*`", _cell))
    if _subs - _tbl:
        doc_fail.append("SKILL 工具表没覆盖这些子命令：%s" % sorted(_subs - _tbl))

    #   —— 以下为**原 `exclusive_assertion_description` 的排他性断言**（并入本块，⛔ 不新开块名）：
    #      与上面那条同属一件事的**两个面** —— A 面：把「粗筛」当成判据陈述算漏改；
    #      B 面：说压平「只有 git diff / 只能靠人工」能发现、却不提 `diffguard`。
    #      ⛔ 两条判据都要保留：合并只省块名，不省判据。
    #     它所在的**小节**里必须出现 `diffguard`。
    #     只匹配字面词「续行符净减少 / 最长行」的守卫会漏掉"只有 `git diff` 能发现"
    #     这类同义改写 —— 实测漏掉 2 处，其中一处还是**文件内部自相矛盾**
    #     （同文件别处正说 diffguard 是唯一的自动化防线）。
    #     判据按**小节**取而不是按行取：同一节里出现过 diffguard 就算交代过了。
    #     起因：只匹配字面词的守卫会漏同义改写（实测漏 2 处、其一自相矛盾）—— 换个说法就不认了。
    for _nm, _ls in docs.items():
        if _nm == "CHANGELOG.md":      # 历史文档，按写入时的事实记，不回改
            continue
        _sec_start, _fence = 0, False
        for _i, _l in enumerate(_ls):
            if _l.strip().startswith("```"):
                _fence = not _fence
                continue
            if _fence:
                continue
            if re.match(r"^#{1,4}\s", _l):
                _sec_start = _i
                continue
            if not re.search(r"(只有|唯一|只能靠)[^。；\n]{0,30}(git diff|人工|手动)", _l):
                continue
            _sec_end = len(_ls)
            for _j in range(_i + 1, len(_ls)):
                if re.match(r"^#{1,4}\s", _ls[_j]):
                    _sec_end = _j
                    break
            _sec = "\n".join(_ls[_sec_start:_sec_end])
            if ("压平" in _sec or "压成一行" in _sec or "合并行" in _sec) \
                    and "diffguard" not in _sec:
                doc_fail.append("%s:%d 「%s」说压平只有 `git diff` / 只能靠人工能发现，"
                                "但该小节里没有 `diffguard`（它已能自动发现）"
                                % (_nm, _i + 1, _l.strip()[:48]))

    # guard: docs.sections.index_contract 索引与节号：中文节号（`§五` / `§7`）可解析 + 导航表目标存在 +
    #     references 无孤儿/悬空 + README 目录树里的文件都在磁盘上。
    #     起因：压缩时材料清单与章节被搬动，索引/节号最容易「指了却没有」；references 里的孤儿与悬空文件也没人发现。
    def _has_sec(relp, key):
        for _l in docs.get(relp, []):
            if re.match(r"^##\s*" + re.escape(key) + r"\s*[、.]", _l):
                return True
        return False

    for nm, ls in docs.items():
        if nm == "CHANGELOG.md":
            continue
        for i, l in enumerate(ls, 1):
            # ⚠️ 数字分支加**内层**负前瞻 `(?!\d*\s*\.\d)`：只写外层 `(?!\s*\.\d)` 时，`\d+` 会
            #   在 `§12.3` 上贪吃 `12`、前瞻遇 `.3` 失败后**回退**成 `1`，把两位节号误判为 `§1`
            #   （既有 bug、非本版引入）。内层用 `\d*` 吃住整串数字再判，回溯即被堵死 ⇒ `§12.3`
            #   整体**不匹配**本臂（它归 `docs.navigation.cross_file_sections` 按标题文本判）。`§二.3` 类中文点号本就不该出现，
            #   外层前瞻保留作兜底。**去重**：由此本臂不再与 `docs.navigation.cross_file_sections` 在同一 `§N.M` 上各报一行。
            for _m in re.finditer(r"§\s*([" + _cn2 + r"]+|\d+(?!\d*\s*\.\d))(?!\s*\.\d)", l):
                _near = list(_fn.finditer(l[: _m.start()]))
                _tg = None
                if _near:
                    _c = [k for k, v in _base.items() if v == _near[-1].group(1)]
                    if _c:
                        _tg = _c[0]
                elif nm.startswith("references/") and "SKILL.md" in l:
                    _tg = "SKILL.md"
                if _tg is None:
                    continue      # 「见 §1」这类缩写没有文档名，判不了归属，放过
                if not _has_sec(_tg, _m.group(1)):
                    doc_fail.append("%s:%d 引用 §%s，但 %s 没有该编号小节"
                                    % (nm, i, _m.group(1), _base.get(_tg, _tg)))
    for i, l in enumerate(docs.get("SKILL.md", []), 1):
        _m = re.match(r"^\|\s*[^|]+\|\s*([^|]+)\|\s*$", l)
        if not _m:
            continue
        for _cm in re.finditer(r"第\s*([" + _cn2 + r"]+)\s*章", _m.group(1)):
            if not _has_sec("SKILL.md", _cm.group(1)):
                doc_fail.append("SKILL.md:%d 导航表指向「第%s章」，但没有这一章" % (i, _cm.group(1)))
        for _fm in re.finditer(r"references/([a-z0-9-]+\.md)", _m.group(1)):
            if not os.path.exists(os.path.join(root, "references", _fm.group(1))):
                doc_fail.append("SKILL.md:%d 导航表指向 %s，但文件不存在" % (i, _fm.group(1)))
    _listed = set(re.findall(r"references/([a-z0-9-]+\.md)", _sk_txt))
    # 列不出 references/ ⇒ **报红**且**跳过**孤儿/缺失两侧比较（读不出要报错、不算「没命中」；在空集合上默默通过＝静默降级）。
    try:
        _on_disk = set(f for f in os.listdir(os.path.join(root, "references")) if f.endswith(".md"))
        _on_disk_ok = True
    except OSError as _exc:
        _on_disk, _on_disk_ok = set(), False
        doc_fail.append("文档守卫：列不出 references/ 目录（%s: %s）—— 报错，不算「没命中」；"
                        "本轮跳过孤儿/缺失两侧比较" % (type(_exc).__name__, _exc))
    # 仓库根 README 机械守卫（不在本守卫的 root=SKILL_ROOT 扫描面；⛔ 不新开块名）
    doc_fail.extend(_doc_guard_root_readme())
    return _listed, _on_disk, _on_disk_ok

