# -*- coding: utf-8 -*-
"""基于 Git 的多行压平检测命令。"""
from __future__ import annotations

import collections
import difflib
import functools
import os
import subprocess
import tempfile

from wb_xwl.files import (
    ANY_EOL_RE,
    cmd_hint,
    count_cont,
    decode,
    quote_arg,
    safe_relpath,
)

_FLAT_RATIO = 1.5      # 最长行至少变成原来的 1.5 倍

_FLAT_DELTA = 40       # 且绝对增量至少 40 字符（避免短行上比值虚高）

_SIM_MIN_TOTAL = 12    # 窗口（连续 ≥2 行去掉续行符后拼接）的**总长度**下限

_SIM_LINE_COV = 0.5    # 窗口内**每一行**至少要有这么大比例被对齐上（见上 ⚠️ ②）

_FLAT_SIM = 0.9        # 相似度阈值（difflib.SequenceMatcher.ratio）

_SIM_GATE = 0.5        # 3-gram Jaccard **松门**：只用来省掉昂贵比较（ratio ≥ 0.9 的对照远高于它）

_SIM_MAX_CMP = 50000   # 昂贵比较（SequenceMatcher）次数硬上限；触顶打 [note]，⛔ 不静默

_SIM_MAX_GATE = 400000 # 松门求交次数硬上限（同性质的有界手段：放开长度门槛后候选变多，得有兜底）；触顶同样打 [note]

_SKIP_WHY = {
    "unchanged": "对应基线行**本次未改**（内容移动/复制或极短行拼接巧合）",
    "partial": "续行组**仍有行本次未改**（只改组内个别行，不是新压平）",
    "existing": "命中位置是**基线里既有的同文本行**（本次没有新压出该行）",
}

def _char_grams(s: str, k: int = 3) -> set:
    """字符串的 `k`-gram 集合（`len < k` 时退化成单元素集合）。"""
    if len(s) < k:
        return {s}
    return {s[i:i + k] for i in range(len(s) - k + 1)}

def _line_coverage(sm, segs) -> float:
    """窗口内**每一行**被匹配块覆盖的**最小**比例（0..1）。`segs` ＝ 每行在拼接串里的 `(起, 止)`。

    只数 `get_matching_blocks()` 的**真匹配段**（`size > 0`），不数 gap —— 于是"内容只是**顺序上**
    相似"不会被算成覆盖。空行（`n <= 0`）跳过，不参与取最小。
    """
    _blocks = [(a, a + sz) for a, _b, sz in sm.get_matching_blocks() if sz]
    worst = 1.0
    for s, e in segs:
        n = e - s
        if n <= 0:
            continue
        cov = 0
        for s2, e2 in _blocks:
            lo, hi = (s if s > s2 else s2), (e if e < e2 else e2)
            if hi > lo:
                cov += hi - lo
        r = cov / n
        if r < worst:
            worst = r
    return worst

def _diff_line_maps(head_text: str, wd_text: str) -> tuple:
    """返回 `(changed_head, new_wd)` 两个 1-based 行号集合（`difflib` **行级**比对，一次算完）。

    · `changed_head` ＝ **基线里被本次改动覆盖**的行号（`replace` / `delete` 的基线侧）——
      供精确/相似度两档判断"这组续行是不是本次新动过"；
    · `new_wd` ＝ **工作区里由 `insert` / `replace` 产出的行号**（"新行"）——
      ⭐ 命中位置必须在其中：命中若落在 `equal` 的工作区行，那只是**基线既有行**
      （「只改组首/组尾＋别处多出同文本」与「组内改一字但命中基线既有近似行」两类误报就是这么来的），
      不是本次新压平出来的行。

    `autojunk=False` 必须显式给 —— 行级列表里重复行很常见，默认 autojunk 会把高频行当垃圾跳过，
    于是"改过的行"漏判、闸失效。
    """
    hl = ANY_EOL_RE.split(head_text)
    wl = ANY_EOL_RE.split(wd_text)
    sm = difflib.SequenceMatcher(None, hl, wl, autojunk=False)
    changed: set = set()
    new_wd: set = set()
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete"):
            changed.update(range(i1 + 1, i2 + 1))
        if tag in ("insert", "replace"):
            new_wd.update(range(j1 + 1, j2 + 1))
    return changed, new_wd

def _similar_merge_hits(head_text: str, wd_text: str, exact_hits=(),
                        changed_lines=None, new_wd=None):
    """判据三（相似度档）：基线里**连续 ≥2 行**被压成工作区一行、**但内容已改**（逐字不等）。

    返回 `(hits, n_cmp, capped)`：`hits` ＝ `[(起始行号, 结束行号, 工作区行号, 该行开头, 相似度)]`。

    为什么要这一档：判据一（`_merged_line_hits`）判的是"**原样**压平"（拼接与工作区该行逐字相等）；
    一旦压平时又顺手改了内容（补个分号、改个变量名），等式就拼不出来 —— 实测正是这一档**两头都不亮**。
    判据二要求"最长行显著变长"，被压的内容若本来不长、或文件里已有更长的行，也不亮。

    ⛔ **必须 ≥2 行**：单行对单行的相似属于"改了内容"，不是压平 —— 那类改动本就不该被 diffguard 拦。

    **与精确判据同权（同一组闸，口径一字不差）**：
      · 窗口内**每一行**都必须是基线变更行（`changed_lines`）—— 只要还有一行本次未改，该组就
        不是"新压平"（只改别处/组首组尾的既有组会在这里被挡下，不再借相似度档复活）；
      · **命中位置必须是工作区新行**（`new_wd`：`insert`/`replace` 产出的行）—— 命中的若是与基线
        某行 `equal` 的既有物理行，那只是**基线里本来就有的近似同文本行**（「组内只改一字、基线已有逐字同文本行」的窄误报），不是新合并。

    **有界**（⛔ 不做全对全）：
      · 只枚举"**以续行符结尾的行**"作起点、且只取**完整组**（组尾是不带续行符的行）—— 与判据一同一个几何；
      · 窗口**总长度**过 `_SIM_MIN_TOTAL` 才进比较（`_SIM_MIN_TOTAL` 是**多行拼接后的总长**，⛔ 不是单行长度）；
        工作区行按**长度分桶**（每 8 字符一桶），只对长度落在 `[0.75, 1.35]` 倍区间
        （ratio ≥ 0.9 的必要条件）的候选做比较；
      · ⭐ **两级闸**：先算 3-gram 集合的 Jaccard（`_SIM_GATE`，O(n)）作松门，过了才跑
        `SequenceMatcher.ratio()`（O(n·m) 那一步才是贵的：最大样本上单跑 ratio 就要 ~1ms/对）；
      · ⭐ **逐行覆盖闸**（`_SIM_LINE_COV`）：ratio 过线后还要问"窗口里**每一行**的内容到底进没进到
        那一行里去" —— 覆盖率不够就否决（这是"短行 ratio 不稳"的正解，见文件上方 ⚠️）；
      · 同一工作区行**只报最长的那一处**（首个命中即收，避免"同一组的不同起点"重复刷屏）；
      · **内容去重**：同一份内容的多行只留一行当代表（结论只取决于内容）—— 大文件里成片的重复
        结构行不再让候选数乘上重复倍数；
      · 总体昂贵比较次数有 `_SIM_MAX_CMP` 硬上限、松门求交次数有 `_SIM_MAX_GATE` 硬上限
        （任一触顶置 `capped`，由调用方打 `[note]`，⛔ 不静默）。⭐ `capped` 是**独立的预算/完成度状态**：
        它与"过滤后还剩几条命中"无关，调用方必须**无条件保存并报告**（触顶即"该文件没检查完"），
        ⛔ 不得因 `hits` 为空而丢弃 —— 丢了就会让没查完的文件被报成完整通过。

    与判据一**不重复报**：已在 `exact_hits` 里的（同 起始/结束/工作区行）跳过。
    """
    hl = ANY_EOL_RE.split(head_text)
    wl = ANY_EOL_RE.split(wd_text)
    if not hl or not wl:
        return [], 0, False

    # 工作区行按长度分桶：桶号 = 长度 // 8。⛔ 不再按单行长度筛掉短行（见文件上方 ⚠️）——
    #   短行正是要抓的那一格；省算力交给"总长下限 ＋ 长度区间 ＋ 两级闸 ＋ 硬上限"。
    #   仅排除**零长行**（空行当候选只会白跑 ratio）。
    # ⭐ **内容去重**（放开长度门槛后必须做的事）：ratio / 逐行覆盖**只取决于内容**，
    #   同一份内容的多行结论完全相同 ⇒ 只留最先出现的那一行当代表。
    #   实测收益：重复的 `    "text": "xxxx…"` 行去重后，每窗口候选数大幅收缩。
    bucket: dict = {}
    dups: dict = {}                           # 内容 → 该内容的全部行号（1-based，首行在首位）
    for k, ln in enumerate(wl, 1):
        if not ln:
            continue
        _seen = dups.get(ln)
        if _seen is not None:
            _seen.append(k)
            continue
        dups[ln] = [k]
        bucket.setdefault(len(ln) // 8, []).append(k)
    _wg: dict = {}                            # 工作区行的 3-gram 缓存（同一行会被多个窗口比到）
    _wgl: dict = {}                           # 同上：`len(3-gram 集合)` 缓存（粗筛要用，别反复算）

    def _wgrams(k):
        if k not in _wg:
            _wg[k] = _char_grams(wl[k - 1])
            _wgl[k] = len(_wg[k])
        return _wg[k]

    done = {(a, b, k) for a, b, k, _h in exact_hits}
    done_pairs = {(a, b) for a, b, _k in done}
    hits: list = []
    hit_k: set = set()
    n_cmp = 0
    n_gate = 0
    capped = False
    n = len(hl)
    max_w = max((len(ln) for ln in wl), default=0)
    for i in range(n - 1):
        if not hl[i].endswith("\\"):
            continue                          # 起点必须是续行（字符串内部的多行）
        acc = hl[i][:-1]
        segs = [(0, len(acc))]                # 每行在 `acc` 里的 `(起, 止)` —— 供逐行覆盖闸用
        for j in range(i + 1, n):
            _seg = hl[j][:-1] if hl[j].endswith("\\") else hl[j]
            _s0 = len(acc)
            acc = acc + _seg
            segs.append((_s0, _s0 + len(_seg)))
            if hl[j].endswith("\\"):
                # 组还没结束：太长就没必要再拼（只会更长）
                if len(acc) > max_w * 1.35:
                    break
                continue
            # 组结束 ⇒ 该起点**唯一**的候选窗口就是这一段（与判据一同一个几何，
            # ⛔ 不把"字符串后面的结构行"也拼进来 —— 那会造出永远不该成立的窗口）。
            # ⭐ 闸①（与精确判据同口径）：窗口内**每一行**都必须是基线变更行；任一未改 ⇒ 不是新压平。
            if changed_lines is not None and not all(
                    (ln + 1) in changed_lines for ln in range(i, j + 1)):
                break
            a_len = len(acc)
            if a_len >= _SIM_MIN_TOTAL and (i + 1, j + 1) not in done_pairs:
                _ga = None
                lo, hi = int(a_len * 0.75) // 8, int(a_len * 1.35) // 8 + 1
                for bno in range(lo, hi + 1):
                    for k in bucket.get(bno, ()):
                        if k in hit_k:
                            continue
                        wl_len = len(wl[k - 1])
                        if not (0.75 * a_len <= wl_len <= 1.35 * a_len):
                            continue
                        # ⭐ 闸②：命中位置必须是工作区**新行**（insert/replace 产出）——
                        #   落在 equal 行上只是"基线既有近似同文本行"（组内改一字、基线已有逐字同文本行），不是新压平。
                        if new_wd is not None and k not in new_wd:
                            continue
                        if _ga is None:
                            _ga = _char_grams(acc)
                        _gb = _wgrams(k)
                        n_gate += 1
                        if n_gate > _SIM_MAX_GATE:
                            capped = True
                            break
                        # 松门：`|∩| < 0.5·|∪|` ⇔ `3·|∩| < |a|+|b|`（代数等价，且省一次并集分配）
                        _ia = _ga.intersection(_gb)
                        if 3 * len(_ia) < len(_ga) + _wgl[k]:
                            continue          # 松门没过 ⇒ 省掉昂贵比较
                        n_cmp += 1
                        if n_cmp > _SIM_MAX_CMP:
                            capped = True
                            break
                        _sm = difflib.SequenceMatcher(None, acc, wl[k - 1],
                                                      autojunk=False)
                        r = _sm.ratio()
                        if r < _FLAT_SIM:
                            continue
                        # 逐行覆盖闸：窗口里每一行都得真进到这一行里去（见文件上方 ⚠️ ②）。
                        # ⚠️ 用同一个 `SequenceMatcher` 的匹配块，不另起一次比较（省一半）。
                        if _line_coverage(_sm, segs) < _SIM_LINE_COV:
                            continue
                        hits.append((i + 1, j + 1, k, wl[k - 1][:70], r))
                        hit_k.update(dups[wl[k - 1]])   # 同内容的行一并算已报（内容相同 ⇒ 结论相同）
                        break
                    if capped:
                        break
            break                             # 处理完这一段就该换下一个起点了
        if capped:
            break
    return hits, n_cmp, capped

def _merged_line_hits(head_text: str, wd_text: str, changed_lines=None,
                      skipped=None, new_wd=None) -> list:
    """精确判据：找出「基线里**连续多行**被拼成了工作区的某一行」的位置。

    这是"压平"的**定义本身** —— 压平就是删掉「续行符 + 换行」，
    于是基线里 `line_i\\` `line_{i+1}\\` … `line_j` 会原样变成工作区的一条物理行：
        工作区该行 == (line_i 去掉续行符) + (line_{i+1} 去掉续行符) + … + line_j

    返回 [(起始行号, 结束行号, 工作区行号, 该行开头), …]（行号均 1-based）。
    同一拼接文本在工作区出现**多处**时逐处返回（行号表存"文本→全部行号"），由调用方按
    `(起始, 结束, 工作区行)` 去重并做有界展示。

    为什么不能只用「最长行长度」当指纹（这是本函数存在的理由，实测两个漏报面）：
      · 被压平的内容若**短于文件里已有的最长行** ⇒ 最长行纹丝不动 ⇒ 完全看不见；
      · 压平增量 < 最长行 × 0.5 ⇒ 被 ratio 门槛吃掉。
    这两个漏报面的实测数字见 SKILL.md §2.6（这里只留结论，不拷贝第二份）。

    为什么不会误报「合法删减」与「单行改长」：
      · 起点必须是**以续行符结尾**的行（只有多行字符串内部的续行才长这样，
        JSON 结构行永远不会）；
      · 必须**至少跨过一条续行**（拼接 ≥2 行）才判；
      · 拼接结果必须与工作区的**某条物理行逐字相同** —— 删行会少内容、单行改长会多内容，
        两者都拼不出这条等式。

    三条「只认新发生的合并」的闸（缺一条就会把既有内容当新压平，或漏掉真压平）：
      ① `changed_lines` 给了时，续行组**每一行**都必须是基线变更行 —— 只要还有一行本次未改，
         该组就不是新压平（「只改组首/组尾＋别处多出同文本行」正是这一格）；
      ② `new_wd` 给了时，命中位置必须是工作区**新行**（`insert`/`replace` 产出的行）——
         命中落在 `equal` 行上只是基线里本来就有的同文本行，不是新合并（「只改组首/组尾」误报的另一半）；
         被这条挡下时只丢该位置，不丢整个组。
      ③ ⛔ **不再有「出现次数必须多于基线」这道闸**：真压平**同时删掉**基线里那处既有同文本行时，
         工作区出现次数与基线相同（「真压平＋删掉既有同文本行」漏报的根因）—— 是否新合并由 ①② 判定，不由计数判定。
    被闸掉的候选写进 `skipped`（若给了列表）：`(起始, 结束, 工作区行或 0, why)`，
    `why` ∈ `"unchanged"`（组内整组未改）/`"partial"`（组内只有部分行被改）/`"existing"`
    （命中位置全是既有行），由调用方打 `[note]` 说明原因，⛔ 不静默丢。
    """
    hl = ANY_EOL_RE.split(head_text)
    wl = ANY_EOL_RE.split(wd_text)
    if not hl or not wl:
        return []
    # ⭐ 行号表：文本 → **全部**行号（不是只留首个）—— 同一拼接在工作区出现多处时逐处报。
    #   raw / rstrip 两张表并存：命中判定允许用 `acc.rstrip()`（工作区该行可能带尾随空白），
    #   行号必须按**命中的那张表**取 ⇒ 行号恒为真实物理行，不会落哨兵 0。
    wpos: dict = {}
    wpos_r: dict = {}
    for k, l in enumerate(wl, 1):
        wpos.setdefault(l, []).append(k)
        wpos_r.setdefault(l.rstrip(), []).append(k)
    max_w = max((len(l) for l in wl), default=0)

    hits = []
    seen: set = set()
    n = len(hl)
    for i in range(n - 1, -1, -1):          # 倒序：便于"跳过已合并组"的剪枝
        if not hl[i].endswith("\\"):
            continue                        # 起点必须是续行（字符串内部）
        acc = hl[i][:-1]                    # 去掉续行符
        for j in range(i + 1, n):
            acc += hl[j][:-1] if hl[j].endswith("\\") else hl[j]
            if len(acc) > max_w:
                break                       # 工作区不可能有这么长的行
            if acc in wpos:                 # raw 命中 → raw 行号表
                want = wpos[acc]
            elif acc.rstrip() and acc.rstrip() in wpos_r:   # rstrip 命中（工作区该行带尾随空白）→ rstrip 表
                want = wpos_r[acc.rstrip()]
            else:
                want = None
            if want is not None:
                # 闸①：组内**每一行**都必须是本次改过的基线行（与相似度档同一口径）。
                if changed_lines is not None:
                    _hit_n = sum(1 for ln in range(i + 1, j + 2) if ln in changed_lines)
                    if _hit_n != j - i + 1:
                        if skipped is not None:
                            why = "unchanged" if _hit_n == 0 else "partial"
                            skipped.append((i + 1, j + 1, want[0], why))
                        break
                # 闸②：命中位置必须是工作区**新行**（insert/replace 产出），否则只是既有同文本行。
                if new_wd is not None:
                    want = [k for k in want if k in new_wd]
                    if not want:
                        if skipped is not None:
                            skipped.append((i + 1, j + 1, 0, "existing"))
                        break
                for k in want:              # 多位置：逐处返回，按 (起, 止, 工作区行) 去重
                    if (i + 1, j + 1, k) in seen:
                        continue
                    seen.add((i + 1, j + 1, k))
                    hits.append((i + 1, j + 1, k, acc[:70]))
                break
            if not hl[j].endswith("\\"):
                break                       # 组到头了（这一行没有续行符）
    return hits

def _norm_lf(text: str) -> str:
    """换行归一成 LF —— 只用于"两侧是否同一份内容"的比较。

    必须归一：git index 存 LF、工作区可能是 CRLF（`core.autocrlf`），
    不归一会把"仅仅换了行尾"误报成"内容变了"。
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")

def _longest_line(text: str) -> tuple:
    """返回 (最长行的长度, 该行的 1-based 行号)。"""
    best, best_no = 0, 0
    for i, ln in enumerate(ANY_EOL_RE.split(text), 1):
        if len(ln) > best:
            best, best_no = len(ln), i
    return best, best_no

_Cap = collections.namedtuple("_Cap", ("returncode", "stdout", "stderr", "timed_out"))

def _cap_run(cmd, *, cwd=None, timeout=None, env=None, input=None, binary=False):
    """跑子进程：`stdout`/`stderr` 落**临时文件**（⛔ 不是管道）＋ `timeout` ⇒ **有界返回**。

    ⭐ 为什么弃 `capture_output=True`（本仓"同形面"病灶）：管道下**后代进程**可能一直持着写端
      ⇒ 收尾等 EOF **永不返回** —— 连 `timeout` 都卡在"等管道"那一步（对照实测：`capture_output`
      被阻塞时**不返回**）。改落临时文件后只等**直子**退出，后代持不持都不阻塞 ⇒ `timeout` 到即返回。
    ⭐ 超时 ⇒ `subprocess.run` 杀掉子进程、`timed_out=True`、`returncode=None`，并把原因**显式**
      写进 `.stderr` 开头（⛔ 不静默降级 —— 本仓判据：静默一律算缺陷）。
    ⚠️ `stdout`/`stderr` **两路分开**（⛔ 不合并）：合并会污染 `stdout` 上的判据
      （如 `stdout.strip() == "true"` 一类）。
    返回 `_Cap(returncode, stdout, stderr, timed_out)`：`binary=False` ⇒ 二者为 `str`
      （`utf-8` ＋ `errors="replace"` ＋ 通用换行，与 `text=True` **同口径**）；`binary=True` ⇒ `bytes`。
    """
    with tempfile.TemporaryFile() as _fo, tempfile.TemporaryFile() as _fe:
        _kw = {"cwd": cwd, "env": env, "stdout": _fo, "stderr": _fe, "timeout": timeout}
        if input is not None:      # `input` ⇒ `subprocess.run` 自会置 `stdin=PIPE`（此处别显式传 stdin）
            _kw["input"] = input.encode("utf-8") if isinstance(input, str) else input
        try:
            _rc, _to = subprocess.run(cmd, **_kw).returncode, False
        except subprocess.TimeoutExpired:
            _rc, _to = None, True
        _fo.seek(0)
        _out = _fo.read()
        _fe.seek(0)
        _err = _fe.read()
    if not binary:
        _out = _out.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        _err = _err.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    if _to:
        _m = "[TIMEOUT] 子进程超过 %ss 未退出，已终止" % timeout
        if binary:      # ⛔ binary 档 `_err` 仍为 bytes：超时提示也须编码成 bytes（str＋bytes ⇒ TypeError 崩块）
            _m = _m.encode("utf-8")
            _nl = b"\n"
        else:
            _nl = "\n"
        _err = (_m + _nl + _err) if _err else _m
    return _Cap(_rc, _out, _err, _to)

_GIT_TIMEOUT = object()

_GIT_REV_TIMEOUT = "GITREVTIMEOUT"

_BATCH_FAIL = "BATCHFAIL"

@functools.lru_cache(maxsize=None)
def _git_prefix(cwd: str):
    """返回 `cwd` **相对仓库根**的路径（仓库根处为 `""`）；不在仓库 / 调不到 git ⇒ `None`；
    **git 调用超时** ⇒ `_GIT_TIMEOUT`（与"不在仓库"可区分，⛔ 不再折成 `None`）。

    **为什么不让 Python 自己算相对路径**：`git rev-parse --show-toplevel` 给出的绝对
    路径与 `os.path.abspath` **不一定同源**。Windows 上 `TEMP` 常是 8.3 短名
    （`C:\\Users\\RUNNER~1\\…`），git 却把仓库根归一成长名 —— 前缀对不上时
    `os.path.relpath` 会算出 `..\\..\\XWL_SH~1\\…` 这种"绕行路径"。
    实测：那种路径以 `..` 开头，被 `cmd_diffguard` 当成"逃逸"**静默跳过**，
    于是 diffguard 整组断言在 `windows-latest` 上全挂（ubuntu 正常）。
    让 **git 自己报**相对路径之后，盘符 / 短名 / MSYS 风格 / 大小写全都不再相关。

    按 `cwd` 缓存：批量跑时同一目录的文件只起一次 git 进程。
    """
    try:
        p = _cap_run(["git", "rev-parse", "--show-prefix"], cwd=cwd,
                     timeout=30, binary=True)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.timed_out:                 # ⭐ 超时 ≠ 不在仓库：哨兵上传，由调用方鉴别
        return _GIT_TIMEOUT
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8", "replace").strip()

@functools.lru_cache(maxsize=None)
def _git_has_rev(rev: str, cwd: str):
    """`rev` 在这个仓库里能否解析（`True` / `False`）；调不到 git / 不在仓库 ⇒ `False`；
    **git 调用超时** ⇒ `_GIT_TIMEOUT`（与"rev 坏"可区分，⛔ 不再折成 `False`）。

    按 `(rev, cwd)` 缓存：`diffguard` 会遍历整个目录，而 `rev` 对同一仓库是常量 ——
    不缓存的话每个文件都要多起一次 git 进程。
    """
    try:
        p = _cap_run(["git", "rev-parse", "--verify", "--quiet", rev],
                     cwd=cwd, timeout=30, binary=True)
    except (OSError, subprocess.SubprocessError):
        return False
    if p.timed_out:                 # ⭐ 超时 ≠ rev 不存在：哨兵上传，由调用方鉴别
        return _GIT_TIMEOUT
    return p.returncode == 0

def _git_show_batch(rev: str, rels: list, cwd: str, timeout: int = 60):
    """一次 `git cat-file --batch` 取**多个** `<rev>:<rel>` 的内容（N 次 spawn → 1 次）。

    `_git_show` 的批量形态：逐个文件起 `git show` 时，`rel` 每文件不同 ⇒ 缓存**无解**。
    本函数把 N 个 `<rev>:<rel>` 一次问完。

    ⭐ **只合并进程、不合并语义**：三个状态**逐文件**交回给调用方，本函数不下结论：
      · 命中 ⇒ `results[rel] = <bytes>`；
      · **该 rev 里没有这个文件** ⇒ `results[rel] = None`（新增文件？）；
      · 超时／解析不出 ⇒ `why` 非 `None`（调用方按**显式降级**处理，⛔ 不许混进上面两态）。
    ⚠️ **`--rev` 本身坏**（`BADREV`）与**不在仓库**这两态**不在这里判** —— 前者的判据是
      `_git_has_rev`（按 `(rev, cwd)` 缓存、不新增 spawn 面），后者的判据是 `_git_prefix`。
      本函数保持"只答内容问题"，调用方的 rc 语义（`BADREV`／超时 ⇒ rc=2）**一字未变**。

    返回 `(results: dict, why: str|None, done: int)`；`done` ＝ **已问完**的条数（超时降级报 `k/N` 用）。
    `why` 只有两种取值来源（都**不可**逐文件归因，故由调用方统一降级）：
      · `"超时（已终止）"` —— 批量请求超时；
      · `"输出不可解析（git 版本？）"` —— 应答头不是 `<oid> <type> <size>` / `<name> missing`。
    """
    if not rels:
        return {}, None, 0
    try:
        got = _cap_run(["git", "cat-file", "--batch"], cwd=cwd, timeout=timeout, binary=True,
                       input="".join("%s:%s\n" % (rev, r) for r in rels))
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, "调不到 git（%s）" % type(exc).__name__, 0
    data = got.stdout if isinstance(got.stdout, (bytes, bytearray)) else b""
    out: dict = {}
    pos = 0
    why = None
    for rel in rels:
        nl = data.find(b"\n", pos)
        if nl < 0:                      # 应答没读全（超时被杀 / git 提前退出）
            why = "超时（已终止）" if got.timed_out else "输出不可解析（git 版本？）"
            break
        head = bytes(data[pos:nl]).decode("utf-8", "replace")
        parts = head.split(" ")
        if len(parts) == 3 and parts[2].isdigit():
            size = int(parts[2])
            start = nl + 1
            end = start + size
            if end > len(data):         # 内容被截断
                why = "超时（已终止）" if got.timed_out else "输出不可解析（git 版本？）"
                break
            out[rel] = bytes(data[start:end])
            pos = end + 1               # 跳过内容后的那个换行
        elif head.endswith(" missing") or head.endswith(" ambiguous"):
            out[rel] = None
            pos = nl + 1
        else:
            why = "输出不可解析（git 版本？）"
            break
    return out, why, len(out)

def _expand_targets(targets: list) -> tuple:
    """把入参（文件或目录）摊平成 .xwl 文件清单。返回 (files, errors)。"""
    files: list[str] = []
    errors: list[str] = []
    for t in targets:
        if os.path.isdir(t):
            for dp, dn, fn in os.walk(t):
                dn[:] = [d for d in dn if d not in (".git", "__pycache__")]
                files.extend(os.path.join(dp, f) for f in sorted(fn) if f.endswith(".xwl"))
        elif os.path.isfile(t):
            files.append(t)
        else:
            errors.append(f"读不到 {t}")
    return files, errors

def cmd_diffguard(args) -> int:
    """相对 git 基线，检测工作区文件里**多行内容被压平**的迹象。

    它回答的是一个只有 git 才能回答的问题：「这份文件相对上次提交，有没有
    **悄悄把多行字符串挤成一行**」。这类改动**格式校验查不出**（压平后自洽），
    所以是 `check` 之外的一道独立防线（见 SKILL.md 2.3）。

    默认只告警（rc=0）；`--strict` 时才把"疑似压平"当成失败（rc=1），供 CI / pre-commit 用。
    """
    files, errors = _expand_targets(args.targets)
    if errors:
        for e in errors:
            print(f"[FAIL] {e}")
        return 2
    if not files:
        print(f"[FAIL] 没找到可检查的 .xwl（{len(args.targets)} 个入参里没有文件）")
        return 2

    # ⭐ **先把基线内容一次问完**，再进逐文件循环。
    #   逐文件起 `git show` 时 `rel` 每件不同 ⇒ 缓存无解；
    #   改成**按目录一次 `git cat-file --batch`**：同一目录下 N 个文件共用 **1 次**进程。
    #   ⚠️ 按 `cwd` 分组（不是全局一次）：入参可能跨目录／跨仓库，`cat-file` 只能在一个工作树里解析
    #     `<rev>:<rel>`；分组后仍是"每目录 1 次"，不会退化成每文件 1 次。
    #   ⚠️ **本阶段只取内容、不下结论、不打印任何行** ⇒ 逐文件的判定顺序与文案**逐字未变**。
    _meta: dict = {}
    _groups: dict = {}
    for _p in files:
        _ap = os.path.abspath(_p)
        _cw = os.path.dirname(_ap) or "."
        # 仓库内路径 = 「仓库根 → cwd」由 **git 自己**给出（带尾斜杠） + 文件名。
        # `basename` 只涉及同一个字符串，不可能算出 `..`；盘符/短名一概不相关。
        _pf = _git_prefix(_cw)
        _rel = (f"{_pf}{os.path.basename(_ap)}"
                if (_pf is not None and _pf is not _GIT_TIMEOUT) else "")
        _meta[_p] = (_cw, _pf, _rel)
        if _rel and not _rel.startswith(".."):     # 纯防御：rel 由 git 给出，正常不会含 ..
            _groups.setdefault(_cw, []).append(_rel)
    _got: dict = {}          # (cwd, rel) -> bytes | None（None ＝ 该 rev 里没有这个文件）
    _batch_bad: dict = {}    # cwd -> (why, done, total)
    for _cw, _rels in _groups.items():
        _r, _why, _done = _git_show_batch(args.rev, _rels, _cw)
        for _rel2, _val in _r.items():
            _got[(_cw, _rel2)] = _val
        if _why:
            _batch_bad[_cw] = (_why, _done, len(_rels))

    n_suspect = n_skip = n_clean = 0
    n_incomplete = 0        # 相似度档预算触顶 ⇒ 该文件**没检查完**（与"有没有命中"无关）
    for path in files:
        name = os.path.basename(path)
        try:
            wd_text, _bom = decode(path)
        except (OSError, UnicodeDecodeError) as exc:
            print(f"=== diffguard: {safe_relpath(path)}")
            print(f"  [note] 跳过：读不出 UTF-8 文本（{getattr(exc, 'strerror', None) or exc}）")
            n_skip += 1
            continue

        cwd, prefix, rel = _meta[path]
        if prefix is _GIT_TIMEOUT:      # ⭐ 超时 ≠ 不在仓库：显式诊断，⛔ 不当成"不是仓库"
            ok, head_bytes, why = False, None, "git 调用超时（已终止）"
        elif prefix is None:
            ok, head_bytes, why = False, None, "不在 git 仓库里（或调不到 git）"
        elif not rel or rel.startswith(".."):
            ok, head_bytes, why = False, None, "路径不在该仓库内"
        else:
            # `--rev` 是否存在：判据与逐文件版**同一处**（`_git_has_rev` 按 `(rev, cwd)` 缓存 ⇒
            # 同一目录只 1 次 spawn）⇒「`BADREV` 直接 rc=2」「rev 探针超时也 rc=2」**一字未变**。
            _has = _git_has_rev(args.rev, cwd)
            if _has is _GIT_TIMEOUT:
                ok, head_bytes, why = False, None, _GIT_REV_TIMEOUT
            elif not _has:
                ok, head_bytes, why = False, None, "BADREV"
            elif cwd in _batch_bad:
                ok, head_bytes, why = False, None, _BATCH_FAIL
            elif (cwd, rel) in _got:
                _val = _got[(cwd, rel)]
                if _val is None:
                    ok, head_bytes, why = False, None, f"在 `{args.rev}` 里没有这个文件（新增文件？）"
                else:
                    ok, head_bytes, why = True, _val, None
            else:
                ok, head_bytes, why = False, None, f"在 `{args.rev}` 里没有这个文件（新增文件？）"

        print(f"=== diffguard: {safe_relpath(path)}")
        if why == "BADREV":
            print(f"[FAIL] 基线 `{args.rev}` 不存在（或不是一个能解析的 revision）")
            return 2
        if why == _GIT_REV_TIMEOUT:      # ⭐ 超时 ≠ 基线不存在：文案说"超时"，但**仍 rc=2**（severity 未变）
            print(f"[FAIL] 调 git 校验基线超时（已终止） —— 无法确认基线 `{args.rev}` 是否存在")
            return 2
        if why == _BATCH_FAIL:
            # ⭐ 批量下**不可逐文件归因** ⇒ **显式降级**：一次红灯 ＋ `k/N` ＋ 未处理清单 ＋ 可粘贴重跑命令。
            #   ⛔ 不混进「缺对象」/「不在仓库」；⛔ 不做逐文件自动重跑（60 件最坏挂 1 小时）；`rc=2`。
            _why_b, _done_b, _tot_b = _batch_bad[cwd]
            _left = files[files.index(path):]
            print(f"[FAIL] 批量取基线内容{_why_b}：本目录已问完 {_done_b}/{_tot_b} 个 —— "
                  f"其余**无法逐文件归因**（⛔ 既不是「缺对象」也不是「不在仓库」）")
            print(f"        未处理文件（{len(_left)} 个）：")
            for _x in _left[:20]:
                print(f"          - {safe_relpath(_x)}")
            if len(_left) > 20:
                print(f"          …另有 {len(_left) - 20} 个（完整清单即本目录入参的展开结果）")
            print("        重跑：%s --rev %s%s"
                  % (cmd_hint("diffguard " + " ".join(quote_arg(_t) for _t in args.targets)),
                     quote_arg(args.rev),
                     " --strict" if args.strict else ""))
            return 2
        if not ok:
            print(f"  [note] 跳过：{why} —— 无法与基线 `{args.rev}` 比对")
            n_skip += 1
            print("  -> 跳过")
            continue

        try:
            head_text = head_bytes.decode("utf-8")
        except UnicodeDecodeError:
            print(f"  [note] 跳过：`{args.rev}` 里的版本不是 UTF-8")
            n_skip += 1
            print("  -> 跳过")
            continue

        if _norm_lf(head_text) == _norm_lf(wd_text):
            print("  [ok]   与基线逐字节一致（忽略行尾差异），无压平迹象")
            n_clean += 1
            print("  -> OK")
            continue

        c_head, c_wd = count_cont(head_text), count_cont(wd_text)
        m_head, _n1 = _longest_line(head_text)
        m_wd, line_no = _longest_line(wd_text)
        n_head = len(ANY_EOL_RE.split(head_text))
        n_wd = len(ANY_EOL_RE.split(wd_text))

        # ⭐ 基线变更行对齐（`difflib` 行级）：精确/相似度两档共用同一组"本次改动动过的基线行"，
        #    以及**工作区新行集**（命中位置必须落在其中）。
        changed, new_wd = _diff_line_maps(head_text, wd_text)
        # 判据一（精确，主判据）：基线里连续多行被拼成了工作区的某一行 —— "压平"的定义本身。
        #    只认**新发生的合并**：组内每一行须是本次改过的基线行、且命中位置须是工作区新行；
        #    被闸挡下的候选进 `skipped`，只在下面给 `[note]`，⛔ 不静默丢。
        skipped: list = []
        hits = _merged_line_hits(head_text, wd_text, changed, skipped, new_wd)
        # 净计数（续行符 / 行数）只作**说明**：它们同时反映"合法删减"，不能当否决条件 ——
        # 拿它当否决就会漏报「补偿式压平」（别处新增续行把净计数抵消掉的真压平）。
        pressed = (c_wd < c_head) or (n_wd < n_head)
        # 判据二（粗筛，补充）：续行符净减少 **且** 最长行显著变长。
        # 保留它是因为它能抓到"精确判据拼不出等式"的形态（例如压平**同时**还改了内容）；
        # 但它单独用会有两个漏报面（见 `_merged_line_hits` 注释），所以只当补充。
        grew = m_wd >= max(m_head * _FLAT_RATIO, m_head + _FLAT_DELTA)
        coarse = c_wd < c_head and grew
        # 判据三（相似度，补「压平**且**改了内容」）：与精确判据**同权** —— 同受基线变更行约束
        #    （窗口不涉及变更行就不是新压平），⛔ 不再以净计数为前置条件。
        sim_hits, sim_cmp, sim_capped = _similar_merge_hits(
            head_text, wd_text, hits, changed, new_wd)
        suspect = bool(hits) or coarse or bool(sim_hits)
        # ⭐ 预算状态**独立保存**：`sim_capped` ＝「该文件没检查完」，与"过滤后是否还有命中"无关。
        #   ⛔ 不得因 `hits` / `sim_hits` 为空而丢掉 —— 丢了就会让触顶的文件仍被报成完整通过。
        incomplete = bool(sim_capped)
        if incomplete:
            n_incomplete += 1
        _capped_note = (f"相似度档触及有界上限（松门求交 {_SIM_MAX_GATE} 次 / 昂贵比较 "
                        f"{_SIM_MAX_CMP} 次）⇒ 本文件**未完成**（可能还有未报的命中），不算完整通过")

        stat = (f"续行符 {c_head} → {c_wd}（{c_wd - c_head:+d}）| "
                f"最长行 {m_head} → {m_wd} 字符 | 行数 {n_head} → {n_wd}")
        if suspect:
            n_suspect += 1
            _whys = []
            if hits:
                _whys.append("精确命中")
            if sim_hits:
                _whys.append("相似度命中（压平＋内容被改）")
            if coarse and not hits and not sim_hits:
                _whys.append("粗筛命中")
            why = "、".join(_whys)
            print(f"  [warn] 疑似把多行内容压平（{why}）—— {stat}")
            for a, b, k, head70 in hits[:3]:
                print(f"         基线第 {a}–{b} 行（{b - a + 1} 行）被合并成工作区第 {k} 行："
                      f"{head70!r}")
            if len(hits) > 3:
                print(f"         （另有 {len(hits) - 3} 处精确命中）")
            for a, b, k, head70, ratio in sim_hits[:3]:
                print(f"         基线第 {a}–{b} 行（{b - a + 1} 行）被压成工作区第 {k} 行，"
                      f"**且内容不再逐字相同**（相似度 {ratio:.2f}）：{head70!r}")
            if len(sim_hits) > 3:
                print(f"         （另有 {len(sim_hits) - 3} 处相似度命中）")
            if incomplete:
                print(f"         [note] {_capped_note}")
            if not hits and not sim_hits:
                print(f"         第 {line_no} 行突然变长，开头是："
                      f"{wd_text.splitlines()[line_no - 1][:70]!r}")
            print("         这类改动**格式校验查不出**（压平后仍是合法 JSON）："
                  "`check` 会全绿、`node --check` 也可能返回 0，但字符串里的换行已经没了。")
            print(f"         复核：`git diff -w {safe_relpath(path)}`；确认误改后，"
                  "从确实存在的操作前副本或本批 before 快照恢复")
            print("  -> FAIL" if args.strict else "  -> OK（仅告警；加 `--strict` 可让它阻塞）")
        else:
            n_clean += 1
            print(f"  [ok]   与基线有差异，但无压平迹象 —— {stat}")
            if incomplete:
                print(f"  [note] {_capped_note}")
            if skipped:
                _why_txt = "；".join(
                    _SKIP_WHY[w] for w in _SKIP_WHY
                    if any(_s[3] == w for _s in skipped))
                _net = (f"续行符 {c_head}→{c_wd}、行数 {n_head}→{n_wd}"
                        + ("（至少一项减少）" if pressed else "（都没减少）"))
                print(f"  [note] 另有 {len(skipped)} 处「内容与基线相邻几行的拼接相同」，"
                      f"但{_why_txt} ⇒ 不计入告警（净计数只作说明：{_net}）")
            if c_wd < c_head and not grew:
                print("         续行符变少而最长行没变长 ⇒ 像是**正常删减**（删多行代码 / 删控件），"
                      "不是「把多行合并成一行」")
            print("  -> OK（未完成：相似度档预算触顶）" if incomplete else "  -> OK")

    _cnt = (f"疑似压平 {n_suspect} / 无迹象 {n_clean} / 跳过 {n_skip}"
            + (f" / 未完成 {n_incomplete}" if n_incomplete else ""))
    _complete = (n_suspect == 0 and n_incomplete == 0 and n_skip == 0)
    if n_suspect and args.strict:
        print(f"=== 结果: FAIL（{_cnt}）")
    elif n_incomplete:
        # 默认档 rc 仍为 0，但**不得**标完整 `ALL OK`（没查完 ≠ 通过）。
        print(f"=== 结果: 未完成（{_cnt}）—— "
              + ("`--strict` 下不能算通过" if args.strict
                 else "默认只告警（rc=0），但不能当成完整通过"))
    else:
        print(f"=== 结果: ALL OK（{'完整通过；' if _complete else ''}{_cnt}）")
    if n_suspect and not args.strict:
        print("> 有疑似压平项，但默认只告警（rc=0）。要让它阻塞请加 `--strict`。")
    if n_incomplete and not args.strict:
        print("> 有文件未检查完（相似度档预算触顶）：默认只告警（rc=0），但这不等于完整通过。")
    # 退出码优先级（`--strict` 下）：**可疑压平 1 > 未完成 2 > 跳过**；默认档：未完成仍 0。
    #   理由：可疑压平是"真的可能改坏了"；未完成是"没查完"（既不能算过、也不该冒充有问题）。
    if n_suspect and args.strict:
        return 1
    if args.strict and n_incomplete:
        return 2
    # 跳过不是"有问题"、也不是"没查完"：有可判定文件时 `--strict` 不因跳过而红
    #   （否则带新增文件的 CI 会永远红）；只有"一个文件都没比成"时才算前置条件不满足（rc=2）。
    if n_skip and args.strict and not (n_clean + n_suspect):
        print("[FAIL] --strict 下至少要有一个文件能比对：本次全部跳过（"
              f"{n_skip} 个），先把原因解决掉（git 仓库 / 基线里有该文件）")
        return 2
    if n_skip and args.strict:
        print(f"[note] 另有 {n_skip} 个文件无法比对（已跳过）—— "
              "`--strict` 下这不阻塞，但别把它们当成「已检查通过」")
    return 0

