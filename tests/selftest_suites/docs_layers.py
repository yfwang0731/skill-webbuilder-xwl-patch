# -*- coding: utf-8 -*-
"""层归属、体量/帮助上限、分发面自包含、函数行数与章节顺序守卫。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import re

from tests.support.runtime import (
    STATE,
    DEV_REPO_ROOT,
    SKILL_ROOT,
    gate_note as _gate_note,
)
from tests.runner.reporting import (
    doc_guard_block_ids as _doc_guard_block_ids,
    doc_guard_block_mismatch as _doc_guard_block_mismatch,
)
from tests.support.guards import (
    cap as _cap,
    scan_cap_functions_static,
)
from wb_xwl import cli as wb_cli
from wb_xwl import controls as wb_controls
from tests.selftest_suites.docs_common import (
    _AUTH_STEMS,
    _DECL_LAYER,
    _META_REQUIRED_FIELDS,
    _auth_layer_misfits,
    _authority_files,
    _chron,
    _chron_exempt,
    _cn,
    _date_re,
    _date_verb,
    _docs_git_arm,
    _git_scan_scope,
    _help_caps,
    _history_skip,
    _layers_map,
    _load_contract_scanner,
    _mask_python_strings,
    _read_doc_chars,
    _real_out_corpus,
    _refs_md,
    _self_contained_code_allow,
    _self_contained_code_pattern,
    _self_contained_docs,
    _self_contained_process_pattern,
    _self_contained_section_pattern,
    _trig,
    _ver_re,
)
from tests.selftest_suites.docs_contract import (
    _ABSENT_S_PROBE,
    _desc_block,
    _src_line_ref_fails,
    _src_ref_abspath,
)
from tests.selftest_suites.docs_xfile import _doc_guard_xfile_pt, _measurement_hits, _measurement_regression_failures

@_cap
def _docs_layers_and_distribution(root: str, tmp: str, docs: dict, doc_fail: list[str], _listed: set, _on_disk: set, _on_disk_ok: bool) -> list[str]:
    """`_check_docs` 的第 3 段（机械切分，判据文本逐字未改）。

    段内通过 `_S` 共享状态：**读**的先取、**写**的末了写回 —— 拆函数不改变语义，
    也不改变任何一条判据的文本（只多了一层状态搬运）。
    """
    # ⚠️ 跨段键一律 `.get(默认)`（双保险：即便将来有人新增一段却忘了在 `_S` 里初始化，也不崩）。
    #    必填键（`doc_fail` / `docs` / `root` / `tmp`）仍**硬取**：它们缺席是调用方坏了。
    _sk_txt = "\n".join(docs.get("SKILL.md", ()))
    _rm_txt = "\n".join(docs.get("README.md", ()))
    _nogit_arms: list[str] = []
    if _on_disk_ok:
        if _on_disk - _listed:
            doc_fail.append("references 里有 SKILL.md 从未提到的文件（孤儿）：%s" % sorted(_on_disk - _listed))
        if _listed - _on_disk:
            doc_fail.append("SKILL.md 提到的 references 文件不存在：%s" % sorted(_listed - _on_disk))
    _disk = set()
    for _r, _dn, _fs in os.walk(root):
        if ".git" in _r or "__pycache__" in _r:
            continue
        for _x in _fs:
            _disk.add(_x)
            _disk.add(os.path.relpath(os.path.join(_r, _x), root).replace(os.sep, "/"))
    _ghost = []
    # ① 根 README.md 的 ASCII 目录树：`[├└]──` 形态（原有面）。
    _tree = re.findall(r"[├└]──\s+([A-Za-z0-9_.\-]+\.(?:md|py|json))", _rm_txt)
    _ghost += [x for x in _tree if x not in _disk]
    # ② `examples/README.md` 表格里提到的 `ops-*.json`（本臂新增面）：
    #     起因：`examples/README.md` 是**对外清单**、逐一列出 `examples/ops-*.json` 并逐份讲"示范什么"，
    #       但 ① 只扫根 README 的 ASCII 树 ⇒ 删掉/改名一份样板后，那张表**照旧列着它**、无人报红
    #       （`docs.examples.ops_smoke` 只跑**磁盘上实际存在**的样板 ⇒ 也不报警）。两臂合起来才盖住"清单 ↔ 实物"两个方向。
    #     ⚠️ 抽取**限 `ops-<小写短横>.json` 族**：`examples/README.md` 里还有别的 `.json` 提法（如未来
    #       的工具输出样例），限族可避免把"非样板"的字面也当成承诺；本文件表形与行内提及**都收**。
    #     ⚠️ 读不出**报红**、不算「没命中」（与全仓其它读盘面同口径：空集合上默默通过＝静默降级）。
    _ex_rm = os.path.join(root, "examples", "README.md")
    try:
        with open(_ex_rm, "r", encoding="utf-8", newline="") as _fx:
            _ex_txt = _fx.read()
    except (OSError, UnicodeDecodeError) as _exc:
        _ex_txt = None
        doc_fail.append("文档守卫：读不出 examples/README.md（%s: %s）—— 报错，不算「没命中」"
                        % (type(_exc).__name__, _exc))
    if _ex_txt is not None:
        _ex_disk = set()
        _ex_dir = os.path.join(root, "examples")
        try:
            _ex_disk = set(f for f in os.listdir(_ex_dir) if f.endswith(".json"))
        except OSError as _exc:
            doc_fail.append("文档守卫：列不出 examples/ 目录（%s: %s）—— 报错，不算「没命中」"
                            % (type(_exc).__name__, _exc))
        _ex_ref = sorted(set(re.findall(r"`(ops-[a-z-]+\.json)`", _ex_txt)))
        _ghost += [x for x in _ex_ref if x not in _ex_disk]
    if _ghost:
        doc_fail.append("README 里列了磁盘上没有的文件：%s" % sorted(set(_ghost)))

    # guard: docs.references.index_bijective 索引双向登记：SKILL.md 里提到的每个 `references/*.md` 都必须在「怎么用」那张
    #     **参考材料索引表**里占一行（那张表是唯一的材料索引）。起因是压缩时把材料清单从
    #     §四 挪进「怎么用」表 —— 挪完若漏登记一个，读者就再也找不到它了。
    _idx: set[str] = set()
    _in_idx, _got_row = False, False
    for _l in _sk_txt.splitlines():
        if "兼作参考材料索引" in _l:
            _in_idx = True
            continue
        if not _in_idx:
            continue
        if _l.startswith("|"):
            _got_row = True
            _idx.update(re.findall(r"references/([a-z0-9-]+\.md)", _l))
        elif _got_row and not _l.strip():
            break      # 表收了行之后再遇到空行才算结束（marker 与表头之间本来就有空行）
    if not _idx:
        doc_fail.append("SKILL.md 的参考材料索引表为空或找不到（「兼作参考材料索引」那张表）")
    _unreg = sorted(set(re.findall(r"references/([a-z0-9-]+\.md)", _sk_txt)) - _idx)
    if _unreg:
        doc_fail.append("SKILL.md 提到但**未登记进参考材料索引表**的文件：%s" % _unreg)

    # guard: docs.limits.document_sizes 篇幅上限：**不是目标，是防回弹的护栏**。压缩过一次之后，新增内容很容易又堆回
    #     SKILL.md；到了上限就该问"这条是不是该下沉到 references/"。数字留了余量，
    #     正常的小幅增补不会触发。
    #     起因：压缩过一轮后，新增内容很容易又堆回 SKILL.md —— 到上限该下沉到 references/，不该抬数字（防回弹护栏）。
    #     ⚠️ **两条上限独立报出**（⛔ 不合并 —— 并成一条会丢信息）：硬上限 **32 000 字符**、
    #       软上限 **28 000 字符**（越过 ＝「该外移了」的信号）；两条都进 `doc_fail`。
    #       ⭐ 换算依据（⛔ 别只写数，否则下批会以为是拍的）：**700 行 × 46.31 ≈ 32 418 ⇒ 取 32 000**；
    #       **600 行 × 46.31 ≈ 27 786 ⇒ 取 28 000**；46.31 ＝ 27 091 字符 ÷ 585 行（同一份 `SKILL.md`
    #       的两把量法；⚠️ 密度**随内容漂** ⇒ 只作换算依据，⛔ 不作判据）。
    #     ⚠️ **单位**：`SKILL.md` 按**字符数**（行数在中英混排里量不出 token，且与 `references/` 的
    #       字符口径不同单位 ⇒ 会造出"看着还有余量"的错觉）；`README.md` 仍按**行数** ——
    #       ⛔ 本格**没换单位**：它没有实测密度可换算（46.31 是 `SKILL.md` 的，⛔ 不可挪用），
    #       连带换等于又改了一条判据。
    #     ⚠️ **12 000 字符是远期目标、⛔ 不进判据**：只由通过态的 `[note]` 报差距。
    #       起因①：阈值须有缓冲 —— 越过上限是「该外移了」的**信号**，但 **severity 是真红**（走 `doc_fail`、`rc=1`），
    #              ⛔ 别读成"可以不管"；硬／软两条**各自报出**、⛔ 不合并。
    #       起因②：改阈值**必须走版本位 ＋ 写明起因**（防"顺手抬上限"）。
    #       起因③：**它证明不了"本次新增没让它涨"**（**跨版本**属性、单树判不了）；且**不为它引 git 历史**
    #              （多一条 `git ls-files` 门控守卫 ⇒ **非 git 时红** ⇒ zip 假报警，与既有方向冲突）。
    #     guard_logic_consolidation 迁入：判定逻辑已迁入 `contract_scanner.guard_length_caps`（读字符数/`_gate_note` 由本文件注入）。
    #       返回 `(violations, notes)`：violations 进 doc_fail（判红），notes 走 `_gate_note`（不进 rc）。
    _scanner_length_caps = _load_contract_scanner()
    if _scanner_length_caps is None:
        doc_fail.append("篇幅上限：contract_scanner 加载失败 —— 报错，不算通过")
    else:
        _sk_hard, _sk_soft, _sk_goal = 32000, 28000, 12000
        _l4_v, _l4_notes = _scanner_length_caps.guard_length_caps(
            root, docs, sk_hard=_sk_hard, sk_soft=_sk_soft, sk_goal=_sk_goal,
            read_chars=_read_doc_chars, gate_note=_gate_note)
        doc_fail.extend(_l4_v)
        for _l4_note in _l4_notes:
            _gate_note(_l4_note)

    # guard: docs.limits.help_sizes `--help` 篇幅上限（通道 B 的护栏）：把 §一/§三/§五/§七 的细节搬进
    #     `xwl.py` 的 `help=` / 参数 help / `epilog` 之后，`--help` 会变长；这条钉住它别再涨。
    #     做法：**内省解析器对象**（`xwl.build_parser()`）逐面 `format_help()` 计行数 ——
    #     **不比对文案**（文案本来就会随措辞改，快照式断言一改就假红），只比「行数 ≤ 上限」。
    #     宽度钉 80 列：这正是管道下 argparse 的默认宽度，也是本批实测表的量法；
    #     终端更窄会多折行、更宽会少折行，不钉死就会随环境漂（假红/假绿都可能）。
    #     上限 = 实测 + 余量（顶层 +10 / 单子命令 +5）。余量依据：给「某个子命令再加 1 条选项
    #     说明」留空间而不误报；再涨就该把内容挪去 `epilog` 或 `references/`（见 workflow-notes §二）。
    #     ⚠️ 两侧都判：`_got > _hcap` = 「超顶」（上限偏低）；`_hcap − _got > 设计余量` = 「上限过松」
    #       （上限被单向放宽、白留空行也无人发觉 —— 常驻注入用例把某子命令上限调大后仍全绿＝活证）。
    #       ⚠️ 只堵「过松」一侧：余量 **＜** 设计余量（＝「守卫偏严」）**不报**（本版已把 `new` /
    #       `expand` 按 `实测 + 5` 补满 ⇒ 现全表余量恰好等于设计余量、无偏严项）。
    #     ⚠️ 新增子命令必须同步在此登记上限（下面 `_h_unreg` 会把漏登的红出来）。
    #     起因：通道 B 把细节搬进 `--help` 后它会一路变长 —— 不钉住就会淹没「必读面」，读者找不到关键项。
    #     ⚠️ 表体已**移出函数体**（bounded_guard_function_split 有界下沉）⇒ 见**模块级常量 `_help_caps`**（本文件 `_check_docs` 之前）。
    try:
        _hp_top = wb_cli.build_parser()
        _hp_sub = next((_a for _a in _hp_top._actions if getattr(_a, "choices", None)), None)
        _wild = os.environ.get("COLUMNS")
        os.environ["COLUMNS"] = "80"
        try:
            _help_n = {None: len(_hp_top.format_help().splitlines())}
            if _hp_sub is not None:
                for _hn2, _hpar in _hp_sub.choices.items():
                    _help_n[_hn2] = len(_hpar.format_help().splitlines())
        finally:
            if _wild is None:
                os.environ.pop("COLUMNS", None)
            else:
                os.environ["COLUMNS"] = _wild
        for _hn, _hcap in _help_caps.items():
            _hn_lbl = "顶层 xwl.py --help" if _hn is None else "xwl.py %s --help" % _hn
            _got = _help_n.get(_hn)
            if _got is None:
                doc_fail.append("`--help` 行数守卫：找不到 %s 对应的 parser" % _hn_lbl)
            elif _got > _hcap:
                doc_fail.append("%s 已 %d 行，超过 %d 行上限（新增说明请走 `epilog` 或 `references/`）"
                                % (_hn_lbl, _got, _hcap))
            else:
                _slack = 10 if _hn is None else 5
                if _hcap - _got > _slack:
                    doc_fail.append("%s：上限 %d 比实测 %d 多出 %d 行、超过设计余量 %d"
                                    "（上限请按「实测 + %d」回填；新增说明请走 epilog 或 references/）"
                                    % (_hn_lbl, _hcap, _got, _hcap - _got, _slack, _slack))
        _h_unreg = sorted(k for k in _help_n if k not in _help_caps)
        if _h_unreg:
            doc_fail.append("`--help` 行数守卫：这些子命令没登记上限（新增子命令要同步补）：%s" % _h_unreg)
    except Exception as _hexc:  # noqa: BLE001 —— 解析器构造失败本身就该红，别静默放过
        doc_fail.append("`--help` 行数守卫跑不起来：%s" % _hexc)

    # guard: docs.support.os_matrix 支持矩阵的**操作系统**行必须存在（SKILL 适用范围表 + metadata.json limitations）。
    #     起因：跨平台是真实约束（Windows 检出/存储形态差异、路径分隔符、换行），
    #     平台适配性评测会看「有没有声明适用 OS」；而这条最容易在精简适用边界表时被顺手删掉。
    #     判据（窄）：SKILL.md 适用范围表里有一行**项 = 操作系统**且同时含 `Windows` 与
    #     `POSIX`（或 `macOS`）；`metadata.json` 的 `limitations` 里也有一条 OS 行（同口径）。
    _os_sk = any(("操作系统" in _l and "Windows" in _l and ("POSIX" in _l or "macOS" in _l))
                 for _l in docs.get("SKILL.md", []) if _l.strip().startswith("|"))
    if not _os_sk:
        doc_fail.append("SKILL.md 适用范围表缺「操作系统」行（须同时含 Windows 与 POSIX/macOS）")
    try:
        with open(os.path.join(root, "metadata.json"), "r", encoding="utf-8") as _fh:
            _mdos = json.load(_fh)
        _os_md = any(("Windows" in str(_x) and ("POSIX" in str(_x) or "macOS" in str(_x)))
                     for _x in (_mdos.get("limitations") or []))
        if not _os_md:
            doc_fail.append("metadata.json 的 limitations 缺「操作系统」行"
                            "（须同时含 Windows 与 POSIX/macOS）")
    except (OSError, ValueError) as _exc:
        doc_fail.append("metadata.json 读不了（OS 行检查）：%s" % _exc)

    # ⚠️ 非 git 停用面登记器：本函数里**依赖 `git ls-files`** 的守卫现为 **2 个** ——
    #   编年守卫（`docs.chronology.no_process_narrative`）／ `docs.distribution.self_contained`；非 git（如平台把 skill 打成 zip 分发、解包后本无 `.git`）时二者
    #   取不到清单。既要**避免 zip 用户被假报警**、又要**避免"静默绿"** ⇒ 现为**默认判红**
    #   （`[FAIL]`、`rc=1`）；**仅**在**显式** `--allow-nogit` 的降级路径下，才把"没跑"的臂
    #   **收集起来**、只打 `[note] …本次没扫`，并在末尾汇总行**显式标注**「本次 … 未执行：无 git」。
    #   （`docs.layers.content_policy` 是**纯结构**守卫、不依赖 git，不计入本集合。）
    _nogit_arms: list[str] = []

    # 误导版措辞的字面量（供 `docs.content.no_legacy_phrases` / `docs.examples.schema_address` 用）：**相邻字面量拼接**写。
    #   拼接的原始理由（本文件也在全仓扫描面内）已随 `docs.content.no_legacy_phrases` 收窄而消失；**保留**拼接是为了
    #   将来若恢复全仓扫描时不致自命中 —— ⛔ 不要改回整词。
    _bad_lit = "app." "<itemId>"

    # guard: docs.content.no_legacy_phrases 分发**文档**里不得再出现误导版措辞字面量（豁免 CHANGELOG.md）。
    #   起因（删了会怎样）：误导版把「工具 `@itemId` 寻址」错说成「运行时用 itemId 取名」——
    #   而运行时注册键其实是 `normalName || itemId`。本仓有 4 处同源订正，而这**无自动化守卫**
    #   （QA 注入：4 处全改回误导版、或只漏改 SKILL.md 一处，selftest 仍 rc=0 / [FAIL]=0）。
    #   ⚠️ **射程（2026-10-19 收窄，⛔ 不是"重复"）**：只扫**已加载的分发文档**
    #     （`SKILL.md` / `README.md` / `references/*.md`），⛔ 不扫 CHANGELOG（按写入时的措辞留史）。
    #     `scripts/*.py` 里的同类措辞由 `docs.examples.schema_address` **行为级**守住（真跑 `schema --skeleton` 断言输出），
    #     故不重复做文本扫描。收窄后**不依赖 git** ⇒ 非 git 分发下同样生效。
    _a9_hits = []
    for _rel9, _ls9 in docs.items():
        if _rel9 == "CHANGELOG.md":
            continue
        for _i9, _l9 in enumerate(_ls9, 1):
            if _bad_lit in _l9:
                _a9_hits.append("docs.content.no_legacy_phrases 旧措辞残留：%s:%d 含「%s」—— 原文：%s"
                                % (_rel9, _i9, _bad_lit, _l9.strip()[:80]))
    if _a9_hits:
        doc_fail.extend(_a9_hits)
    else:
        print("[ok]  docs.content.no_legacy_phrases 分发文档无旧措辞「%s」残留（豁免 CHANGELOG.md）" % _bad_lit)

    # guard: docs.outputs.inline_runtime_match 承诺的输出文案必须真的存在：SKILL.md 里用反引号引的、以行首标记开头的
    #     **工具输出字面量**，其内容必须能在工具**真跑出来的输出**里找到。
    #     起因：SKILL.md 承诺过「`edit` 写盘后给 `[note] 该文件是 LF 换行（…）`」，
    #     而代码对**无换行**文件走的是另一个分支（`[note] 该文件是单行形态（…）`）——
    #     文档承诺了一个工具不会打印的提示。这类"文案承诺"只有对着**真实输出**查才看得出。
    #     ⚠️ oracle 口径（本轮仪表审计整改）：**不再**拿 `xwl.py` 的源码串当期望 —— 源码串里
    #     注释、或永不执行的字符串常量，都能满足"源码里出现过"，那是**可判定的自证循环**；
    #     现在期望来自 `_real_out_corpus()` 的**真实输出**（见其 docstring 的语料面说明）。
    #     判据要窄：只看 `[note]/[warn]/[FAIL]/[ok]` 开头且正文 ≥8 字的；
    #     带省略号（`…`）的按省略号前的内容比对（作者是有意截断）。
    _real_out = _real_out_corpus(tmp)
    for _i, _l in enumerate(_sk_txt.splitlines(), 1):
        for _m in re.finditer(r"`(\[(?:note|warn|FAIL|ok)\])((?:(?!`).)*)`", _l):
            _body = _m.group(2)
            _body = _body.split("…")[0] if "…" in _body else _body
            _n = re.sub(r"\s+", "", _body)
            if len(_n) < 8:
                continue
            # 比对前缀取 16 字（而不是 8）—— 8 字太短，「设计器/仓库」这类**词序对调**
            # 发生在第 9 字之后，8 字比不出来（负向测试实测漏过）。
            _probe = _n[:16]
            if _probe not in _real_out:
                doc_fail.append("SKILL.md:%d 承诺的输出文案 `%s…` 在工具的**真实输出**里找不到"
                                "（若确为工具会打印的新文案，请在 `_real_out_corpus()` 里补一次真实调用）"
                                % (_i, (_m.group(1) + _body)[:34]))

    # 跨文件节号指针／目录顺序／围栏输出文案三臂**已移出函数体**（bounded_guard_function_split 有界下沉）——
    #   函数体逼近 1300 行阈值（余量只剩 5、低于设计下限 20）⇒ 三臂编号连续、自成一段，
    #   只依赖 `docs`／`doc_fail`／`_real_out` 三个入参 ⇒ 是「漂移为零」的切法。见模块级同名函数。
    _doc_guard_xfile_pt(docs, doc_fail, _real_out)

    # guard: docs.chronology.no_process_narrative 编年纪律（三条臂）：非编年文件里不得出现"哪天 / 哪一版发生过什么"。
    #     分工与豁免面的完整说明在 `references/workflow-notes.md` 第一节 —— 改词表或豁免面前先读它。
    #     ⚠️ 词表用**相邻字面量拼接**写：守卫扫的是全部分发文件（**含本文件**），
    #        整词直写会让本文件被自己这三条臂判红。
    #     ⚠️ 作用域 = `git ls-files` ∪ 磁盘新增未跟踪（见 `_git_scan_scope`）—— **未 `git add` 的新文件
    #        也要被看到**。取不到 git ⇒ **默认判红**（静默绿是病根）；确无 `.git` 时须显式 `--allow-nogit`
    #        才降级为"标注继续"，那时其"未执行"由 `_check_docs` 汇总大绿行**显式标注**（见 `_nogit_arms`）。
    #     起因：正文只该留结论；「哪天在哪一版发生过什么」属编年，只许进 CHANGELOG 与依据层 —— 混进正文会让现行事实与历史不分。
    # ⚠️ 三张词表/正则（`_chron`／`_date_verb`＋`_date_re`／`_ver_re`）已**移出函数体**（bounded_guard_function_split 有界下沉）
    #    ⇒ 见**模块级同名常量**（本文件 `_check_docs` 之前）；本函数只引用。
    # ⚠️ **豁免面是「结构判据」**：不写死名单，由 `_chron_exempt(root)` 现算 ——
    #    {`CHANGELOG.md`, `metadata.json`} ∪ `metadata.json` 的 `layers` 里登记为 `evidence` 的文件
    #    （唯一真源在打包元数据，各份参考材料的首行声明已删）⇒ 拆分后新增的依据层文件**自动**进豁免面；
    #    把某份的 `layers` 值改回 `spec` ⇒ 该份**立刻失豁免**（可注入验证）。
    # guard_logic_consolidation 迁入：判定逻辑已迁入 `contract_scanner.guard_chronology`；词表/正则、`_chron_exempt`、
    #   `_git_scan_scope`、`_docs_git_arm` 均由本文件注入（保持单一真源、结果逐条等价）。
    _scanner_chronology = _load_contract_scanner()
    if _scanner_chronology is None:
        doc_fail.append("编年守卫：contract_scanner 加载失败 —— 报错，不算通过")
    else:
        _scanner_chronology.guard_chronology(
            root, doc_fail, _nogit_arms, STATE["SUBCHECKS"], "编年守卫",
            chron=_chron, date_verb=_date_verb, date_re=_date_re, ver_re=_ver_re,
            chron_exempt=_chron_exempt, git_scan_scope=_git_scan_scope,
            docs_git_arm=_docs_git_arm)

    # guard: docs.references.named_targets_resolve 判据溯源自检：`scripts/*.py` 里的**点名式引用**必须可解析（点名 = 写了文档名）。
    #     裸 `§N.M`（没写文档名）不判 —— 那会把各文件自己的节号当成跨文件引用，踩出一片误报。
    #     起因：两处"见 SKILL.md 4.1"其实该指 §4.2（退出码表在那儿）—— 说明这类引用没人守。
    _sk_heads = set()
    for _l in docs.get("SKILL.md", []):
        _mh = re.match(r"^#{1,4}\s*(\d+\.\d+)\s", _l)
        if _mh:
            _sk_heads.add(_mh.group(1))
    _refdir = os.path.join(root, "references")
    for _rel in ("scripts/xwl.py", "scripts/selftest.py"):
        try:
            _bl = open(_src_ref_abspath(_rel),
                       encoding="utf-8", newline="").read().splitlines()
        except OSError:
            continue
        for _i, _l in enumerate(_bl, 1):
            if "CHANGELOG" in _l:
                continue      # 历史条目按写入时的结构记，不按当前结构校验
            for _mh in re.finditer(r"SKILL\.md\s*§?\s*(\d)\.(\d)", _l):
                if "%s.%s" % (_mh.group(1), _mh.group(2)) not in _sk_heads:
                    doc_fail.append("%s:%d 引用 SKILL.md §%s.%s，但 SKILL.md 没有该编号小节"
                                    % (_rel, _i, _mh.group(1), _mh.group(2)))
            for _mh in re.finditer(r"SKILL\.md\s*「([^」]{1,24})」", _l):
                if "%" in _mh.group(1):
                    continue      # 格式化占位符（`SKILL.md「%s」`）不是引用
                if _mh.group(1) not in _sk_txt:
                    doc_fail.append("%s:%d 引用 SKILL.md「%s」，但 SKILL.md 里找不到这个说法"
                                    % (_rel, _i, _mh.group(1)))
            for _mh in re.finditer(r"references/([a-z0-9-]+\.md)", _l):
                if not os.path.exists(os.path.join(_refdir, _mh.group(1))):
                    doc_fail.append("%s:%d 引用 references/%s，但文件不存在"
                                    % (_rel, _i, _mh.group(1)))
    # 源码行号引用（`xxx.py:N` / `` `符号名`（`:N`） ``）必须还指得准 —— 判据与残余见 `_src_line_ref_fails`。
    doc_fail.extend(_src_line_ref_fails(root))
    return _nogit_arms

_FN_CAP = 400

_CAP_FNS_BASELINE = (
    "_check_basics", "_check_basics_tail", "_check_bc_contract", "_check_bc_contract_tail",
    "_check_docs", "_check_events_and_expand", "_check_subcommands", "_check_subcommands_tail",
    "_check_write_gate", "_check_write_gate_rest", "_doc_guard_xfile_pt", "_docs_contract",
    "_docs_layers_and_distribution", "_docs_numbers_and_tables", "_docs_tail_scaffold",
    "_docs_xfile_consistency", "_ng_check_controls", "_ng_cli_readonly", "_ng_contract_and_unit",
    "_ng_params_defaults", "_ng_platform", "_ng_write_overwrite", "_check_request_identity_sqlrefs_and_empty_results",
)

def _fn_cap_check(doc_fail) -> None:
    """纯静态 AST 扫描顶层带 `@_cap` / `@cap` 装饰器的函数，核对纳管集合与行数上限。

    无需执行任何测试模块即可按（相对路径, 函数名）核对身份与行数。
    两条判定各自独立（集合不一致 + 行数超标可同时报出）。
    """
    try:
        entries = scan_cap_functions_static(DEV_REPO_ROOT)
    except (OSError, SyntaxError) as _cap_exc:  # noqa: BLE001
        doc_fail.append("函数行数上限：读不了或解析不了真实实现（%s）—— 报错，不算通过" % _cap_exc)
        return
    found_names = sorted({e["name"] for e in entries})
    if found_names != sorted(_CAP_FNS_BASELINE):
        _cap_miss = sorted(set(_CAP_FNS_BASELINE) - set(found_names))
        _cap_extra = sorted(set(found_names) - set(_CAP_FNS_BASELINE))
        doc_fail.append(
            "函数行数上限：@_cap 派生集合与独立纳管清单不一致 —— 缺 %s / 多 %s"
            "（缺 = 有函数**被摘掉 @_cap** 或将纳管对象删了却未同步 `_CAP_FNS_BASELINE`；"
            "多 = 新加 @_cap 却未登记清单）。⛔ 别为变绿单方面改清单。"
            % (_cap_miss, _cap_extra)
        )
    _cap_hit = []
    for e in entries:
        if e["lines"] > _FN_CAP:
            _cap_hit.append("%s (%s) %d 行" % (e["name"], e["rel_path"], e["lines"]))
    if _cap_hit:
        doc_fail.append(
            "函数行数上限：%d 个函数超过 %d 行（%s）—— 该拆了，⛔ 别把上限调高"
            % (len(_cap_hit), _FN_CAP, "；".join(_cap_hit))
        )
    try:
        from tests import structure_guard as _structure_guard
        _sg_errors = _structure_guard.check_structure(DEV_REPO_ROOT)
    except Exception as _sg_exc:  # noqa: BLE001
        doc_fail.append("静态结构守卫：structure_guard 加载或执行失败（%s）—— 报错，不算通过" % _sg_exc)
    else:
        doc_fail.extend(_sg_errors)

@_cap
def _docs_tail_scaffold(root: str, tmp: str, docs: dict, doc_fail: list[str], failures: list[str], _nogit_arms: list[str]) -> None:
    """`_check_docs` 的第 4 段（机械切分，判据文本逐字未改）。

    段内通过 `_S` 共享状态：**读**的先取、**写**的末了写回 —— 拆函数不改变语义，
    也不改变任何一条判据的文本（只多了一层状态搬运）。
    """
    # ⚠️ 跨段键一律 `.get(默认)` —— 本段就是崩溃点（`KeyError: '_hit'`），`.get` 是兜底。必填键仍硬取。
    _txt = {k: "\n".join(v) for k, v in docs.items()}
    _sk_txt = _txt.get("SKILL.md", "")
    _rm_txt = _txt.get("README.md", "")


    # guard: docs.skill.trigger_anchors frontmatter description 的**触发场景下限**：少一条锚点就失败
    #     （description 是路由真正读的字段，瘦身时最容易顺手删掉的就是触发词）。
    #     起因：description 是路由真正读的字段，瘦身时最容易顺手删掉触发词 —— 少一条锚点，对应场景就路由不到本 skill。
    _skfm = _sk_txt.split("---")[1] if _sk_txt.startswith("---") else ""
    # ⚠️ 取段必须走 `_desc_block`（按行扫描）：description 若是 frontmatter **最后一个键**，
    #    「下一行是顶格键」的正则取不到 ⇒ `_dsc` 为空 ⇒ 13 个锚点全被判丢（假红）。
    _dsc = _desc_block(_skfm)
    _lost = [t for t in _trig if t not in _dsc]
    if _lost:
        doc_fail.append("SKILL.md 的 description 少了触发场景锚点：%s" % _lost)
    if len(_skfm) > 900:
        doc_fail.append("SKILL.md 的 frontmatter 已 %d 字符，超过 900 的护栏（平台上限 1024）"
                        % len(_skfm))

    # guard: docs.registry.controls_filename `controlsold.json` 不得被当成注册表（`discover_controls` 只认 controls.json）
    #     起因：目录里可能并存 controls.json 与 controlsold.json；若把后者当注册表，推断出的控件会失真却看不出（故真跑一次钉住）。
    _probe = os.path.join(tmp, "regprobe", "a", "b")
    os.makedirs(os.path.join(_probe, "system"), exist_ok=True)
    with open(os.path.join(_probe, "system", "controlsold.json"), "w", encoding="utf-8") as _fh:
        _fh.write("{}")
    if wb_controls.discover_controls(os.path.join(_probe, "page.xwl")) is not None:
        doc_fail.append("`discover_controls` 把 controlsold.json 当成注册表了")

    # guard: docs.layers.content_policy 依据层的内容守卫：`references/workflow-notes.md` 三臂全豁免（它记的就是"什么时候发现了什么"），
    #     所以它的内容必须另有几条**形式**约束 —— 否则豁免会把它慢慢变成编年垃圾场。
    #     判据只认**结构**（小节锚点 + 发版编年的格式），不判语义 —— 语义判据会引来误报。
    #     起因：依据层两文件享有编年三臂全豁免 ⇒ 必须另有形式约束，否则豁免会把它慢慢变成编年垃圾场。
    # ⚠️ 检查对象改「**主文件 及其拆出的依据层文件**」（本轮）：由 `_authority_files(root)` **动态**取全部
    #    依据层文件 —— 拆分后 workflow-notes 主 ＋ 其拆出的 guards 文件都在内（不再指名两份）。
    _auth_rels = _authority_files(root)
    _wn_rels = [r for r in _auth_rels if os.path.basename(r).startswith("workflow-notes")]
    _wn = "\n".join(_txt.get(r, "") for r in _wn_rels)
    _lack = [k for k in ("判据的因果", "已作废的做法", "编年纪律") if k not in _wn]
    if _lack:
        # ⚠️ 文案符实（本轮修正）：`_wn` 是 **workflow-notes 家族**（主文件 ＋ 其拆出的依据层文件）的
        #    拼接 ⇒ 红行不得再单指 `references/workflow-notes.md` 一份（该文件可能已不含被搬走的节）。
        doc_fail.append("依据层 workflow-notes 家族（%s）缺小节：%s"
                        "（依据层只放 因果 / 作废记录 / 编年纪律说明 三类）"
                        % ("、".join(_wn_rels), _lack))
    # ⚠️ 依据层是**多份**文件（measured-data 主＋4、workflow-notes 主＋1）—— 它们都享编年三臂豁免，
    #    所以都不得出现发版编年的格式，否则豁免迟早变成编年垃圾场。
    #    ⚠️ 本臂是**负面约束、最易漏**：漏改 ⇒ 拆出的新文件可合法携带编年格式（正是本臂要防的事）。
    for _bn in _auth_rels:
        _bt = _txt.get(_bn, "")
        if re.search(r"^##\s*\[", _bt, re.M) or re.search(
                r"^###\s+(Added|Changed|Fixed|Testing)\b", _bt, re.M):
            doc_fail.append("%s 里出现了**发版编年**的格式"
                            "（版本段 `## [x.y.z]` 或 Added/Changed/Fixed/Testing 小节）"
                            "—— 发版编年只许写在 CHANGELOG.md" % _bn)

    # guard: docs.claims.no_unscoped_measurements 实测数字禁令。
    # 起因：语料文件数、样本大小与命令耗时在正文、帮助和测试注释里各留副本时，
    # 任一处复采都会让同一事实出现多个现值。实测值只由 measured-data 家族承载；
    # CHANGELOG、metadata.update_history 与 tests/baseline.json 保留各自历史/基线用途。
    # 扫描面：分发包全树、主自检、tests 与 CI workflow；候选不按扩展名筛选，
    # 仅排除版本库与编译缓存目录。三类 token 逐类可注入。
    _measure_n, _measure_hits, _measure_face = _measurement_hits(root)
    for _face_problem in _measure_face:
        doc_fail.append("docs.claims.no_unscoped_measurements 扫描面不完整：%s" % _face_problem)
    for _mrel, _mline, _mlabel, _mtok, _mtext in _measure_hits:
        doc_fail.append("%s:%d 含实测数字「%s」（%s）：只许留在 measured-data 账本、"
                        "CHANGELOG、metadata.update_history 或基线文件"
                        % (_mrel, _mline, _mtok, _mlabel))
    for _regression in _measurement_regression_failures():
        doc_fail.append("docs.claims.no_unscoped_measurements 数字禁令回归失败：%s" % _regression)
    if not _measure_hits and not _measure_face:
        print("[ok]  docs.claims.no_unscoped_measurements 实测数字禁令：扫描 %d 个文件；语料数/样本大小/耗时只由账本、"
              "历史段与基线承载" % _measure_n)

    # guard: docs.layers.ownership 层归属声明：`references/` 下**每一份** md 在 `metadata.json` 的 `layers` 里**恰有一条**、
    #     值 ∈ {`spec`, `evidence`}；`layers` 里不得有 `references/` 以外的键、也不得指向不存在的文件。
    #     起因（不这么做会漏什么）：编年豁免面（`docs.chronology.no_process_narrative`）与引用权威面（`docs.layers.content_policy`）都按 `layers[rel] == "evidence"`
    #     机械选取 —— 条目缺失 / 值写错时那些守卫会**静默选错对象**（漏扫或误红），而单看它们的绿行看不出来，
    #     故把「条目齐不齐、值合不合法、有没有多出来的键」单列一块钉住。
    #     ⚠️ 扫描面**动态**取（遍历 `references/` 实际文件），⛔ 不许写死清单 —— 否则新文件对本块又静默隐形。
    #     ⚠️ 本条**只认** `metadata.json`：层归属的唯一真源在那一处（各份参考材料的首行声明已删），
    #       故这里不再读任何正文首行。
    #     ⭐ **判定补强（堵「自授豁免」）**：光判「值合法」不够 —— 把某份**规格层**文件的 `layers` 值改成
    #       `evidence` 即可悄悄拿到编年三臂全豁免。故 `evidence` 须有**结构佐证**：stem 落在 `_AUTH_STEMS`
    #       （依据层家族前缀）内，否则**判红**。家族内加文件无需改代码（登记驱动）；给无关文件开豁免须显式改代码。
    #     ⚠️ 已知边界（如实登记，不当已覆盖）：JSON 对象键唯一性由解析器保证（重复键**后者胜**）⇒
    #       「同一 rel 写了两次」不会红；能漏掉的只有「先写错值、再写对值」这种**结果正确**的情形。
    _b1_files = _refs_md(root)
    _b1_lay = _layers_map(root)
    if not _b1_files:
        doc_fail.append("docs.layers.ownership 层归属声明：列不出 references/ 下的文件 ⇒ 本项无法判定，判红")
    elif _b1_lay is None:
        doc_fail.append("docs.layers.ownership 层归属声明：metadata.json 的 `layers` 读不出 / 不是对象 / 有非法值"
                        "（须为 `{\"references/<文件名>\": \"spec\"|\"evidence\"}`，两个字面量之一）"
                        "⇒ 本项无法判定，判红")
    else:
        _b1_bad = [_r for _r, _fp in _b1_files if _b1_lay.get(_r) not in _DECL_LAYER]
        _b1_fake = _auth_layer_misfits(root)
        _b1_seen = {_r for _r, _fp in _b1_files}
        _b1_extra = sorted(_k for _k in _b1_lay if _k not in _b1_seen)
        if _b1_bad:
            doc_fail.append("docs.layers.ownership 层归属声明：这些文件在 metadata.json 的 `layers` 里缺条目（或值不在 "
                            "spec/evidence 内）：%s" % _b1_bad[:12])
        if _b1_extra:
            doc_fail.append("docs.layers.ownership 层归属声明：`layers` 里有 %d 个多出来的键（不指向 references/ 下实际存在的 "
                            "`.md` —— 多是已删文件残留或笔误）：%s" % (len(_b1_extra), _b1_extra[:12]))
        if _b1_fake:
            doc_fail.append("docs.layers.ownership 层归属声明：这些文件在 `layers` 里登记为 `evidence` 但 stem 不属于任何依据层家族"
                            "（%s）⇒ 不予豁免（给无关文件开豁免须显式改代码 `_AUTH_STEMS`）：%s"
                            % ("、".join(_AUTH_STEMS), _b1_fake[:12]))
        if not (_b1_bad or _b1_fake or _b1_extra):
            print("[ok]  docs.layers.ownership 层归属声明：references/ 下 %d 份在 metadata.json 的 `layers` 里均恰有一条、"
                  "值为 spec/evidence（evidence 均有家族结构佐证）" % len(_b1_files))

        # 起因：依据层单件过长会突破按需读取成本，新增家族成员也须受约束。
        # 8 000 ＝ 5 000 tokens × 1.61 字符/token ＝ 8 050，向下取整（取更严一侧）。
        # 依据：业界对 SKILL.md 的建议 ≈5k tokens（agentskills.io／Microsoft Learn 的 500 行口径）
        for _ev_rel in (_r for _r, _layer in _b1_lay.items() if _layer == "evidence"):
            try:
                with io.open(os.path.join(root, _ev_rel), encoding="utf-8", newline="") as _ev_fh:
                    _ev_chars = len(_ev_fh.read())
            except (OSError, UnicodeError) as _ev_exc:
                doc_fail.append("依据层字符上限：%s 读不出（%s）" % (_ev_rel, _ev_exc))
            else:
                if _ev_chars > 8000:
                    doc_fail.append("依据层字符上限：%s 为 %d 字符，超过 8000" % (_ev_rel, _ev_chars))
    # guard: docs.distribution.self_contained 分发面自包含：扫描面（`git ls-files` ∪ 磁盘新增未跟踪，见 `_git_scan_scope`）里不得出现
    #     「指向 skill 包外」的引用。
    #     判据 = 包外文档名（四种，见下方 _self_contained_docs 元组）
    #          + 外部计划文档的条目代号（**已知形态**：单字母-数字 ／ 字母-短横-数字 ／ 单字母-短横-小写字母，
    #            以及原「SITE ＋ 数字」形态）+ §N-M 形式的节号指针。
    #          + 前置批次号（PRE 加数字）与过程角色编号（eng-/qa-/pm-/arch-/reg-/tl- 加数字）。
    #     `.py` 只在**字符串字面量之外**判（词法掩码），免得把夹具/文案里的代号当残留。
    #     无短横那一半**只收单字母** ⇒ **已收窄的假阳性面（无短横的多字母缩写）**不误抓；
    #       带短横那一半仍覆盖多字母；另有一支「单字母 ＋ 短横 ＋ 单个小写字母」，右侧界定符只排除「点 ＋ 词字符」⇒ 带扩展名文件名不误抓、句末 ASCII 句点仍判。
    #     两处**按语义**的豁免（非逐文件 / 逐条名单）：`CHANGELOG.md` 整体（历史记录）；`metadata.json`
    #       的 `update_history` 段（**同属历史记录语义**，按段跳过、其余字段仍判）＋ **字符编码名词形**一类。
    #     ⚠️ 起因：说明文字本身也在扫描面内 ⇒ 注释里不得出现被禁字面量，否则守卫会把自己判红。
    # 有界下沉：`_self_contained_docs` / `_self_contained_code_pattern` / `_self_contained_code_allow` / `_self_contained_section_pattern` / `_self_contained_process_pattern` 已移出函数体 ⇒ 见模块级同名常量。

    # 有界下沉：`_mask_python_strings` / `_history_skip`（纯助手）已移出函数体 ⇒ 见模块级同名函数。
    # guard_logic_consolidation 迁入：判定逻辑已迁入 `contract_scanner.guard_dist_selfcontained`；判据表/助手、`_git_scan_scope`、
    #   `_docs_git_arm` 均由本文件注入（保持单一真源、结果逐条等价）。
    _scanner_self_contained = _load_contract_scanner()
    if _scanner_self_contained is None:
        doc_fail.append("docs.distribution.self_contained 分发面自包含：contract_scanner 加载失败 —— 报错，不算通过")
    else:
        _scanner_self_contained.guard_dist_selfcontained(
            root, doc_fail, _nogit_arms, STATE["SUBCHECKS"], "docs.distribution.self_contained 分发面自包含",
            self_contained_docs=_self_contained_docs, self_contained_code_pattern=_self_contained_code_pattern, self_contained_code_allow=_self_contained_code_allow,
            self_contained_section_pattern=_self_contained_section_pattern, self_contained_process_pattern=_self_contained_process_pattern,
            mask_strings=_mask_python_strings, history_skip=_history_skip,
            git_scan_scope=_git_scan_scope, docs_git_arm=_docs_git_arm,
            ok_print=lambda _files: print(
                "[ok]  docs.distribution.self_contained 分发面自包含：%d 个分发文件里无包外引用"
                "（无《验收基线》/《落地清单》/施工索引/施工单、无施工单条目代号（**A–L 单字母**-数字 ／ 字母-短横-数字〔任意 1–3 个字母〕／ **A–L 单字母**-短横-小写字母 形态）、"
                "无 §N-M 形式的节号指针、无前置批次号/过程角色编号；"
                "`.py` 只判字符串字面量之外；CHANGELOG 整文件 ＋ 历史记录段 ＋ 编码名词形豁免）"
                % len(_files)))

    _check_docs_section_order(failures)

    # ⚠️ 破计数遮蔽（本轮仪表审计整改）：判**每个块名份数不降 ＋ 新增块名须在 `CHANGELOG` 声明**。
    #   起因与"如何有意增删块时更新基线"见模块级 `_DOC_GUARD_BLOCK_BASE` 的注释。
    _blk_bad = _doc_guard_block_mismatch()
    if _blk_bad:
        doc_fail.append(_blk_bad)

    # 函数体行数上限：判据本体在模块级 `_fn_cap_check`（⛔ 不许内联回函数体 —— 那会让判据住在
    #   被它自己限制的函数里，往这段加一行就顶穿自己的上限）。
    _fn_cap_check(doc_fail)

    if doc_fail:                # ⚠️ 截断必须显式（不说"还有 N 条"⇒ 读者以为"就这些"）。⛔ 别再加行。
        failures.extend(doc_fail[:12] + (["文档守卫：另有 %d 条失败**未展开**（上面只列前 12 条）" % (len(doc_fail) - 12)] if len(doc_fail) > 12 else []))
    else:
        # 非 git 时把"没跑的臂"**显式标在汇总大绿行上**（由上方两处分支收集的 `_nogit_arms`）。
        #   ⚠️ 该句现在**只在 `--allow-nogit` 降级路径下**才可能非空 —— 默认非 git 已判红、走不进本分支。
        _nogit_suffix = ("　（⚠️ **本次 %s 未执行：无 git** —— 臂依赖 `git ls-files`，"
                         "`--allow-nogit` 已降级；不计入通过）" % " / ".join(_nogit_arms)
                         ) if _nogit_arms else ""
        # ⚠️ 打印**实际**份数 / 基线（不取基线常量当分子）：新增基线外块后仍能看出真实块数。
        _blk_total = sum((_doc_guard_block_ids() or {}).values())
        print("[ok]  文档守卫：实际 %d / 基线 %d 块（每个块名份数不降；基线外新块须在 CHANGELOG 独立提及）"
              "—— 任意两文档间无重复表格 / "
              "编号·章·步·节号引用可解析（含跨文件）/ "
              "链接存在 / 外移点两侧都在 / 格式五项（表格·跳级·代码块·行尾·末尾）/ 自称数字一致 / "
              "导航表与目录索引一致 / 无业务路径残留 / 反模式有入口 / "
              "**编年三臂（事件词·施工日期·发版号）** / **scripts 里的点名式引用可解析** / "
              "**触发场景锚点未丢** / 注册表不认 controlsold / **依据层只放因果·作废·守卫说明** / "
              "**实测数字禁令（语料数·样本大小·命令耗时）** / **`--help` 行数上限（顶层 36 / 子命令实测+5）** / "
              "**支持矩阵 OS 行（SKILL 适用范围表 + metadata.json limitations）** / "
              "**跨文件节号指针可解析（docs.navigation.cross_file_sections）** / **目录顺序与实际小节一致（docs.navigation.toc_order_and_completeness）** / "
              "**围栏块输出文案符实（docs.outputs.fenced_runtime_match）** / **行号锚点四形（现值面 0 命中）** / "
              "**目录条目完整性（每个 `##` 级小节至少一条；有意不进目录的走模块级豁免清单）**"
              % (_blk_total, sum(__import__('tests.runner.reporting', fromlist=['load_doc_guard_baseline']).load_doc_guard_baseline()[0].values()))
              + _nogit_suffix)

    # ---- 18. SKILL.md 必须声明平台边界、调用入口与规模约束 ----
    # 起因：SkillHub TRACE 评测的 adaptability 维给了这两个子项低分 ——
    # 「未明确声明仅适用 WebBuilder 平台」「未说明输入文件大小等性能约束」「普通用户不知道从哪儿调」。
    # 这几行很容易在后续精简文档时被删掉，所以钉成断言。
    b_fail: list[str] = []
    if "SKILL.md" in docs:
        body = "\n".join(docs["SKILL.md"])
        if "WebBuilder" not in body or not re.search(r"不适用|仅适用|仅支持", body):
            b_fail.append("SKILL.md 未声明平台边界（需同时出现 WebBuilder 与「不适用/仅适用」）")
        if not re.search(r"^##\s*怎么用", body, re.M):
            b_fail.append("SKILL.md 缺少「怎么用」小节（调用入口）")
        if "scripts/xwl.py" not in body:
            b_fail.append("SKILL.md 的「怎么用」未给出命令行入口（scripts/xwl.py）")
        if not re.search(r"KB|MB", body):
            b_fail.append("SKILL.md 未声明输入规模约束（应给出实测文件大小量级）")
        # frontmatter 有长度上限（平台侧 1024）：description 是路由真正读的字段，
        # 每次往里补触发词都在吃这个额度 —— 实测写全触发词时到过 **1029**、当前 **839**，
        # 是靠人工量出来的。钉住：description 与整个 frontmatter 块都必须留余量。
        _fm = body.split("---")[1] if body.startswith("---") else ""
        # ⚠️ 取段必须走 `_desc_block`（按行扫描）：正则取不到时 `_dlen` 会是 0，
        #    `0 > 1024` 恒假 ⇒ 这条护栏会**静默失效**（假绿），比假红危险得多。
        _dlen = len(_desc_block(_fm))
        if _dlen > 1024:
            b_fail.append("SKILL.md 的 description %d 字符，超过 1024 上限" % _dlen)
        if len(_fm) > 1024:
            b_fail.append("SKILL.md 的 frontmatter 块 %d 字符，超过 1024 上限" % len(_fm))
        # 打包声明：SkillHub 的平台评测读这几样。缺了就会在"必需文件 / 能力声明"上扣分，
        # 而它们都是**内容侧**可控制的（`_meta.json` 不是 —— 那是平台在发布时生成的，
        # CLI 源码 `_is_junk_zip_path()` 明确把 `_meta.json` 排除在内容哈希之外）。
        if not os.path.isdir(os.path.join(root, "examples")):
            b_fail.append("缺少 examples/ 目录（平台评测的「示例充分性」会扣分）")
        _mjp = os.path.join(root, "metadata.json")
        if not os.path.exists(_mjp):
            b_fail.append("缺少 metadata.json（平台评测读它拿能力/边界声明）")
        else:
            try:
                _md = json.load(open(_mjp, encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                b_fail.append("metadata.json 不是合法 JSON：%s" % exc)
            else:
                _miss = sorted(_META_REQUIRED_FIELDS - set(_md))
                if _miss:
                    b_fail.append("metadata.json 缺字段：%s" % _miss)
        if "metadata:" not in body[:500]:
            b_fail.append("SKILL.md 的**前 500 字**内没有 `metadata:` 字段"
                          "（SkillHub 自检只看前 500 字，放 frontmatter 末尾不算）")
    if b_fail:
        failures.extend(b_fail)
    else:
        print("[ok]  SKILL.md 声明了平台边界、调用入口与规模约束")

def _check_docs_section_order(failures) -> None:
    # ---- 11k.（**归位**）SKILL.md 章节结构守卫（格式不变式，不写死章名）----
    #   ⚠️ 本块原**寄居**于 `_check_itemids`（itemids 块）——它判的是 **SKILL.md 的章节结构**，
    #     与 itemids 无关。`#10b③` 归位到**文档守卫侧**；旧标识 `11k` 保留（不重编，免动全库引用）。
    #   换判据：原来把某次的 9 个章名抄进两个模块级常量，布局一改就红，那是快照不是判据。
    #   改判四条格式不变式（章序是否被打乱不再由机器判，改由人工评审看）。
    # 带编号章的中文序号：按「一」到「二十」的整词匹配（长的在前，免得「十一」被拆成「十」）。
    # 超出这张表的序号（二十一及以上）匹配不到 ⇒ 不计入、序号也就不连续，照样判红。
    _cn = ["二十", "十九", "十八", "十七", "十六", "十五", "十四", "十三", "十二", "十一",
           "十", "九", "八", "七", "六", "五", "四", "三", "二", "一"]
    _seq = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
            "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十"]
    skill_md = os.path.join(SKILL_ROOT, "SKILL.md")
    if os.path.exists(skill_md):
        with open(skill_md, "r", encoding="utf-8", newline="") as f:
            raw = f.read().splitlines()
        # ① 带编号的 `##` 章：中文序号从「一」起连续、不缺号、不重复。
        numbered = []
        for i, line in enumerate(raw):
            m = re.match(r"^## (%s)、" % "|".join(_cn), line)
            if m:
                numbered.append((i, m.group(1), line))
        got = [c for _, c, _ in numbered]
        want = _seq[:len(got)]
        bad = []
        if got != want:
            bad.append("带编号章的序号不从「一」连续（得到 %s）" % "".join(got))
        # ② 每个带编号的 `##` 后必有非空正文（≥1 行非空，且不是紧接另一个 `##`）。
        for i, _c, line in numbered:
            body = []
            for nxt in raw[i + 1:]:
                if nxt.startswith("## "):
                    break
                if nxt.strip():
                    body.append(nxt)
            if not body:
                bad.append("带编号章「%s」下面没有正文" % line.strip()[:24])
        # ③ 下限：带编号的 `##` 至少 5 个。出处：闭环至少需要「是什么／硬规则／怎么做／工具／收口」五段。
        if len(numbered) < 5:
            bad.append("带编号的 ## 章有 %d 个，少于 5 个" % len(numbered))
        # 上限：超过 10 个只提示、不阻断。「10」没有任何可引用的出处，写成阻断就是拿拍的数当判据。
        # ⛔ 上限不再当阻断；要给上限找出处才可恢复阻断。
        if len(numbered) > 10:
            _gate_note("SKILL.md 带编号章 %d 个，超过 10 —— 只提示、不阻断"
                  "（上限没有出处；要恢复阻断先给出处）" % len(numbered))
        # ④ 「单行源 vs 多行源」不得单列一章（应并入格式章）。
        if any("单行源" in t for t in raw if t.startswith("## ")):
            bad.append("「单行源 vs 多行源」应并入格式章，不该单列一章")
        if bad:
            failures.extend("SKILL.md 章节结构：%s" % b for b in bad)
        else:
            print("[ok]  SKILL.md 章节结构合规（序号连续、无空节、章数 ≥5）")
    else:
        print("[note] 未找到 SKILL.md，跳过章节结构守卫")

