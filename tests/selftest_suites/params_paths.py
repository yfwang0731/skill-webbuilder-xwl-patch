# -*- coding: utf-8 -*-
"""自检块实现。由 scripts/selftest.py 按稳定块 ID 调度。"""
from __future__ import annotations

import ast as ast
import collections
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import tokenize
import traceback
from unittest import mock as _umock

def _load_selftest():
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.path.join(os.path.dirname(os.path.dirname(here)), "scripts", "selftest.py")
    name = "xwl_selftest_runtime"
    mod = sys.modules.get(name)
    if mod is None:
        spec = importlib.util.spec_from_file_location(name, path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    return mod

_st = _load_selftest()
globals().update({k: getattr(_st, k) for k in dir(_st) if not k.startswith("__")})

# 套件自己的 @_cap。导入 selftest 会带入同名装饰器，必须在导入后重新定义。
_CAP_FN_NAMES = set()


def _cap(fn):
    _CAP_FN_NAMES.add(fn.__name__)
    return fn

_FIELD_FALLBACK_EXPECT = ("check", "combo", "date", "datetime", "displayfield", "file",
                          "hidden", "htmleditor", "number", "picker", "radio", "text",
                          "textarea", "time")

def _check_params_paths(tmp, node, failures, write) -> None:
    """params 两条通路 + 注释剔除与多容器 out（第 8~10 组）"""

    # ---- 8. params：两条通路的识别（out / params） ----
    FIELD = xwl.field_types(None)
    js_out = "app.grid1.store.load({ out: app.tbar });"
    js_gv = "app.grid1.store.load({ params: Wb.getValue(app.tbar) });"
    js_obj = "app.grid1.store.load({ params: { cId: rec.data.MR_ID, sql: 'a,b:c', nested: {x: 1} } });"
    js_both = "Wb.request({ url: 'm?xwl=demo/x', out: app.editWin, params: { a: 1 }, success: fn });"
    tr_out = xwl.find_transfers(js_out, FIELD)
    tr_gv = xwl.find_transfers(js_gv, FIELD)
    tr_obj = xwl.find_transfers(js_obj, FIELD)
    tr_both = xwl.find_transfers(js_both, FIELD)
    for name, cond in {
        "识别 out 通路（容器 app.tbar）":
            [t[0] for t in tr_out] == ["out"] and tr_out[0][1] == ["tbar"],
        "识别 params: Wb.getValue（等价 out）":
            [t[0] for t in tr_gv] == ["params=Wb.getValue"] and tr_gv[0][1] == ["tbar"],
        "识别 params: 对象键（跳过字符串值与嵌套层）":
            bool(tr_obj) and tr_obj[0][0] == "params=对象" and tr_obj[0][2] == ["cId", "sql", "nested"],
        "out 与 params 同时出现时各自独立识别":
            {t[0] for t in tr_both} == {"out", "params=对象"},
        "read_expr 括号配平":
            xwl.read_expr(js_both, js_both.index("out:") + 4).strip() == "app.editWin",
    }.items():
        if cond:
            print(f"[ok]  {name}")
        else:
            failures.append(
                f"{name} 失败（out={tr_out} gv={tr_gv} obj={tr_obj} both={tr_both}）")

    # ---- 9–10. 注释剔除 / 多容器 out / 剔注释不粘连 ----
    for name, cond in {
        "行注释里的 out 不被误判":
            [t[1] for t in xwl.find_transfers(
                "// g.load({ out: app.tbar });\ng.load({ out: app.tbar2 });", FIELD)] == [["tbar2"]],
        "块注释里的 params 不被误判":
            [t[2] for t in xwl.find_transfers(
                "/* params: { a: 1 } */\ng.load({ params: { b: 2 } });", FIELD)] == [["b"]],
        "字符串里的 // 不被当注释":
            [t[2] for t in xwl.find_transfers(
                "g.load({ params: { u: 'http://x/y' } });", FIELD)] == [["u"]],
        "多容器 out: [app.a, app.b]":
            [t[1] for t in xwl.find_transfers("g.load({ out: [app.a, app.b] });", FIELD)] == [["a", "b"]],
        "剔注释不粘连代码":
            xwl.strip_js_comments("var a = 1; // c\nvar b = 2;") == "var a = 1; \nvar b = 2;",
        # ---- 以下 4 条是「**判据依据**」断言：守的是"判据本身对不对"，不是"行为有没有变" ----
        # 起因：本仓每版都有自检，但自检长期只覆盖"行为一致性" ⇒ 一个**从第一版就存在**的判据错误
        # （`field_types` 只取注册表）能活到 1.3.x 才被撞出来。这几条断言的就是那类错误。
        # ⚠️ 期望用**手写**清单 `_FIELD_FALLBACK_EXPECT`（**不再**由 `xwl._FIELD_FALLBACK` 自己拼出）：
        #   否则兜底清单被清空 / 砍短时谓词恒真、退化无感（定点实测）。
        "field_types = 注册表 ∪ 内置兜底（兜底为**手写**期望，不是二选一、也不是自比）":
            (set(_FIELD_FALLBACK_EXPECT) | {"onlyinreg"}) <= set(xwl.field_types(
                write("k21-controls.json", json.dumps(
                    {"n": {"id": "onlyinreg", "general": {"type": "Ext.form.field.text"}}},
                    ensure_ascii=False)))),
        "strip_sql_type_prefix：类型前缀剥 / DATETIME 不剥 / 原名命中不剥 / 纯数字不剥":
            (xwl.strip_sql_type_prefix("timestamp.endDate", set()) == "endDate"
             and xwl.strip_sql_type_prefix("TIMESTAMP.a", set()) == "a"
             and xwl.strip_sql_type_prefix("DATETIME.start", set()) == "DATETIME.start"
             and xwl.strip_sql_type_prefix("datetime.start", {"datetime.start"}) == "datetime.start"
             and xwl.strip_sql_type_prefix("123.a", set()) == "123.a"),
        "equivalent 能区分 1 / 1.0 / true 与**键序**（Python 的 `==` 不能）":
            (not xwl.equivalent({"a": 1}, {"a": 1.0})
             and not xwl.equivalent({"a": 1}, {"a": True})
             and not xwl.equivalent({"a": 1, "b": 2}, {"b": 2, "a": 1})
             and not xwl.equivalent({"x": -0.0}, {"x": 0})
             and xwl.equivalent({"a": 1}, {"a": 1})),
        "bare_nul_in_strings：只数字符串里的裸 NUL，转义写法不算":
            (xwl.bare_nul_in_strings('{"x":"a' + chr(0) + 'b"}') == 1
             and xwl.bare_nul_in_strings('{"x":"a\\u0000b"}') == 0),
    }.items():
        if cond:
            print(f"[ok]  {name}")
        else:
            failures.append(f"{name} 失败")

    # ---- 判据依据续：`sys.` 前缀的来源与两个入口的寻址同源 ----
    # 起因：`sys.` 曾硬编码（工程自定义命名空间不认）；`paths` 曾按"能嵌套的整棵树"遍历，
    #   会给出 `patch` 的 `@itemId` 解不开的路径 —— 两个入口必须用**同一套**寻址语义。
    _xwlsrc = open(os.path.join(SKILL_ROOT, "scripts", "xwl.py"), encoding="utf-8").read()
    _cp_body = _xwlsrc.split("def cmd_paths(")[1].split("\ndef ")[0]
    _fa_body = _xwlsrc.split("def _find_all_by_itemid(")[1].split("\ndef ")[0]
    _k3wb = os.path.join(tmp, "k3proj", "src", "main", "webapp", "wb")
    os.makedirs(os.path.join(_k3wb, "system"), exist_ok=True)
    os.makedirs(os.path.join(_k3wb, "modules"), exist_ok=True)
    _k3pg = os.path.join(_k3wb, "modules", "p.xwl")
    with open(_k3pg, "w", encoding="utf-8") as _f:
        _f.write("{}")
    _k3base, _k3base_fail = xwl.builtin_prefixes(_k3pg)
    _varp = os.path.join(_k3wb, "system", "var.json")
    with open(_varp, "w", encoding="utf-8") as _f:
        json.dump({"sys": {}, "myapp": {}}, _f)
    _k3var, _k3var_fail = xwl.builtin_prefixes(_k3pg)
    with open(_varp, "w", encoding="utf-8") as _f:
        _f.write("{ not json")
    _k3bad, _k3bad_fail = xwl.builtin_prefixes(_k3pg)
    for name, cond in {
        "builtin_prefixes 基线：无 var.json 时 = 内置（含 sys. / Str.）且无读失败":
            "sys." in _k3base and "Str." in _k3base and _k3base_fail is None,
        "builtin_prefixes：认 var.json 的顶层键（工程自定义命名空间）":
            "myapp." in _k3var and "sys." in _k3var and _k3var_fail is None,
        "builtin_prefixes：var.json 坏掉时退回内置、**且记录读失败**（不再静默吞）":
            _k3bad == _k3base and _k3bad_fail is not None and _k3bad_fail[0] == _varp,
        "paths 与 patch 的 @itemId 寻址同源（都按控件树 _iter_controls）":
            "_iter_controls(" in _cp_body and "_iter_controls(" in _fa_body,
        # ⚠️ 内联对象**必须带 `type`**：`_iter_controls` 只 yield 有字符串 `type` 的节点，
        #    不带 `type` 的 fixture 抓不到"没跳过 configs"这个注入（实测过 —— 那种是**假绿**）。
        "configs 里的内联同名对象不算控件（@itemId 不会误指）":
            len(xwl._find_all_by_itemid(
                {"children": [{"configs": {"itemId": "dup",
                                           "vals": [{"type": "text",
                                                     "configs": {"itemId": "dup"}}]},
                               "type": "panel", "children": []}]}, "dup")) == 1,
    }.items():
        if cond:
            print(f"[ok]  {name}")
        else:
            failures.append(f"{name} 失败")

    # dependency_read_completeness：读依赖失败不得被吞（可选资源面：`var.json` 三分＋sqlrefs 同源；依赖面在 new_guards 块）
    failures.extend(_dependency_var_cases(tmp))
    # params --upstream 五类默认/strict 真实 rc 矩阵
    failures.extend(_dependency_upstream_matrix_cases(tmp))
    # registry_single_load：注册表一次加载的 `params` 面（check/itemids 面在 new_guards 块）
    failures.extend(_params_registry_single_load_cases(tmp))
    # parameter_request_identity 序1：调用点、字段和位置身份（本块）
    failures.extend(_request_identity_parser_cases())
    # beforeload_effective_keys 序2：直属 beforeload 的键集合计算（本块）
    failures.extend(_beforeload_parser_cases())
    # xwl_string_controls：公共解析层拒绝字符串内裸 CR/LF/CRLF/NUL，并守兼容面
    failures.extend(_xwl_string_control_cases(tmp))
    # 1.9.2：--list-fields 显式坏注册表降级、grid→store 静态关联、JS 真假引用共享提取器
    failures.extend(_check_param_binding_and_list_fields(tmp))
    failures.extend(_paths_json_cases(tmp))


def _xwl_string_control_cases(tmp):
    """公共取值层：裸控制字符定位、首对象边界与既有宽容面的正反对照。"""
    failures = []

    def _reject(label, parser, text, kind):
        try:
            parser(text)
        except Exception as exc:  # noqa: BLE001
            message = str(exc)
            missing = [part for part in (kind, "规范化坐标", "请") if part not in message]
            if missing:
                failures.append(
                    "xwl_string_controls %s：诊断缺 %r，实得 %r"
                    % (label, missing, message)
                )
        else:
            failures.append("xwl_string_controls %s：公共解析未拒绝字符串内%s" % (label, kind))

    _reject("值 LF", xwl.parse_xwl, '{"title":"a\nb"}', "裸 LF")
    _reject("值 CR", xwl.parse_xwl, '{"title":"a\rb"}', "裸 CR")
    _reject("值 CRLF", xwl.parse_xwl, '{"title":"a\r\nb"}', "裸 CRLF")
    _reject("值 NUL", xwl.parse_xwl, '{"title":"a\x00b"}', "裸 NUL")
    _reject("键 LF", xwl.parse_xwl, '{"ti\ntle":"a"}', "裸 LF")
    _reject("宽容单引号", xwl.loader_parse, "{'title':'a\nb'}", "裸 LF")
    _reject("坏首对象", xwl.loader_parse, '{"title":"a\nb"}{"title":"ok"}', "裸 LF")

    leading = 'prefix\r\n{"title":"one\\\r\n\r\ntwo"}'
    try:
        xwl.parse_xwl(leading)
    except Exception as exc:  # noqa: BLE001
        message = str(exc)
        expected_type = getattr(xwl, "XwlBareStringControlError", None)
        if (
            "裸 CRLF" not in message
            or "第 2 行第 16 列" not in message
            or expected_type is None
            or not isinstance(exc, expected_type)
        ):
            failures.append(
                "xwl_string_controls 前导规范化坐标/异常类型错误：%r；message=%r"
                % (type(exc).__name__, message)
            )
    else:
        failures.append("xwl_string_controls 前导内容下的裸 CRLF 未拒绝")

    loader_path = os.path.join(tmp, "k15-tolerant-loader.xwl")
    with open(loader_path, "wb") as stream:
        stream.write(b"{'title':'one\\\r\n\r\ntwo'}")
    try:
        xwl.load_xwl(loader_path, loader=True)
    except xwl.XwlLoadError as exc:
        message = str(exc)
        if "裸 CRLF" not in message or "第 1 行第 16 列" not in message or "请" not in message:
            failures.append("xwl_string_controls load_xwl(loader=True) 丢失宽容诊断：%r" % message)
    else:
        failures.append("xwl_string_controls load_xwl(loader=True) 未拒绝宽容坏源")

    accepted = {
        "裸 Tab": ('{"title":"a\tb"}', "a\tb"),
        "JSON 转义": (r'{"title":"a\n\r\t\u0000b"}', "a\n\r\t\x00b"),
        "字符串外空行": ('{\r\n\r\n"title":"a"}', "a"),
        "尾随逗号": ('{"title":"a",}', "a"),
        "宽容键值": ("{title:'a',}", "a"),
    }
    for eol_name, eol in (("LF", "\n"), ("CRLF", "\r\n"), ("CR", "\r")):
        accepted["合法续行 " + eol_name] = ('{"title":"a\\' + eol + 'b"}', "a\nb")
        accepted["带续行符空行 " + eol_name] = (
            '{"title":"a\\' + eol + "\\" + eol + 'b"}', "a\n\nb"
        )
    for label, (text, expected) in accepted.items():
        try:
            got = xwl.loader_parse(text)
        except Exception as exc:  # noqa: BLE001
            failures.append("xwl_string_controls 兼容面 %s 被误拒：%s" % (label, exc))
            continue
        if got != {"title": expected}:
            failures.append(
                "xwl_string_controls 兼容面 %s 的值应 %r，实得 %r"
                % (label, {"title": expected}, got)
            )

    # 加载器只读第一个对象：合法首对象后的坏尾仍按既有契约忽略。
    try:
        tail = xwl.loader_parse('{"title":"ok"}{"title":"bad\nvalue"}')
    except Exception as exc:  # noqa: BLE001
        failures.append("xwl_string_controls 合法首对象后的坏尾不应参与首对象判定：%s" % exc)
    else:
        if tail != {"title": "ok"}:
            failures.append("xwl_string_controls 首对象取值错误：%r" % (tail,))

    # 引号/反斜杠奇偶：加载器对“反斜杠+真实换行”做全局替换，按既有契约逐值守住。
    slash_cases = [
        (1, "a\nb"),
        (2, "a\\nb"),
        (3, "a\\\nb"),
    ]
    for slash_count, expected in slash_cases:
        source = '{"title":"a' + ("\\" * slash_count) + '\nb"}'
        try:
            got = xwl.parse_xwl(source)
        except Exception as exc:  # noqa: BLE001
            failures.append(
                "xwl_string_controls %d 个反斜杠续行被误拒：%s" % (slash_count, exc)
            )
            continue
        if got != {"title": expected}:
            failures.append(
                "xwl_string_controls %d 个反斜杠续行取值应 %r，实得 %r"
                % (slash_count, {"title": expected}, got)
            )

    if failures:
        return failures
    print("[ok]  xwl_string_controls：裸 CR/LF/CRLF/NUL 在公共解析层拒绝并给规范化坐标；"
          "Tab、转义、续行、宽容语法、尾随逗号及首对象边界保持")
    return []


def _request_identity_parser_cases():
    """调用参数对象顶层字段、空参身份、嵌套边界与动态 params。"""
    failures = []
    field_set = xwl.field_types(None)
    js = ("Wb.request({url:'m?xwl=demo/carrier',params:{K:1}}); "
          "Wb.request({url:'m?xwl=demo/carrier',params:{other:1}}); "
          "Wb.request({params:runtimeParams});")
    transfers = xwl.find_transfers_with_target(js, field_set)
    identities = [item[10] for item in transfers]
    if len(transfers) != 3:
        failures.append("parameter_request_identity：三处静态调用/动态 params 应各留一个传参点，实得 %d"
                        % len(transfers))
    if len(set(identities)) != 3:
        failures.append("parameter_request_identity：同段 JS 的请求身份不应按 SQL 物理路径合并：%r"
                        % (identities,))
    if [item[0] for item in transfers] != ["params=对象", "params=对象", "params=动态"]:
        failures.append("parameter_request_identity：动态 params 必须单独标为动态，不冒充显式键：%r"
                        % ([item[0] for item in transfers],))
    if [item[2] for item in transfers] != [["K"], ["other"], []]:
        failures.append("parameter_request_identity：请求供给键必须按调用点分开：%r"
                        % ([item[2] for item in transfers],))
    combined = xwl.find_transfers_with_target(
        "Wb.request({url:'m?xwl=demo/carrier',params:{K:1},out:app.tbar});",
        field_set)
    if (len(combined) != 2
            or {item[0] for item in combined} != {"out", "params=对象"}
            or len({item[10] for item in combined}) != 1):
        failures.append("parameter_request_identity：同一调用的 out+params 必须归一到唯一身份：%r"
                        % (combined,))
    empty = xwl.find_transfers_with_target(
        "Wb.request({url:'m?xwl=demo/carrier'});", field_set)
    if (len(empty) != 1 or empty[0][0] != "无传参"
            or empty[0][4] != "demo/carrier" or empty[0][2]):
        failures.append("parameter_request_identity：静态目标明确的空参调用必须保留独立身份：%r"
                        % (empty,))
    nested = xwl.find_transfers_with_target(
        "Wb.request({url:'m?xwl=demo/carrier',params:{K:1},"
        "callback:function(){out:app.tbar;}});", field_set)
    if (len(nested) != 1 or nested[0][0] != "params=对象"
            or nested[0][1] or "app.tbar" in nested[0][3]):
        failures.append("parameter_request_identity：嵌套回调/对象中的 out 不得附着外层调用：%r"
                        % (nested,))
    nested_url = xwl.find_transfers_with_target(
        "Wb.request({params:{K:1},callback:function(){url:'m?xwl=demo/hidden';}});",
        field_set)
    if len(nested_url) != 1 or nested_url[0][4] is not None:
        failures.append("parameter_request_identity：嵌套对象中的 url 不得冒充调用顶层目标：%r"
                        % (nested_url,))
    nested_function = xwl.find_transfers_with_target(
        "function nested(){Wb.request({url:'m?xwl=demo/carrier',params:{K:1}});} "
        "Wb.request({url:'m?xwl=demo/carrier',params:{other:1}});", field_set)
    if (len(nested_function) != 2
            or len({item[10] for item in nested_function}) != 2
            or [item[2] for item in nested_function] != [["K"], ["other"]]):
        failures.append("parameter_request_identity：嵌套函数内真实调用应独立列出、不得与外层互补：%r"
                        % (nested_function,))
    quoted = xwl.find_transfers_with_target(
        "var s = \"Wb.request({url:'m?xwl=demo/carrier', params:{K:1}})\";", field_set)
    if quoted:
        failures.append("parameter_request_identity：字符串字面量内的调用标记不得产生请求/供给：%r"
                        % (quoted,))
    call_url = xwl.find_transfers_with_target(
        "app.st.load({url:'m?xwl=demo/other', params:{K:1}});", field_set)
    if (len(call_url) != 1 or call_url[0][4] != "demo/other"
            or len(call_url[0]) < 12 or not call_url[0][11]):
        failures.append("parameter_request_identity：store.load 调用级 url 应作为该次目标并标记 has_url：%r"
                        % (call_url,))
    store_url = xwl.find_transfers_with_target(
        "app.st.load({params:{K:1}});", field_set)
    if (len(store_url) != 1 or store_url[0][4] is not None
            or len(store_url[0]) < 12 or store_url[0][11]):
        failures.append("parameter_request_identity：未写 url 的 store.load 不应伪造 has_url：%r"
                        % (store_url,))
    if failures:
        return failures
    print("[ok]  parameter_request_identity 解析面：同调用 out+params 归一、空参建身份、"
          "顶层字段边界与嵌套调用独立")
    return []


def _beforeload_parser_cases():
    """直属 beforeload 的整体覆盖、追加、Ext.apply 合并、条件/动态未知与边界。"""
    failures = []

    def check(name, js, initial, expected, unknown_keys, residual_unknown):
        present, got_unknown_keys, got_residual_unknown, _notes = (
            xwl._beforeload_param_effect(js, set(initial)))
        if present != set(expected):
            failures.append("beforeload_effective_keys %s：有效键应 %r，实得 %r"
                            % (name, sorted(expected), sorted(present)))
        if set(got_unknown_keys) != set(unknown_keys):
            failures.append("beforeload_effective_keys %s：确定未核对的键应 %r，实得 %r"
                            % (name, sorted(unknown_keys), sorted(got_unknown_keys)))
        if bool(got_residual_unknown) != bool(residual_unknown):
            failures.append("beforeload_effective_keys %s：其余键未知标记应 %r，实得 %r"
                            % (name, residual_unknown, got_residual_unknown))

    check("静态保留", "", {"K"}, {"K"}, set(), False)
    check("整体覆盖删除", "operation.params = {other: 1};", {"K"},
          {"other"}, set(), False)
    check("固定键追加", "operation.params.K = 1;", set(), {"K"}, set(), False)
    check("先追加后覆盖", "operation.params.K = 1; operation.params = {other: 2};",
          {"S"}, {"other"}, set(), False)
    check("覆盖后追加恢复", "operation.params = {}; operation.params.K = 1;",
          {"S"}, {"K"}, set(), False)
    check("Ext.apply 保留并合并",
          "operation.params = Ext.apply({}, operation.params, {other: 1});",
          {"K"}, {"K", "other"}, set(), False)
    check("Wb.apply 合并固定键",
          "Wb.apply(operation.params, {other: 1});",
          {"K"}, {"K", "other"}, set(), False)
    check("Ext.apply 第三参数 defaults 先写",
          "operation.params = Ext.apply({K: 1}, {}, {other: 2});",
          {"S"}, {"K", "other"}, set(), False)
    check("条件追加未知",
          "if (flag) operation.params.K = 1;",
          set(), set(), {"K"}, False)
    check("动态整体覆盖未知",
          "operation.params = buildParams();",
          {"K"}, set(), set(), True)
    check("假值守卫不执行",
          "if (!operation.params) operation.params = {}; operation.params.K = 1;",
          set(), {"K"}, set(), False)
    check("未执行嵌套函数不作供给",
          "function nested() { operation.params.K = 1; }",
          set(), set(), set(), True)
    check("嵌套函数只读不误判",
          "function nested() { var x = operation.params.K; }",
          {"K"}, {"K"}, set(), False)
    check("注释与字符串内容不作供给",
          "// operation.params.K = 1;\n"
          "operation.params.S = 'operation.params.Z = 1;';",
          set(), {"S"}, set(), False)
    check("别名整体未知",
          "var p = operation.params;",
          {"K"}, set(), set(), True)
    check("字符串键追加",
          "operation.params['K'] = 1;",
          set(), {"K"}, set(), False)
    check("对象字面量带引号键与保留字键",
          "operation.params = {'K': 1, params: 2, callback: 3, nested: {Z: 4}};",
          set(), {"K", "params", "callback", "nested"}, set(), False)
    check("三元值中的字符串不作键",
          "operation.params = {K: flag ? 'a' : 'b'};",
          set(), {"K"}, set(), False)
    check("条件整体覆盖未知",
          "if (flag) operation.params = {K: 1};",
          {"K"}, {"K"}, set(), False)
    check("delete 固定键移除",
          "delete operation.params.K;",
          {"K"}, set(), set(), False)
    check("Ext.apply 空对象整体替换",
          "operation.params = Ext.apply({}, {K: 1});",
          {"S"}, {"K"}, set(), False)
    check("Ext.apply 未知实参只追加键、保留原键",
          "Ext.apply(operation.params, runtime);",
          {"K"}, {"K"}, set(), True)
    check("丢弃返回值的 Ext.apply 不改键",
          "Ext.apply({}, operation.params, {other: 1});",
          {"K"}, {"K"}, set(), False)
    check("括号 params 整体覆盖",
          "operation['params'] = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("括号 params 固定键追加",
          "operation['params']['K'] = 1;",
          set(), {"K"}, set(), False)
    check("简单 operation 别名整体覆盖",
          "var op = operation; op.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("括号右值别名整体覆盖",
          "var op = (operation); op.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("链式别名整体覆盖",
          "var op = operation; var op2 = op; op2.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("括号链式别名整体覆盖",
          "var op = (operation); var op2 = (op); op2.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("未识别别名整体改写未知",
          "var op = getOperation(); op.params = {other: 1};",
          {"K"}, set(), set(), True)
    check("无初始化后动态赋值整体改写未知",
          "var op; op = getOperation(); op.params = {other: 1};",
          {"K"}, set(), set(), True)
    check("无初始化后已知别名整体覆盖",
          "var op; op = operation; op.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("已知别名重赋动态值后整体改写未知",
          "var op = operation; op = getOperation(); op.params = {other: 1};",
          {"K"}, set(), set(), True)
    check("独立对象重赋动态值后整体改写未知",
          "var op = {}; op = getOperation(); op.params = {other: 1};",
          {"K"}, set(), set(), True)
    check("动态值重赋已知别名后整体覆盖",
          "var op = getOperation(); op = operation; op.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("独立对象先改写后重赋 operation 不污染",
          "var op = {}; op.params = {other: 1}; op = operation;",
          {"K"}, {"K"}, set(), False)
    check("已知别名先改写后重赋未知仍覆盖",
          "var op = operation; op.params = {other: 1}; op = getOperation();",
          {"K"}, {"other"}, set(), False)
    check("无初始化后动态赋值括号 params 整体改写未知",
          "var op; op = getOperation(); op['params'] = {other: 1};",
          {"K"}, set(), set(), True)
    check("无初始化复制后动态赋值链式改写未知",
          "var op; var op2 = op; op = getOperation(); op2.params = {other: 1};",
          {"K"}, set(), set(), True)
    check("括号链式动态别名整体改写未知",
          "var op = (getOperation()); var op2 = (op); op2.params = {other: 1};",
          {"K"}, set(), set(), True)
    check("无初始化声明不重置已建立别名",
          "var op = operation; var op; op.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("无关对象 params 不污染",
          "var other = {}; other.params = {X: 1};",
          {"K"}, {"K"}, set(), False)
    check("括号化 IIFE 整体覆盖",
          "(function(){ operation.params = {other: 1}; })();",
          {"K"}, {"other"}, set(), False)
    check("箭头 IIFE 整体覆盖",
          "(() => { operation.params = {other: 1}; })();",
          {"K"}, {"other"}, set(), False)
    check("别名保存整体未知",
          "var p = operation.params; delete p.K;",
          {"K"}, set(), set(), True)
    check("确定整体覆盖清掉旧未知",
          "var q; q = pick(); q.params = {Z: 1}; operation.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("条件覆盖后条件分支不恢复确定缺失",
          "operation.params = {other: 1}; "
          "if (window.flag) { operation.params = {Q: 1}; }",
          {"K"}, set(), {"Q", "other"}, False)
    check("未知接收者被后续确定覆盖",
          "var q; q = pick(); q.params = {Z: 1}; "
          "var r = operation; r.params = {other: 1};",
          {"K"}, {"other"}, set(), False)
    check("条件分支可能恢复才未知",
          "operation.params = {other: 1}; "
          "if (window.flag) { operation.params = {K: 1}; }",
          {"K"}, set(), {"K", "other"}, False)
    check("固定键追加恢复确定性",
          "operation.params = {other: 1}; operation.params.K = 1;",
          {"S"}, {"K", "other"}, set(), False)

    if failures:
        return failures
    print("[ok]  beforeload_effective_keys 解析面：整体覆盖／追加／Ext.apply 方向／顺序／"
          "条件与动态未知／注释字符串与嵌套函数边界")
    return []

def _dump(obj, path):
    """按设计器格式（缩进 1、CRLF）写一份 `.xwl` 夹具；父目录自动建。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(xwl.dumps_designer(obj, 1, CRLF))

def _store(iid, url):
    """造一个最小 `store` 节点（`configs.itemId` ＋ `url`）。"""
    return {"configs": {"itemId": iid, "url": url}, "type": "store",
            "expanded": False, "children": []}

_DEPENDENCY_CARRIER_OK = ('{"children":[{"type":"dataprovider","configs":'
                   '{"itemId":"dp","sql":"select * from t where a={?p?}"}}]}')

def _dependency_project(tmp, case):
    r = os.path.join(tmp, "dependency_cases", case)
    m = os.path.join(r, "modules")
    os.makedirs(m, exist_ok=True)
    return r, m

def _write_dependency_var(r, body=None):
    vp = os.path.join(r, "wb", "system", "var.json")
    os.makedirs(os.path.dirname(vp), exist_ok=True)
    if body is not None:
        with open(vp, "w", encoding="utf-8", newline="") as f:
            f.write(body)
    return vp

def _write_dependency_carrier(m, body=_DEPENDENCY_CARRIER_OK):
    p = os.path.join(m, "demo", "carrier.xwl")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(body)
    return p

def _make_dependency_page(m, *, provide=True, extra=()):
    s1 = _store("s1", "m?xwl=demo/carrier")
    if provide:
        s1["configs"]["params"] = "{p:1}"
    _dump({"title": "p", "children": [s1] + list(extra)},
          os.path.join(m, "demo", "page.xwl"))
    return os.path.join(m, "demo", "page.xwl")

def _run_dependency_params(page, m, strict=False, upstream=False):
    return _run(xwl.cmd_params, file=page, module_root=m, controls=None,
                list_fields=False, strict=strict, upstream=upstream)

def _dependency_var_cases(tmp):
    """dependency_read_completeness 可选资源面：`var.json` 三分 ＋ `sqlrefs` 同源（放在 `params_paths` 块）。

    三分：未发现（可选资源缺席 ⇒ **不算失败**）／合法（含空字典）／存在但读不出或结构不合（**失败**）。
    返回失败文案列表（空 = 通过）；通过时单独打一行 `[ok]`。
    """
    fail: list = []
    r, m = _dependency_project(tmp, "var_kinds")
    page = _make_dependency_page(m)
    _write_dependency_carrier(m)

    # ① 未发现 ⇒ 用内置兜底、不算失败（rc=0，且不出现「读依赖失败」）
    rc, out = _run_dependency_params(page, m)
    if rc != 0 or "读依赖失败" in out:
        fail.append("dependency_read_completeness：未发现 var.json 不应算失败（应 rc=0），实得 %s\n%s" % (rc, out))
    # ② 合法空字典 ⇒ 正常
    _write_dependency_var(r, "{}")
    rc, out = _run_dependency_params(page, m)
    if rc != 0 or "读依赖失败" in out:
        fail.append("dependency_read_completeness：var.json 合法空字典不应算失败（应 rc=0），实得 %s\n%s" % (rc, out))
    # ③ 坏 JSON ⇒ 默认/strict 均 rc=2 且点名
    _write_dependency_var(r, "{ not json")
    for _strict in (False, True):
        rc, out = _run_dependency_params(page, m, strict=_strict)
        if rc != 2:
            fail.append("dependency_read_completeness：var.json 坏 JSON（strict=%s）应 rc=2，实得 %s\n%s"
                        % (_strict, rc, out))
        if "读依赖失败" not in out:
            fail.append("dependency_read_completeness：var.json 坏 JSON（strict=%s）未点名读失败：\n%s" % (_strict, out))
    # ④ 结构不合（顶层非对象）⇒ rc=2 且点名
    _write_dependency_var(r, "[]")
    rc, out = _run_dependency_params(page, m)
    if rc != 2 or "读依赖失败" not in out:
        fail.append("dependency_read_completeness：var.json 结构不合（顶层非对象）应 rc=2 且点名，实得 %s\n%s" % (rc, out))

    # ⑤ strict「var 读失败 ＋ 已确认缺参」⇒ rc=1 并同时列读取失败；默认档仅有缺参时读失败才升 2
    r, m = _dependency_project(tmp, "var_bad_miss")
    page = _make_dependency_page(m, provide=False)
    _write_dependency_carrier(m)
    _write_dependency_var(r, "{ not json")
    rc1, out1 = _run_dependency_params(page, m, strict=True)
    if rc1 != 1:
        fail.append("dependency_read_completeness：strict「var 读失败＋已确认缺参」应 rc=1，实得 %s\n%s" % (rc1, out1))
    if "读依赖失败" not in out1:
        fail.append("dependency_read_completeness：strict 缺参时未同时列出 var 读取失败：\n%s" % out1)
    rc0, out0 = _run_dependency_params(page, m)
    if rc0 != 2:
        fail.append("dependency_read_completeness：默认档「var 读失败＋仅缺参」应 rc=2（读失败本身升级），实得 %s\n%s"
                    % (rc0, out0))

    # ⑥ 无 needed 的**早返**路径：坏 var ⇒ default/strict 均 rc=2 并点名；无 var ⇒ rc=0（未发现不算失败）
    #    （复核退回项：早返曾只合并 carrier/反查失败、漏 `_pref_fail`）
    r, m = _dependency_project(tmp, "noneed_var")
    _dump({"title": "p", "children": [{"configs": {"itemId": "btn"}, "type": "button",
                                       "expanded": False, "children": []}]},
          os.path.join(m, "demo", "empty.xwl"))
    page = os.path.join(m, "demo", "empty.xwl")
    rc, out = _run_dependency_params(page, m)
    if rc != 0 or "读依赖失败" in out:
        fail.append("dependency_read_completeness 早返：无 needed＋无 var.json 应 rc=0（未发现不算失败），实得 %s\n%s"
                    % (rc, out))
    _write_dependency_var(r, "{ not json")
    for _strict in (False, True):
        rc, out = _run_dependency_params(page, m, strict=_strict)
        if rc != 2:
            fail.append("dependency_read_completeness 早返：无 needed＋var.json 坏（strict=%s）应 rc=2，实得 %s\n%s"
                        % (_strict, rc, out))
        if "读依赖失败" not in out:
            fail.append("dependency_read_completeness 早返：无 needed＋var.json 坏（strict=%s）未点名读失败：\n%s"
                        % (_strict, out))

    # ⑦ `sqlrefs` 的 `var.json` 同源：未发现 ⇒ rc=0；坏 ⇒ rc=2 且点名
    r, m = _dependency_project(tmp, "sqlrefs_var")
    carrier = _write_dependency_carrier(m)
    rc, out = _run(xwl.cmd_sqlrefs, file=carrier)
    if rc != 0:
        fail.append("dependency_read_completeness：sqlrefs 未发现 var.json 应 rc=0，实得 %s\n%s" % (rc, out))
    _note = ("[note] 本检查仅作文件内静态供给集合核对；不证明供给调用必经执行、消费前时序、"
             "分支或跨 module 生命周期有效。")
    if out.splitlines().count(_note) != 1:
        fail.append("dependency_read_completeness：sqlrefs 未发现 var.json 时证明边界 note 不是恰一次：\n%s" % out)
    _write_dependency_var(r, "{ not json")
    rc, out = _run(xwl.cmd_sqlrefs, file=carrier)
    if rc != 2 or "读依赖失败" not in out:
        fail.append("dependency_read_completeness：sqlrefs 的 var.json 坏 JSON 应 rc=2 且点名，实得 %s\n%s" % (rc, out))
    if out.splitlines().count(_note) != 1:
        fail.append("dependency_read_completeness：sqlrefs 依赖读失败时证明边界 note 不是恰一次：\n%s" % out)
    _lines = out.splitlines()
    if _note in _lines:
        _pos = _lines.index(_note)
        if _pos + 1 >= len(_lines) or not _lines[_pos + 1].startswith("=== 结果:"):
            fail.append("dependency_read_completeness：sqlrefs 依赖读失败时证明边界 note 不在统一结果行之前：\n%s" % out)

    if fail:
        return fail
    print("[ok]  dependency_read_completeness 可选资源面：var.json 三分（未发现不算失败/空字典正常/坏或结构不合失败）"
          "＋ sqlrefs 同源；default/strict 与「同时有已确认缺参」组合按码值解释")
    return []

def _dependency_upstream_matrix_cases(tmp):
    """`params --upstream` 五类场景的默认/strict rc 矩阵。"""
    fail: list = []
    cases = (
        ("normal", True, False, False, (0, 0)),
        ("confirmed_content_issue", False, False, False, (0, 1)),
        ("read_failure_only", True, True, False, (2, 2)),
        ("read_failure_and_content", False, True, False, (2, 1)),
        ("unknown_only", False, False, True, (0, 2)),
    )
    no_need_carrier = ('{"children":[{"type":"dataprovider","configs":'
                       '{"itemId":"dp","sql":"select 1 from dual"}}]}')
    for name, provide, reads_bad, unknown, expected in cases:
        r, m = _dependency_project(tmp, "upstream_matrix_" + name)
        extra = []
        if unknown:
            extra.append({
                "type": "button", "configs": {"itemId": "dyn"},
                "expanded": False, "children": [],
                "events": {"click": "Wb.request({url:dynUrl, params:{p:1}});"},
            })
        page = _make_dependency_page(m, provide=provide, extra=extra)
        _write_dependency_carrier(m, no_need_carrier if name == "read_failure_only"
                           else _DEPENDENCY_CARRIER_OK)
        if reads_bad:
            with open(os.path.join(m, "bad_caller.xwl"), "w",
                      encoding="utf-8", newline="") as f:
                f.write("{ broken caller")
        actual = tuple(_run_dependency_params(page, m, strict=strict, upstream=True)[0]
                       for strict in (False, True))
        if actual != expected:
            fail.append("upstream 五类矩阵 %s 默认/strict 应 %r，实得 %r"
                        % (name, expected, actual))
    if fail:
        return fail
    print("[ok]  params --upstream 默认/strict rc 矩阵五类齐全")
    return []

_REGISTRY_SINGLE_LOAD_FIXTURE = [
    {"id": "onlyinreg", "general": {"type": "Ext.form.field.text"},
     "configs": {"normalName": "x", "itemId": {"type": "str"}}},
    {"id": "onlynormal", "configs": {"normalName": "y"}},
]

def _write_registry_fixture(ctrl, body):
    with open(ctrl, "w", encoding="utf-8", newline="") as f:
        f.write(body)

def _run_params_registry_single_load(ctrl, page, **kw):
    kw.setdefault("module_root", None)
    kw.setdefault("list_fields", False)
    kw.setdefault("upstream", False)
    kw.setdefault("strict", False)
    return _run(xwl.cmd_params, file=page, controls=ctrl, **kw)

def _params_registry_single_load_cases(tmp):
    """registry_single_load 的 `params` 面（挂 `params_paths`）：一次上下文只解析 1 次＋坏注册表可见降级＋union 生效。"""
    fail: list = []
    r = os.path.join(tmp, "av03params")
    ctrl = os.path.join(r, "wb", "system", "controls.json")
    page = os.path.join(r, "wb", "modules", "page.xwl")
    os.makedirs(os.path.dirname(ctrl), exist_ok=True)
    os.makedirs(os.path.dirname(page), exist_ok=True)
    _dump({"title": "t", "children": [{"type": "panel", "configs": {"itemId": "p"}}]}, page)

    # ① 正常注册表：rc=0、解析 1 次、来源行带路径
    _write_registry_fixture(ctrl, json.dumps(_REGISTRY_SINGLE_LOAD_FIXTURE, ensure_ascii=False))
    n0 = xwl._REG_LOADS
    rc, out = _run_params_registry_single_load(ctrl, page)
    if rc != 0 or xwl._REG_LOADS - n0 != 1:
        fail.append("registry_single_load(params)：正常注册表应 rc=0 且解析 1 次，实得 rc=%s n=%d\n%s"
                    % (rc, xwl._REG_LOADS - n0, out))
    if "控件注册表:" not in out or "读注册表失败" in out:
        fail.append("registry_single_load(params)：正常注册表下来源行/失败提示不对：\n%s" % out)

    # ② 坏注册表：rc 保持改前基线 0、解析 1 次、**可见「不可用＋据已降级」**
    _write_registry_fixture(ctrl, "{ not json")
    n0 = xwl._REG_LOADS
    rc, out = _run_params_registry_single_load(ctrl, page)
    if rc != 0 or xwl._REG_LOADS - n0 != 1:
        fail.append("registry_single_load(params)：坏注册表应保持 rc=0（改前基线）且解析 1 次，实得 rc=%s n=%d\n%s"
                    % (rc, xwl._REG_LOADS - n0, out))
    for k in ("[warn] 读注册表失败：", "已回退内置兜底"):
        if k not in out:
            fail.append("registry_single_load(params)：坏注册表缺少降级说明 %r：\n%s" % (k, out))

    # ③ `--list-fields` 也走同一事实源：注册表里的类型出现在字段清单、解析 1 次
    _write_registry_fixture(ctrl, json.dumps(_REGISTRY_SINGLE_LOAD_FIXTURE, ensure_ascii=False))
    n0 = xwl._REG_LOADS
    rc, out = _run_params_registry_single_load(ctrl, page, list_fields=True)
    if rc != 0 or xwl._REG_LOADS - n0 != 1:
        fail.append("registry_single_load(params)：--list-fields 应 rc=0 且解析 1 次，实得 rc=%s n=%d\n%s"
                    % (rc, xwl._REG_LOADS - n0, out))
    if "onlyinreg" not in out:
        fail.append("registry_single_load(params)：--list-fields 未并入注册表类型（onlyinreg）：\n%s" % out)

    if fail:
        return fail
    print("[ok]  registry_single_load(params) 注册表一次加载：正常/坏注册表均解析 1 次、坏注册表 rc 保持 0"
          " 且可见「不可用＋已回退内置兜底」、--list-fields 共用同一事实源")
    return []


def _check_param_binding_and_list_fields(tmp):
    """1.9.2 list_fields_degradation/grid_store_association/js_reference_filter/requestag_fixed_url 的定向可失败判据。"""
    fail = []
    root = os.path.join(tmp, "parameter_binding")
    os.makedirs(root, exist_ok=True)

    def _run_both(**kw):
        out = io.StringIO()
        err = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = xwl.cmd_params(type("NS", (), kw)())
        return rc, out.getvalue(), err.getvalue()

    ctrl = os.path.join(root, "controls.json")
    with open(ctrl, "w", encoding="utf-8", newline="") as fh:
        fh.write("{ not json")
    before_loads = xwl._REG_LOADS
    rc, out, err = _run_both(file=None, module_root=None, controls=ctrl,
                             list_fields=True, upstream=False, strict=False)
    if rc != 0 or xwl._REG_LOADS - before_loads != 1:
        fail.append("list_fields_degradation --list-fields 坏 --controls 应 rc=0 且单次读取，实得 rc=%r n=%d"
                    % (rc, xwl._REG_LOADS - before_loads))
    if "[warn] 读注册表失败：" not in err or "已回退内置兜底" not in err:
        fail.append("list_fields_degradation --list-fields 坏 --controls 必须在 stderr 可见降级说明，"
                    "stdout=%r stderr=%r" % (out, err))
    missing = os.path.join(root, "missing-controls.json")
    before_loads = xwl._REG_LOADS
    rc, out, err = _run_both(file=None, module_root=None, controls=missing,
                             list_fields=True, upstream=False, strict=False)
    if rc != 0 or xwl._REG_LOADS - before_loads != 0:
        fail.append("list_fields_degradation --list-fields 缺失 --controls 应 rc=0 且不重复读，实得 rc=%r n=%d"
                    % (rc, xwl._REG_LOADS - before_loads))
    if "[warn] 读注册表失败：" not in err:
        fail.append("list_fields_degradation --list-fields 缺失 --controls 必须在 stderr 可见降级说明")
    rc, out, err = _run_both(file=None, module_root=None, controls=None,
                             list_fields=True, upstream=False, strict=False)
    if rc != 0 or "读注册表失败" in out or "读注册表失败" in err:
        fail.append("list_fields_degradation --list-fields 未指定 controls 不应报失败降级")

    # js_reference_filter：三处入口共用同一提取器，字符串/模板字面量与注释不是引用。
    ref_cases = {
        "普通单引号字符串": ("var s='app.tbar';", []),
        "普通双引号字符串": ('var s="app.tbar";', []),
        "纯模板文字": ("var s=`app.tbar`;", []),
        "点号": ("app.tbar;", ["tbar"]),
        "get": ("app.get('tbar');", ["tbar"]),
        "方括号单引号": ("app['tbar'];", ["tbar"]),
        "方括号双引号": ('app["tbar"];', ["tbar"]),
    }
    for label, (expr, expected) in ref_cases.items():
        got = xwl._app_refs_in(expr)
        if got != expected:
            fail.append("js_reference_filter %s 的 app 引用应为 %r，实得 %r" %
                        (label, expected, got))

    def _dump(path, obj):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(xwl.dumps_designer(obj, 1, CRLF))

    module_root = os.path.join(root, "modules")
    carrier = os.path.join(module_root, "demo", "carrier.xwl")
    _dump(carrier, {"children": [
        {"type": "dataprovider", "configs": {
            "itemId": "dp", "sql": "select * from t where kw={?kw?}"},
         "expanded": False, "children": []}
    ]})

    def _grid_store(grid_item="g1", stores=None, event=None, direct=True):
        store = {"type": "store", "configs": {
            "itemId": "store", "url": "m?xwl=demo/carrier"},
                 "expanded": False, "children": []}
        stores = [store] if stores is None else stores
        if direct:
            grid_children = stores + [
                {"type": "toolbar", "configs": {"itemId": "tbar"},
                 "expanded": False, "children": [
                     {"type": "text", "configs": {"itemId": "kw"},
                      "expanded": False, "children": []}
                 ]}
            ]
        else:
            grid_children = [{
                "type": "panel", "configs": {"itemId": "holder"},
                "expanded": False, "children": stores,
            }]
        return {
            "hidden": False,
            "children": [
                {"type": "viewport", "configs": {"itemId": "viewport"},
                 "expanded": False, "children": [
                     {"type": "grid", "configs": {"itemId": grid_item},
                      "expanded": False, "children": grid_children},
                     {"type": "button", "configs": {"itemId": "query"},
                      "expanded": False, "children": [], "events": {"click": event}},
                 ]},
            ],
            "roles": {},
            "title": "t",
            "iconCls": "",
            "inframe": False,
            "pageLink": "",
        }

    page = os.path.join(module_root, "demo", "page.xwl")
    _dump(page, _grid_store(
        event="app.g1.store.load({ out: app.tbar });"))
    rc, out = _run(xwl.cmd_params, file=page, module_root=module_root, controls=None,
                   list_fields=False, upstream=False, strict=True)
    if rc != 0 or "请求:" not in out or "供给键 ['kw']" not in out:
        fail.append("grid_store_association 唯一 grid→直接 store 槽位 strict 应关联请求并供给 kw，rc=%r\n%s"
                    % (rc, out))

    two_grids = _grid_store(event="app.g1.store.load({ out: app.tbar });")
    two_grids["children"][0]["children"].append({
        "type": "grid", "configs": {"itemId": "g1"},
        "expanded": False,
        "children": [{
            "type": "store", "configs": {
                "itemId": "store", "url": "m?xwl=demo/carrier"},
            "expanded": False, "children": []
        }],
    })
    page = os.path.join(module_root, "demo", "page_ambiguous_grid.xwl")
    _dump(page, two_grids)
    rc, out = _run(xwl.cmd_params, file=page, module_root=module_root, controls=None,
                   list_fields=False, upstream=False, strict=True)
    if rc != 2 or "未核对" not in out:
        fail.append("grid_store_association grid 注册键歧义必须 strict rc=2 且未核对，实得 rc=%r\n%s"
                    % (rc, out))

    multiple = [_grid_store()["children"][0]["children"][0],
                {"type": "store", "configs": {
                    "itemId": "store2", "url": "m?xwl=demo/carrier"},
                 "expanded": False, "children": []}]
    page = os.path.join(module_root, "demo", "page_multi_store.xwl")
    _dump(page, _grid_store(
        stores=multiple, event="app.g1.store.load({ out: app.tbar });"))
    rc, out = _run(xwl.cmd_params, file=page, module_root=module_root, controls=None,
                   list_fields=False, upstream=False, strict=True)
    if rc != 2 or "未核对" not in out:
        fail.append("grid_store_association grid 多 store 必须 strict rc=2 且未核对，实得 rc=%r\n%s"
                    % (rc, out))

    page = os.path.join(module_root, "demo", "page_nonslot.xwl")
    _dump(page, _grid_store(
        direct=False, event="app.g1.store.load({ out: app.tbar });"))
    rc, out = _run(xwl.cmd_params, file=page, module_root=module_root, controls=None,
                   list_fields=False, upstream=False, strict=True)
    if rc != 2 or "未核对" not in out:
        fail.append("grid_store_association store 非 grid 直接槽位必须 strict rc=2 且未核对，实得 rc=%r\n%s"
                    % (rc, out))

    if fail:
        return fail
    print("[ok]  list_fields_degradation/grid_store_association/js_reference_filter/requestag_fixed_url：list-fields 降级可见且单次读取、"
          "grid→store 唯一正例与歧义/多 store/非槽位负例、JS 真假引用共享提取器")
    return []


def _paths_json_cases(tmp):
    """UX03 `paths --json` 机器可读输出契约（字段完整/唯一与重名 at_path/空字段仍合法 JSON）。"""
    fail = []
    long_script = "x" * 130
    obj = {"title": "json页", "children": [
        {"type": "dataprovider", "configs": {"itemId": "dp1", "sql": "select * from T",
                                             "totalSql": "select count(*) from T"}, "children": []},
        {"type": "panel", "configs": {"itemId": "p1", "serverScript": "var a=1;\nvar b=2;"},
         "children": []},
        {"type": "store", "configs": {"itemId": "dup", "url": "m?xwl=demo/a"}, "children": []},
        {"type": "store", "configs": {"itemId": "dup", "url": "m?xwl=demo/b"}, "children": []},
        {"type": "store", "configs": {"url": "m?xwl=demo/c"}, "children": []},
        {"type": "panel", "configs": {"itemId": "ln", "serverScript": long_script}, "children": []},
    ]}
    p = os.path.join(tmp, "paths_json.xwl")
    with open(p, "w", encoding="utf-8", newline="") as fh:
        fh.write(xwl.dumps_designer(obj, 1, CRLF))
    rc, out, err = _run_cli(["paths", p, "--json"])
    if rc != 0:
        fail.append("paths --json rc=%s（应 0）：%s" % (rc, _cli_text(out, err)))
        return fail
    try:
        payload = json.loads(out)
    except Exception as exc:  # noqa: BLE001
        fail.append("paths --json 输出不是合法 JSON：%s\n%s" % (exc, out))
        return fail
    if not isinstance(payload, dict) or set(payload) != {"file", "items"}:
        fail.append("paths --json 顶层字段集合应为 file/items，实得 %r" % (sorted(payload) if isinstance(payload, dict) else type(payload).__name__,))
        return fail
    if payload.get("file") != p:
        fail.append("paths --json 的 file 不等于 args.file：%r" % (payload.get("file"),))
    items = payload.get("items")
    if not isinstance(items, list):
        fail.append("paths --json 的 items 不是数组")
        return fail
    want_keys = {"field", "type", "itemId", "length", "raw_path", "at_path", "dup_count", "preview"}
    for it in items:
        if not isinstance(it, dict) or set(it) != want_keys:
            fail.append("paths --json item 字段集合不符：%r" % (sorted(it) if isinstance(it, dict) else it,))
            break
    if len(items) != 7:
        fail.append("paths --json items 条数应为 7，实得 %d" % len(items))

    def _find(field, item_id, url=None):
        for it in items:
            if it.get("field") == field and it.get("itemId") == item_id:
                if url is None or any(seg == url for seg in it.get("raw_path") or []):
                    return it
        return None

    sql_item = _find("sql", "dp1")
    if sql_item is None:
        fail.append("paths --json 缺 dp1.sql 项")
    else:
        if sql_item.get("type") != "dataprovider":
            fail.append("dp1.sql 的 type 应为 dataprovider：%r" % sql_item.get("type"))
        if sql_item.get("length") != len("select * from T"):
            fail.append("dp1.sql length 不符：%r" % sql_item.get("length"))
        if sql_item.get("raw_path") != ["children", 0, "configs", "sql"]:
            fail.append("dp1.sql raw_path 未含 configs 层：%r" % (sql_item.get("raw_path"),))
        if sql_item.get("at_path") != ["@dp1", "configs", "sql"]:
            fail.append("dp1.sql at_path 不符：%r" % (sql_item.get("at_path"),))
        if sql_item.get("dup_count") != 1:
            fail.append("dp1.sql dup_count 应为 1：%r" % sql_item.get("dup_count"))
        if sql_item.get("preview") != xwl._path_preview_body("select * from T", len("select * from T")):
            fail.append("dp1.sql preview 未复用 _path_preview_body")
    for it in [x for x in items if x.get("itemId") == "dup"]:
        if it.get("dup_count") != 2 or it.get("at_path") is not None:
            fail.append("重名 itemId=dup 的 dup_count/at_path 不符：%r" % (it,))
    noid = [x for x in items if x.get("itemId") is None]
    if len(noid) != 1:
        fail.append("无 itemId 节点应产生 1 项 itemId=null，实得 %d" % len(noid))
    else:
        it = noid[0]
        if it.get("field") != "url" or it.get("at_path") is not None or it.get("dup_count") != 0:
            fail.append("无 itemId 项的 field/at_path/dup_count 不符：%r" % (it,))
        if it.get("raw_path") != ["children", 4, "configs", "url"]:
            fail.append("无 itemId 项 raw_path 不符：%r" % (it.get("raw_path"),))
    ln_item = _find("serverScript", "ln")
    if ln_item is None:
        fail.append("paths --json 缺 ln.serverScript 项")
    else:
        if ln_item.get("length") != 130:
            fail.append("ln.serverScript length 应为 130：%r" % ln_item.get("length"))
        if ln_item.get("preview") != xwl._path_preview_body(long_script, 130):
            fail.append("ln.serverScript preview 截断口径不符")
        if "…（共 130 字符）" not in (ln_item.get("preview") or ""):
            fail.append("ln.serverScript preview 未显示截断标记：%r" % ln_item.get("preview"))

    empty = os.path.join(tmp, "paths_json_empty.xwl")
    with open(empty, "w", encoding="utf-8", newline="") as fh:
        fh.write(xwl.dumps_designer({"title": "空", "children": []}, 1, CRLF))
    rc_e, out_e, err_e = _run_cli(["paths", empty, "--json"])
    if rc_e != 1:
        fail.append("空字段 paths --json rc=%s（应 1）：%s" % (rc_e, _cli_text(out_e, err_e)))
    try:
        payload_e = json.loads(out_e)
        if payload_e != {"file": empty, "items": []}:
            fail.append("空字段 paths --json 输出不符：%r" % (payload_e,))
    except Exception as exc:  # noqa: BLE001
        fail.append("空字段 paths --json 不是合法 JSON：%s\n%s" % (exc, out_e))
    rc_t, out_t, err_t = _run_cli(["paths", empty])
    if rc_t != 1 or "没有 sql / totalSql / serverScript / url 字段" not in out_t:
        fail.append("默认文本输出未保持不变（空字段 rc=%s）：%s" % (rc_t, _cli_text(out_t, err_t)))
    rc_d, out_d, err_d = _run_cli(["paths", p])
    if rc_d != 0 or "原路径 :" not in out_d or out_d.lstrip().startswith("{"):
        fail.append("paths 默认文本输出回归（rc=%s）：%s" % (rc_d, _cli_text(out_d, err_d)))
    src = open(os.path.join(SKILL_ROOT, "scripts", "xwl.py"), encoding="utf-8").read()
    cp_body = src.split("def cmd_paths(")[1].split("\ndef ")[0]
    if "_iter_controls(" not in cp_body:
        fail.append("_iter_controls( 不在 cmd_paths 函数体内（同源断言被破坏）")
    if not fail:
        print("[ok]  paths --json：字段完整、唯一/重名 at_path、itemId=null、preview 截断复用、空字段合法 JSON + rc=1、文本输出不变")
    return fail

