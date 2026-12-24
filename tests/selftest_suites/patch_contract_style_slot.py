# -*- coding: utf-8 -*-
"""patch_contract 风格门禁、槽位门禁与 configs 路径守卫测试。"""
from __future__ import annotations

import hashlib
import json
import os

from tests.support.runtime import (
    CRLF,
    run as _run,
    run_cli as _run_cli,
)
from wb_xwl import codec as wb_codec
from wb_xwl import files as wb_files
from wb_xwl import patch as wb_patch

def _sty_page(children):
    return {"hidden": False, "children": children, "roles": {}, "title": "t",
            "iconCls": "", "inframe": "", "pageLink": ""}

def _sty_btn(iid, click=None, **cfg):
    node = {"configs": dict({"itemId": iid, "text": iid}, **cfg), "expanded": False,
            "children": [], "type": "button"}
    if click is not None:
        node["events"] = {"click": click}
    return node

def _style_patch_switch_cases(tmp, node):
    """`patch` 写前可读性门禁：开关三档、拒写字节、零额外输出与保守顺序。"""
    fail: list = []
    seq = [0]

    def mk(children):
        seq[0] += 1
        path = os.path.join(tmp, "sty_patch_%d.xwl" % seq[0])
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(wb_codec.dumps_designer(_sty_page(children), 1, "\n"))
        return path

    def go(path, ops, *flags):
        seq[0] += 1
        opath = os.path.join(tmp, "sty_ops_%d.json" % seq[0])
        with open(opath, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False)
        return _run_cli(["patch", path, "--ops", opath, "--no-js"] + list(flags))

    def sl(out):
        return [ln for ln in out.splitlines() if "style" in ln]

    def warns(out):
        return [ln for ln in out.splitlines() if ln.startswith("[warn] style(")]

    def fails(out):
        return [ln for ln in out.splitlines() if ln.startswith("[FAIL] style(")]

    def set_click(iid, value):
        return [{"op": "set", "path": ["@" + iid, "events", "click"], "value": value}]

    bad_line = "a();b();"
    for style_flags, style_label in (([], "默认 error"), (["--style-check", "error"], "显式 error")):
        for extra in ([], ["--dry-run"]):
            page = mk([_sty_btn("btn1", "ok();")])
            before = open(page, "rb").read()
            rc, out, err = go(page, set_click("btn1", bad_line), "--backup", *style_flags, *extra)
            if (rc != 1 or open(page, "rb").read() != before or os.path.exists(page + ".bak")
                    or len(fails(out)) != 1):
                fail.append("%s（%s）应 rc=1、目标与 .bak 不动、恰 1 条 [FAIL] style：rc=%s %s"
                            % (style_label, extra or "写盘", rc, sl(out)))
                continue
            got = fails(out)
            for need in ("single-line-multi-stmt", "@btn1", "children[0]", "events.click", "L1", "a();b();"):
                if need not in got[0]:
                    fail.append("%s [FAIL] 缺结构化要素 %r：%s" % (style_label, need, got[0]))
            summary = [ln for ln in out.splitlines() if ln.startswith("[FAIL] style 汇总")]
            if (len(summary) != 1 or "净新增 1" not in summary[0]
                    or "--style-check warn" not in summary[0]
                    or "--style-check error" in summary[0]):
                fail.append("%s 汇总行须提示逃生开关 --style-check warn 且不得提示 --style-check error：%s"
                            % (style_label, summary))

    page = mk([_sty_btn("btn1", "ok();")])
    before = open(page, "rb").read()
    rc, out, err = go(page, set_click("btn1", bad_line), "--style-check", "warn", "--dry-run")
    if rc != 0 or open(page, "rb").read() != before or len(warns(out)) != 1:
        fail.append("warn 档 --dry-run 应同判告警、rc=0、不写盘：rc=%s %s" % (rc, sl(out)))
    rc, out, err = go(page, set_click("btn1", bad_line), "--style-check", "warn", "--backup")
    got = warns(out)
    if (rc != 0 or len(got) != 1 or "single-line-multi-stmt" not in got[0]
            or bad_line not in open(page, encoding="utf-8").read()):
        fail.append("warn 逃生档：新增单行多语句应 rc=0、写盘且恰 1 条结构化 [warn]：rc=%s %s"
                    % (rc, sl(out)))
    else:
        for need in ("@btn1", "children[0]", "events.click", "L1", "a();b();"):
            if need not in got[0]:
                fail.append("[warn] 缺结构化要素 %r：%s" % (need, got[0]))
        summary = [ln for ln in out.splitlines() if ln.startswith("[warn] style 汇总")]
        if (len(summary) != 1 or "净新增 1" not in summary[0]
                or "--style-check error" not in summary[0]
                or "--style-check warn" in summary[0]):
            fail.append("warn 档须附一行汇总（净新增计数＋error 提示）：%s" % summary)
    if not os.path.isfile(page + ".bak") or open(page + ".bak", "rb").read() != before:
        fail.append("warn 逃生档 --backup 应保留原始字节")

    page = mk([_sty_btn("btn1", "ok();")])
    rc, out, err = go(page, set_click("btn1", bad_line), "--style-check", "off")
    if (rc != 0 or warns(out) or fails(out)
            or not any(ln.startswith("[note]") and "style" in ln and "off" in ln
                       for ln in out.splitlines())
            or bad_line not in open(page, encoding="utf-8").read()):
        fail.append("off 档应跳过扫描、写盘并留 [note] 痕迹：rc=%s %s" % (rc, sl(out)))

    page = mk([_sty_btn("btn1", "ok();")])
    rc_a, out_a, err_a = go(page, [{"op": "set", "path": ["title"], "value": "t2"}])
    page2 = mk([_sty_btn("btn1", "ok();")])
    rc_b, out_b, err_b = go(page2, [{"op": "set", "path": ["title"], "value": "t2"}],
                            "--style-check", "warn")
    if sl(out_a) or sl(out_b) or err_a or err_b or rc_a or rc_b:
        fail.append("干净 patch 不得有任何 style 输出且 stderr 为空：%s %s %r" % (sl(out_a), sl(out_b), err_a))

    if node:
        page = mk([_sty_btn("btn1", "ok();")])
        before = open(page, "rb").read()
        opath = os.path.join(tmp, "sty_ops_syntax.json")
        with open(opath, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(set_click("btn1", "a();b(;"), fh)
        rc, out, err = _run_cli(["patch", page, "--ops", opath, "--node", node, "--style-check", "error"])
        if rc != 1 or open(page, "rb").read() != before or sl(out):
            fail.append("⑥ 语法错应先于风格判定拒写（rc=1、无 style 行）：rc=%s %s" % (rc, sl(out)))
    return fail

def _style_patch_isolation_cases(tmp):
    """`patch` 增量隔离：未改字段跳过、净新增多重集、恶化判定与双配对适配。"""
    fail: list = []
    seq = [0]

    def mk(children):
        seq[0] += 1
        path = os.path.join(tmp, "sty_iso_%d.xwl" % seq[0])
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(wb_codec.dumps_designer(_sty_page(children), 1, "\n"))
        return path

    def go(path, ops, *flags):
        seq[0] += 1
        opath = os.path.join(tmp, "sty_iso_ops_%d.json" % seq[0])
        with open(opath, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False)
        return _run_cli(["patch", path, "--ops", opath, "--no-js"] + list(flags))

    def sl(out):
        return [ln for ln in out.splitlines() if "style" in ln]

    def warns(out):
        return [ln for ln in out.splitlines() if ln.startswith("[warn] style(")]

    def set_click(iid, value):
        return [{"op": "set", "path": ["@" + iid, "events", "click"], "value": value}]

    old_multi = "if (a) b();\nfoo();"
    for label, ops in (
        ("改无关字段", [{"op": "set", "path": ["title"], "value": "t3"}]),
        ("前插兄弟", [{"op": "insert", "path": ["children"], "index": 0, "value": _sty_btn("front", "ok();")}]),
        ("删前兄弟", [{"op": "delete", "path": ["children"], "index": 0}]),
        ("整块替换 configs 并改 itemId", [{"op": "set", "path": ["@old1", "configs"],
                                        "value": {"itemId": "renamed", "text": "changed"}}]),
        ("整块替换 events", [{"op": "set", "path": ["@old1", "events"],
                             "value": {"click": old_multi, "dblclick": "ok();"}}]),
        ("整块替换 configs", [{"op": "set", "path": ["@old1", "configs"],
                              "value": {"itemId": "old1", "text": "changed"}}]),
    ):
        p = mk([_sty_btn("keep", "ok();"), _sty_btn("old1", old_multi)])
        rc, out, err = go(p, ops, "--style-check", "warn")
        if rc != 0 or sl(out):
            fail.append("既有违规字段未改（%s）不得有任何 style 输出：rc=%s %s" % (label, rc, sl(out)))

    p = mk([_sty_btn("old1", old_multi)])
    rc, out, err = go(p, set_click("old1", old_multi + "\nif (c) d();"), "--style-check", "warn")
    if rc != 0 or len(warns(out)) != 1 or "braceless-if" not in warns(out)[0] or "净新增 1" not in out:
        fail.append("旧多行字段新增 1 行无括号 if：仅报净新增 1 条：%s" % sl(out))
    p = mk([_sty_btn("old1", old_multi)])
    rc, out, err = go(p, set_click("old1", "if (a) z();\nfoo();"), "--style-check", "warn")
    if len(warns(out)) != 1 or "braceless-if" not in out:
        fail.append("保留 if 头行仅改无括号体行不得放行：%s" % sl(out))
    p = mk([_sty_btn("old1", old_multi)])
    rc, out, err = go(p, set_click("old1", "  if (a)   b();   // 注释\n  foo();"),
                      "--style-check", "warn")
    if warns(out) or rc != 0:
        fail.append("纯重缩进/空白折叠/改注释不得误报：%s" % sl(out))
    p = mk([_sty_btn("old1", "foo();\nif (a) b();")])
    rc, out, err = go(p, set_click("old1", "foo();\nif (a) b();\nif (a) b();"),
                      "--style-check", "warn")
    if len(warns(out)) != 1:
        fail.append("复制新增同类坏行按多重集 +1 仍须报 1 条：%s" % sl(out))

    for label, old_body, new_body, expected in (
        ("追加体行语句", "if (a)\n  x();", "if (a)\n  x(); y();", 1),
        ("改写体行后续语句", "if (a)\n  x(); y();", "if (a)\n  x(); z();", 1),
        ("追加 else 体行语句", "if (a) {\n  ok();\n} else\n  x();",
         "if (a) {\n  ok();\n} else\n  x(); y();", 1),
        ("仅改体行注释和缩进", "if (a)\n  x();", "if (a)\n    x(); // note", 0),
    ):
        target = mk([_sty_btn("body1", old_body)])
        before = wb_files.read_bytes(target)
        backup = target + ".bak"
        wb_files.write_bytes(backup, b"K1 existing backup")
        rc, out, _ = go(target, set_click("body1", new_body), "--style-check", "error", "--backup")
        if expected:
            ok = (rc == 1 and "[FAIL] style(braceless-if)" in out
                  and wb_files.read_bytes(target) == before and wb_files.read_bytes(backup) == b"K1 existing backup")
        else:
            ok = (rc == 0 and "[note] style" in out and "[FAIL] style" not in out
                  and wb_files.read_bytes(target) != before)
        if not ok:
            fail.append(f"K1 {label} rc={rc}：{sl(out)}")

    old_tag = "{\n  a: function(){x();}, b: function(){y();}\n}"
    btn = _sty_btn("tagger", "ok();")
    btn["events"]["tagEvents"] = old_tag
    ops = [{"op": "set", "path": ["@tagger", "events", "tagEvents"],
            "value": old_tag.replace("y();}", "y();} // c")}]
    rc, out, _ = go(mk([btn]), ops, "--style-check", "error")
    if rc or "[FAIL] style" in out or "[note] style" not in out:
        fail.append("F2 tagEvents 仅改注释应保留既有问题：" + str(sl(out)))
    rc, out, _ = go(mk([_sty_btn("one1", "a();b();")]),
                    set_click("one1", "if(x){a();b();}"), "--style-check", "error")
    if rc or "[FAIL] style" in out or "[note] style" not in out:
        fail.append("F3 增加嵌套块未增加顶层语句：" + str(sl(out)))
    rc, out, _ = go(mk([btn]), [{**ops[0], "value":
                    "{a:function(){x();},b:function(){y();},c:function(){z();}}"}],
                    "--style-check", "warn")
    if rc or len(warns(out)) != 1 or "净新增 1" not in out:
        fail.append("F7 同行三个方法应仅报告一次：" + str(sl(out)))

    one = "a();b();"
    for label, newval, want in (
        ("等长微调", "a();c();", False),
        ("语句增加", "a();b();c();", True),
        ("净增 20 字符", "a();b('" + "x" * 22 + "');", True),
    ):
        p = mk([_sty_btn("one1", one)])
        rc, out, err = go(p, set_click("one1", newval), "--style-check", "warn")
        if bool(warns(out)) != want or rc != 0:
            fail.append("旧单行字段「%s」恶化判定应%s告警：%s" % (label, "有" if want else "无", sl(out)))
        if label == "等长微调" and not any(ln.startswith("[note]") and "style" in ln
                                           for ln in out.splitlines()):
            fail.append("旧单行字段原地微调应留 [note] 建议拆行：%s" % sl(out))
    sql_old = ("SELECT a.ID, CASE WHEN a.X = 1 THEN 'A' ELSE 'B' END AS T, b.NAME FROM TABLE_A a "
               "LEFT JOIN TABLE_B b ON a.ID = b.AID WHERE a.DEL = 0 AND b.ACTIVE_STATUS = 1")
    sql_node = [{"type": "dataprovider", "expanded": False, "children": [],
                 "configs": {"itemId": "dp1", "sql": sql_old}}]
    for label, newval, want in (
        ("SQL 原地微调", sql_old.replace("a.DEL = 0", "a.DEL = 1"), False),
        ("SQL 新增复杂子句", sql_old + " ORDER BY a.ID", True),
    ):
        p = mk(sql_node)
        rc, out, err = go(p, [{"op": "set", "path": ["@dp1", "configs", "sql"], "value": newval}],
                          "--style-check", "warn")
        if bool(warns(out)) != want or (want and "single-line-complex-sql" not in out):
            fail.append("旧单行 SQL「%s」恶化判定应%s告警：%s" % (label, "有" if want else "无", sl(out)))

    p = mk([_sty_btn("old1", old_multi), _sty_btn("tail1", "ok();")])
    rc, out, err = go(p, [{"op": "delete", "path": ["children"], "index": 0},
                          {"op": "append", "path": ["children"], "value": _sty_btn("old1", old_multi)}],
                      "--style-check", "warn")
    if rc != 0 or warns(out):
        fail.append("delete+insert 重建同 itemId 且字段逐字相等应等值兜底：%s" % sl(out))
    p = mk([_sty_btn("old1", old_multi), _sty_btn("tail1", "ok();")])
    rc, out, err = go(p, [{"op": "delete", "path": ["children"], "index": 0},
                          {"op": "append", "path": ["children"],
                           "value": _sty_btn("old1", old_multi + "\nfoo2();")}],
                      "--style-check", "warn")
    if len(warns(out)) != 1:
        fail.append("delete+insert 后字段被改应 fail-closed 按新字段全量判：%s" % sl(out))
    p = mk([_sty_btn("old1", old_multi)])
    rc, out, err = go(p, [{"op": "append", "path": ["children"], "value": _sty_btn("old1x", old_multi)}],
                      "--style-check", "warn")
    if len(warns(out)) != 1:
        fail.append("复制出的新节点（旧节点仍在）应按新节点全量判 1 条：%s" % sl(out))

    code = "if (!a) return;\nfoo();"
    p = mk([_sty_btn("btn1", "ok();")])
    rc, out, err = go(p, set_click("btn1", code), "--style-check", "warn")
    if rc != 0 or warns(out):
        fail.append("客户端独立成行纯单句早退应放行：%s" % sl(out))
    dp = [{"type": "dataprovider", "expanded": False, "children": [],
           "configs": {"itemId": "dp1", "sql": "SELECT 1"}}]
    ops = [{"op": "set", "path": ["@dp1", "configs", "serverScript"], "value": code, "create": True}]
    rc, out, err = go(mk(dp), ops, "--style-check", "warn")
    if len(warns(out)) != 1 or "braceless-if" not in out or "服务端" not in out:
        fail.append("serverScript 零豁免：同样代码应命中 braceless-if：%s" % sl(out))
    rc, out, err = go(mk(dp), ops, "--style-check", "error")
    if rc != 1:
        fail.append("serverScript 无括号 if 在 error 档应拒写 rc=1：rc=%s" % rc)
    return fail

def _check_slot_gate(tmp):
    """段 32：patch 写前槽位三档、无副作用、既有问题移位与父对象身份。"""
    fail = []

    def _ok(label, problems):
        if problems:
            fail.extend("§slot-gate " + item for item in problems)
        else:
            print("[ok]  §slot-gate " + label)

    def _page(children):
        return {"hidden": False, "children": children, "roles": {}, "title": "slot",
                "iconCls": "", "inframe": "", "pageLink": ""}

    def _ctl(typ, item_id, children=None):
        return {"configs": {"itemId": item_id}, "expanded": False,
                "children": [] if children is None else children, "type": typ}

    def _write_page(name, children):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(wb_codec.dumps_designer(_page(children), 1, CRLF))
        return path

    def _write_ops(name, ops):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False, indent=1)
        return path

    def _md5(path):
        return hashlib.md5(open(path, "rb").read()).hexdigest()

    def _run_patch(path, ops, *, dry_run, backup, slot_check):
        return _run(wb_patch.cmd_patch, file=path, ops=_write_ops(
                        "slot_%s_%s_%s.json" % (
                            os.path.basename(path).replace(".", "_"), slot_check,
                            "dry" if dry_run else "real"),
                        ops),
                    indent=1, eol="auto", dry_run=dry_run, backup=backup,
                    node=None, no_js=True, allow_new_key=False,
                    slot_check=slot_check)

    bad_append = [{"op": "append", "path": ["@grid1", "children"], "value":
                   _ctl("store", "wrongStore")}]

    for dry in (True, False):
        target = _write_page("slot_default_%s.xwl" % ("dry" if dry else "real"),
                             [_ctl("grid", "grid1", [_ctl("store", "store")])])
        before = open(target, "rb").read()
        md5 = _md5(target)
        rc, out = _run_patch(
            target, bad_append, dry_run=dry, backup=(not dry), slot_check=None)
        label = "预演" if dry else "实写"
        probs = []
        if rc != 1:
            probs.append("default/%s rc=%d（应 1）" % (label, rc))
        if "[FAIL] ⑪" not in out or "wrongStore" not in out or "@grid1" not in out:
            probs.append("default/%s 未给出同路径的 ⑪ FAIL:\n%s" % (label, out))
        if open(target, "rb").read() != before or os.path.exists(target + ".bak"):
            probs.append("default/%s 改动了目标或生成了备份" % label)
        if _md5(target) != md5:
            probs.append("default/%s 目标 MD5 变化" % label)
        _ok("default 档%s拒绝且目标/备份零副作用" % label, probs)

    for dry in (True, False):
        target = _write_page("slot_warn_%s.xwl" % ("dry" if dry else "real"),
                             [_ctl("grid", "grid1", [_ctl("store", "store")])])
        before = open(target, "rb").read()
        md5 = _md5(target)
        rc, out = _run_patch(
            target, bad_append, dry_run=dry, backup=(not dry), slot_check="warn")
        label = "预演" if dry else "实写"
        probs = []
        if rc != 0:
            probs.append("warn/%s rc=%d（应 0）" % (label, rc))
        if "[warn] ⑪" not in out or "wrongStore" not in out or "@grid1" not in out:
            probs.append("warn/%s 未给出同路径的 ⑪ 告警:\n%s" % (label, out))
        if dry:
            if open(target, "rb").read() != before or os.path.exists(target + ".bak"):
                probs.append("warn/预演 改动了目标或生成了备份")
        else:
            if (not os.path.exists(target + ".bak")
                    or open(target + ".bak", "rb").read() != before):
                probs.append("warn/实写 备份不等于原始字节")
            if _md5(target + ".bak") != md5:
                probs.append("warn/实写 备份 MD5 不等于原始 MD5")
        _ok("warn 档%s均告警且写侧合同保持" % label, probs)

    for dry in (True, False):
        target = _write_page("slot_error_%s.xwl" % ("dry" if dry else "real"),
                             [_ctl("grid", "grid1", [_ctl("store", "store")])])
        before = open(target, "rb").read()
        md5 = _md5(target)
        rc, out = _run_patch(target, bad_append, dry_run=dry,
                             backup=False, slot_check="error")
        probs = []
        if rc != 1:
            probs.append("error/%s rc=%d（应 1）" % ("预演" if dry else "实写", rc))
        if "[FAIL] ⑪" not in out or "wrongStore" not in out or "@grid1" not in out:
            probs.append("error/%s 未给出同路径的 ⑪ FAIL:\n%s"
                         % ("预演" if dry else "实写", out))
        if open(target, "rb").read() != before:
            probs.append("error/%s 改动了目标" % ("预演" if dry else "实写"))
        if os.path.exists(target + ".bak"):
            probs.append("error/%s 生成了备份" % ("预演" if dry else "实写"))
        if _md5(target) != md5:
            probs.append("error/%s 目标 MD5 变化" % ("预演" if dry else "实写"))
        _ok("error 档%s拒绝且目标/备份零副作用" % ("预演" if dry else "实写"), probs)

    healthy = _write_page("slot_healthy.xwl", [
        _ctl("grid", "grid1", [
            _ctl("store", "store"), _ctl("toolbar", "tbar"),
            _ctl("array", "columns", [_ctl("column", "col1")]),
        ])])
    before = open(healthy, "rb").read()
    rc, out = _run_patch(healthy, [{"op": "set", "path": ["title"], "value": "ok"}],
                         dry_run=True, backup=False, slot_check="error")
    probs = []
    if rc != 0:
        probs.append("健康候选 rc=%d（应 0）" % rc)
    if "[ok]   ⑪ 写前槽位检查通过（无新增问题）" not in out:
        probs.append("健康候选缺逐字通过行:\n%s" % out)
    if open(healthy, "rb").read() != before:
        probs.append("健康候选预演改动了目标")
    _ok("健康候选显式 error 通过且逐字给通过行", probs)

    shift = _write_page("slot_shift.xwl", [
        _ctl("grid", "grid1", [_ctl("store", "wrongStore")]),
    ])
    rc, out = _run_patch(
        shift, [{"op": "set", "path": ["@wrongStore", "configs", "itemId"],
                 "value": "stillWrong"}],
        dry_run=True, backup=False, slot_check="error")
    probs = []
    if rc != 0 or "[FAIL] ⑪" in out:
        probs.append("既有同类问题移位被误拒：rc=%d\n%s" % (rc, out))
    _ok("既有同类问题在同一父对象内移位允许", probs)

    two_parents = _write_page("slot_two_parents.xwl", [
        _ctl("grid", "gridA", [_ctl("store", "wrongStore")]),
        _ctl("grid", "gridB", [_ctl("store", "wrongStore")]),
    ])
    before = open(two_parents, "rb").read()
    rc, out = _run_patch(two_parents, [
        {"op": "set", "path": ["@gridA", "@wrongStore", "configs", "itemId"], "value": "store"},
        {"op": "append", "path": ["@gridB", "children"], "value": _ctl("store", "wrongStore")},
    ], dry_run=False, backup=True, slot_check="error")
    probs = []
    if rc != 1 or "@gridB" not in out or "[FAIL] ⑪" not in out:
        probs.append("两个同名父节点一处修复另一处新增未拒：rc=%d\n%s" % (rc, out))
    if open(two_parents, "rb").read() != before or os.path.exists(two_parents + ".bak"):
        probs.append("父对象身份负例产生了目标/备份副作用")
    _ok("父对象身份不同处新增拒绝，且保留已删父引用不误放行", probs)
    return fail

def _check_slot_diagnostic_paths(tmp):
    """round 2：同名/多层父的诊断必须同时保留短名与完整结构路径。"""
    fail = []

    def _ok(label, problems):
        if problems:
            fail.extend("§slot-path " + item for item in problems)
        else:
            print("[ok]  §slot-path " + label)

    def _ctl(typ, item_id, children=None):
        return {"configs": {"itemId": item_id}, "expanded": False,
                "children": [] if children is None else children, "type": typ}

    def _page(children):
        return {"hidden": False, "children": children, "roles": {}, "title": "slot-path",
                "iconCls": "", "inframe": "", "pageLink": ""}

    def _write(name, payload):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            if isinstance(payload, str):
                fh.write(payload)
            else:
                fh.write(wb_codec.dumps_designer(payload, 1, CRLF))
        return path

    def _run_patch(path, ops, *, dry, backup, mode):
        ops_path = _write(os.path.basename(path) + ".%s.%s%s.ops.json" % (
            mode, "dry" if dry else "real", "b" if backup else ""),
            json.dumps(ops, ensure_ascii=False, indent=1))
        return _run(wb_patch.cmd_patch, file=path, ops=ops_path, indent=1, eol="auto",
                    dry_run=dry, backup=backup, node=None, no_js=True,
                    allow_new_key=False,
                    slot_check=None if mode == "default" else mode)

    full_same = "children[1].children[0].configs.itemId"
    short_same = "@gridSame/@wrongStore"
    same_base = _page([
        _ctl("grid", "gridSame", [_ctl("store", "wrongStore")]),
        _ctl("grid", "gridSame"),
    ])
    same_ops = [
        {"op": "set", "path": ["@gridSame#1", "children", 0, "configs", "itemId"],
         "value": "store"},
        {"op": "append", "path": ["@gridSame#2", "children"],
         "value": _ctl("store", "wrongStore")},
    ]
    for mode in ("default", "warn", "error"):
        for dry in (True, False):
            for backup in (False, True):
                label = "%s/%s/%s" % (mode, "dry" if dry else "real",
                                       "backup" if backup else "no-backup")
                target = _write("slot_path_%s_%s_%s.xwl" % (
                    mode, "dry" if dry else "real", "b" if backup else "n"), same_base)
                before = open(target, "rb").read()
                rc, out = _run_patch(target, same_ops, dry=dry, backup=backup, mode=mode)
                probs = []
                expect_rc = 1 if mode in ("default", "error") else 0
                if rc != expect_rc:
                    probs.append("rc=%d（应 %d）\n%s" % (rc, expect_rc, out))
                marker = "[FAIL] ⑪" if mode in ("default", "error") else "[warn] ⑪"
                if marker not in out:
                    probs.append("缺 %s" % marker)
                if short_same not in out:
                    probs.append("丢短名 %s" % short_same)
                if full_same not in out:
                    probs.append("缺可消歧结构路径 %s" % full_same)
                if (dry or mode in ("default", "error")) and open(target, "rb").read() != before:
                    probs.append("拒绝/预演路径改动了目标")
                if open(target, "rb").read() != before and os.path.exists(target + ".bak"):
                    pass
                expect_bak = (not dry and mode == "warn" and backup)
                if os.path.exists(target + ".bak") != expect_bak:
                    probs.append("备份存在性不符（expect=%r）" % expect_bak)
                elif expect_bak and open(target + ".bak", "rb").read() != before:
                    probs.append("备份字节不等于操作前")
                _ok("同名兄弟父三档矩阵 %s" % label, probs)

    multi_base = _page([
        _ctl("panel", "outer", [
            _ctl("panel", "middle", [_ctl("grid", "gridSame", [
                _ctl("store", "wrongStore"),
            ])]),
            _ctl("panel", "middle2", [_ctl("grid", "gridSame")]),
        ]),
    ])
    multi_ops = [
        {"op": "set", "path": ["@gridSame#1", "children", 0, "configs", "itemId"],
         "value": "store"},
        {"op": "append", "path": ["@gridSame#2", "children"],
         "value": _ctl("store", "wrongStore")},
    ]
    multi = _write("slot_path_multi.xwl", multi_base)
    rc, out = _run_patch(multi, multi_ops, dry=True, backup=False, mode="error")
    multi_path = "children[0].children[1].children[0].children[0].configs.itemId"
    _ok("多层父输出完整 children 下标链", [] if (
        rc == 1 and multi_path in out and short_same in out) else [
            "rc=%d；期望路径=%s\n%s" % (rc, multi_path, out)])

    duplicate_base = _page([
        _ctl("grid", "gridDup", [
            _ctl("store", "wrongStore"),
            _ctl("store", "wrongStore"),
        ]),
    ])
    duplicate = _write("slot_path_duplicate.xwl", duplicate_base)
    rc, out = _run_patch(
        duplicate, [{"op": "set", "path": ["title"], "value": "same"}],
        dry=True, backup=False, mode="warn")
    p0 = "children[0].children[0].configs.itemId"
    p1 = "children[0].children[1].configs.itemId"
    _ok("既有重复供给保留多条完整路径", [] if (
        rc == 0 and p0 in out and p1 in out and "同一直接父级重复供给" in out) else [
            "rc=%d\n%s" % (rc, out)])

    shift_base = _page([
        _ctl("grid", "gridShift", [_ctl("store", "wrongStore")]),
    ])
    shift = _write("slot_path_shift.xwl", shift_base)
    shift_ops = [{"op": "insert", "path": ["children"], "index": 0,
                  "value": _ctl("panel", "inserted")}]
    rc, out = _run_patch(shift, shift_ops, dry=True, backup=False, mode="error")
    shifted_path = "children[1].children[0].configs.itemId"
    _ok("兄弟插入后按同一父对象保留既有问题、输出当前路径", [] if (
        rc == 0 and "[FAIL] ⑪" not in out and shifted_path in out) else [
            "rc=%d；期望当前路径=%s\n%s" % (rc, shifted_path, out)])
    return fail

def _check_configs_path_guard(tmp):
    """configs_path_guard：漏 `configs` 只在同名键已存在或显式放行新建时误写。"""
    fail = []

    def _write(name, obj):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(wb_codec.dumps_designer(obj, 1, CRLF))
        return path

    def _ops(name, ops):
        path = os.path.join(tmp, name)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            json.dump(ops, fh, ensure_ascii=False)
        return path

    obj = {
        "title": "t",
        "children": [{
            "type": "panel",
            "configs": {"itemId": "p", "sql": "CHILD_UNCHANGED"},
            "expanded": False,
            "children": [],
            "sql": "ROOT_OLD",
        }],
    }
    page = _write("configs_path.xwl", obj)
    target = _ops("configs_path_ops.json", [{
        "op": "set", "path": ["children", 0, "sql"], "value": "ROOT_NEW",
    }])
    rc, out = _run(wb_patch.cmd_patch, file=page, ops=target, indent=1, eol="auto",
                   dry_run=False, backup=True, node=None, no_js=True,
                   allow_new_key=False)
    if rc != 0:
        fail.append("configs_path_guard 同名错层写入应能执行以暴露风险，rc=%r\n%s" % (rc, out))
    _t, _b, got = wb_codec.load_xwl(page)
    node = got["children"][0]
    if node.get("sql") != "ROOT_NEW" or node["configs"].get("sql") != "CHILD_UNCHANGED":
        fail.append("configs_path_guard 同名错层反例没有写到节点根或污染了 configs.sql")

    missing_page = _write("configs_missing.xwl", obj)
    before = open(missing_page, "rb").read()
    missing_ops = _ops("configs_missing_ops.json", [{
        "op": "set", "path": ["children", 0, "configs", "newKey"], "value": "v",
    }])
    rc, out = _run(wb_patch.cmd_patch, file=missing_page, ops=missing_ops, indent=1,
                   eol="auto", dry_run=False, backup=False, node=None, no_js=True,
                   allow_new_key=False)
    if rc != 2 or open(missing_page, "rb").read() != before:
        fail.append("configs_path_guard 缺键且未显式放行必须 rc=2 且零写入，rc=%r\n%s"
                    % (rc, out))

    allowed_page = _write("configs_allowed.xwl", obj)
    allowed_ops = _ops("configs_allowed_ops.json", [{
        "op": "set", "path": ["children", 0, "newRoot"], "value": "v",
    }])
    rc, out = _run(wb_patch.cmd_patch, file=allowed_page, ops=allowed_ops, indent=1,
                   eol="auto", dry_run=False, backup=False, node=None, no_js=True,
                   allow_new_key=True)
    if rc != 0 or "[warn] --allow-new-key 已放行 1 个新建键" not in out:
        fail.append("configs_path_guard --allow-new-key 显式放行新建键应 rc=0 且可见警告，rc=%r\n%s"
                    % (rc, out))

    if fail:
        return fail
    print("[ok]  configs_path_guard 漏 configs：同名目标已存在时误写可见反例、缺键默认拒绝、"
          "显式 --allow-new-key 才放行")
    return []

