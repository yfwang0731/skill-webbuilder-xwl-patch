# -*- coding: utf-8 -*-
"""patch_contract _step/resolve 路径与缺键测试。"""
from __future__ import annotations

import json
import os

from tests.support.runtime import (
    CRLF,
    run as _run,
)
from wb_xwl import codec as wb_codec
from wb_xwl import itemids as wb_itemids
from wb_xwl import patch as wb_patch
from wb_xwl import tree as wb_tree
from tests.selftest_suites.patch_contract_strings import _op_template_ok

def _step_and_missing_key_cases(tmp):
    """UX04 `_step` 路径解析与缺必填字段统一中文报错，含 `ItemIdError` 优先透传负例。"""
    fail = []

    def _expect_err(label, obj, op, kind, want_words=()):
        snapshot = json.dumps(obj, ensure_ascii=False, sort_keys=True)
        try:
            wb_patch.apply_ops(obj, [op])
            fail.append("%s 应抛 ValueError（未报错）" % label)
            return ""
        except ValueError as exc:
            msg = str(exc)
            if not _op_template_ok(msg, kind):
                fail.append("%s 报错未走统一模板/含裸异常名：%s" % (label, msg))
            for word in want_words:
                if word not in msg:
                    fail.append("%s 报错缺 %r：%s" % (label, word, msg))
            if json.dumps(obj, ensure_ascii=False, sort_keys=True) != snapshot:
                fail.append("%s 失败后改动了对象" % label)
            return msg
        except Exception as exc:  # noqa: BLE001
            fail.append("%s 抛了非 ValueError：%s: %s" % (label, type(exc).__name__, exc))
            return ""

    _expect_err("缺中间键", {"a": {"b": 1}},
                {"op": "set", "path": ["a", "zzz", "c"], "value": 1}, "set",
                want_words=("第 2 段", "zzz", "dict", "键"))
    _expect_err("数组下标越界", {"children": [1]},
                {"op": "set", "path": ["children", 5, "x"], "value": 1}, "set",
                want_words=("第 2 段", "5", "数组长度 1"))
    _expect_err("非容器段", {"title": "abc"},
                {"op": "set", "path": ["title", "x", "y"], "value": 1}, "set",
                want_words=("第 2 段", "x", "str"))
    _expect_err("末段父容器非容器", {"title": "abc"},
                {"op": "set", "path": ["title", "x"], "value": 1}, "set",
                want_words=("str", "x"))
    _expect_err("末段数组键非整数", {"children": []},
                {"op": "set", "path": ["children", "abc"], "value": 1}, "set",
                want_words=("abc",))
    _expect_err("list 非整数下标段（字符串）", {"children": [1]},
                {"op": "set", "path": ["children", "x", "y"], "value": 1}, "set",
                want_words=("第 2 段", "x", "数组", "整数", "下标"))
    _expect_err("append 路径缺键", {"children": []},
                {"op": "append", "path": ["nope"], "value": 1}, "append",
                want_words=("第 1 段", "nope"))
    _expect_err("insert 路径越界", {"children": []},
                {"op": "insert", "path": ["children", 3], "value": 1}, "insert",
                want_words=("第 2 段", "3"))
    _expect_err("delete 路径缺中间键", {"a": {}},
                {"op": "delete", "path": ["a", "zzz", "k"]}, "delete",
                want_words=("第 2 段", "zzz"))

    for kind, obj, op in (
        ("set", {"title": "t"}, {"op": "set", "path": ["title"]}),
        ("set", {"title": "t"}, {"op": "set", "path": ["nk"], "create": True}),
        ("insert", {"children": []}, {"op": "insert", "path": ["children"]}),
        ("append", {"children": []}, {"op": "append", "path": ["children"]}),
        ("insertKey", {"title": "t"}, {"op": "insertKey", "path": ["x"]}),
    ):
        _expect_err("%s 缺 value" % kind, json.loads(json.dumps(obj)), op, kind,
                    want_words=("缺少必填字段", "value"))

    dup_obj = {"children": [
        {"type": "panel", "configs": {"itemId": "dup"}, "children": []},
        {"type": "panel", "configs": {"itemId": "dup"}, "children": []},
    ]}

    def _expect_itemid(label, fn):
        try:
            fn()
            fail.append("%s 应抛 ItemIdError（未报错）" % label)
        except wb_itemids.ItemIdError as exc:
            msg = str(exc)
            if "候选清单" not in msg or "不猜顺序" not in msg or "\n" not in msg:
                fail.append("%s ItemIdError 缺多行候选清单：%r" % (label, msg[:200]))
            if "第 1 个 op（" in msg or "用 paths / dump 核对 path" in msg:
                fail.append("%s ItemIdError 被统一模板吞掉：%r" % (label, msg[:200]))
        except Exception as exc:  # noqa: BLE001
            fail.append("%s 被包装成 %s（应原样透传 ItemIdError）：%s"
                        % (label, type(exc).__name__, exc))

    _expect_itemid("apply_ops set @重名",
                   lambda: wb_patch.apply_ops(json.loads(json.dumps(dup_obj)),
                                         [{"op": "set", "path": ["@dup", "configs", "x"], "value": 1}]))
    _expect_itemid("apply_ops delete 末段 @重名",
                   lambda: wb_patch.apply_ops(json.loads(json.dumps(dup_obj)),
                                         [{"op": "delete", "path": ["children", "@dup"]}]))
    _expect_itemid("resolve_path @重名",
                   lambda: wb_tree.resolve_path(json.loads(json.dumps(dup_obj)), ["@dup", "configs"]))
    _expect_itemid("_step @重名",
                   lambda: wb_tree._step(json.loads(json.dumps(dup_obj)), "@dup"))

    for bad_seg in ("x", True, 1.5):
        try:
            wb_tree._step([1], bad_seg)
            fail.append("_step([1], %r) 应抛 ValueError（未报错）" % (bad_seg,))
        except ValueError as exc:
            msg_s = str(exc)
            if not all(w in msg_s for w in ("数组", "整数", "下标", "核对 path")):
                fail.append("_step([1], %r) 未准确提示数组整数下标：%s" % (bad_seg, msg_s))
            if "不是对象或数组" in msg_s:
                fail.append("_step([1], %r) 仍误称 list 不是对象或数组：%s" % (bad_seg, msg_s))
            if any(tok in msg_s for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback")):
                fail.append("_step([1], %r) 冒了裸异常类名：%s" % (bad_seg, msg_s))
        except Exception as exc:  # noqa: BLE001
            fail.append("_step([1], %r) 抛了非 ValueError：%s: %s"
                        % (bad_seg, type(exc).__name__, exc))

    # 定向负例：普通 KeyError/IndexError/TypeError 仍转统一模板，不被错误放行
    try:
        wb_tree.resolve_path({"a": {}}, ["a", "missing"])
    except ValueError as exc:
        if not _op_template_ok(str(exc), "resolve_path") and "核对 path" not in str(exc):
            fail.append("resolve_path 普通缺键未转 ValueError：%s" % exc)
    except Exception as exc:  # noqa: BLE001
        fail.append("resolve_path 普通缺键抛了 %s" % type(exc).__name__)

    def _write_page(name):
        p = os.path.join(tmp, name)
        obj = {"hidden": False, "children": [
            {"type": "panel", "configs": {"itemId": "p"}, "children": []}],
            "roles": {}, "title": "t", "iconCls": "", "inframe": False, "pageLink": ""}
        with open(p, "w", encoding="utf-8", newline="") as fh:
            fh.write(wb_codec.dumps_designer(obj, 1, CRLF))
        return p

    for idx, (kind, op) in enumerate((
        ("set", {"op": "set", "path": ["title"]}),
        ("insert", {"op": "insert", "path": ["children"]}),
        ("append", {"op": "append", "path": ["children"]}),
        ("insertKey", {"op": "insertKey", "path": ["x"]}),
    )):
        p = _write_page("mk_%d.xwl" % idx)
        orig = open(p, "rb").read()
        ops_p = os.path.join(tmp, "mk_%d_ops.json" % idx)
        with open(ops_p, "w", encoding="utf-8", newline="\n") as fh:
            json.dump([op], fh, ensure_ascii=False)
        rc, out = _run(wb_patch.cmd_patch, file=p, ops=ops_p, indent=1, eol="auto",
                       dry_run=False, backup=True, node=None, no_js=True, allow_new_key=False)
        if rc != 2 or open(p, "rb").read() != orig or os.path.exists(p + ".bak"):
            fail.append("%s 缺 value CLI 应 rc=2 且不写盘不动 .bak（rc=%r）：%s" % (kind, rc, out))
        if "第 1 个 op（%s）" % kind not in out or "缺少必填字段" not in out:
            fail.append("%s 缺 value CLI 未点名 op 与字段：%s" % (kind, out))
        if any(tok in out for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback")):
            fail.append("%s 缺 value CLI 冒了裸异常类名：%s" % (kind, out))

    p_list = _write_page("mk_listseg.xwl")
    orig_list = open(p_list, "rb").read()
    ops_list = os.path.join(tmp, "mk_listseg_ops.json")
    with open(ops_list, "w", encoding="utf-8", newline="\n") as fh:
        json.dump([{"op": "set", "path": ["children", "x", "y"], "value": 1}], fh, ensure_ascii=False)
    rc_l, out_l = _run(wb_patch.cmd_patch, file=p_list, ops=ops_list, indent=1, eol="auto",
                       dry_run=False, backup=True, node=None, no_js=True, allow_new_key=False)
    if rc_l != 2 or open(p_list, "rb").read() != orig_list or os.path.exists(p_list + ".bak"):
        fail.append("_step 列表非整数下标 CLI 应 rc=2 且不写盘不动 .bak（rc=%r）：%s" % (rc_l, out_l))
    if "（set）" not in out_l or "整数" not in out_l:
        fail.append("_step 列表非整数下标 CLI 报错未走统一模板/未提示整数下标：%s" % out_l)
    if any(tok in out_l for tok in ("KeyError", "IndexError", "TypeError", "ValueError", "Traceback")):
        fail.append("_step 列表非整数下标 CLI 冒了裸异常类名：%s" % out_l)

    if not fail:
        print("[ok]  UX04 _step/resolve 报错统一模板（段序/段值/容器）/缺 value 报错/ItemIdError 原样透传优先于包装")
    return fail

