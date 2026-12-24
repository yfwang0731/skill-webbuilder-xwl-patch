# -*- coding: utf-8 -*-
"""params_paths 自检块薄入口。"""
from __future__ import annotations

import json
import os

from tests.support.runtime import (
    SKILL_ROOT,
)
from wb_xwl import check as wb_check
from wb_xwl import codec as wb_codec
from wb_xwl import controls as wb_controls
from wb_xwl import js as wb_js
from wb_xwl import requests_xwl as wb_requests_xwl
from wb_xwl import sqlrefs as wb_sqlrefs
from wb_xwl import tree as wb_tree
from tests.selftest_suites.params_paths_binding import (
    _FIELD_FALLBACK_EXPECT,
    _check_param_binding_and_list_fields,
    _dependency_upstream_matrix_cases,
    _dependency_var_cases,
    _params_registry_single_load_cases,
    _paths_json_cases,
)
from tests.selftest_suites.params_paths_parsers import _beforeload_parser_cases, _request_identity_parser_cases, _xwl_string_control_cases

def _check_params_paths(tmp, node, failures, write) -> None:
    """params 两条通路 + 注释剔除与多容器 out（第 8~10 组）"""

    # ---- 8. params：两条通路的识别（out / params） ----
    FIELD = wb_controls.field_types(None)
    js_out = "app.grid1.store.load({ out: app.tbar });"
    js_gv = "app.grid1.store.load({ params: Wb.getValue(app.tbar) });"
    js_obj = "app.grid1.store.load({ params: { cId: rec.data.MR_ID, sql: 'a,b:c', nested: {x: 1} } });"
    js_both = "Wb.request({ url: 'm?xwl=demo/x', out: app.editWin, params: { a: 1 }, success: fn });"
    tr_out = wb_requests_xwl.find_transfers(js_out, FIELD)
    tr_gv = wb_requests_xwl.find_transfers(js_gv, FIELD)
    tr_obj = wb_requests_xwl.find_transfers(js_obj, FIELD)
    tr_both = wb_requests_xwl.find_transfers(js_both, FIELD)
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
            wb_requests_xwl.read_expr(js_both, js_both.index("out:") + 4).strip() == "app.editWin",
    }.items():
        if cond:
            print(f"[ok]  {name}")
        else:
            failures.append(
                f"{name} 失败（out={tr_out} gv={tr_gv} obj={tr_obj} both={tr_both}）")

    # ---- 9–10. 注释剔除 / 多容器 out / 剔注释不粘连 ----
    for name, cond in {
        "行注释里的 out 不被误判":
            [t[1] for t in wb_requests_xwl.find_transfers(
                "// g.load({ out: app.tbar });\ng.load({ out: app.tbar2 });", FIELD)] == [["tbar2"]],
        "块注释里的 params 不被误判":
            [t[2] for t in wb_requests_xwl.find_transfers(
                "/* params: { a: 1 } */\ng.load({ params: { b: 2 } });", FIELD)] == [["b"]],
        "字符串里的 // 不被当注释":
            [t[2] for t in wb_requests_xwl.find_transfers(
                "g.load({ params: { u: 'http://x/y' } });", FIELD)] == [["u"]],
        "多容器 out: [app.a, app.b]":
            [t[1] for t in wb_requests_xwl.find_transfers("g.load({ out: [app.a, app.b] });", FIELD)] == [["a", "b"]],
        "剔注释不粘连代码":
            wb_js.strip_js_comments("var a = 1; // c\nvar b = 2;") == "var a = 1; \nvar b = 2;",
        # ---- 以下 4 条是「**判据依据**」断言：守的是"判据本身对不对"，不是"行为有没有变" ----
        # 起因：本仓每版都有自检，但自检长期只覆盖"行为一致性" ⇒ 一个**从第一版就存在**的判据错误
        # （`field_types` 只取注册表）能活到 1.3.x 才被撞出来。这几条断言的就是那类错误。
        # ⚠️ 期望用**手写**清单 `_FIELD_FALLBACK_EXPECT`（**不再**由 `xwl._FIELD_FALLBACK` 自己拼出）：
        #   否则兜底清单被清空 / 砍短时谓词恒真、退化无感（定点实测）。
        "field_types = 注册表 ∪ 内置兜底（兜底为**手写**期望，不是二选一、也不是自比）":
            (set(_FIELD_FALLBACK_EXPECT) | {"onlyinreg"}) <= set(wb_controls.field_types(
                write("k21-controls.json", json.dumps(
                    {"n": {"id": "onlyinreg", "general": {"type": "Ext.form.field.text"}}},
                    ensure_ascii=False)))),
        "strip_sql_type_prefix：类型前缀剥 / DATETIME 不剥 / 原名命中不剥 / 纯数字不剥":
            (wb_sqlrefs.strip_sql_type_prefix("timestamp.endDate", set()) == "endDate"
             and wb_sqlrefs.strip_sql_type_prefix("TIMESTAMP.a", set()) == "a"
             and wb_sqlrefs.strip_sql_type_prefix("DATETIME.start", set()) == "DATETIME.start"
             and wb_sqlrefs.strip_sql_type_prefix("datetime.start", {"datetime.start"}) == "datetime.start"
             and wb_sqlrefs.strip_sql_type_prefix("123.a", set()) == "123.a"),
        "equivalent 能区分 1 / 1.0 / true 与**键序**（Python 的 `==` 不能）":
            (not wb_codec.equivalent({"a": 1}, {"a": 1.0})
             and not wb_codec.equivalent({"a": 1}, {"a": True})
             and not wb_codec.equivalent({"a": 1, "b": 2}, {"b": 2, "a": 1})
             and not wb_codec.equivalent({"x": -0.0}, {"x": 0})
             and wb_codec.equivalent({"a": 1}, {"a": 1})),
        "bare_nul_in_strings：只数字符串里的裸 NUL，转义写法不算":
            (wb_check.bare_nul_in_strings('{"x":"a' + chr(0) + 'b"}') == 1
             and wb_check.bare_nul_in_strings('{"x":"a\\u0000b"}') == 0),
    }.items():
        if cond:
            print(f"[ok]  {name}")
        else:
            failures.append(f"{name} 失败")

    # ---- 判据依据续：`sys.` 前缀的来源与两个入口的寻址同源 ----
    # 起因：`sys.` 曾硬编码（工程自定义命名空间不认）；`paths` 曾按"能嵌套的整棵树"遍历，
    #   会给出 `patch` 的 `@itemId` 解不开的路径 —— 两个入口必须用**同一套**寻址语义。
    _insp_src = open(os.path.join(SKILL_ROOT, "scripts", "wb_xwl", "inspect_fields.py"), encoding="utf-8").read()
    _tree_src = open(os.path.join(SKILL_ROOT, "scripts", "wb_xwl", "tree.py"), encoding="utf-8").read()
    _cp_body = _insp_src.split("def cmd_paths(")[1].split("\ndef ")[0]
    _fa_body = _tree_src.split("def _find_all_by_itemid(")[1].split("\ndef ")[0]
    _k3wb = os.path.join(tmp, "k3proj", "src", "main", "webapp", "wb")
    os.makedirs(os.path.join(_k3wb, "system"), exist_ok=True)
    os.makedirs(os.path.join(_k3wb, "modules"), exist_ok=True)
    _k3pg = os.path.join(_k3wb, "modules", "p.xwl")
    with open(_k3pg, "w", encoding="utf-8") as _f:
        _f.write("{}")
    _k3base, _k3base_fail = wb_sqlrefs.builtin_prefixes(_k3pg)
    _varp = os.path.join(_k3wb, "system", "var.json")
    with open(_varp, "w", encoding="utf-8") as _f:
        json.dump({"sys": {}, "myapp": {}}, _f)
    _k3var, _k3var_fail = wb_sqlrefs.builtin_prefixes(_k3pg)
    with open(_varp, "w", encoding="utf-8") as _f:
        _f.write("{ not json")
    _k3bad, _k3bad_fail = wb_sqlrefs.builtin_prefixes(_k3pg)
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
            len(wb_tree._find_all_by_itemid(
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

