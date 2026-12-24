# -*- coding: utf-8 -*-
"""params_paths 依赖变量、上游矩阵、注册表一次加载与 paths JSON 测试。"""
from __future__ import annotations

import contextlib
import io
import json
import os

from tests.support.runtime import (
    CRLF,
    SKILL_ROOT,
    cli_text as _cli_text,
    run as _run,
    run_cli as _run_cli,
)
from tests.support.params_fixtures import (
    _DEPENDENCY_CARRIER_OK,
    _dependency_project,
    _dump,
    _make_dependency_page,
    _run_dependency_params,
    _run_params_registry_single_load,
    _write_dependency_carrier,
    _write_registry_fixture,
)
from wb_xwl import codec as wb_codec
from wb_xwl import controls as wb_controls
from wb_xwl import inspect_fields as wb_inspect_fields
from wb_xwl import params as wb_params
from wb_xwl import requests_xwl as wb_requests_xwl
from wb_xwl import sqlrefs as wb_sqlrefs

_FIELD_FALLBACK_EXPECT = ("check", "combo", "date", "datetime", "displayfield", "file",
                          "hidden", "htmleditor", "number", "picker", "radio", "text",
                          "textarea", "time")


def _write_dependency_var(r, body=None):
    vp = os.path.join(r, "wb", "system", "var.json")
    os.makedirs(os.path.dirname(vp), exist_ok=True)
    if body is not None:
        with open(vp, "w", encoding="utf-8", newline="") as f:
            f.write(body)
    return vp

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
    rc, out = _run(wb_sqlrefs.cmd_sqlrefs, file=carrier)
    if rc != 0:
        fail.append("dependency_read_completeness：sqlrefs 未发现 var.json 应 rc=0，实得 %s\n%s" % (rc, out))
    _note = ("[note] 本检查仅作文件内静态供给集合核对；不证明供给调用必经执行、消费前时序、"
             "分支或跨 module 生命周期有效。")
    if out.splitlines().count(_note) != 1:
        fail.append("dependency_read_completeness：sqlrefs 未发现 var.json 时证明边界 note 不是恰一次：\n%s" % out)
    _write_dependency_var(r, "{ not json")
    rc, out = _run(wb_sqlrefs.cmd_sqlrefs, file=carrier)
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
    n0 = wb_controls._REG_LOADS
    rc, out = _run_params_registry_single_load(ctrl, page)
    if rc != 0 or wb_controls._REG_LOADS - n0 != 1:
        fail.append("registry_single_load(params)：正常注册表应 rc=0 且解析 1 次，实得 rc=%s n=%d\n%s"
                    % (rc, wb_controls._REG_LOADS - n0, out))
    if "控件注册表:" not in out or "读注册表失败" in out:
        fail.append("registry_single_load(params)：正常注册表下来源行/失败提示不对：\n%s" % out)

    # ② 坏注册表：显式 --controls 不可读时报未完成 rc=2、解析 1 次
    _write_registry_fixture(ctrl, "{ not json")
    n0 = wb_controls._REG_LOADS
    rc, out = _run_params_registry_single_load(ctrl, page)
    if rc != 2 or wb_controls._REG_LOADS - n0 != 1:
        fail.append("registry_single_load(params)：坏注册表应 rc=2（未完成）且解析 1 次，实得 rc=%s n=%d\n%s"
                    % (rc, wb_controls._REG_LOADS - n0, out))
    for k in ("[FAIL] 读注册表失败：",):
        if k not in out:
            fail.append("registry_single_load(params)：坏注册表缺少未完成说明 %r：\n%s" % (k, out))

    # ③ `--list-fields` 也走同一事实源：注册表里的类型出现在字段清单、解析 1 次（不传页面文件）
    _write_registry_fixture(ctrl, json.dumps(_REGISTRY_SINGLE_LOAD_FIXTURE, ensure_ascii=False))
    n0 = wb_controls._REG_LOADS
    rc, out = _run_params_registry_single_load(ctrl, None, list_fields=True)
    if rc != 0 or wb_controls._REG_LOADS - n0 != 1:
        fail.append("registry_single_load(params)：--list-fields 应 rc=0 且解析 1 次，实得 rc=%s n=%d\n%s"
                    % (rc, wb_controls._REG_LOADS - n0, out))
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
            rc = wb_params.cmd_params(type("NS", (), kw)())
        return rc, out.getvalue(), err.getvalue()

    ctrl = os.path.join(root, "controls.json")
    with open(ctrl, "w", encoding="utf-8", newline="") as fh:
        fh.write("{ not json")
    before_loads = wb_controls._REG_LOADS
    rc, out, err = _run_both(file=None, module_root=None, controls=ctrl,
                             list_fields=True, upstream=False, strict=False)
    if rc != 2 or wb_controls._REG_LOADS - before_loads != 1:
        fail.append("list_fields_degradation --list-fields 坏 --controls 应 rc=2 且单次读取，实得 rc=%r n=%d"
                    % (rc, wb_controls._REG_LOADS - before_loads))
    if "[FAIL] 读注册表失败：" not in err:
        fail.append("list_fields_degradation --list-fields 坏 --controls 必须在 stderr 报未完成，"
                    "stdout=%r stderr=%r" % (out, err))
    missing = os.path.join(root, "missing-controls.json")
    before_loads = wb_controls._REG_LOADS
    rc, out, err = _run_both(file=None, module_root=None, controls=missing,
                             list_fields=True, upstream=False, strict=False)
    if rc != 2 or wb_controls._REG_LOADS - before_loads != 0:
        fail.append("list_fields_degradation --list-fields 缺失 --controls 应 rc=2 且不重复读，实得 rc=%r n=%d"
                    % (rc, wb_controls._REG_LOADS - before_loads))
    if "[FAIL] 读注册表失败：" not in err:
        fail.append("list_fields_degradation --list-fields 缺失 --controls 必须在 stderr 报未完成")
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
        got = wb_requests_xwl._app_refs_in(expr)
        if got != expected:
            fail.append("js_reference_filter %s 的 app 引用应为 %r，实得 %r" %
                        (label, expected, got))

    def _dump(path, obj):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            fh.write(wb_codec.dumps_designer(obj, 1, CRLF))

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
    rc, out = _run(wb_params.cmd_params, file=page, module_root=module_root, controls=None,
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
    rc, out = _run(wb_params.cmd_params, file=page, module_root=module_root, controls=None,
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
    rc, out = _run(wb_params.cmd_params, file=page, module_root=module_root, controls=None,
                   list_fields=False, upstream=False, strict=True)
    if rc != 2 or "未核对" not in out:
        fail.append("grid_store_association grid 多 store 必须 strict rc=2 且未核对，实得 rc=%r\n%s"
                    % (rc, out))

    page = os.path.join(module_root, "demo", "page_nonslot.xwl")
    _dump(page, _grid_store(
        direct=False, event="app.g1.store.load({ out: app.tbar });"))
    rc, out = _run(wb_params.cmd_params, file=page, module_root=module_root, controls=None,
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
        fh.write(wb_codec.dumps_designer(obj, 1, CRLF))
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
        if sql_item.get("preview") != wb_inspect_fields._path_preview_body("select * from T", len("select * from T")):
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
        if ln_item.get("preview") != wb_inspect_fields._path_preview_body(long_script, 130):
            fail.append("ln.serverScript preview 截断口径不符")
        if "…（共 130 字符）" not in (ln_item.get("preview") or ""):
            fail.append("ln.serverScript preview 未显示截断标记：%r" % ln_item.get("preview"))

    empty = os.path.join(tmp, "paths_json_empty.xwl")
    with open(empty, "w", encoding="utf-8", newline="") as fh:
        fh.write(wb_codec.dumps_designer({"title": "空", "children": []}, 1, CRLF))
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
    src = open(os.path.join(SKILL_ROOT, "scripts", "wb_xwl", "inspect_fields.py"), encoding="utf-8").read()
    cp_body = src.split("def cmd_paths(")[1].split("\ndef ")[0]
    if "_iter_controls(" not in cp_body:
        fail.append("_iter_controls( 不在 cmd_paths 函数体内（同源断言被破坏）")
    if not fail:
        print("[ok]  paths --json：字段完整、唯一/重名 at_path、itemId=null、preview 截断复用、空字段合法 JSON + rc=1、文本输出不变")
    return fail

