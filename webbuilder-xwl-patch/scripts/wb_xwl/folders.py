# -*- coding: utf-8 -*-
"""folder.json 索引检查与登记命令。"""
from __future__ import annotations

import json
import os

from wb_xwl.files import (
    CRLF,
    _rotate_bak,
    decode,
    read_bytes,
    safe_relpath,
    write_bytes,
    write_text,
)

_FOLDER_NAME = "folder.json"

_FJ_ABSENT = "absent"          # 文件不存在（良性缺索引，不是损坏）

_FJ_UNREADABLE = "unreadable"  # 存在但读不动（I/O、权限、解码）⇒ 无法判断

_FJ_BAD_JSON = "bad_json"      # 可读，但不是合法 JSON

_FJ_BAD_STRUCT = "bad_struct"  # 合法 JSON，但结构不合法（顶层非对象／index 非数组／元素非字符串）

_FJ_OK = "ok"

def _read_folder_json(d: str):
    """读 `<d>/folder.json`，返回 `(state, data, path, why)`。

    `state` ∈ `{ok, absent, unreadable, bad_json, bad_struct}`：
      · `absent`     ＝ 文件不存在（**良性**：不是损坏，也不是"全部未登记"）；
      · `unreadable` ＝ 存在但读不动（I/O／权限／解码）⇒ **无法判断**（⛔ 不许当成"损坏"或"跳过"）；
      · `bad_json`   ＝ 可读但不是合法 JSON；
      · `bad_struct` ＝ 合法 JSON 但结构不合法：顶层非对象／`index` 不是数组／`index` 元素不是字符串。
    `data` 仅当 `state=="ok"` 时为解析后的 dict；`why` 是 `state!="ok"` 时的人读原因。
    """
    p = os.path.join(d, _FOLDER_NAME)
    if not os.path.exists(p):
        return _FJ_ABSENT, None, p, "文件不存在"
    try:
        with open(p, "rb") as fh:
            raw = fh.read()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return _FJ_UNREADABLE, None, p, "%s: %s" % (type(exc).__name__, exc)
    try:
        data = json.loads(text)
    except ValueError as exc:  # json.JSONDecodeError 是 ValueError 子类
        return _FJ_BAD_JSON, None, p, "JSON 语法错误（%s）" % exc
    if not isinstance(data, dict):
        return _FJ_BAD_STRUCT, None, p, "顶层不是对象（%s）" % type(data).__name__
    idx = data.get("index")
    if not isinstance(idx, list):
        return _FJ_BAD_STRUCT, None, p, "`index` 不是数组（%s）" % type(idx).__name__
    _not_str = [x for x in idx if not isinstance(x, str)]
    if _not_str:
        return _FJ_BAD_STRUCT, None, p, "`index` 有非字符串元素 %r" % (_not_str[:3],)
    return _FJ_OK, data, p, ""

def _register_one(target: str, args) -> int:
    """把文件名追加到所在目录 `folder.json` 的 `index` 末尾（保留原键序与单行形态）。"""
    d = os.path.dirname(target)
    name = os.path.basename(target)
    if not os.path.exists(target):
        print(f"[FAIL] 文件不存在：{target}")
        return 2
    state, data, jp, why = _read_folder_json(d)
    if state == _FJ_ABSENT:
        print(f"[FAIL] {d} 下没有 {_FOLDER_NAME} —— 该目录未被设计器管理，")
        print("       请先在设计器里建这个目录（或确认路径是否写错）。")
        return 2
    if state == _FJ_UNREADABLE:
        print(f"[FAIL] {jp} 读不动（{why}）—— 无法判断其结构，本工具不动它")
        return 2
    if state in (_FJ_BAD_JSON, _FJ_BAD_STRUCT):
        print(f"[FAIL] {jp} 结构不合法（{why}），本工具不动它")
        return 2
    idx = data["index"]
    if name in idx:
        print(f"[ok]   {name} 已登记在 {jp} 的 index 第 {idx.index(name) + 1} 项，无需改动")
        return 0

    text, has_bom = decode(jp)
    if has_bom:
        print(f"[FAIL] {jp} 带 BOM，本工具不动它（先手工去掉 BOM）")
        return 2
    eol = CRLF if text.count(CRLF) else ("\n" if "\n" in text else "")
    tail = eol if text.endswith(("\n", "\r")) else ""
    idx.append(name)
    out = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + tail

    print(f"将追加 index 项 {name!r} → {safe_relpath(jp)}（登记后共 {len(idx)} 项）")
    if args.dry_run:
        print(f"  before: {text.rstrip()[:140]}")
        print(f"  after : {out.rstrip()[:140]}")
        print(f"[dry-run] 备份计划：{jp}.bak（预演未创建或轮换备份）")
        print("[dry-run] 未写入")
        return 0

    bak = jp + ".bak"
    for line in _rotate_bak(jp, bak):
        print(line)
    write_bytes(bak, read_bytes(jp))
    write_text(jp, out)
    print(f"备份 -> {bak}")
    print(f"已写入: {jp}")
    print("> index 的顺序 = 设计器导航树里的显示顺序（追加在末尾）。")
    return 0

def cmd_folders(args) -> int:
    """检查 `folder.json`（设计器导航树的目录索引）与实际文件是否一致。

    `folder.json` 形如 `{"hidden":false,"index":[…],"title":"…","iconCls":"…"}`；
    **`index` 里带 `.xwl` 后缀的是文件，不带后缀的才是子目录**。
    新建一个 xwl 后，只有需要设计器导航树展示或打开编辑时才登记进直接父 `folder.json`。

    `--register` **只认文件路径**（给目录会被拒绝：一个目录里可能有好几个文件，工具不知道登记哪个）；
    所在目录还没有 `folder.json` 时**不会替你创建**（会报错退出 2）。
    默认**只读**；只有 `--register` 才写（把该文件名追加到 index 末尾）。

    检查是**分层**的（码值 2／1／0；⛔ 不再把「读不动」「结构坏了」与「磁盘有文件未登记」混成一句）：
      · 索引**读不动**（I/O／权限／解码）⇒ `rc=2`（无法判断：既不算通过、也不算"不一致"）；
      · JSON 或结构不合法（顶层非对象／`index` 非数组／元素非字符串）⇒ `rc=1`；
      · `index` 悬空项**确认存在**（已登记、盘上确实没有）⇒ `rc=1`；
      · 良性未登记（盘上有 `.xwl`、索引没登记）⇒ 只进明细，`rc=0`；
      · 目录里没有 `folder.json`（只读）⇒ `rc=0` ＋ `[note] 未发现 folder.json，本次未执行索引检查`。
    多目标聚合取**最高严重度**（2 > 1 > 0）；每个坏目录点名相对路径与原因。
    只读扫描的**应检索引面**：含 `folder.json` **或**含 `.xwl` 的目录都纳入 —— 连「只有 `folder.json`、
    没有任何 `.xwl`」的子目录也会被枚举（否则它的悬空项永远看不见）。
    """
    target = os.path.abspath(args.path)
    if getattr(args, "dry_run", False) and not getattr(args, "register", False):
        print("[FAIL] --dry-run 仅用于 --register 写操作")
        return 2
    if os.path.isfile(target):
        if not target.lower().endswith(".xwl"):
            print(f"[FAIL] 不是 .xwl 文件：{target}")
            return 2
        if bool(args.register):
            return _register_one(target, args)
        jobs = [(os.path.dirname(target), [os.path.basename(target)])]
        base = os.path.dirname(target)
        recursive = False
    elif os.path.isdir(target):
        if bool(args.register):
            # 原来这里会**静默忽略** --register、只做只读扫描并以 0 退出 —— 用户以为登记了、其实没有。
            hint = os.path.join(target, "<文件名>.xwl")
            print(f"[FAIL] --register 要指到具体文件上：给一个目录，工具不知道该登记哪一个。")
            print(f"       正确写法：xwl.py folders {hint} --register")
            return 2
        jobs_by_dir: dict[str, set[str]] = {}
        base = target
        recursive = True
        for d, subs, files in os.walk(target):
            xs = [x for x in files if x.endswith(".xwl")]
            # 直接父索引要同时覆盖文件项与直接子目录项；目录目标的上层目录只检查
            # “本目录是否登记在父索引”，不继续枚举父目录的其他子树。
            names = set(xs) | set(subs)
            if _FOLDER_NAME in files or xs or subs:
                jobs_by_dir.setdefault(d, set()).update(names)
        _parent = os.path.dirname(target)
        if _parent and _parent != target:
            jobs_by_dir.setdefault(_parent, set()).add(os.path.basename(target))
        jobs = [(d, sorted(names)) for d, names in sorted(jobs_by_dir.items())]
        if not jobs:
            print(f"[FAIL] {target} 下没有可检查的目录"
                  f"（既无 {_FOLDER_NAME} 也无 .xwl 文件）")
            return 2
    else:
        print(f"[FAIL] 路径不存在：{target}")
        return 2

    n_dir = n_fj = n_unreg = n_dangling = n_bad = n_unread = n_missing_idx = 0
    level = 0                  # 最高严重度：读不动 2 ＞ 结构损坏／确认悬空 1 ＞ 0
    detail: list = []
    registered_at = None
    _has_fj = False   # 目录索引提示：本轮是否见过「可用的 folder.json」（决定建议 `--register` 还是「先建 folder.json」）
    for d, names in sorted(jobs):
        n_dir += 1
        rel = safe_relpath(d, base) if recursive else os.path.basename(d)
        state, data, jp, why = _read_folder_json(d)
        if state == _FJ_ABSENT:
            n_missing_idx += 1
            if names:
                detail.append(("直接父索引不存在（未核对）", rel,
                               "需要核对 %s" % ", ".join(names)))
            continue
        if state == _FJ_UNREADABLE:
            n_unread += 1
            level = 2          # 读不动 ⇒ 无法判断：最高严重度（⛔ 不许与"确认悬空"同格）
            detail.append(("读不动（无法判断）", rel, why))
            continue
        if state in (_FJ_BAD_JSON, _FJ_BAD_STRUCT):
            n_bad += 1
            level = max(level, 1)
            detail.append(("folder.json 损坏", rel, why))
            continue
        # state == ok
        n_fj += 1
        _has_fj = True   # 目录索引提示：该目录有可用的 folder.json ⇒ `--register` 才可能成功
        idx = data["index"]
        miss = [x for x in names if x not in idx]
        if miss:
            n_unreg += len(miss)
            shown = ", ".join(miss[:6]) + ("…" if len(miss) > 6 else "")
            detail.append(("未登记", rel, shown))
        elif not recursive and names:
            registered_at = (names[0], jp, idx.index(names[0]) + 1)
        # 悬空：index 项在磁盘上既不是文件也不是子目录（文件/目录被删了但登记还留着）
        for it in idx:
            if it and not os.path.exists(os.path.join(d, it)):
                n_dangling += 1
                level = max(level, 1)
                detail.append(("index 悬空（已登记、盘上无）", rel, it))

    # 结论行：**确认的问题**（悬空／损坏）与**无法判断**（读不动）分列；「未登记」只进明细、不上结论行
    #   —— 实测"未登记"约一成、且多是"被引用的片段页"（本就不该进导航树）⇒ 上结论行会恒亮。
    print(f"目录 {n_dir} 个（有 folder.json {n_fj} 个） | index 悬空项 {n_dangling} 个 | "
          f"folder.json 损坏 {n_bad} 个 | 读不动 {n_unread} 个")
    if detail:
        print("\n明细（最多 40 条）：")
        for kind, rel, info in detail[:40]:
            print(f"  [{kind}] {rel}/  {info}")
        if len(detail) > 40:
            print(f"  ...（另有 {len(detail) - 40} 条）")
    elif registered_at:
        nm, jp, pos = registered_at
        print(f"[ok]   {nm} 已登记在 {safe_relpath(jp)} 的 index 第 {pos} 项。")
    elif n_fj:
        print("[ok]   index 与实际文件一致。")
    if n_fj == 0 and n_unread == 0 and n_bad == 0:
        # 只读、且整个应检面里没有任何文件夹索引可读 ⇒ 明确"未执行"，⛔ 不得宣称一致
        print(f"[note] 未发现 {_FOLDER_NAME}，本次未执行索引检查")
    if n_missing_idx:
        print(f"[note] 直接父 folder.json 不存在，本次未执行父索引检查：{n_missing_idx} 个目录")
        if n_fj == 0:
            print("[note] 该目标目录还没有 folder.json；请先在设计器里建这个目录，"
                  "或补上 folder.json 后再登记。")
    if n_unreg and not recursive:
        if _has_fj:
            print(f"\n登记：xwl.py folders {safe_relpath(target)} --register")
        else:
            print(f"\n登记：该目录还没有 {_FOLDER_NAME} —— 请先在**设计器里建这个目录**（或手动补 {_FOLDER_NAME}），再跑 `xwl.py folders {safe_relpath(target)} --register`。")
    if n_unreg:
        print("\n> index 里带 `.xwl` 的是文件、不带后缀的是子目录；顺序 = 导航树显示顺序。")
    return level

