# -*- coding: utf-8 -*-
"""patch_contract strReplace 与错误模板测试。"""
from __future__ import annotations

import json
import os
import re
import sys

from tests.support.runtime import (
    STATE,
    CRLF,
    SKILL_ROOT,
    cap_run as _cap_run,
    run as _run,
    run_cli as _run_cli,
)
from tests.runner.reporting import (
    mark_sub as _mark_sub,
)
from tests.runner.execution import load_suite as _load_suite
from wb_xwl import codec as wb_codec
from wb_xwl import patch as wb_patch

def _op_template_ok(msg, kind):
    """统一中文模板且不冒裸异常类名。"""
    if not re.match(r"^第 \d+ 个 op（%s）：.+ —— .+；用 paths / dump 核对 path" % re.escape(kind),
                    msg, re.S):
        return False
    return not any(tok in msg for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback"))

def _str_replace_cases(tmp, node=None):
    """UX01 `strReplace` 契约（单元 + CLI）与 `bc19` 零新增 stdout/stderr。"""
    fail = []

    def _mkobj():
        return {
            "title": "T-ABC-ABC",
            "children": [
                {"type": "button",
                 "configs": {"itemId": "btn1", "text": "hello world hello",
                             "sql": "select 1", "count": 3},
                 "children": [], "events": {"click": "Wb.warn('旧提示');"}},
                {"type": "panel", "configs": {"itemId": "p1"}, "children": []},
            ],
        }

    want = frozenset({"op", "path", "old", "new", "expect"})
    if wb_patch._OP_FIELDS.get("strReplace") != want:
        fail.append("_OP_FIELDS['strReplace'] 登记不符：%r" % (wb_patch._OP_FIELDS.get("strReplace"),))

    def _apply_ok(label, op, getter):
        doc = _mkobj()
        try:
            wb_patch.apply_ops(doc, [op])
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace %s 抛异常：%s: %s" % (label, type(exc).__name__, exc))
            return
        got = getter(doc)
        if got != {
            "单次": "Wb.warn('新提示');",
            "expect=2": "hi world hi",
            "expect=all": "hi world hi",
            "new=''": "Wb.warn('');",
        }[label]:
            fail.append("strReplace %s 结果不符：%r" % (label, got))

    _apply_ok("单次", {"op": "strReplace", "path": ["@btn1", "events", "click"],
                       "old": "旧提示", "new": "新提示"},
              lambda d: d["children"][0]["events"]["click"])
    _apply_ok("expect=2", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                           "old": "hello", "new": "hi", "expect": 2},
              lambda d: d["children"][0]["configs"]["text"])
    _apply_ok("expect=all", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                             "old": "hello", "new": "hi", "expect": "all"},
              lambda d: d["children"][0]["configs"]["text"])
    _apply_ok("new=''", {"op": "strReplace", "path": ["@btn1", "events", "click"],
                         "old": "旧提示", "new": ""},
              lambda d: d["children"][0]["events"]["click"])

    doc = _mkobj()
    before = json.dumps(doc, ensure_ascii=False, sort_keys=True)
    try:
        wb_patch.apply_ops(doc, [{"op": "strReplace", "path": ["@btn1", "configs", "text"],
                             "old": "hello", "new": "hello", "expect": 2}])
        if json.dumps(doc, ensure_ascii=False, sort_keys=True) != before:
            fail.append("strReplace old==new 改动了目标字段")
    except Exception as exc:  # noqa: BLE001
        fail.append("strReplace old==new 幂等路径抛异常：%s: %s" % (type(exc).__name__, exc))

    def _expect_err(label, op, obj=None, kind="strReplace", want_words=()):
        target = _mkobj() if obj is None else obj
        snapshot = json.dumps(target, ensure_ascii=False, sort_keys=True)
        try:
            wb_patch.apply_ops(target, [op])
            fail.append("strReplace %s 应抛 ValueError（未报错）" % label)
            return ""
        except ValueError as exc:
            msg = str(exc)
            if not _op_template_ok(msg, kind):
                fail.append("strReplace %s 报错未走统一模板/含裸异常名：%s" % (label, msg))
            for word in want_words:
                if word not in msg:
                    fail.append("strReplace %s 报错缺 %r：%s" % (label, word, msg))
            if json.dumps(target, ensure_ascii=False, sort_keys=True) != snapshot:
                fail.append("strReplace %s 失败后改动了目标字段" % label)
            return msg
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace %s 抛了非 ValueError：%s: %s" % (label, type(exc).__name__, exc))
            return ""

    _expect_err("expect 不符", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                              "old": "hello", "new": "x", "expect": 1},
                want_words=("2", "expect"))
    for bad_expect in (0, -1, True, 1.0, None, "some", []):
        _expect_err("expect=%r" % (bad_expect,),
                    {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                     "old": "hello", "new": "x", "expect": bad_expect},
                    want_words=("expect",))
    for label_b, obj_b, op_b, shown in (
        ("1 命中字段 + expect=True", {"s": "one"},
         {"op": "strReplace", "path": ["s"], "old": "one", "new": "x", "expect": True}, "True"),
        ("0 命中字段 + expect=False", {"s": "one"},
         {"op": "strReplace", "path": ["s"], "old": "two", "new": "x", "expect": False}, "False"),
    ):
        try:
            wb_patch.apply_ops(obj_b, [op_b])
            fail.append("strReplace bool 拦截隔离（%s）应抛 ValueError（未报错）" % label_b)
        except ValueError as exc:
            msg_b = str(exc)
            if not _op_template_ok(msg_b, "strReplace"):
                fail.append("strReplace bool 拦截隔离（%s）报错未走统一模板：%s" % (label_b, msg_b))
            if "只接受正整数" not in msg_b or ("收到 %s" % shown) not in msg_b or "bool" not in msg_b.lower():
                fail.append("strReplace bool 拦截隔离（%s）报错未明确类型/正整数限制：%s" % (label_b, msg_b))
            if "与 expect=" in msg_b or "命中 0 次" in msg_b:
                fail.append("strReplace bool 拦截隔离（%s）被当成命中次数不符：%s" % (label_b, msg_b))
            if obj_b.get("s") != "one":
                fail.append("strReplace bool 拦截隔离（%s）失败后改动了目标字段" % label_b)
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace bool 拦截隔离（%s）抛了非 ValueError：%s: %s"
                        % (label_b, type(exc).__name__, exc))
    _expect_err("all 零命中", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                               "old": "没有这段", "new": "x", "expect": "all"})
    _expect_err("old 为空", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                             "old": "", "new": "x"}, want_words=("old",))
    _expect_err("old 非字符串", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                                 "old": 9, "new": "x"}, want_words=("old",))
    _expect_err("new 非字符串", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                                 "old": "hello", "new": None}, want_words=("new",))
    _expect_err("缺 old", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                           "new": "x"}, want_words=("缺少", "old"))
    _expect_err("缺 new", {"op": "strReplace", "path": ["@btn1", "configs", "text"],
                           "old": "hello"}, want_words=("缺少", "new"))
    _expect_err("字段不存在", {"op": "strReplace", "path": ["@btn1", "events", "nope"],
                               "old": "x", "new": "y"})
    _expect_err("字段非 str", {"op": "strReplace", "path": ["@btn1", "configs", "count"],
                               "old": "3", "new": "4"})
    for bad_create in (True, False, 0, None, "false"):
        obj_c = {"s": "one"}
        try:
            wb_patch.apply_ops(obj_c, [{"op": "strReplace", "path": ["s"], "old": "one", "new": "x",
                                   "create": bad_create}])
            fail.append("strReplace 带 create=%r 未报错" % (bad_create,))
        except ValueError as exc:
            msg_c = str(exc)
            if not _op_template_ok(msg_c, "strReplace"):
                fail.append("strReplace 带 create=%r 报错未走统一模板/含裸异常名：%s"
                            % (bad_create, msg_c))
            for word in ("`create`", "只用于", "strReplace"):
                if word not in msg_c:
                    fail.append("strReplace 带 create=%r 报错缺 %r：%s"
                                % (bad_create, word, msg_c))
            if obj_c.get("s") != "one":
                fail.append("strReplace 带 create=%r 失败后改动了目标字段" % (bad_create,))
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace 带 create=%r 抛了非 ValueError：%s: %s"
                        % (bad_create, type(exc).__name__, exc))

    crlf = {"children": [{"type": "panel", "configs": {"itemId": "p", "serverScript": "a\r\nb"},
                          "children": []}]}
    m1 = _expect_err("CRLF 差（字段 CRLF、old LF）",
                     {"op": "strReplace", "path": ["@p", "configs", "serverScript"],
                      "old": "a\nb", "new": "x"}, obj=crlf)
    if "换行" not in m1 or "CRLF" not in m1:
        fail.append("CRLF 差报错未明确提示换行差异：%s" % m1)
    lf = {"children": [{"type": "panel", "configs": {"itemId": "p", "serverScript": "a\nb"},
                        "children": []}]}
    m2 = _expect_err("换行差（字段 LF、old CRLF）",
                     {"op": "strReplace", "path": ["@p", "configs", "serverScript"],
                      "old": "a\r\nb", "new": "x"}, obj=lf)
    if "换行" not in m2 or "CRLF" not in m2:
        fail.append("LF/CRLF 差报错未明确提示换行差异：%s" % m2)
    doc = {"children": [{"type": "panel", "configs": {"itemId": "p", "serverScript": "a\r\nb"},
                         "children": []}]}
    try:
        wb_patch.apply_ops(doc, [{"op": "strReplace", "path": ["@p", "configs", "serverScript"],
                             "old": "a\r\nb", "new": "x\r\ny"}])
        if doc["children"][0]["configs"]["serverScript"] != "x\r\ny":
            fail.append("strReplace 精确匹配 CRLF 时未保留换行形态：%r"
                        % doc["children"][0]["configs"]["serverScript"])
    except Exception as exc:  # noqa: BLE001
        fail.append("strReplace 精确 CRLF 匹配抛异常：%s: %s" % (type(exc).__name__, exc))

    # ---- CLI：写盘 / 失败不写盘不动 .bak / dry-run / 风格门禁联动 ----
    def _sr_page():
        return {"hidden": False, "children": [
            {"type": "button", "configs": {"itemId": "btn1", "text": "hello world", "sql": "select 1"},
             "children": [], "events": {"click": "app.a();"}},
        ], "roles": {}, "title": "T", "iconCls": "", "inframe": False, "pageLink": ""}

    def _write_page(name):
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(wb_codec.dumps_designer(_sr_page(), 1, CRLF))
        return p

    def _write_ops(name, ops):
        p = os.path.join(tmp, name)
        with open(p, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(ops, fh, ensure_ascii=False, indent=1)
        return p

    def _run_patch_cli(path, ops_path, style_mode=None, dry_run=False, backup=True):
        return _run(wb_patch.cmd_patch, file=path, ops=ops_path, indent=1, eol="auto",
                    dry_run=dry_run, backup=backup, node=None, no_js=True,
                    allow_new_key=False, style_check=style_mode)

    for label_c, val_c in (("true", True), ("false", False)):
        pc = _write_page("sr_create_%s.xwl" % label_c)
        origc = open(pc, "rb").read()
        opsc = _write_ops("sr_create_%s_ops.json" % label_c, [
            {"op": "strReplace", "path": ["@btn1", "configs", "text"],
             "old": "hello", "new": "x", "create": val_c}])
        rcc, outc = _run_patch_cli(pc, opsc)
        if rcc != 2 or open(pc, "rb").read() != origc or os.path.exists(pc + ".bak"):
            fail.append("strReplace 带 create=%s CLI 应 rc=2 且不写盘不动 .bak（rc=%r）：%s"
                        % (val_c, rcc, outc))
        if "第 1 个 op（strReplace）" not in outc or "`create`" not in outc:
            fail.append("strReplace 带 create=%s CLI 未走统一模板点名：%s" % (val_c, outc))
        if "字段 `create` 不生效" in outc:
            fail.append("strReplace 带 create=%s CLI 仍打未识别字段警告：%s" % (val_c, outc))
        if any(tok in outc for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback")):
            fail.append("strReplace 带 create=%s CLI 冒了裸异常类名：%s" % (val_c, outc))

    p1 = _write_page("sr_ok.xwl")
    orig1 = open(p1, "rb").read()
    ops1 = _write_ops("sr_ok_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "configs", "text"],
         "old": "world", "new": "there"}])
    rc1, out1 = _run_patch_cli(p1, ops1)
    if rc1 != 0:
        fail.append("strReplace CLI rc=%d（应 0）：%s" % (rc1, out1))
    if wb_codec.load_xwl(p1)[2]["children"][0]["configs"]["text"] != "hello there":
        fail.append("strReplace CLI 未写入目标字段")
    if not os.path.isfile(p1 + ".bak") or open(p1 + ".bak", "rb").read() != orig1:
        fail.append("strReplace --backup 未保留原始字节")

    p2 = _write_page("sr_fail.xwl")
    orig2 = open(p2, "rb").read()
    ops2 = _write_ops("sr_fail_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "app.a();", "new": "app.b();"},
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "不存在", "new": "x"}])
    rc2, out2 = _run_patch_cli(p2, ops2)
    if rc2 != 2:
        fail.append("多 op 链第二条失败 rc=%d（应 2）：%s" % (rc2, out2))
    if open(p2, "rb").read() != orig2:
        fail.append("多 op 链失败后目标文件被改写")
    if os.path.exists(p2 + ".bak"):
        fail.append("多 op 链失败后生成了 .bak")
    if "第 2 个 op（strReplace）" not in out2 or not _op_template_ok(
            out2.split("应用 ops 失败:", 1)[-1].strip(), "strReplace"):
        fail.append("多 op 链失败未点名第 2 个 op 或未走统一模板：%s" % out2)

    p3 = _write_page("sr_dry.xwl")
    orig3 = open(p3, "rb").read()
    ops3 = _write_ops("sr_dry_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "configs", "text"],
         "old": "hello", "new": "bye"}])
    rc3, out3 = _run_patch_cli(p3, ops3, dry_run=True)
    if rc3 != 0 or open(p3, "rb").read() != orig3 or os.path.exists(p3 + ".bak"):
        fail.append("strReplace --dry-run 不应写盘或生成 .bak（rc=%d）：%s" % (rc3, out3))

    p4 = _write_page("sr_style.xwl")
    orig4 = open(p4, "rb").read()
    ops4 = _write_ops("sr_style_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "app.a();", "new": "app.a(); app.b();"}])
    rc4, out4 = _run_patch_cli(p4, ops4, style_mode="error")
    if rc4 != 1 or open(p4, "rb").read() != orig4 or os.path.exists(p4 + ".bak"):
        fail.append("strReplace 引入净新增违规在 --style-check error 下应 rc=1 且不写盘不动 .bak（rc=%d）：%s"
                    % (rc4, out4))
    if "style(single-line-multi-stmt)" not in out4:
        fail.append("strReplace 风格门禁未报告 single-line-multi-stmt：%s" % out4)
    rc5, out5 = _run_patch_cli(p4, ops4, style_mode="warn")
    if rc5 != 0:
        fail.append("strReplace --style-check warn 应 rc=0（实得 %d）：%s" % (rc5, out5))
    if "[warn] style(single-line-multi-stmt)" not in out5:
        fail.append("strReplace --style-check warn 未打 [warn]：%s" % out5)
    if wb_codec.load_xwl(p4)[2]["children"][0]["events"]["click"] != "app.a(); app.b();":
        fail.append("strReplace --style-check warn 未写入")

    p6 = _write_page("sr_style_default.xwl")
    orig6 = open(p6, "rb").read()
    ops6 = _write_ops("sr_style_default_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "app.a();", "new": "app.a(); app.b();"}])
    rc6, out6, err6 = _run_cli(["patch", p6, "--ops", ops6, "--no-js", "--backup"])
    if (rc6 != 1 or open(p6, "rb").read() != orig6 or os.path.exists(p6 + ".bak")
            or "[FAIL] style(single-line-multi-stmt)" not in out6):
        fail.append("strReplace 无 --style-check 默认 error 应 rc=1、目标与 .bak 不动、打 [FAIL] style：rc=%s %s %s"
                    % (rc6, out6, err6))
    summary6 = [ln for ln in out6.splitlines() if ln.startswith("[FAIL] style 汇总")]
    if (len(summary6) != 1 or "净新增 1" not in summary6[0]
            or "--style-check warn" not in summary6[0]
            or "--style-check error" in summary6[0]):
        fail.append("strReplace 默认 error 汇总行须提示 --style-check warn 且不得提示 --style-check error：%s"
                    % summary6)
    p7 = _write_page("sr_style_warn.xwl")
    orig7 = open(p7, "rb").read()
    ops7 = _write_ops("sr_style_warn_ops.json", [
        {"op": "strReplace", "path": ["@btn1", "events", "click"],
         "old": "app.a();", "new": "app.a(); app.b();"}])
    rc7, out7, err7 = _run_cli(
        ["patch", p7, "--ops", ops7, "--no-js", "--style-check", "warn", "--backup"])
    if (rc7 != 0 or not os.path.isfile(p7 + ".bak")
            or open(p7 + ".bak", "rb").read() != orig7
            or "[warn] style(single-line-multi-stmt)" not in out7):
        fail.append("strReplace 显式 --style-check warn 应 rc=0、写盘并保留 .bak、打 [warn]：rc=%s %s %s"
                    % (rc7, out7, err7))
    summary7 = [ln for ln in out7.splitlines() if ln.startswith("[warn] style 汇总")]
    if len(summary7) != 1 or "净新增 1" not in summary7[0] or "--style-check error" not in summary7[0]:
        fail.append("strReplace 显式 warn 汇总行应提示 --style-check error：%s" % summary7)
    if wb_codec.load_xwl(p7)[2]["children"][0]["events"]["click"] != "app.a(); app.b();":
        fail.append("strReplace 显式 --style-check warn 未写入")

    # ---- old==new 幂等成功路径对 bc19 冻结基线零新增 stdout/stderr ----
    if not node:
        _mark_sub(STATE["SUBCHECKS"], "js.bc19_strreplace", "未完成",
                  "Node 不可用，strReplace bc19 逐字输出基线对比未执行")
        print("[note] 未执行：strReplace bc19 逐字输出基线对比（Node 不可用）")
    else:
        _bc19_fail_before = len(fail)
        try:
            _bc19 = _load_suite("bc_contract")
            run_dir = os.path.join(tmp, "sr_bc19")
            os.makedirs(run_dir, exist_ok=True)
            with open(os.path.join(run_dir, "clean.xwl"), "wb") as fh:
                fh.write(_bc19._BC19_CLEAN_BEFORE)
            op_bytes = json.dumps([{"op": "strReplace", "path": ["children", 0, "type"],
                                    "old": "module", "new": "module"}],
                                  ensure_ascii=False).encode("utf-8") + b"\r\n"
            with open(os.path.join(run_dir, "ops.json"), "wb") as fh:
                fh.write(op_bytes)
            line_break = os.linesep.encode("utf-8")
            old_lines = list(_bc19._BC19_OLD_STDOUT_LINES)
            old_lines[2] = old_lines[2].replace("239 B (+13)", "226 B (+0)")
            expected_lines = old_lines[:3] + [_bc19._BC19_MARKER_LINE] + old_lines[3:]
            expected_stdout = b"".join((line + os.linesep).encode("utf-8") for line in expected_lines)
            env19 = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
            proc = _cap_run(
                [sys.executable, "-B", os.path.join(SKILL_ROOT, "scripts", "xwl.py"),
                 "patch", "clean.xwl", "--ops", "ops.json", "--backup"],
                cwd=run_dir, timeout=120, env=env19, binary=True)
            if proc.returncode != 0:
                fail.append("strReplace old==new rc=%r（应 0）" % proc.returncode)
            if proc.stderr != b"":
                fail.append("strReplace old==new stderr 应精确为空，实得 %r" % proc.stderr)
            if proc.stdout != expected_stdout:
                fail.append("strReplace old==new stdout 与 bc19 基线不一致：\n实际=%r\n期望=%r"
                            % (proc.stdout, expected_stdout))
            if open(os.path.join(run_dir, "clean.xwl"), "rb").read() != _bc19._BC19_CLEAN_BEFORE:
                fail.append("strReplace old==new 改动了目标文件字节")
            if open(os.path.join(run_dir, "clean.xwl.bak"), "rb").read() != _bc19._BC19_CLEAN_BEFORE:
                fail.append("strReplace old==new 的 .bak 字节与原始不同")
            if line_break != os.linesep.encode("utf-8"):
                fail.append("平台换行构造异常")
        except Exception as exc:  # noqa: BLE001
            fail.append("strReplace bc19 零新增输出用例自身出错：%s: %s" % (type(exc).__name__, exc))
        if len(fail) == _bc19_fail_before:
            _mark_sub(STATE["SUBCHECKS"], "js.bc19_strreplace", "通过", "strReplace bc19 JS 校验基线通过")
        else:
            _mark_sub(STATE["SUBCHECKS"], "js.bc19_strreplace", "失败", "strReplace bc19 JS 校验基线失败")

    if not fail:
        print("[ok]  UX01 strReplace：单次/多次/all/空串删除/old==new 幂等/expect 与 create 拒绝/"
              "双向换行差提示/CLI 失败不写盘不动 .bak/风格门禁联动/bc19 零新增 stdout 与 stderr")
    return fail

