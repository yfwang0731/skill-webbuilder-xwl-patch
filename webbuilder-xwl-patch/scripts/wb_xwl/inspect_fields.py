# -*- coding: utf-8 -*-
"""schema、paths、dump、sql、events 只读与导出命令。"""
from __future__ import annotations

import collections
import json
import os
import re
import sys

from wb_xwl.codec import XwlLoadError, load_xwl
from wb_xwl.controls import _SCHEMA_DIR_BUDGET, _schema_controls_candidates
from wb_xwl.files import (
    CRLF,
    XwlWriteError,
    _ensure_within,
    write_text,
)
from wb_xwl.slots import _slot_skeleton_children
from wb_xwl.tree import _iter_controls, collect_events, collect_sql

def _obs_root(controls: str, observed: str) -> str:
    """定「实测语料根」：显式 `--observed ROOT` 用 ROOT；缺省只在可推导时由 `--controls` 反推。

    仅当 `controls` 形如 `.../wb/system/controls.json`，或 `system` 的同父级存在 `modules/` 时
    才推导语料根；否则拒绝盲猜（抛 ValueError，由 `cmd_schema` 转 rc=2 提示显式 `--observed ROOT`）。
    """
    if observed and observed != "__auto__":
        return os.path.abspath(observed)
    p = os.path.abspath(controls)
    sysdir = os.path.dirname(p)
    root = os.path.dirname(sysdir)
    if (os.path.basename(sysdir).lower() == "system"
            and os.path.basename(root).lower() == "wb"):
        return root
    if os.path.isdir(os.path.join(root, "modules")):
        return root
    raise ValueError(
        "无法从 controls 路径 %s 自动推导语料根（既不是 .../wb/system/controls.json，"
        "同父级也没有 modules/）—— 拒绝盲猜，请显式给 --observed ROOT" % p)

def _scan_observed(root: str, type_name: str, reg_cfg: dict) -> dict:
    """扫 `<root>/modules/**/*.xwl`，统计 `type == type_name` 的节点**实测**用过的 configs 键 ＋ 频次。

    - **频次口径**：**含该键的节点数**（不是键的原始出现次数）。
    - 解析不过的文件只计数、跳过（`skipped`），不中断也不报错 —— 语料里本就有不可加载的文件。
    - ⚠️ 默认扫整个 wb 根、大仓会慢 ⇒ 结果带 `files` / `skipped`（可看出没挂住），
      并可用 `--observed ROOT` 限定范围。
    - 另附与注册表的差集：`not_in_registry`（实测有、注册表未声明 ⇒ 新字段 or 拼写错误）／
      `never_seen`（注册表声明、语料从未实测）。
    """
    mods = os.path.join(root, "modules")
    counts: collections.Counter = collections.Counter()
    files = 0
    skipped = 0
    sample = 0
    for dirpath, _dirs, names in os.walk(mods):
        for nm in names:
            if not nm.lower().endswith(".xwl"):
                continue
            try:
                _t, _b, obj = load_xwl(os.path.join(dirpath, nm))
            except Exception:  # noqa: BLE001 —— 语料里本就有解析不过的文件，跳过即可
                skipped += 1
                continue
            files += 1
            for _node, t, cfg, *_ in _iter_controls(obj):
                if t != type_name:
                    continue
                sample += 1
                for key in cfg:
                    counts[key] += 1
    keys = collections.OrderedDict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    reg_keys = set(reg_cfg)
    return collections.OrderedDict([
        ("root", root),
        ("modules", mods),
        ("files", files),
        ("skipped", skipped),
        ("sample", sample),
        ("keys", keys),
        ("not_in_registry", sorted(k for k in keys if k not in reg_keys)),
        ("never_seen", sorted(k for k in reg_keys if k not in keys)),
    ])

def _print_observed(obs: dict) -> None:
    """人读版「语料实测」段（`--observed`）—— JSON 形态见 `cmd_schema` 的 `--json` 分支。"""
    tail = f"，跳过 {obs['skipped']} 个解析失败" if obs["skipped"] else ""
    print(f"\n--- 语料实测（{obs['sample']} 个节点 / {obs['files']} 个文件{tail}；"
          f"语料根 {obs['root']}）---")
    if not obs["keys"]:
        print("  （没实测到该类型的节点 —— 语料里没用过，或 ROOT 指错了）")
        return
    n = obs["sample"] or 1
    for k, c in obs["keys"].items():
        print(f"  {k:<20} {c} / {n}")
    if obs["not_in_registry"]:
        print("  ⚠ 实测有、注册表未声明（新字段 or 拼写错误？）：" + ", ".join(obs["not_in_registry"]))
    if obs["never_seen"]:
        print("  · 注册表声明、语料从未实测：" + ", ".join(obs["never_seen"]))

def cmd_schema(args) -> int:
    """从设计器的控件注册表（wb/system/controls.json）查某控件的合法 configs / events。

    这是「新建节点该写哪些字段」的**权威来源** —— 不用猜、也不用从 IDE 反编译。

    `--json`：出机器可读形态（供工具消费）；`--observed`：再叠一层「语料里**实测**用过哪些
    configs 键 ＋ 频次」。两者都是**加法**：都不给时，输出与本子命令的默认输出**逐字节一致**。
    """
    want_json = getattr(args, "json", False)
    want_obs = getattr(args, "observed", None)   # None=未给；"__auto__"=缺省语料根；否则=显式 ROOT
    # 组合规则（详见 references/controls.md）：`--tree` 是「面板分组示意」、给人看的，v1 不出 JSON；
    # `--observed` 针对**一个具体控件类型**，不与「看全部」的 `--list` 或分组的 `--tree` 同用。
    if want_json and getattr(args, "tree", False):
        print("[FAIL] `--json` 与 `--tree` 不能同用（`--tree` 是面板分组示意，v1 不出 JSON）")
        return 2
    if args.list and getattr(args, "tree", False):
        print("[FAIL] `--list` 与 `--tree` 不能同用（具体类型 / --list / --tree 三选一）")
        return 2
    if args.type and (args.list or getattr(args, "tree", False)):
        print("[FAIL] 指定控件类型时不能与 `--list` / `--tree` 同用（三选一）")
        return 2
    if getattr(args, "skeleton", False) and (args.list or getattr(args, "tree", False) or not args.type):
        print("[FAIL] `--skeleton` 仅用于具体控件类型，不能与 `--list` / `--tree` 同用或省略类型")
        return 2
    if want_obs is not None and (args.list or getattr(args, "tree", False)):
        print("[FAIL] `--observed` 针对一个具体控件类型，不能与 `--list` / `--tree` 同用")
        return 2
    if want_obs is not None and not args.type:
        print("[FAIL] `--observed` 需要同时指定具体控件类型")
        return 2
    controls = getattr(args, "controls", None)
    if controls is None:
        cands, truncated, _visited = _schema_controls_candidates(os.getcwd())
        if truncated:
            print("[FAIL] 自动探测 controls.json 时目录遍历超过预算（%d 个目录）—— 请用 --controls 显式指定%s"
                  % (_SCHEMA_DIR_BUDGET,
                     ("；已发现候选：%s" % "；".join(cands)) if cands else ""))
            return 2
        if not cands:
            print("[FAIL] 未自动找到 controls.json（向上只认 wb/system/controls.json 或同父级含 modules/ 的 "
                  "system/controls.json；向下限 5 层）—— 请用 --controls 显式指定")
            return 2
        if len(cands) > 1:
            print("[FAIL] 自动发现 %d 份 controls.json，拒绝猜测（即使内容相同也不放行）：" % len(cands))
            for _cand in cands:
                print("  - " + _cand)
            print("请用 --controls 显式指定其中一份")
            return 2
        controls = cands[0]
        print("[note] 自动定位 controls.json: %s" % controls, file=sys.stderr)
    try:
        # `utf-8-sig`：带 UTF-8 BOM 的注册表是 Windows 手工编辑的常见形态，⛔ 不该被判"读不了"。
        reg = json.load(open(controls, "r", encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 读注册表失败: {exc}")
        return 2

    nodes: dict[str, dict] = {}

    def walk(o):
        if isinstance(o, dict):
            i = o.get("id")
            if isinstance(i, str) and i not in nodes:
                nodes[i] = o
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(reg)

    if getattr(args, "tree", False):
        def brief(n):
            g = n.get("general") or {}
            lb = (g.get("tag") or {}).get("lib")
            parts = [(" [容器]" if g.get("container") else ""),
                     " [%s]" % {1: "桌面", 2: "移动", 3: "原生"}.get(lb, "结构/服务端")]
            if g.get("design", True) is False:
                parts.append(" [内部·面板里没有]")
            return "".join(parts)
        print("设计器左侧控件面板的分组结构（括号内为库 / 是否容器）：\n")
        for child in (reg.get("children") or []):
            if child.get("children"):
                print(f"{child.get('text') or child.get('id')}")
                for c in [x for x in child["children"] if not x.get("children")]:
                    print(f"  {c['id']:<18}{brief(c)}")
                for sub in [x for x in child["children"] if x.get("children")]:
                    print(f"  {sub.get('text') or sub.get('id')}:")
                    for c in sub["children"]:
                        print(f"    {c['id']:<18}{brief(c)}")
            else:
                print(f"(根) {child['id']}{brief(child)}")
        print("\n> 每个控件「干什么 / 该挂在哪里 / 哪种情况用哪个」见 "
              "skill 的 references/controls.md。")
        return 0

    if args.list:
        ids = sorted(k for k, v in nodes.items() if "general" in v)
        if want_json:
            print(json.dumps(ids, ensure_ascii=False, indent=2))
        else:
            for k in ids:
                print(k)
        return 0

    node = nodes.get(args.type)
    if node is None:
        print(f"[FAIL] 注册表里没有 id={args.type!r}（用 `--list` 看全部）")
        return 2

    general = node.get("general") or {}
    lib = (general.get("tag") or {}).get("lib")
    libname = {1: "桌面 ExtJS", 2: "移动 Touch(t*)", 3: "原生 HTML"}.get(lib, "结构/服务端")
    cfg = node.get("configs") or {}
    ev = node.get("events") or {}
    shown = {k: v for k, v in ev.items() if not (isinstance(v, dict) and v.get("hidden"))}

    def _skeleton():
        """按注册表声明推导「该控件最小骨架」—— 只含该控件**允许**的键（不是写死 text）。"""
        sk = collections.OrderedDict()
        cfgs = collections.OrderedDict()
        cfgs["itemId"] = "<必填：工具寻址用（@itemId）>"
        for cand in ("text", "title"):          # 只加该控件**确实允许**的「显示名」键
            if cand in cfg:
                cfgs[cand] = ""
        if args.type == "window":
            # 窗口这两个键**都是非缺省**（缺省分别是「真」与 'hide'），写错代价最大 ——
            # `closeAction=destroy` 时若仍复用实例、第二次打开即空白窗 ⇒ 预填「每次重建」那一档。
            cfgs["createInstance"] = "false"
            cfgs["closeAction"] = "destroy"
        sk["configs"] = cfgs
        sk["expanded"] = False
        sk["children"] = _slot_skeleton_children(args.type)
        sk["type"] = args.type
        if "click" in shown:
            # 真实控件节点的键集合只有两种：无事件时**没有** events 键（见 SKILL 1.2）
            sk["events"] = {"click": ""}
        return sk

    obs = None
    if want_obs is not None:
        try:
            obs_root = _obs_root(controls, want_obs)
        except ValueError as exc:
            print("[FAIL] %s" % exc)
            return 2
        obs = _scan_observed(obs_root, args.type, cfg)

    if want_json:
        out = collections.OrderedDict()
        out["type"] = args.type
        out["lib"] = lib
        out["libname"] = libname
        out["xtype"] = general.get("xtype")
        out["extClass"] = general.get("type")
        out["container"] = bool(general.get("container"))
        out["inPanel"] = general.get("design", True) is not False
        if general.get("autoNames"):
            out["autoNames"] = general["autoNames"]
        out["configs"] = collections.OrderedDict(
            (k, ({"type": v.get("type"), "list": v.get("list"), "group": v.get("group")}
                 if isinstance(v, dict) else {}))
            for k, v in cfg.items())
        out["events"] = collections.OrderedDict(
            (k, ({"rename": v.get("rename")} if isinstance(v, dict) and v.get("rename") else {}))
            for k, v in shown.items())
        if args.skeleton:
            out["skeleton"] = _skeleton()
        if obs is not None:
            out["observed"] = obs
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    # ---- 人读路径（不给 --json / --observed 时，输出与本子命令默认逐字节一致）----
    print(f"type = {args.type}   [{libname}]")
    print(f"  xtype={general.get('xtype')!r}  ExtJS 类={general.get('type')!r}  "
          f"容器={bool(general.get('container'))}  "
          f"出现在面板={general.get('design', True) is not False}")
    if general.get("autoNames"):
        print(f"  自动 itemId（按父控件 type）: {json.dumps(general['autoNames'], ensure_ascii=False)}"
              "  ← 挂到哪个父控件下、自动叫什么名字")

    print(f"\n合法 configs（{len(cfg)} 个）：")
    for k, v in cfg.items():
        if isinstance(v, dict):
            t = v.get("type") or ""
            lst = v.get("list")
            extra = f"  取值={lst}" if lst else ""
            grp = f"  group={v['group']}" if v.get("group") else ""
            print(f"  {k:<20} [{t}]{grp}{extra}")
        else:
            print(f"  {k}")

    print(f"\n合法 events（{len(shown)} 个，已隐藏 hidden 项）：")
    for k, v in shown.items():
        rn = v.get("rename") if isinstance(v, dict) else None
        print(f"  {k}" + (f"  (实际名 {rn})" if rn else ""))

    if args.skeleton:
        # 骨架只含该控件允许的键（由 `_skeleton()` 从注册表声明推导）。
        sk = _skeleton()
        keys = ", ".join(sk.keys())
        print(f"\n设计器同款最小骨架（键序与设计器一致：{keys}）：")
        print(json.dumps(sk, ensure_ascii=False, indent=2))
        if not shown:
            print("\n> 该控件 events 为 0 个 —— 骨架里**不带** events 键（与真实文件形态一致）。")
        elif "click" not in shown:
            print(f"\n> 该控件没有 click 事件；可挂的是：{' / '.join(shown)} —— 需要时自己加 events 键。")
        if args.type in ("grid", "tree"):
            print(f"> 提示：configs 只放上表列出的键（共 {len(cfg)} 个）；槽位不可改。")
        else:
            print(f"> 提示：configs 只放上表列出的键（共 {len(cfg)} 个）；注册键（normalName||itemId）必须唯一。")

    if obs is not None:
        _print_observed(obs)
    return 0

_PATH_PREVIEW_PREFIX = "   预览   : "

_PATH_PREVIEW_MAX = 120

_PATH_NO_TRUNC_LIMIT = 100

def _path_preview_body(v: str, decl_len: int) -> str:
    """把一个字段值渲染成**单行**预览**正文**（不含前缀），必要时截断。

    转义口径（本段的**选择**，⛔ 换口径要同步改验收器的期望）：
      · `\\r` / `\\n` / `\\t` → **字面两字符**（`\\r` / `\\n` / `\\t`），所以预览里**永不出现真实控制符**；
      · 其余字符原样（中文不转义、双引号不转义）—— 预览是给人看的，不是可回读的序列化。
    ⚠️ **兜底**（代价：预览有损）：若转义后超出预算、而**原值本身 ≤ `_PATH_NO_TRUNC_LIMIT`**
      （极端情形：短值里塞了一堆换行），改用**单个空格**替换 `\\r`/`\\n`/`\\t` ——
      这样"短值"一定能在 120 字符内**完整**显示（验收器对此类有硬判据：≤100 的值不许截断）。
    截断点按 `_PATH_PREVIEW_MAX - len(前缀)` 的预算算；**N 取字段行里声明的那个字符数**（不是转义后的长度）。
    """
    budget = _PATH_PREVIEW_MAX - len(_PATH_PREVIEW_PREFIX)
    esc = v.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    if decl_len <= _PATH_NO_TRUNC_LIMIT:
        if len(esc) <= budget:
            return esc
        return v.replace("\r", " ").replace("\n", " ").replace("\t", " ")[:budget]
    suffix = "…（共 %d 字符）" % decl_len
    return esc[:max(0, budget - len(suffix))] + suffix

def cmd_paths(args) -> int:
    """列出可编辑字段的位置：sql / totalSql / serverScript / url（给 patch 的 path 用）。"""
    want_json = getattr(args, "json", False)
    try:
        text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2

    # ⚠️ 用 `_iter_controls`（**控件树语义**）而不是 `iter_nodes` —— 必须与 `patch` 的
    # `@itemId` 寻址**同源**：`iter_nodes` 会下钻 `configs` 内联对象，把那些"幻影控件"
    # 也报成可编辑字段、并推荐 `["@x","configs","sql"]` 这类路径，而 `patch` 解不开
    # （报 `ItemIdError`）。实测那些内联对象全量 1070 个、带 `itemId`/`sql` 的 = 0
    # ⇒ 统一后**不丢任何可编辑字段**。
    iid_count: dict = {}
    for _n, _t, _cfg, _p, _a, _c, _k in _iter_controls(obj):
        _i = _cfg.get("itemId")
        if isinstance(_i, str) and _i:
            iid_count[_i] = iid_count.get(_i, 0) + 1

    rows = []
    for _n, t, cfg, path, _a, _c, _k in _iter_controls(obj):
        iid = cfg.get("itemId")
        for k in ("sql", "totalSql", "serverScript", "url"):
            v = cfg.get(k)
            if not isinstance(v, str):
                continue
            # 注意必须带 "configs" 一层：iter_nodes 给出的 path 指向**节点本身**，
            # 而 sql / serverScript 是节点 `configs` 下的键。漏掉这一层时 patch 不会报错，
            # 而是把字段写到节点根上（静默语义损坏）。
            raw_path = list(path) + ["configs", k]
            raw = "[" + ", ".join(json.dumps(x) if isinstance(x, str) else str(x)
                                  for x in raw_path) + "]"
            if isinstance(iid, str) and iid:
                at = "[" + ", ".join(json.dumps(x) for x in ["@" + iid, "configs", k]) + "]"
            else:
                at = "（该节点无 itemId，只能用原路径）"
            dup = iid_count.get(iid, 0) if isinstance(iid, str) else 0
            rows.append((k, t, iid, raw, at, len(v), dup, v, raw_path))

    if not rows:
        if want_json:
            print(json.dumps({"file": args.file, "items": []}, ensure_ascii=False, indent=2))
            return 1
        print("（没有 sql / totalSql / serverScript / url 字段）")
        return 1

    if want_json:
        items = []
        for k, t, iid, _raw, _at, ln, dup, val, raw_path in rows:
            iid_ok = isinstance(iid, str) and bool(iid)
            items.append({
                "field": k,
                "type": t,
                "itemId": iid if iid_ok else None,
                "length": ln,
                "raw_path": raw_path,
                "at_path": (["@" + iid, "configs", k] if (iid_ok and dup == 1) else None),
                "dup_count": dup,
                "preview": _path_preview_body(val, ln),
            })
        print(json.dumps({"file": args.file, "items": items}, ensure_ascii=False, indent=2))
        return 0

    dup_any = False
    # ⭐ 序 10：**同一 `itemId` 只打一次**点名告警（按 itemId 归并）。
    #   起因（不这么做会漏什么）：一个重名控件往往挂 3–15 个字段 ⇒ 逐字段各打一遍三行提示，
    #     整份输出被同一段话刷屏、真正的字段位置反而被淹掉；而"信息量"并不因重复而增加。
    #   ⛔ 归并**不许降信息量**（那三条要点全部保留），⛔ 也不许给后续行新造"无推荐"的第三种形态
    #     （那会被 `@写法 : 需点名` 之外的标记误伤）—— 后续行就是**什么都不打**。
    dup_warned: set = set()
    for k, t, iid, raw, at, ln, dup, val, _raw_path in rows:
        print(f"{k}  ({t}, itemId={iid!r}, {ln} 字符)")
        print(f"   原路径 : {raw}")
        print(_PATH_PREVIEW_PREFIX + _path_preview_body(val, ln))
        if dup > 1:
            dup_any = True
            if iid in dup_warned:
                continue                      # 同一 itemId：已经点过名，不再重复
            dup_warned.add(iid)
            print(f"   ⚠ @写法 : 需点名 —— itemId {iid!r} 在全文件出现 {dup} 次，`@` 寻址不猜顺序")
            print(f"             · 若目标就是第 1 个：`@{iid}#1`（序号从 1 起）")
            print("             · 否则跑 `xwl.py itemids <file> --dups-only` 看候选清单（含建议改名）")
            print("             · 或路径里串联 `@` 段缩小范围：[\"@父级itemId\", \"@%s\"]" % iid)
        else:
            print(f"   推荐   : {at}")
    print("\n把上方与目标对应的实际路径（或点名的原路径）复制到 op.path，")
    print("按需填写 value；完整 ops 语法见 `xwl.py patch --help`。")
    if dup_any:
        print("注意：上面标 ⚠ 的条目 itemId 不唯一 —— 用 `@名字#N` 点名第 N 个候选，")
        print("      或直接看 `xwl.py itemids <file>` 的候选清单与建议改名（工具不猜顺序）。")
    return 0

def cmd_dump(args) -> int:
    try:
        # `loader=True`：`dump` 是**只读**命令 ⇒ 与 `check` ④ / `params` 走同一份宽容面。
        _text, _has_bom, obj = load_xwl(args.file, loader=True)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    return 0

def cmd_sql(args) -> int:
    try:
        _text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    items = collect_sql(obj)
    if not items:
        print("(未找到含 'sql' 的键)", file=sys.stderr)
        return 1
    for i, (key, sql) in enumerate(items, 1):
        print(f"----- [{i}/{len(items)}] key={key} -----")
        print(sql)
    return 0

_EVENT_TAG_BAD = re.compile(r"[^A-Za-z0-9_-]")

_EVENT_TAG_MAX = 60

def _event_file_tag(name: str) -> str:
    """把事件键清洗成文件名里的**安全标签**；空串表示"没有可用标签"（省略标签段）。

    ⚠️ 不做 `str(name)` 兜底：`events` 的键来自 JSON，恒为 `str`；留着转换只会把
    "上游给了非串"这件事**静默转成看起来正常**（与清单侧 `str(it)` 同族的病）。
    """
    tag = _EVENT_TAG_BAD.sub("_", name)[:_EVENT_TAG_MAX]
    if not tag or set(tag) == {"_"}:
        return ""
    return tag

def cmd_events(args) -> int:
    try:
        _text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    events = collect_events(obj)
    if not events:
        print("(无 events 节点)", file=sys.stderr)
        return 1
    if args.outdir:
        # 建目录**也**走统一写盘出口：原来这句是裸调用，`main()` 只 catch `XwlWriteError`
        #   ⇒ `--outdir` 指到普通文件／无权限目录时会甩一段 Python traceback（本仓明令禁止）。
        try:
            os.makedirs(args.outdir, exist_ok=True)
        except OSError as exc:
            # 措辞与 `_write_file` 同形（`getattr(exc, "strerror", None) or exc`），且必须点名「导出目录」——
            #   断言要看"红的是这一条"，不能只判"非零"（别的失败也非零）。
            raise XwlWriteError("无法创建导出目录 %s：%s"
                                % (args.outdir, getattr(exc, "strerror", None) or exc)) from None
        written = []
        # `outdir` 在一次运行内不变 ⇒ `realpath` 在**循环外**算一次；每个 `fp` 的那次仍逐文件算。
        _out_real = os.path.realpath(os.path.abspath(args.outdir))
        for i, (name, code) in enumerate(events, 1):
            tag = _event_file_tag(name)
            fname = f"event_{i}_{tag}.js" if tag else f"event_{i}.js"
            fp = os.path.join(args.outdir, fname)
            _ensure_within(args.outdir, fp, _out_real)   # 落点**独立**校验（⛔ 不靠"名字已清洗"）
            # 只有写入成功后才能宣称覆盖；失败由统一写盘出口返回 rc=2。
            had_existing = os.path.exists(fp)
            write_text(fp, code.replace(CRLF, "\n"))
            if had_existing:
                print("[note] 已存在、已覆盖：%s" % fname)
            written.append((fp, name))
        print(f"已导出 {len(written)} 个事件 JS -> {args.outdir}")
        for fp, name in written:
            print(" ", fp)
            # 文件名与事件键**可能不是同一个串**（键已被清洗成标签）⇒ 紧跟一行原键。
            #   位置选"导出清单"而不是 `--help`／`references/`：这是"用 `--outdir` 就一定看得见"的地方。
            print("   ← 原事件键：%s" % json.dumps(name, ensure_ascii=False))
    else:
        for i, (name, code) in enumerate(events, 1):
            print(f"----- [{i}/{len(events)}] events.{name} -----")
            print(code)
    return 0

