# -*- coding: utf-8 -*-
"""subcommands 尾段与 schema 自动探测测试。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys

from tests.support.runtime import (
    CRLF,
    SKILL_ROOT,
    cap_run as _cap_run,
    cli_text as _cli_text,
    run as _run,
    run_check as _run_check,
    run_cli as _run_cli,
)
from tests.support.guards import (
    cap as _cap,
)
from wb_xwl import codec as wb_codec
from wb_xwl import controls as wb_controls
from wb_xwl import editing as wb_editing
from wb_xwl import folders as wb_folders
from wb_xwl import inspect_fields as wb_inspect_fields
from wb_xwl import patch as wb_patch
from wb_xwl import sqlrefs as wb_sqlrefs

@_cap
def _check_subcommands_tail(tmp, failures) -> None:
    """`_check_subcommands` 的尾段（有界下沉，判据文本逐字未改）。

    只依赖 `tmp` 与 `failures` 两个入参，其余都是模块级名字。
    """
    # ---- 13. new：从零生成（内置骨架 / 设计器键序 / 拒绝覆盖 / 补齐缺键）----
    new_fail: list[str] = []
    a_sql = os.path.join(tmp, "new_sql.xwl")
    code, _out = _run(wb_editing.cmd_new, out=a_sql, kind="sql", from_json=None, title="出库单查询",
                      roles=None, eol="lf", indent=1, force=False, dry_run=False,
                      node=None, no_js=True)
    if code != 0:
        new_fail.append("new --kind sql 返回 %d" % code)
    else:
        _t, _b, o = wb_codec.load_xwl(a_sql)
        if list(o.keys()) != list(wb_editing._PAGE_KEYS):
            new_fail.append("new 生成的顶层键序不是设计器键序: %s" % list(o.keys()))
        c2, cout = _run_check([a_sql], None)
        if c2 != 0:
            new_fail.append("new 的产出没通过 check:\n%s" % cout)
        cb = io.StringIO()
        with contextlib.redirect_stdout(cb):
            rc2 = wb_sqlrefs.cmd_sqlrefs(type("NS", (), {"file": a_sql})())
        if rc2 != 0:
            new_fail.append("new --kind sql 的 {#sql#} 与 serverScript 不自洽:\n%s" % cb.getvalue())

    # 默认必须拒绝覆盖已存在文件，且不得改动原文件
    before = open(a_sql, "rb").read()
    code, _out = _run(wb_editing.cmd_new, out=a_sql, kind="page", from_json=None, title="X",
                      roles=None, eol="lf", indent=1, force=False, dry_run=False,
                      node=None, no_js=True)
    if code != 2 or open(a_sql, "rb").read() != before:
        new_fail.append("new 未拒绝覆盖已存在文件（exit=%d）" % code)

    # --from-json：补齐缺失的页面钥匙，但不许覆盖用户给的值
    inc_p = os.path.join(tmp, "inc.json")
    with open(inc_p, "w", encoding="utf-8") as f:
        json.dump({"hidden": False, "children": [], "roles": {"demo": 1}, "title": "残缺页"},
                  f, ensure_ascii=False)
    fixd = os.path.join(tmp, "fixed.xwl")
    code, _out = _run(wb_editing.cmd_new, out=fixd, kind="page", from_json=inc_p, title="",
                      roles=None, eol="lf", indent=1, force=False, dry_run=False,
                      node=None, no_js=True)
    _t, _b, o2 = wb_codec.load_xwl(fixd)
    if list(o2.keys()) != list(wb_editing._PAGE_KEYS):
        new_fail.append("--from-json 未按设计器键序补齐: %s" % list(o2.keys()))
    if o2.get("roles") != {"demo": 1} or o2.get("title") != "残缺页":
        new_fail.append("--from-json 覆盖了用户给的值: roles=%s title=%s"
                        % (o2.get("roles"), o2.get("title")))
    if new_fail:
        failures.extend(new_fail)
    else:
        print("[ok]  new：生成物可 check + sqlrefs、拒绝覆盖、--from-json 按设计器键序补齐")

    # ---- 14. folders：未登记/悬空检出；--register 幂等、保键序、保单行 ----
    fd = os.path.join(tmp, "folder_case")
    os.makedirs(fd, exist_ok=True)
    fj = os.path.join(fd, "folder.json")
    with open(fj, "w", encoding="utf-8", newline="") as f:
        f.write('{"hidden":false,"index":[],"title":"样本目录","iconCls":""}')
    for nm in ("a.xwl", "b.xwl"):
        with open(os.path.join(fd, nm), "w", encoding="utf-8", newline="") as f:
            f.write('{"hidden":false,"children":[],"roles":{},"title":"t","iconCls":""}')
    fl_fail: list[str] = []
    code, out = _run(wb_folders.cmd_folders, path=os.path.join(fd, "a.xwl"), register=None, dry_run=False)
    if "未登记" not in out:
        fl_fail.append("folders 未报出未登记: %s" % out)
    code, out = _run(wb_folders.cmd_folders, path=os.path.join(fd, "a.xwl"),
                     register=True, dry_run=True)
    if "未写入" not in out or json.load(open(fj, encoding="utf-8")).get("index") != []:
        fl_fail.append("folders --register --dry-run 竟然写了盘")
    code, out = _run(wb_folders.cmd_folders, path=os.path.join(fd, "a.xwl"),
                     register=True, dry_run=False)
    txt = open(fj, "r", encoding="utf-8", newline="").read()
    j = json.loads(txt)
    if j.get("index") != ["a.xwl"]:
        fl_fail.append("register 后 index 不对: %s" % j.get("index"))
    if list(j.keys()) != ["hidden", "index", "title", "iconCls"]:
        fl_fail.append("register 改了 folder.json 的键序: %s" % list(j.keys()))
    if "\n" in txt or "\r" in txt:
        fl_fail.append("register 把单行 folder.json 写成了多行")
    code, out = _run(wb_folders.cmd_folders, path=os.path.join(fd, "a.xwl"),
                     register="a.xwl", dry_run=False)
    if open(fj, "r", encoding="utf-8", newline="").read() != txt:
        fl_fail.append("重复 register 改动了 folder.json（应幂等）")
    jj = json.loads(txt)
    jj["index"].append("gone.xwl")
    with open(fj, "w", encoding="utf-8", newline="") as f:
        f.write(json.dumps(jj, ensure_ascii=False, separators=(",", ":")))
    code, out = _run(wb_folders.cmd_folders, path=fd, register=None, dry_run=False)
    if "悬空" not in out:
        fl_fail.append("folders 未检出 index 悬空项: %s" % out)
    # `folder_index_guidance`：建议行须按「目录有没有 folder.json」分岔 —— 缺 folder.json 时**不得**直接建议
    #   `--register`（该建议必 rc=2）⇒ 改提示"先在设计器里建这个目录/补 folder.json"；有则照旧。
    fdn = os.path.join(tmp, "folder_nofj")
    os.makedirs(fdn, exist_ok=True)
    with open(os.path.join(fdn, "c.xwl"), "w", encoding="utf-8", newline="") as f:
        f.write('{"hidden":false,"children":[],"roles":{},"title":"t","iconCls":""}')
    code, out = _run(wb_folders.cmd_folders, path=os.path.join(fdn, "c.xwl"), register=None, dry_run=False)
    if "还没有 folder.json" not in out:
        fl_fail.append("`folder_index_guidance`：缺 folder.json 时未给「先建 folder.json」提示: %s" % out)
    if "登记：xwl.py folders" in out:
        fl_fail.append("`folder_index_guidance`：缺 folder.json 时仍直接建议 `--register`（必 rc=2）: %s" % out)
    fdy = os.path.join(tmp, "folder_yesfj")
    os.makedirs(fdy, exist_ok=True)
    with open(os.path.join(fdy, "folder.json"), "w", encoding="utf-8", newline="") as f:
        f.write('{"hidden":false,"index":[],"title":"t","iconCls":""}')
    with open(os.path.join(fdy, "d.xwl"), "w", encoding="utf-8", newline="") as f:
        f.write('{"hidden":false,"children":[],"roles":{},"title":"t","iconCls":""}')
    code, out = _run(wb_folders.cmd_folders, path=os.path.join(fdy, "d.xwl"), register=None, dry_run=False)
    if "登记：xwl.py folders" not in out or "--register" not in out:
        fl_fail.append("`folder_index_guidance`：有 folder.json 时未直接建议 `--register`（误伤正路）: %s" % out)
    for _ln in out.splitlines():
        if "登记：xwl.py folders" in _ln and "--register" in _ln:
            _after_reg = _ln.split("--register", 1)[1].strip()
            if _after_reg and not _after_reg.startswith("#"):
                fl_fail.append("`folder_index_guidance`：建议命令中 --register 后不得再跟值（照抄必 rc=2）：%s" % _ln)
    # folders_index_validation：分层校验 + 应检枚举面（坏 JSON／结构／读不动／悬空／良性／无索引／空子目录／register 前置）
    from tests.selftest_suites.subcommands_events_folders import _check_folders_index_validation
    fl_fail.extend(_check_folders_index_validation(tmp))
    if fl_fail:
        failures.extend(fl_fail)
    else:
        print("[ok]  folders：未登记/悬空检出、register 幂等且保键序保单行形态；缺 folder.json 时提示先建而非直接 --register")

    # ---- 15. paths 的「原路径」必须带 configs 层，照抄就该改对地方 ----
    # 经 `_run_cli`（子进程真 CLI）取值：同 12b 的起因 —— 直调时被测行为一旦抛异常，异常冲出 `_run`
    #   ⇒ 定向断言没跑到；经 CLI 则异常被进程隔离、红行必落在下面两条"原路径带 configs 层"断言上。
    p_fail: list[str] = []
    _c15, out, _e15 = _run_cli(["paths", a_sql])
    if '["children", 0, "configs", "serverScript"]' not in out:
        p_fail.append("paths 的原路径没带 configs 层（照抄会把字段写到节点根上）:\n%s" % out)
    if '["children", 0, "children", 0, "configs", "sql"]' not in out:
        p_fail.append("paths 的 sql 原路径没带 configs 层:\n%s" % out)
    ops_p = os.path.join(tmp, "ops_from_paths.json")
    with open(ops_p, "w", encoding="utf-8") as f:
        json.dump([{"op": "set", "path": ["children", 0, "configs", "serverScript"],
                    "value": "var sql='PATCHED';"}], f, ensure_ascii=False)
    pt_target = os.path.join(tmp, "paths_patch.xwl")
    with open(pt_target, "wb") as f:
        f.write(open(a_sql, "rb").read())
    code, _out = _run(wb_patch.cmd_patch, file=pt_target, ops=ops_p, indent=1, eol="auto",
                      dry_run=False, backup=False, node=None, no_js=True)
    _t, _b, o3 = wb_codec.load_xwl(pt_target)
    mod = o3["children"][0]
    if mod.get("configs", {}).get("serverScript") != "var sql='PATCHED';":
        p_fail.append("照抄 paths 的原路径没改到 configs.serverScript")
    if "serverScript" in mod:
        p_fail.append("照抄 paths 的原路径把字段写到了节点根上")
    if p_fail:
        failures.extend(p_fail)
    else:
        print("[ok]  paths 原路径带 configs 层，照抄即可改到正确位置")

    # ---- 15b. paths 对「恰好两个同名 itemId」必须给 ⚠ 点名告警（不许直接推荐有歧义的 @ 路径）----
    # 起因（仪表审计实测）：`paths` 的重名阈值被改成"重复 > 2 才告警"时，**恰好 2 个同名**的节点会被
    #   直接推荐一个会产生歧义的 `@` 路径（用户照抄，到 `patch` 执行才报"不猜顺序"）—— 而旧自检的
    #   夹具 `itemId` 全唯一、只做"输出含原路径"级冒烟 ⇒ 该回归**全绿**。故补"恰好两个同名"夹具。
    dup_fail: list[str] = []
    _dup_obj = {"title": "重名页", "children": [
        {"configs": {"itemId": "d1", "url": "a.html"}, "type": "store",
         "expanded": False, "children": []},
        {"configs": {"itemId": "d1", "url": "b.html"}, "type": "store",
         "expanded": False, "children": []},
    ]}
    _dup_page = os.path.join(tmp, "paths_dup.xwl")
    with open(_dup_page, "w", encoding="utf-8", newline="") as f:
        f.write(wb_codec.dumps_designer(_dup_obj, 1, CRLF))
    _rc_pd, _out_pd, _err_pd = _run_cli(["paths", _dup_page])
    if _rc_pd != 0:
        dup_fail.append("paths 对重名页 rc=%s（应 0）：\n%s" % (_rc_pd, _cli_text(_out_pd, _err_pd)))
    if "⚠ @写法" not in _out_pd or "出现 2 次" not in _out_pd:
        dup_fail.append("paths 对「恰好 2 个同名 itemId」未给 ⚠ 点名告警：\n%s" % _out_pd)
    if "推荐" in _out_pd:
        dup_fail.append("paths 对重名 itemId 直接推荐了有歧义的 `@` 路径（应只给 ⚠ 点名提示）：\n%s"
                        % _out_pd)
    if dup_fail:
        failures.extend(dup_fail)
    else:
        print("[ok]  paths 对「恰好 2 个同名 itemId」给 ⚠ 点名告警、不直接推荐有歧义的 @ 路径")

    # ---- 16. schema --skeleton 只输出该控件允许的键 ----
    reg = os.path.join(tmp, "mini_controls.json")
    with open(reg, "w", encoding="utf-8") as f:
        json.dump({"children": [
            {"id": "dataprovider", "general": {"design": False},
             "configs": {"itemId": {"type": "string"}, "sql": {"type": "sql"}}, "events": {}},
            {"id": "button", "general": {"design": True, "xtype": "button"},
             "configs": {"itemId": {"type": "string"}, "text": {"type": "string"}},
             "events": {"click": {"type": ""}}},
        ]}, f, ensure_ascii=False)
    s_fail: list[str] = []
    code, out = _run(wb_inspect_fields.cmd_schema, type="dataprovider", controls=reg, list=False,
                     tree=False, skeleton=True)
    if '"events"' in out:
        s_fail.append("dataprovider（0 个 events）的骨架不该带 events 键")
    if '"text"' in out:
        s_fail.append("dataprovider 的 configs 里不该有 text（不是它的合法键）")
    code, out = _run(wb_inspect_fields.cmd_schema, type="button", controls=reg, list=False,
                     tree=False, skeleton=True)
    if '"text"' not in out or '"click"' not in out:
        s_fail.append("button 的骨架应含 text + click:\n%s" % out)
    if s_fail:
        failures.extend(s_fail)
    else:
        print("[ok]  schema --skeleton：只含该控件允许的键，events 键按该控件实际事件决定")


    # ---- 序 7 归位：`docs.examples.schema_address`／`docs.examples.window_defaults`／`docs.examples.ops_smoke` 从 `_check_docs` 移来（**块头与块名不变**）----
    #   起因（为什么该挪这儿）：这三块的实质是「**真跑 CLI 再断言输出**」，与 `_check_docs` 的
    #     文档一致性职责不同类；混在一个函数里会让两边职责互相渗透、行数也一路涨。
    #   ⛔ 块名一个都没改（块基线照旧咬得住它们）；⛔ 判据一条都没动（文本逐字搬过来）。
    #   `doc_fail` 在这里是**局部同名清单**（搬过来的文本一字未改）⇒ 末端并进 `failures`。
    _root_sub = SKILL_ROOT
    doc_fail: list[str] = []
    # `docs.examples.schema_address` 用的「误导版措辞」字面量：原来定义在 `_check_docs` 里，搬过来要**自带一份**。
    # ⛔ 保持这种**拼接**写法（本文件也在扫描面内，整词直写会自命中）。
    _bad_lit = "app." "<itemId>"

    # guard: docs.examples.schema_address `schema --skeleton` 的 itemId 占位值必须写对口径（**行为级**：真跑一次再断言输出）。
    #     起因（删了会怎样）：占位值曾把「工具 `@itemId` 寻址」与「运行时注册键取名」混为一谈；
    #     修正后**无自动化守卫**（QA 注入：把占位改回 `<必填>`，selftest 仍 rc=0 / [ok]=111 / [FAIL]=0）。
    #     删掉本断言 ⇒ 占位值再被改回误导版会静默回归。
    #     判据：真跑 `schema button --controls <fixture> --skeleton`，输出须含 `@itemId` 与「工具寻址」、
    #     且不含误导版字面量。fixture 由本测试**自建**（同 §16 的 mini 注册表）—— CI 里没有工程样本，
    #     若改去"工程内发现 controls.json"，守卫在 CI 恒为 `[note]`、等于没守。
    _reg10 = os.path.join(tmp, "guard_controls.json")
    try:
        with open(_reg10, "w", encoding="utf-8") as _f10:
            json.dump(_GUARD10_FIXTURE, _f10, ensure_ascii=False)
        _c10, _out10 = _run(wb_inspect_fields.cmd_schema, type="button", controls=_reg10,
                            list=False, tree=False, skeleton=True)
        _bad10 = []
        if "@itemId" not in _out10 or "工具寻址" not in _out10:
            _bad10.append("docs.examples.schema_address `schema --skeleton` 的 itemId 占位值丢了「工具寻址（@itemId）」口径："
                          "输出里找不到。含 itemId 的行：%s"
                          % " | ".join(_l.strip() for _l in _out10.splitlines() if "itemId" in _l)[:160])
        if _bad_lit in _out10:
            _bad10.append("docs.examples.schema_address `schema --skeleton` 的 itemId 占位值出现误导版措辞「%s」" % _bad_lit)
        if _bad10:
            doc_fail.extend(_bad10)
        else:
            print("[ok]  docs.examples.schema_address `schema --skeleton` 的 itemId 占位值口径正确（行为级：真跑 + 断言输出）")
    except (OSError, ValueError) as _exc:
        doc_fail.append("docs.examples.schema_address `schema --skeleton` 占位值守卫跑不起来：%s" % _exc)

    # guard: docs.examples.window_defaults `schema --skeleton` 对 `window` 必须预填两个**非缺省**推荐键（**行为级**：真跑一次再断言输出）。
    #     起因（删了会怎样）：窗口这两个键的缺省分别是「真」与 'hide'，写错代价最大 ——
    #     `closeAction=destroy` 时若仍复用实例，第二次打开就是空白窗。预填是"防呆"，
    #     把它改回缺省（即不再预填）必须当场红，否则这条防呆会静默失效。
    #     判据：真跑 `schema window --controls <fixture> --skeleton`，输出须同时含
    #     `createInstance`/`false` 与 `closeAction`/`destroy` 两项。fixture 由本测试**自建**
    #     （CI 无工程样本，靠"发现工程内 controls.json"会让守卫在 CI 恒为 `[note]`、等于没守）。
    _reg11 = os.path.join(tmp, "guard_window_controls.json")
    try:
        with open(_reg11, "w", encoding="utf-8") as _f11:
            json.dump(_GUARD11_FIXTURE, _f11, ensure_ascii=False)
        _c11, _out11 = _run(wb_inspect_fields.cmd_schema, type="window", controls=_reg11,
                            list=False, tree=False, skeleton=True)
        _bad11 = []
        if '"createInstance"' not in _out11 or '"false"' not in _out11:
            _bad11.append("docs.examples.window_defaults `schema window --skeleton` 丢了预填的 createInstance=\"false\""
                          "（窗口「每次重建」档据此写，缺了会退化成复用实例的空白窗写法）")
        if '"closeAction"' not in _out11 or '"destroy"' not in _out11:
            _bad11.append("docs.examples.window_defaults `schema window --skeleton` 丢了预填的 closeAction=\"destroy\"")
        if _bad11:
            doc_fail.extend(_bad11)
        else:
            print("[ok]  docs.examples.window_defaults `schema window --skeleton` 预填 createInstance/closeAction"
                  "（行为级：真跑 + 断言输出）")
    except (OSError, ValueError) as _exc:
        doc_fail.append("docs.examples.window_defaults 窗口骨架预填守卫跑不起来：%s" % _exc)

    # guard: docs.examples.ops_smoke 真跑 examples/ 下全部 ops-*.json 样板：空页 `new` → `patch --ops` → `check`，三步都要 rc=0。
    #   起因：样板是"从 `new --kind page` 空页出发、同文件自洽"的**对外承诺**，无守卫保证它**当下**跑得通 ——
    #     改了 `xwl.py` 的 ops 语义、或样板的 `path` 指错，样板跑不通了没人知道。经 `_run_cli`（子进程跑真 CLI）：
    #     拿真实退出码、异常被进程隔离；`new`/`patch` 带 `--no-js` 免依赖 node，`check` **不带**（连事件 JS 一起校验）。
    _ops_dir = os.path.join(_root_sub, "examples")
    _ops_names = sorted(_n for _n in (os.listdir(_ops_dir) if os.path.isdir(_ops_dir) else [])
                         if _n.startswith("ops-") and _n.endswith(".json"))
    _ops_bad: list = []
    for _ops_name in _ops_names:
        _ops_page = os.path.join(tmp, "ops-sample-%s.xwl" % _ops_name[4:-5])
        for _ops_command in (["new", _ops_page, "--kind", "page", "--no-js"],
                          ["patch", _ops_page, "--ops", os.path.join(_ops_dir, _ops_name), "--no-js"],
                          ["check", _ops_page]):
            _ops_rc, _ops_out, _ops_err = _run_cli(_ops_command)
            if _ops_rc != 0:
                _ops_tail = (_ops_out or _ops_err).strip().splitlines()
                _ops_bad.append("真跑样板 %s 失败（%s rc=%s）：%s"
                                 % (_ops_name, _ops_command[0], _ops_rc,
                                    _ops_tail[-1] if _ops_tail else "（无输出）"))
                break
    if _ops_bad:
        doc_fail.extend(_ops_bad)
    else:
        print("[ok]  真跑 examples/ops-*.json 样板（%d 份）全部通过" % len(_ops_names))

    if doc_fail:
        failures.extend(doc_fail)
    failures.extend(_schema_autodetect_cases(tmp))

_GUARD10_FIXTURE = {"children": [
    {"id": "button", "general": {"design": True, "xtype": "button"},
     "configs": {"itemId": {"type": "string"}, "text": {"type": "string"}},
     "events": {"click": {"type": ""}}},
]}

_GUARD11_FIXTURE = {"children": [
    {"id": "window", "general": {"design": True, "xtype": "window"},
     "configs": {"itemId": {"type": "string"}, "title": {"type": "string"}},
     "events": {}},
]}

def _schema_conflict_cand_paths(text):
    """只从冲突输出的候选行（strip 后 "- " 开头且以 controls.json 结尾）解析规范绝对路径列表。"""
    cands = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("- ") and stripped[2:].strip().endswith("controls.json"):
            cands.append(os.path.normpath(os.path.abspath(stripped[2:].strip())))
    return cands


def _schema_multi_conflict_check(root, label, create_order, write_controls, run_cli):
    """构造指定创建顺序的双候选冲突夹具，校验候选完整路径 sorted 顺序与既有冲突契约。"""
    fail = []
    os.makedirs(root, exist_ok=True)
    for name in create_order:
        write_controls(os.path.join(root, name, "wb", "system", "controls.json"))
    expected = [
        os.path.normpath(os.path.abspath(
            os.path.join(root, name, "wb", "system", "controls.json")))
        for name in ("aa", "zz")
    ]
    r1, o1, e1 = run_cli(["schema", "button", "--json"], root)
    r2, o2, e2 = run_cli(["schema", "button", "--json"], root)
    both = o1 + e1
    got = _schema_conflict_cand_paths(both)
    if r1 != 2 or r2 != 2:
        fail.append("%s 多 webapp 冲突应 rc=2，实得 %s/%s" % (label, r1, r2))
    if got != expected:
        fail.append("%s 多 webapp 候选完整路径或顺序不符（got=%r expected=%r，aa 应在 zz 前）：%s"
                    % (label, got, expected, both[:300]))
    if "拒绝猜测" not in both and "不猜" not in both:
        fail.append("%s 多 webapp 冲突未声明拒绝猜测：%s" % (label, both[:300]))
    if (o1, e1) != (o2, e2):
        fail.append("%s 多 webapp 冲突输出不确定" % label)
    rc, _out, err = run_cli(["schema", "button", "--controls", expected[0], "--json"], root)
    if rc != 0 or "自动定位" in err:
        fail.append("%s 冲突 cwd 下显式 --controls 应 rc=0 且零提示（rc=%s err=%r）"
                    % (label, rc, err))
    return fail


def _schema_autodetect_cases(tmp):
    """UX02 `schema` 独立自动探测 / 多 webapp 冲突 / 预算 / `_obs_root` 保护 / bc12 裸 Namespace 兼容。"""
    fail = []
    reg_body = json.dumps({"children": [{
        "id": "button", "general": {"design": True, "xtype": "button"},
        "configs": {"itemId": {"type": "string"}, "text": {"type": "string"}},
        "events": {"click": {"type": ""}}}]}, ensure_ascii=False)
    want_keys = {"type", "lib", "libname", "xtype", "extClass", "container",
                 "inPanel", "configs", "events"}

    def _write_controls(path, body=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(reg_body if body is None else body)
        return path

    def _run_cli_cwd(argv, cwd):
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        pr = _cap_run([sys.executable, "-B", os.path.join(SKILL_ROOT, "scripts", "xwl.py"), *argv],
                      cwd=cwd, timeout=120, env=env)
        return pr.returncode, (pr.stdout or ""), (pr.stderr or "")

    def _run_in(cwd, **kw):
        old = os.getcwd()
        out, err = io.StringIO(), io.StringIO()
        ns = type("NS", (), dict(type="button", list=False, tree=False, skeleton=False,
                                 json=True, **kw))()
        try:
            os.chdir(cwd)
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    rc = wb_inspect_fields.cmd_schema(ns)
                except Exception as exc:  # noqa: BLE001
                    rc = None
                    err.write("EXC:%s:%s" % (type(exc).__name__, exc))
        finally:
            os.chdir(old)
        return rc, out.getvalue(), err.getvalue()

    # 1) 显式 --controls：零自动定位提示，且即使 cwd 有可探测项目也只用显式
    proj = os.path.join(tmp, "sa_proj")
    reg_proj = _write_controls(os.path.join(proj, "wb", "system", "controls.json"))
    os.makedirs(os.path.join(proj, "wb", "modules", "sub"), exist_ok=True)
    reg_other = _write_controls(os.path.join(tmp, "sa_other", "controls.json"))
    rc, out, err = _run_cli_cwd(["schema", "button", "--controls", reg_other, "--json"], proj)
    if rc != 0 or "自动定位" in err or "自动定位" in out:
        fail.append("显式 --controls 不应自动定位或提示（rc=%s err=%r）" % (rc, err))
    try:
        if set(json.loads(out)) != want_keys:
            fail.append("显式 --controls 的 schema --json 顶层键集合变化")
    except Exception as exc:  # noqa: BLE001
        fail.append("显式 --controls 输出不是 JSON：%s" % exc)

    # 2) bc12 裸 Namespace（无 observed 等属性）
    rc, out, err = _run_in(tmp, controls=reg_other)
    if rc != 0:
        fail.append("裸 Namespace controls=... 调用失败 rc=%s：%s" % (rc, err))
    else:
        try:
            payload = json.loads(out)
            if set(payload) != want_keys:
                fail.append("裸 Namespace schema --json 顶层键集合变化：%r" % sorted(payload))
        except Exception as exc:  # noqa: BLE001
            fail.append("裸 Namespace 输出不是 JSON：%s" % exc)

    # 3) cwd 向上：从 wb/modules/sub 与 cwd=wb 两种位置
    for label, cwd in (("wb/modules/sub", os.path.join(proj, "wb", "modules", "sub")),
                       ("wb 本身", os.path.join(proj, "wb"))):
        rc, out, err = _run_cli_cwd(["schema", "button", "--json"], cwd)
        if rc != 0:
            fail.append("向上探测（%s）rc=%s：%s" % (label, rc, err or out))
            continue
        if "自动定位 controls.json" not in err or os.path.basename(reg_proj) not in err:
            fail.append("向上探测（%s）stderr 缺 [note] 自动定位：%r" % (label, err))
        if "自动定位" in out or not out.lstrip().startswith("{"):
            fail.append("向上探测（%s）stdout 被提示污染或不是 JSON：%r" % (label, out[:120]))
        try:
            if set(json.loads(out)) != want_keys:
                fail.append("向上探测（%s）--json 顶层键集合变化" % label)
        except Exception as exc:  # noqa: BLE001
            fail.append("向上探测（%s）输出不是 JSON：%s" % (label, exc))

    # 4) 非 wb 布局：system/controls.json 同父级有 modules/
    custom = os.path.join(tmp, "sa_custom")
    reg_custom = _write_controls(os.path.join(custom, "system", "controls.json"))
    os.makedirs(os.path.join(custom, "modules", "x"), exist_ok=True)
    rc, out, err = _run_in(os.path.join(custom, "modules", "x"))
    if rc != 0 or "自动定位 controls.json" not in err:
        fail.append("同父级 modules/ 的 system/controls.json 未识别（rc=%s err=%r out=%r）"
                    % (rc, err, out[:120]))

    # 5) 向下有限扫描：深度 2 命中；深度 6 不命中（rc=2 提示显式 --controls）
    down = os.path.join(tmp, "sa_down")
    reg_down = _write_controls(os.path.join(down, "app1", "wb", "system", "controls.json"))
    os.makedirs(down, exist_ok=True)
    rc, out, err = _run_cli_cwd(["schema", "button", "--json"], down)
    if rc != 0 or reg_down.replace("\\", "/") not in err.replace("\\", "/"):
        fail.append("向下探测深度 2 未命中唯一 controls（rc=%s err=%r）" % (rc, err))
    deep = os.path.join(tmp, "sa_deep")
    _write_controls(os.path.join(deep, "a", "b", "c", "d", "e", "f", "wb", "system", "controls.json"))
    os.makedirs(deep, exist_ok=True)
    rc, out, err = _run_cli_cwd(["schema", "button", "--json"], deep)
    if rc != 2 or "--controls" not in (out + err):
        fail.append("向下探测深度 6 不应命中且应 rc=2 提示 --controls（rc=%s out=%r err=%r）"
                    % (rc, out[:160], err[:160]))

    # 6) 多 webapp 冲突：即使内容哈希相同也 rc=2 列候选、sorted 确定性顺序
    fail.extend(_schema_multi_conflict_check(
        os.path.join(tmp, "sa_multi"), "sa_multi", ("zz", "aa"), _write_controls, _run_cli_cwd))
    # 6b) 固定父目录以 aa / zz 结尾（不依赖随机 tmp 后缀）× 正/逆候选创建顺序
    for suffix in ("aa", "zz"):
        for tag, order in (("fwd", ("aa", "zz")), ("rev", ("zz", "aa"))):
            label = "sa_fixed_%s_%s" % (tag, suffix)
            fixed_parent = os.path.join(tmp, label)
            assert os.path.basename(fixed_parent).endswith(suffix)
            fail.extend(_schema_multi_conflict_check(
                fixed_parent, label, order, _write_controls, _run_cli_cwd))

    # 7) 目录遍历预算：默认 2000 / 深度 5；超预算 rc=2 提示显式 --controls
    if (getattr(wb_controls, "_SCHEMA_DIR_BUDGET", None) != 2000
            or getattr(wb_controls, "_SCHEMA_WALK_DEPTH", None) != 5):
        fail.append("探测预算/深度常量不符：%r/%r"
                    % (getattr(wb_controls, "_SCHEMA_DIR_BUDGET", None), getattr(wb_controls, "_SCHEMA_WALK_DEPTH", None)))
    budget_root = os.path.join(tmp, "sa_budget")
    for i in range(8):
        os.makedirs(os.path.join(budget_root, "d%d" % i), exist_ok=True)
    rc, out, err = (None, "", "")
    if hasattr(wb_controls, "_SCHEMA_DIR_BUDGET"):
        old_budget = wb_controls._SCHEMA_DIR_BUDGET
        try:
            wb_controls._SCHEMA_DIR_BUDGET = 3
            rc, out, err = _run_in(budget_root)
        finally:
            wb_controls._SCHEMA_DIR_BUDGET = old_budget
    if rc != 2 or "预算" not in (out + err) or "--controls" not in (out + err):
        fail.append("超目录预算应 rc=2 并提示显式 --controls（rc=%s out=%r err=%r）"
                    % (rc, out[:160], err[:160]))

    # 8) _obs_root 边界保护
    try:
        got_wb = wb_inspect_fields._obs_root(reg_proj, "__auto__")
        if os.path.normcase(got_wb) != os.path.normcase(os.path.abspath(os.path.join(proj, "wb"))):
            fail.append("_obs_root 对 wb/system/controls.json 推导错误：%r" % got_wb)
        got_custom = wb_inspect_fields._obs_root(reg_custom, "__auto__")
        if os.path.normcase(got_custom) != os.path.normcase(os.path.abspath(custom)):
            fail.append("_obs_root 对同父级 modules/ 推导错误：%r" % got_custom)
        explicit = os.path.join(tmp, "sa_obs_explicit")
        if wb_inspect_fields._obs_root(reg_other, explicit) != os.path.abspath(explicit):
            fail.append("_obs_root 显式 --observed ROOT 未直接采用")
        orphan = _write_controls(os.path.join(tmp, "sa_orphan", "controls.json"))
        try:
            wb_inspect_fields._obs_root(orphan, "__auto__")
            fail.append("_obs_root 对无 wb/modules 的 orphan 路径未拒绝盲猜")
        except ValueError as exc:
            if "--observed ROOT" not in str(exc):
                fail.append("_obs_root 拒绝文案未提示 --observed ROOT：%s" % exc)
        rc, out, err = _run_cli_cwd(["schema", "button", "--controls", orphan, "--observed", "--json"],
                                    tmp)
        if rc != 2 or "--observed ROOT" not in (out + err):
            fail.append("CLI --observed 缺省推导保护应 rc=2 提示 --observed ROOT（rc=%s out=%r err=%r）"
                        % (rc, out[:160], err[:160]))
    except Exception as exc:  # noqa: BLE001
        fail.append("_obs_root 边界用例自身出错：%s: %s" % (type(exc).__name__, exc))

    # 9) _find_upward 未被破坏
    probe = os.path.join(proj, "wb", "system", "probe.txt")
    if os.path.normcase(str(wb_controls._find_upward(probe, os.path.join("system", "controls.json")))) \
            != os.path.normcase(os.path.abspath(reg_proj)):
        fail.append("_find_upward 行为被改变（从文件位置向上找 system/controls.json 失败）")
    if os.path.normcase(str(wb_controls.discover_controls(reg_proj))) != os.path.normcase(os.path.abspath(reg_proj)):
        fail.append("discover_controls 行为被改变")

    if not fail:
        print("[ok]  UX02 schema：显式零提示/向上与向下探测/深度 5 与 2000 预算/多 webapp 冲突列候选/"
              "唯一命中 [note] 走 stderr/9 键不变/_obs_root 边界保护/_find_upward 未动/裸 Namespace 兼容")
    return fail

