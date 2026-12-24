# -*- coding: utf-8 -*-
"""文档守卫共享只读常量、扫描范围与无副作用辅助函数。"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import tempfile
import tokenize

from tests.support.runtime import (
    CRLF,
    SCRIPTS_DIR,
    SKILL_ROOT,
    STATE,
    SUITE_DIR,
    cap_run as _cap_run,
    run as _run,
    run_check as _run_check,
)
from tests.runner.reporting import (
    mark_sub as _mark_sub,
)
from tests.support.guards import (
    cap as _cap,
)
from wb_xwl import codec as wb_codec
from wb_xwl import diffguard as wb_diffguard
from wb_xwl import itemids as wb_itemids
from wb_xwl import params as wb_params
from wb_xwl import patch as wb_patch

HERE = str(SCRIPTS_DIR)

_SUITE_DIR = str(SUITE_DIR)

_FENCE_FOUR_ARM_DIVISION = """\
① 格式面 —— 表列数／标题跳级／代码块闭合／行尾空白／末尾换行。
   围栏只豁免「标题跳级」（`_fence % 2 == 0`）；表列数与行尾空白没有围栏条件 ⇒ 围栏内照判
   （两树对照实测：围栏内注入列数不齐的表，两树都报「表格本行 3 格、表头 2 格」）；闭合按 ``` 计数判。
② 承诺文案面（docs.outputs.inline_runtime_match）—— 只扫 SKILL.md 全行（含围栏内），判行内反引号里
   `[note]/[warn]/[FAIL]/[ok]` 文案的**前 16 字**是否在**真跑语料**里存在（⛔ 不比 `xwl.py` 源码串）。
③ 跨文件指针面（本臂 docs.navigation.cross_file_sections）—— 扫 docs 全行（含围栏内）（遍历时跳过 CHANGELOG.md），
   判跨文件节号指针是否存在，零豁免。
④ 围栏内输出文案面（docs.outputs.fenced_runtime_match）—— 仅围栏内、仅裸以 `[note]/[warn]/[FAIL]/[ok]` 开头的行，
   扫全 docs（不含 CHANGELOG.md、不含 examples/README.md）。
⟂ 互斥（两树对照实测）：② 要反引号包裹、④ 要裸行首标记 ⇒ 对「同一个标记的出现」互斥，
   而不是"同一行至多一条"：一行同时含裸 `[note]` 与反引号 `[ok]` 时两臂都报（实测 2 条）。
⚠️ 双报的归属别挂错（两树对照实测）：围栏外的 `§N.M`／`§N` 死指针被本臂与另一条引用守卫
   各报一行 = 既有（基线树也报 2 条）；围栏内同款各报一行 = 本版新增
   （基线树只报 1 条〈另一条守卫〉，本版因取消跳围栏才变 2 条）。
"""

_SPLIT_CARRIERS = [
    ("第五章 5.4 四条通路／五 5.4 四条易踩", "references/js-api.md",
     ["Wb.request", "Wb.open", "Wb.upload", "Wb.requestAg",
      "能力边界不是错误", "不用写", "错误对象"]),
    ("第 4 步 逐项判据／三第4步 两坑", "references/faq.md",
     ["无 BOM", "换行一致", "重名", "别写成", "不是替换成换行符"]),
    ("4.2 退出码与输出约定／四 4.2 退出码", "references/faq.md",
     ["退出码", "不影响退出码", "严格二分", "行首标记", "报告类"]),
    ("2.4 写回算法／2.4 规模占比", "references/measured-data-designer.md",
     ["toString(1)", "syncSave", "updateModule", "≈ 三成", "别把 diff 当", "本次改动"]),
    ("7.1 框架侧源码", "references/measured-data-addressing.md",
     ["ComponentManager", "unregister"]),
    ("FAQ 全量问答", "references/faq.md", ["怎么排查"]),
    ("改完自检清单", "references/checklist.md", ["- [ ]"]),
    ("反模式清单", "references/anti-patterns.md", ["为什么诱人"]),
    ("端到端实操", "references/walkthrough.md", ["第 1 步"]),
    ("2.6 diffguard 判据细节", "references/faq.md", ["粗筛", "定义级"]),
    ("2.6 diffguard 因果", "references/workflow-notes-guards.md", ["定义级", "粗筛"]),
    # ---- 结构下沉（第一步）：下面这些是正文从 SKILL.md 搬进 references/ 后的外移点 ----
    # 承载词取「必须存活」清单：把 SKILL 里的叙述搬进 references 后，
    # 目标文件里这些词必须还在。迁到 `--help`（通道 B）的那几处，其承载词同样在目标
    # references 里留一份兜底（`docs.navigation.moved_content_visible` 只加载 markdown，读不到 `scripts/*.py` 的 `--help`/注释）。
    ("2.3 静默语义损坏", "references/anti-patterns.md",
     ["静默", "绝不能", "相对基线"]),
    # （原「2.4 规模占比」已并入表首的「2.4 写回算法／2.4 规模占比」—— 同锚点同目标，keys 取并集）
    ("2.4 --eol 回退", "references/faq.md",
     ["不静默", "回退 LF", "`edit` 不提供 `--eol`", "`patch/expand` 执行整文件 EOL"]),
    # ⚠️ 本外移点原指 `references/measured-data.md` 一份 ⇒ 拆分后其承载词**跨两份**：
    #    「语义无损」「给谁看」落 §五（→ designer），「逐字节相同」落 §九（→ skeleton）
    #    ⇒ 拆成两条（各指其新文件），以保住「承载词缺一即判红」的力度。
    ("2.5 字面反斜杠 n", "references/measured-data-designer.md",
     ["语义无损", "给谁看"]),
    ("2.5 骨架侧（种子无关性）", "references/measured-data-skeleton.md",
     ["逐字节相同"]),
    ("三第0步 folder", "references/faq.md",
     ["不登记就看不到", "只认文件路径", "不替你创建"]),
    ("三第3步 三点#3", "references/measured-data-designer.md",
     ["顺带规整", "语义等价", "diff 只含", "重定向"]),
    # （原「三第4步 两坑」已并入「第 4 步 逐项判据／三第4步 两坑」；原「四 4.2 退出码」已并入
    #   「4.2 退出码与输出约定／四 4.2 退出码」—— 均为同锚点同目标，keys 取并集）
    ("五 5.2 url 口径", "references/sql-fragments.md",
     ["不解析", "只判本 wb 根", "单 webapp", "url:"]),
    ("七 7.2 normalName", "references/measured-data-addressing.md",
     ["不是所有控件都接受", "非法配置", "会跳过并回报"]),
    ("七 7.3 重名建议／七 7.3 命令示例", "references/measured-data-addressing.md",
     ["不猜顺序", "能用 normalName 就用", "必须同步改 JS", "tbarGrid",
      "--dups-only", "--name", "--suggest"]),
    ("1.2 控件骨架", "references/controls.md",
     ["必须唯一", "会与设计器产物不一致", "取值相反"]),
    ("三第3步 ops 示例／三第3步 @itemId", "references/sql-fragments.md",
     ["insert", "append", "delete", "按顺序执行", "@名字#N", "串联", "不猜顺序"]),
    ("三第3步 改前核对", "references/anti-patterns.md",
     ["configs` 一层", "照抄"]),
    # （原「五 5.4 四条易踩」已并入表首的「第五章 5.4 四条通路／五 5.4 四条易踩」）
    ("五 5.1 引用读法", "references/sql-fragments.md",
     ["补上 `.xwl`", "被引用的片段是", "从文件找引用方"]),
    # （原「七 7.3 命令示例」已并入上面的「七 7.3 重名建议／七 7.3 命令示例」）
    # ---- 核心 8 块结构下沉时新增的外移点 ----
    # 2.1：5 条硬规则搬进 faq §一（第 4 步的 ①–⑤ 清单是就地承载体）；
    # 4.3：环境依赖搬进 README（SKILL 适用范围表的环境行是就地承载体）。
    ("2.1 硬规则", "references/faq.md",
     ["无 BOM", "换行一致", "末行结构"]),
    ("4.3 环境依赖", "README.md",
     ["Python 3.9+", "NODE_BIN"]),
]

_SPLIT_POINTERS = [
    ("第 4 步 逐项判据／三第4步 两坑", "SKILL.md", "references/faq.md", "格式校验", 3),
    ("4.2 退出码与输出约定／四 4.2 退出码", "SKILL.md", "references/faq.md", "退出码与输出约定", 3),
    ("2.4 写回算法／2.4 规模占比", "SKILL.md", "references/measured-data-designer.md", "换行与展开", 3),
    ("FAQ 全量问答", "SKILL.md", "references/faq.md", "常见问题", 2),
    ("改完自检清单", "SKILL.md", "references/checklist.md", "自检清单", 2),
    ("反模式清单", "SKILL.md", "references/anti-patterns.md", "自检清单", 2),
    ("端到端实操", "SKILL.md", "references/walkthrough.md", "新建文件", 3),
    ("2.6 diffguard 判据细节", "SKILL.md", "references/faq.md", "压平检测", 3),
    ("2.6 diffguard 因果", "SKILL.md", "references/workflow-notes-guards.md", "压平检测", 3),
    ("2.3 静默语义损坏", "SKILL.md", "references/anti-patterns.md", "多行源为什么绝不能压成一行", 3),
    ("2.4 --eol 回退", "SKILL.md", "references/faq.md", "换行与展开", 3),
    ("2.5 字面反斜杠 n", "SKILL.md", "references/measured-data-designer.md", "值里的", 3),
    ("2.5 骨架侧（种子无关性）", "SKILL.md", "references/measured-data-skeleton.md", "页面顶层骨架", 3),
    ("三第0步 folder", "SKILL.md", "references/faq.md", "新建文件", 3),
    ("三第3步 三点#3", "SKILL.md", "references/measured-data-designer.md", "第 3 步", 3),
    ("1.2 控件骨架", "SKILL.md", "references/controls.md", "控件节点的标准形态", 3),
    ("三第3步 ops 示例／三第3步 @itemId", "SKILL.md", "references/sql-fragments.md", "两级结构", 3),
    ("三第3步 改前核对", "SKILL.md", "references/anti-patterns.md", "常见问题", 2),
    ("2.1 硬规则", "SKILL.md", "references/faq.md", "多行源的磁盘形态", 3),
    ("4.3 环境依赖", "SKILL.md", "README.md", "环境依赖与自检", 3),
]

_help_caps = {
    # 顶层 `xwl.py --help`（实测 **27** 行：子命令简介折行占 2 行）。
    #   ⚠️ 上限 36 不动 —— `36-27=9 ≤ 10`，仍满足"上限不得比实测大 10 行以上"的设计余量。
    None: 36,
    # COLUMNS=80：check、edit、patch、new 分别为 19、19、54、29 行，余量均为 5 行；
    # paths 实测 9 ⇒ 上限 14，schema 实测 26 ⇒ 上限 31。
    # `diffguard`：COLUMNS=80 实测 9 ⇒ 9 ＋ 5 ＝ 14；`params` 实测 17 ⇒ 上限 22。
    "check": 24, "edit": 24, "patch": 59, "params": 22, "paths": 14,
    "new": 34, "folders": 14, "itemids": 27, "sqlrefs": 12, "diffguard": 14,
    "schema": 31, "dump": 12, "expand": 26, "sql": 12, "events": 13,
}

_chron = ["曾" "经", "原" "先", "早" "先", "此" "前", "一" "度", "当" "年", "旧" "版",
          "旧" "实现", "旧" "判据", "原" "判据", "上" "一轮", "上" "一版", "当" "时", "历史" "上",
          "以" "前"]

_date_verb = ("实测", "真机", "复现", "审查", "修正", "发布", "事故")

_date_re = re.compile(r"\d{4}-\d{2}-\d{2}")

_ver_re = re.compile(r"\d+\.\d+\.\d+")

_DECL_LAYER = ("spec", "evidence")

_AUTH_STEMS = ("measured-data", "workflow-notes")

def _layers_map(root):
    """读 `<root>/metadata.json` 的 `layers` ⇒ `{rel: "spec"|"evidence"}`。

    **读不出 / 不是对象 / 值非法 ⇒ `None`** —— 调用方据 `None` **判红**。
    起因（不这么做会漏什么）：若把"元数据坏了"折成空集合返回，调用方看到的是"每份文件都缺条目"，
    于是报错文案指向**文件**、而病根在**元数据**；更要紧的是空集合下 `_authority_files` 会返回 `[]`
    ⇒ 编年三臂的豁免面凭空缩成 2 份 ⇒ 一堆本该豁免的依据层文件被判红，**错误方向指向正文**。
    故"读不到"必须是 `None`（一个可判红的显式状态），⛔ 不许静默降级成 `{}`。
    """
    _p = os.path.join(root, "metadata.json")
    try:
        with open(_p, "r", encoding="utf-8") as _f:
            _md = json.load(_f)
    except (OSError, ValueError):
        return None
    if not isinstance(_md, dict):
        return None
    _lay = _md.get("layers")
    if not isinstance(_lay, dict):
        return None
    for _k, _v in _lay.items():
        if not isinstance(_k, str) or _v not in _DECL_LAYER:
            return None
    return dict(_lay)

def _decl_layer(fp):
    """`fp` 的层归属（`spec` / `evidence`）；`layers` 读不到或该文件没条目 ⇒ `None`。

    签名不变（仍只吃一个绝对路径）⇒ 调用点无需改：`root` 与 `rel` 由 `fp` 现算
    （`fp` 恒在 `<root>/references/` 下 —— 由 `_refs_md` 产出，见其实现）。
    """
    _fp = os.path.abspath(fp)
    _root = os.path.dirname(os.path.dirname(_fp))
    _rel = os.path.relpath(_fp, _root).replace(os.sep, "/")
    _lay = _layers_map(_root)
    if _lay is None:
        return None
    return _lay.get(_rel)

def _refs_md(root):
    """`references/` 下全部 `.md` 的 `(相对路径, 绝对路径)` 列表 —— **动态遍历**（不硬编码清单）。

    列不出目录 ⇒ 返回 `[]`（调用方据空表**判红**，不在空集合上静默通过）。
    """
    _d = os.path.join(root, "references")
    try:
        _nms = sorted(os.listdir(_d))
    except OSError:
        return []
    return [("references/" + _n, os.path.join(_d, _n)) for _n in _nms if _n.endswith(".md")]

def _auth_stem_ok(rel):
    """`rel` 的 stem 是否落在依据层家族前缀内（`_AUTH_STEMS`）—— 依据层声明的**结构佐证**。"""
    _stem = os.path.basename(rel)
    if _stem.endswith(".md"):
        _stem = _stem[:-3]
    return any(_stem == _s or _stem.startswith(_s + "-") for _s in _AUTH_STEMS)

def _authority_files(root):
    """**依据层**文件（`layers[rel] == "evidence"` **且** stem 属依据层家族的全部 `.md`，按路径排序）。

    `layers` 读不到 ⇒ `_decl_layer` 一律 `None` ⇒ 返回 `[]`（该情形由 `docs.layers.ownership` 显式判红，
    ⛔ 不在这里静默通过）。
    """
    return [_rel for _rel, _fp in _refs_md(root)
            if _decl_layer(_fp) == "evidence" and _auth_stem_ok(_rel)]

def _auth_layer_misfits(root):
    """登记 `evidence` 但 stem **不**属任何依据层家族的文件（**自授豁免**候选）—— 按路径排序，供 `docs.layers.ownership` 判红。

    起因（按守卫维护纪律，不这么做会漏什么）：`docs.layers.ownership` 只校验层归属**值合法**、不校验归属**对不对**
    ⇒ 把某份**规格层**文件（如 `faq.md`）的 `layers` 值改成 `evidence`，它**悄悄获得编年三臂全豁免**、
    无守卫会响（改造前豁免面是 4 条**封闭集**、改不动）= 本「名单 → 结构判据」改造引入的**新静默面**。
    结构佐证：依据层家族由代码里的 `_AUTH_STEMS` **显式**声明 ⇒ 家族内加文件无需改代码（登记驱动），
    但给无关文件开豁免必须改代码（显式、会被 review）= 要的**不对称**。
    """
    return [_rel for _rel, _fp in _refs_md(root)
            if _decl_layer(_fp) == "evidence" and not _auth_stem_ok(_rel)]

def _chron_exempt(root):
    """`docs.chronology.no_process_narrative` 编年三臂的豁免面（**结构判据**）：{`CHANGELOG.md`, `metadata.json`} ∪ 依据层文件。

    起因（不这么做会漏什么）：原为写死 4 条 —— 拆分后新增的文件不在其中，会被编年三臂全扫、必红；
    改成按层归属机械选取后，**登记即豁免、注销即失效**（可注入验证）。
    """
    _ex = set()
    _ex.add("CHANGELOG.md")
    _ex.add("CHANGELOG-archive.md")
    _ex.add("metadata.json")
    _ex.update(_authority_files(root))
    return _ex

_ROOTS_MD = ("SKILL.md", "README.md", "CHANGELOG.md")   # 结构性根文档：固定，写死无妨

def _doc_names(root):
    """文档守卫扫描面清单：根三份（固定）＋ `references/` 下实际 `*.md`（**磁盘推导**、`sorted` 定序）。"""
    return list(_ROOTS_MD) + [_rel for _rel, _fp in _refs_md(root)]

doc_names = _doc_names(SKILL_ROOT)

def _nogit_gate(arm: str, doc_fail: list, nogit_arms: list) -> None:
    """`git ls-files` 门控守卫"取不到 git"时的统一处置（口径见上方 `ALLOW_NOGIT` 起因）。"""
    if STATE["ALLOW_NOGIT"]:
        nogit_arms.append(arm)
        print("[note] %s：取不到 `git ls-files` 清单 ⇒ 本次**没扫**"
              "（`--allow-nogit` 降级：不算通过也不算失败）" % arm)
    else:
        doc_fail.append(
            "%s：取不到 `git ls-files` 清单 ⇒ 本次**没扫**（默认判红 —— 静默绿是病根）。"
            "确无 `.git`（如 zip 分发解包后）需降级时，显式加 `--allow-nogit`。" % arm)

def _docs_git_arm(arm: str, shipped, doc_fail: list, nogit_arms: list, checks: dict, sid: str) -> bool:
    """Git 守卫族的统一入口。取不到清单时返回 False，调用方不要再扫。

    普通档维持原口径：默认判红，显式 `--allow-nogit` 才降级成 note。
    `--require-all` 不接受这次降级：两档 profile 都把该臂记成未完成。
    """
    if shipped is not None:
        _mark_sub(checks, sid, "通过", "%s 已取得 git 清单" % arm)
        return True
    if STATE["REQUIRE_ALL"]:
        _mark_sub(checks, sid, "未完成", "%s 取不到 git 清单，本次没扫" % arm)
        print("[note] %s：取不到 `git ls-files` 清单 ⇒ 必需范围未完成" % arm)
        return False
    _nogit_gate(arm, doc_fail, nogit_arms)
    if STATE["ALLOW_NOGIT"]:
        _mark_sub(checks, sid, "未完成", "%s 按 --allow-nogit 降级（取不到 git 清单），本次没扫" % arm)
    else:
        _mark_sub(checks, sid, "失败", "%s 取不到 git 清单，默认判红" % arm)
    return False

def _git_scan_scope(root: str):
    """`git ls-files` 门控守卫的扫描面：`ls-files` ∪ 磁盘新增（`--others --exclude-standard`）。

    返回 `(scope, why)`：取不到 git ⇒ `(None, 原因)`。

    起因（未跟踪文件对内容守卫隐形，定点实测）：只扫 `git ls-files` 时，**新增但未 `git add`** 的
    文件对「编年三臂 / 旧措辞 / 分发面自包含」**完全隐形** —— 往 `references/` 放一份未 `git add`
    的 md、内容含内容守卫该拦的字样，两族一条都不命中；`git add` 之后立刻新增 3 条 `[FAIL]`。
    ⇒ 把扫描面扩成「已跟踪 ∪ 未跟踪（排除 `.gitignore` 忽略项）」：**未 `git add` 的新文件也要被看到**。
    """
    scope: list = []
    _seen: set = set()
    for _c in (["ls-files"], ["ls-files", "--others", "--exclude-standard"]):
        try:
            _pr = _cap_run(["git", "-C", root, *_c], timeout=120, env=dict(os.environ))
        except (OSError, ValueError) as _exc:
            return None, "%s: %s" % (type(_exc).__name__, _exc)
        if _pr.timed_out:
            return None, "`git %s` 超时未返回" % " ".join(_c)
        if _pr.returncode != 0:
            return None, "`git %s` 返回 %s" % (" ".join(_c), _pr.returncode)
        for _x in _pr.stdout.splitlines():
            _x = _x.strip()
            if _x and _x not in _seen:
                _seen.add(_x)
                scope.append(_x)
    return scope, None

def _real_out_corpus(tmp: str) -> str:
    """**真跑**一批 `cmd_*`（含加载失败分支），把工具**实际打印过**的输出行收成语料。

    供 `docs.outputs.inline_runtime_match` / `docs.outputs.fenced_runtime_match` 做 oracle：这两条守卫的 oracle **取错了源** —— 把 `xwl.py` 的
    **源码串（含注释）**当期望：
    只要源码里**出现过**这段文字（**哪怕是注释、或一个永不执行的字符串常量**）就算"文案承诺成立"。
    ⇒ 那是**可判定的自证循环**：工具把文案改坏、文档同步改，判据恒真；纯注释也能满足它。
    改法：期望值必须是工具**真的打印出来**的文本 —— `docs.outputs.inline_runtime_match` 比前 16 字、`docs.outputs.fenced_runtime_match` 比整串 —— 于是注释与死字符串再也满足不了。

    ⚠️ 语料面**有意做窄**（只覆盖被这两条守卫引到的真实文案）；若将来文档开始承诺**新的**输出文案，
    需在下面**补一次真实调用**把该文案跑出来，否则守卫会报红 —— 这正是要的：承诺必须能被真跑复现。
    返回：逐行剔除空白后、以换行拼接的真实输出语料（调用方做子串匹配）。
    """
    _buf: list = []

    def _cap(fn, **kw):
        try:
            _buf.append(_run(fn, **kw)[1])
        except Exception:   # noqa: BLE001 —— 语料构造失败不该让守卫崩（缺语料 ⇒ 调用方判红）
            pass

    def _capchk(paths):
        try:
            _buf.append(_run_check(paths, None)[1])
        except Exception:   # noqa: BLE001
            pass

    def _w(nm, text):
        p = os.path.join(tmp, nm)
        with open(p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        return p

    # ⑧ 加载链完整性：无异常 / 有告警 / 因解析失败跳过（三态都来自 `check`）
    _capchk([_w("corpus_ok.xwl", wb_codec.dumps_designer(
        {"title": "c", "roles": {}, "children": [
            {"configs": {"itemId": "v"}, "type": "viewport",
             "expanded": False, "children": []}]}, 1, CRLF))])
    _capchk([_w("corpus_chain.xwl", wb_codec.dumps_designer(
        {"title": "c", "children": {}, "roles": {}}, 1, CRLF))])
    _capchk([_w("corpus_badjson.xwl", "{ not json")])
    # 非 UTF-8 文本 ⇒ 加载失败分支的 `[FAIL] 不是 UTF-8 文本（…）`
    _nu = os.path.join(tmp, "corpus_notutf8.xwl")
    with open(_nu, "wb") as f:
        f.write(b"\xff\xfe\x00bad")
    _capchk([_nu])
    # `[ok] SQL 需要的参数在页面侧都能找到来源` ⇒ `params` 在「有需求且无 miss」时的输出：
    #   造一个 SQL 载体（dataprovider 的 sql 含 `{?kw?}`）+ 一个引用它的页面（用 `out: app.tbar`
    #   把容器内取值控件 `kw` 送出）⇒ 页面送出与 SQL 需要相等、无 miss。
    _w("corpus_sqlcarrier.xwl", wb_codec.dumps_designer(
        {"title": "carrier", "roles": {"default": 1}, "children": [
            {"configs": {"itemId": "module",
                         "serverScript": "var sql = '';\nrequest.setAttribute('sql', sql);"},
             "type": "module", "expanded": True, "children": [
                 {"configs": {"itemId": "dp", "sql": "select 1 from t where a={?kw?}"},
                  "type": "dataprovider", "expanded": False, "children": []}]}]}, 1, CRLF))
    _pp = _w("corpus_params.xwl", wb_codec.dumps_designer(
        {"title": "p", "roles": {"default": 1}, "children": [
            {"configs": {"itemId": "viewport"}, "type": "viewport", "expanded": False, "children": [
                {"configs": {"itemId": "tbar"}, "type": "toolbar", "expanded": False, "children": [
                    {"configs": {"itemId": "kw"}, "type": "text", "expanded": False, "children": []}]},
                {"configs": {"itemId": "gs", "url": "m?xwl=corpus_sqlcarrier"},
                 "type": "store", "expanded": False, "children": []},
                {"configs": {"itemId": "btn"}, "type": "button", "expanded": False, "children": [],
                 "events": {"click": "app.gs.load({ out: app.tbar });"}}]}]}, 1, CRLF))
    _cap(wb_params.cmd_params, file=_pp, module_root=tmp, controls=None, list_fields=False)
    # `[warn] 本次写入含 N 处 configs 非字符串值（<itemId>.<key>, …）：check 的 ⑩ 会判 FAIL，请改成字符串`
    #   ⇒ `patch`（及 edit / expand / new）**写盘后自检**里那条预告。造一个含**非字符串** `configs` 值的
    #   夹具（`width: 40` 是 int）＋ 一条无害 op（改 `title`），真跑一次 `patch`。
    #   ⚠️ `no_js=True` ⇒ 免依赖 node（本语料只用它的 stdout 做 oracle，不判 JS）。
    #   ⚠️ 必须**真打出**那条 warn：`configs` 全为字符串时本工具有意**不打**（正常文件输出不变的承诺）
    #      ⇒ 夹具里那个 int 是这条语料成立的前提，别"顺手改成字符串"。
    _pw = _w("corpus_cfgwarn.xwl", wb_codec.dumps_designer(
        {"title": "c", "roles": {}, "children": [
            {"configs": {"itemId": "t1", "html": "x", "width": 40},
             "type": "text", "expanded": False, "children": []}]}, 1, CRLF))
    _pops = os.path.join(tmp, "corpus_cfgwarn_ops.json")
    with open(_pops, "w", encoding="utf-8") as f:
        json.dump([{"op": "set", "path": ["title"], "value": "c2"}], f)
    _cap(wb_patch.cmd_patch, file=_pw, ops=_pops, eol="auto", indent=1, dry_run=False,
         backup=False, allow_new_key=False, node=None, no_js=True)
    # `--allow-new-key` 放行新建键的那条 `[warn]`：两个新建键、真写盘。
    # 文档围栏里的例子就是这一次的输出（`@panel1.configs.newKeyA` / `newKeyB`），
    # 不补这一次，那行在语料里找不到。
    _ank = _w("corpus_allownew.xwl", wb_codec.dumps_designer(
        {"title": "c", "roles": {}, "children": [
            {"configs": {"itemId": "panel1", "html": "x"},
             "type": "text", "expanded": False, "children": []}]},
        1, CRLF))
    _ank_ops = os.path.join(tmp, "corpus_allownew_ops.json")
    with open(_ank_ops, "w", encoding="utf-8") as f:
        json.dump([
            {"op": "set", "path": ["@panel1", "configs", "newKeyA"], "value": "v1"},
            {"op": "set", "path": ["@panel1", "configs", "newKeyB"], "value": "v2"},
        ], f)
    _cap(wb_patch.cmd_patch, file=_ank, ops=_ank_ops, eol="auto", indent=1, dry_run=False,
         backup=False, allow_new_key=True, node=None, no_js=True)
    # itemids 全量重名报告：两个按钮共用注册键 `btn`，其中一个被事件 JS 引用
    # ⇒ 打出 `[error] 重名 + 已被 JS 引用` 与「全量重名报告」这一族。不补这一次，文档里对这些句的承诺在语料里找不到。
    _idup = _w("corpus_itemids.xwl", wb_codec.dumps_designer(
        {"title": "dups", "roles": {}, "children": [
            {"configs": {"itemId": "btn", "text": "a"},
             "type": "button", "expanded": False, "children": [],
             "events": {"click": "app.btn.setText('x');"}},
            {"configs": {"itemId": "btn", "text": "b"},
             "type": "button", "expanded": False, "children": []}]},
        1, CRLF))
    _cap(wb_itemids.cmd_itemids, file=_idup, name=None, dups_only=False, suggest=False,
         fix="auto", controls=None, json=False)
    # 「全量重名报告」那句不在 itemids 的报告里，它在重名寻址失败时由
    # `format_itemid_candidates` 抛出。用一次会撞上重名 `@btn` 的 patch 把它打出来。
    _iops = os.path.join(tmp, "corpus_itemids_ops.json")
    with open(_iops, "w", encoding="utf-8") as f:
        json.dump([{"op": "set", "path": ["@btn", "configs", "text"], "value": "z"}], f)
    _cap(wb_patch.cmd_patch, file=_idup, ops=_iops, eol="auto", indent=1, dry_run=True,
         backup=False, allow_new_key=False, node=None, no_js=True)
    # diffguard 重跑提示：不在 git 仓的文件会走「跳过」支，文案要求用户改完再跑一次。
    # ⚠️ 用独立临时目录，不把 skill 仓自己的 .git 当成本条的基线。
    _dg = tempfile.mkdtemp(prefix="xwl_corpus_dg_")
    try:
        _dgf = os.path.join(_dg, "plain.xwl")
        with open(_dgf, "w", encoding="utf-8", newline="") as _fh:
            _fh.write("{not json")
        _cap(wb_diffguard.cmd_diffguard, targets=[_dgf], rev="HEAD", strict=False)
    finally:
        shutil.rmtree(_dg, ignore_errors=True)
    return "\n".join(re.sub(r"\s+", "", _ln) for _t in _buf for _ln in _t.splitlines())

_fn = re.compile(r"([\w-]+\.md)")

_cn = "一二三四五六七八九十"

mref = re.compile(r"m\?xwl=(?!<|…)([A-Za-z0-9_./-]+)")

paths = re.compile(r"[A-Za-z0-9_<>.…/-]+\.xwl")

ok_head = re.compile(r"^(?:…|<[^/]*>|xxx|dev|examples|common)$", re.I)

generic = re.compile(
    r"^(?:page|file|out|sql|big|x|t|p|g|smoke|one|two|valid|edit|noname|fixed|"
    r"demo-page|demo-querySql|queryXxx|myPage|queryBizList|queryOrder|orderQuery)"
    r"[A-Za-z0-9_.-]*\.xwl$")

rx_env = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?![.\\/])([A-Za-z0-9_.-]{2,})")

skip_env = re.compile(r"RUNNER|[<…]")     # CI 短名示例 / 占位写法

marks = re.compile(r"[<…]|xxx|Xxx")

link = re.compile(r"\]\((?!https?:|#)([^)]+\.(?:md|json|yml|py))\)")

_cn2 = "一二三四五六七八九十"

_pt_file = re.compile(r"([A-Za-z0-9][A-Za-z0-9-]*\.md)")

_pt_num = re.compile(r"§\s*([0-9]+(?:\.[0-9]+)?)")

_pt_cn = re.compile(r"§\s*([一二三四五六七八九十]+)")

_pt_jie = re.compile(r"第\s*([一二三四五六七八九十]+)\s*节")

_pt_tail = re.compile(r"[）)的\s]{0,2}「([^」]{2,60})」")

_fence_ph = re.compile(r"[<>]|…|%[sd]|\.\.\.")

_VOLATILE_RE = re.compile(r"0x[0-9a-fA-F]{2}|position\s*\d+|第\s*\d+\s*行|\bline\s*\d+")

def _vn(_s):
    """抹掉可变段。⚠️ 比对**两侧都要过**本函数，⛔ 只抹一侧（那会把"文案被改坏"也一起豁免掉）。"""
    return _VOLATILE_RE.sub("«V»", _s)

def _fence_mask(_lines):
    """返回与 `_lines` 等长的布尔序列：该行是否落在代码围栏内。

    围栏行本身（以 ``` 开头）不算围栏内。三面共用这一份，⛔ 不许各自再数一遍。
    """
    _inside = False
    _out = []
    for _line in _lines:
        if _line.strip().startswith("```"):
            _inside = not _inside
            _out.append(False)
        else:
            _out.append(_inside)
    return _out

_trig = ["加删控件", "挂改事件", "改网格列", "SQL 片段", "传参链路", "重名", "从零新建页面",
         "folder.json", "白屏", "压成一行", "压平", "事件 JS", "WebBuilder"]

_self_contained_docs = ("《验收基线》", "《落地清单》", "施工索引", "施工单")

_self_contained_code_pattern = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-L]\d{1,2}|[A-Z]{1,3}-\d{1,2}|[A-L]-[a-z])(?![A-Za-z0-9_]|\.\w)"
    r"|(?<![A-Za-z0-9_])SITE\d(?![A-Za-z0-9_])")

_self_contained_code_allow = re.compile(
    r"^(?:UTF-?8|UTF-?16|UTF-?32|UTF8|UTF16|UTF32|UCS-?[24]|ISO-8859-\d{1,2}"
    r"|GB\d{4}|GBK|GB18030|CP\d{3,5}|KOI8-[RU]|SHIFT_JIS|EUC-[A-Z]{2})$", re.I)

_self_contained_section_pattern = re.compile(r"§\d{1,3}-\d{1,2}")

_self_contained_process_pattern = re.compile(r"\bPRE\d+\b|\b(?:eng|qa|pm|arch|reg|tl)-\d{1,3}\b")

_META_REQUIRED_FIELDS = {"name", "version", "description", "input_schema",
                         "output_schema", "error_handling"}

def _mask_python_strings(_text):
    """把 .py 里字符串字面量的内容抹成空格（保留行列结构），供 docs.distribution.self_contained 判据使用。"""
    try:
        _toks = list(tokenize.generate_tokens(io.StringIO(_text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return None
    _starts, _acc = [], 0
    for _ln in _text.split("\n"):
        _starts.append(_acc)
        _acc += len(_ln) + 1
    _buf = list(_text)
    for _tk in _toks:
        _nm = tokenize.tok_name.get(_tk.type, "")
        if _nm == "STRING" or _nm.startswith("FSTRING"):
            _a = _starts[_tk.start[0] - 1] + _tk.start[1]
            _b = _starts[_tk.end[0] - 1] + _tk.end[1]
            for _k in range(_a, min(_b, len(_buf))):
                if _buf[_k] != "\n":
                    _buf[_k] = " "
    return "".join(_buf)

def _history_skip(_rel, _text):
    """「历史记录类载体」中应**整段跳过**扫描的行号集合（1 基）；无 ⇒ 空集。

    判据（**按语义、非按文件名单**）：`CHANGELOG.md` 已有整体豁免（它是历史记录）；`metadata.json` 的
    `update_history` 段是**同语义**（契约字段、只记录历史、不改写）⇒ 把既有豁免**按语义推广**到该段 ——
    该段整体跳过，**其余字段仍在扫描面**（⛔ 不整文件豁免 `metadata.json`）。
    实现：定位 `update_history` 键值后的 `[`，做**字符串感知**的括号配对找闭合 `]`，再折算成行号区间。
    """
    if not _rel.endswith(".json"):
        return set()
    _k = _text.find('"update_history"')
    if _k < 0:
        return set()
    _j = _text.find("[", _k + len('"update_history"'))
    if _j < 0:
        return set()
    _depth = 0
    _in = False
    _esc = False
    _p = _j
    while _p < len(_text):
        _c = _text[_p]
        if _in:
            if _esc:
                _esc = False
            elif _c == "\\":
                _esc = True
            elif _c == '"':
                _in = False
        else:
            if _c == '"':
                _in = True
            elif _c == "[":
                _depth += 1
            elif _c == "]":
                _depth -= 1
                if _depth == 0:
                    break
        _p += 1
    _ls = _text.count("\n", 0, _j) + 1
    _le = _text.count("\n", 0, _p) + 1
    return set(range(_ls, _le + 1))

def _trows(ls):
    return {l.strip() for l in ls
            if l.strip().startswith("|") and l.strip().endswith("|")
            and not set(l.strip()) <= set("|-: ")}

def _read_doc_chars(root, rel):
    """读文档字符数（＝ `wc -m` 口径）：返回 `(chars, None)`；读不出 `(None, exc)`。

    guard_logic_consolidation 迁入：`docs.limits.document_sizes` 篇幅上限的读字符数助手（原 inline 于 `_docs_layers_and_distribution`），
    现作为 `contract_scanner.guard_length_caps` 的注入依赖。
    """
    try:
        return len(io.open(os.path.join(root, rel), encoding="utf-8", newline="").read()), None
    except (OSError, UnicodeDecodeError) as _exc:   # UnicodeDecodeError 是 ValueError 子类 ⇒ 必须并列
        return None, _exc

def _load_contract_scanner():
    """按需加载 `skill/tests/contract_scanner.py`（与 `_contract_scan_fails` 同路径；失败 ⇒ `None`）。

    guard_logic_consolidation 迁入：docs.tables.no_duplicate_rows/docs.chronology.no_process_narrative/docs.distribution.self_contained/docs.limits.document_sizes 的判定逻辑已物理迁入该模块，本文件的对应段函数改为调用其函数。
    模块级缓存到 `sys.modules`；加载失败返回 `None`，调用方**判红**（不算通过），与 contract_scan_regression 接入门一致。
    """
    name = "xwl_contract_scanner"
    mod = sys.modules.get(name)
    if mod is not None:
        return mod
    tests_dir = os.path.join(os.path.dirname(HERE), "tests")
    path = os.path.join(tests_dir, "contract_scanner.py")
    try:
        import importlib.util as _ilu
        spec = _ilu.spec_from_file_location(name, path)
        mod = _ilu.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
        return mod
    except Exception:  # noqa: BLE001
        return None

