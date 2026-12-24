# -*- coding: utf-8 -*-
"""new_guards 控件、注册表一次加载、可读性词法、槽位门禁与父索引测试。"""
from __future__ import annotations

import json
import os
import re

from tests.support.runtime import (
    run as _run,
)
from tests.support.params_fixtures import (
    _DEPENDENCY_CARRIER_OK,
    _dependency_project,
    _dump,
    _make_dependency_page,
    _run_dependency_params,
    _run_params_registry_single_load,
    _store,
    _write_dependency_carrier,
    _write_registry_fixture,
)
from wb_xwl import codec as wb_codec
from wb_xwl import controls as wb_controls
from wb_xwl import editing as wb_editing
from wb_xwl import folders as wb_folders
from wb_xwl import style as wb_style
from tests.selftest_suites.new_guards_cli import (
    _registry_project,
    _run_check_registry_single_load,
    _run_itemids_registry_single_load,
)

def _dependency_read_cases(tmp):
    """dependency_read_completeness 依赖读取面：`params` 的 SQL 载体 ＋ `_scan_upstream`（放在 `new_guards` 块）。

    判据：读失败 **默认与 `--strict` 均 rc=2**（"没检查完"），逐条点名路径与原因；
    `--strict` 下若另有**已确认内容失败**（确缺参／确悬空）⇒ 汇总 rc=1 并**同时列出**读取失败；
    默认档原本仅告警的缺参**不因并存而升级**。
    另核「宽容写法载体」（单引号键）经**公共加载入口**可正确解析并报缺（⛔ 不再当读失败吞掉）。
    返回失败文案列表（空 = 通过）；通过时单独打一行 `[ok]`。
    """
    fail: list = []

    # ① 全依赖失败（载体读不动）⇒ 默认/strict 均 rc=2，逐条点名（旧树：静默 continue ⇒ rc=0）
    r, m = _dependency_project(tmp, "carrier_bad")
    page = _make_dependency_page(m)
    _write_dependency_carrier(m, "{ 坏掉的 json")
    for _strict in (False, True):
        rc, out = _run_dependency_params(page, m, strict=_strict)
        if rc != 2:
            fail.append("dependency_read_completeness：SQL 载体读不动（strict=%s）应 rc=2，实得 %s\n%s"
                        % (_strict, rc, out))
        if "读取失败" not in out or "未完成" not in out:
            fail.append("dependency_read_completeness：SQL 载体读不动（strict=%s）没留缺口（缺「读取失败/未完成」）：\n%s"
                        % (_strict, out))

    # ② 部分失败：一个载体成功 **不抵消** 一个失败 ⇒ 仍 rc=2，且成功那份的 SQL 侧照常打印
    r, m = _dependency_project(tmp, "carrier_partial")
    page = _make_dependency_page(m)
    _write_dependency_carrier(m)                       # 成功：demo/carrier.xwl
    with open(os.path.join(m, "demo", "bad2.xwl"), "w", encoding="utf-8", newline="") as f:
        f.write("{ 另一个坏载体")
    s1 = _store("s2", "m?xwl=demo/bad2")
    _dump({"title": "p", "children": [_store("s1", "m?xwl=demo/carrier"), s1]},
          os.path.join(m, "demo", "page.xwl"))
    rc, out = _run_dependency_params(page, m)
    if rc != 2:
        fail.append("dependency_read_completeness：部分失败（一成功一失败）应 rc=2（成功不抵消失败），实得 %s\n%s"
                    % (rc, out))
    if "SQL 侧: demo/carrier.xwl" not in out:
        fail.append("dependency_read_completeness：部分失败时成功载体的 SQL 侧未照常打印（过早上抛）：\n%s" % out)

    # ③ 宽容写法（单引号键）载体：公共加载入口应正确解析并报缺（⛔ 不计读取失败）
    r, m = _dependency_project(tmp, "carrier_tolerant")
    page = _make_dependency_page(m, provide=False)
    _write_dependency_carrier(m, "{'children':[{'type':'dataprovider','configs':{'itemId':'dp',"
                          "'sql':'select * from t where a={?p?}'}}]}")
    rc, out = _run_dependency_params(page, m)
    if rc != 0:
        fail.append("dependency_read_completeness：宽容写法载体（单引号键）默认档应 rc=0（仅告警缺参），实得 %s\n%s"
                    % (rc, out))
    if "SQL 侧: demo/carrier.xwl" not in out or "读取失败" in out:
        fail.append("dependency_read_completeness：宽容写法载体（单引号键）未被公共加载入口解析（仍按读失败）：\n%s" % out)
    if "缺参" not in out:
        fail.append("dependency_read_completeness：宽容写法载体被解析后应报出确缺参：\n%s" % out)
    rc, out = _run_dependency_params(page, m, strict=True)
    if rc != 1 or "缺参" not in out:
        fail.append("dependency_read_completeness：宽容写法载体 strict 下应因确缺参 rc=1，实得 %s\n%s" % (rc, out))

    # ④ 读失败 ＋ 已确认悬空（strict）⇒ 汇总 rc=1 且**同时列出**读取失败；默认档读失败仍 2
    r, m = _dependency_project(tmp, "carrier_bad_dangling")
    page = _make_dependency_page(m, extra=[_store("s2", "m?xwl=demo/missing")])
    _write_dependency_carrier(m, "{ 坏掉的 json")
    rc1, out1 = _run_dependency_params(page, m, strict=True)
    if rc1 != 1:
        fail.append("dependency_read_completeness：strict 下「读失败＋已确认悬空」应 rc=1（内容失败优先），实得 %s\n%s"
                    % (rc1, out1))
    if "读取失败" not in out1:
        fail.append("dependency_read_completeness：strict 内容失败时未同时列出读取失败：\n%s" % out1)
    rc0, out0 = _run_dependency_params(page, m)
    if rc0 != 2:
        fail.append("dependency_read_completeness：默认档「读失败＋悬空」应 rc=2（读失败本身升级），实得 %s\n%s"
                    % (rc0, out0))

    # ⑤ 反查扫描读取失败 ⇒ 两个汇总出口直接消费 `_scan_upstream.failed` 的原始相对路径。
    #    早返出口用“SQL 无占位符”使 `needed` 为空；末行出口仍保留一个真实占位符。
    #    路径夹具同时覆盖根文件、子目录普通 `.xwl` 和合法 `.xwl.xwl`。
    _upstream_paths = ("caller.xwl", "sub/caller.xwl", "double/name.xwl.xwl")

    def _exercise_upstream_failure_paths(case, carrier_body):
        _r5, _m5 = _dependency_project(tmp, case)
        _page5 = _make_dependency_page(_m5)
        _write_dependency_carrier(_m5, carrier_body)
        for _rel5 in _upstream_paths:
            _bad5 = os.path.join(_m5, *(_rel5.split("/")))
            os.makedirs(os.path.dirname(_bad5), exist_ok=True)
            with open(_bad5, "w", encoding="utf-8", newline="") as _fh5:
                _fh5.write("{ 坏掉的 caller")
        for _strict in (False, True):
            _rc5, _out5 = _run_dependency_params(_page5, _m5, strict=_strict, upstream=True)
            _where5 = "%s strict=%s" % (case, _strict)
            if _rc5 != 2:
                fail.append("dependency_read_completeness：反查扫描读失败（%s）应 rc=2，实得 %s\n%s"
                            % (_where5, _rc5, _out5))
            if "扫描范围：本根" not in _out5 or "读取失败 3" not in _out5:
                fail.append("dependency_read_completeness：反查未给「扫描范围/读取失败 3 处分桶」（%s）：\n%s"
                            % (_where5, _out5))
            if "反查覆盖" not in _out5 or "未完成" not in _out5:
                fail.append("dependency_read_completeness：反查有失败时未标「反查覆盖未完成」（%s）：\n%s"
                            % (_where5, _out5))
            _listed5 = []
            for _line5 in _out5.splitlines():
                _m5path = re.search(r"·\s+([^：]+)：", _line5)
                if _m5path:
                    _listed5.append(_m5path.group(1))
            if set(_upstream_paths) - set(_listed5):
                fail.append("dependency_read_completeness：反查失败清单未按真实相对路径逐字列出（%s）：%r\n%s"
                            % (_where5, _listed5, _out5))
            for _wrong5 in ("caller.xwl.xwl", "sub/caller.xwl.xwl",
                            "double/name.xwl.xwl.xwl"):
                if _wrong5 in _out5:
                    fail.append("dependency_read_completeness：反查失败路径被重复追加 `.xwl`（%s，出现 %r）：\n%s"
                                % (_where5, _wrong5, _out5))
            if "[FAIL] 依赖读取失败 3 处" not in _out5:
                fail.append("dependency_read_completeness：汇总失败行未准确保留 3 个反查读取失败（%s）：\n%s"
                            % (_where5, _out5))

    _exercise_upstream_failure_paths(
        "upstream_bad_early", '{"children":[{"type":"dataprovider","configs":'
                             '{"itemId":"dp","sql":"select 1 from dual"}}]}')
    _exercise_upstream_failure_paths("upstream_bad_final", _DEPENDENCY_CARRIER_OK)

    # ⑥ 早返出口的「strict 悬空 ＋ 反查读取失败」仍是 rc=1，并同列读取失败。
    r, m = _dependency_project(tmp, "upstream_bad_early_dangling")
    page = os.path.join(m, "demo", "page.xwl")
    _dump({"title": "p", "children": [_store("s1", "m?xwl=demo/missing")]}, page)
    with open(os.path.join(m, "bad_caller.xwl"), "w", encoding="utf-8", newline="") as f:
        f.write("{ 坏掉的 caller")
    for _strict, _want in ((False, 2), (True, 1)):
        rc, out = _run_dependency_params(page, m, strict=_strict, upstream=True)
        if rc != _want:
            fail.append("dependency_read_completeness：早返「悬空＋反查读失败」strict=%s 应 rc=%s，实得 %s\n%s"
                        % (_strict, _want, rc, out))
        if "反查覆盖" not in out or "读取失败" not in out:
            fail.append("dependency_read_completeness：早返「悬空＋反查读失败」strict=%s 未同列读取失败：\n%s"
                        % (_strict, out))
        if _strict and not any(l.strip().startswith("[warn]") and "取数 url" in l
                               for l in out.splitlines()):
            fail.append("dependency_read_completeness：早返 strict 未报告 >0 处悬空：\n%s" % out)

    # ⑦ 上游候选不加入 `provided`；关闭 --upstream 的既有诊断保持。
    r, m = _dependency_project(tmp, "upstream_candidate")
    page = _make_dependency_page(m, provide=False)
    _write_dependency_carrier(m)
    _dump({"title": "caller", "children": [{
        "type": "button", "configs": {"itemId": "open"},
        "expanded": False, "children": [],
        "events": {"click": "Wb.open({url:'m?xwl=demo/page', params:{p:1}});"},
    }]}, os.path.join(m, "caller.xwl"))
    rc, out = _run_dependency_params(page, m, strict=True, upstream=True)
    if rc != 1 or "外部可传入" not in out or "确缺参" not in out or "p" not in out:
        fail.append("dependency_read_completeness：上游候选不得抵消本页确缺参（应 rc=1 且同时出现候选与缺参）：\n%s" % out)
    rc_off, out_off = _run_dependency_params(page, m)
    if (rc_off != 0 or "确缺参" not in out_off or "外部可传入" in out_off
            or "扫描范围：本根" in out_off):
        fail.append("dependency_read_completeness：关闭 --upstream 的既有 params 输出发生漂移：rc=%s\n%s"
                    % (rc_off, out_off))

    # ⑧ 未定位模块根必须明确提示跳过，不能把未执行反查说成成功。
    _r8 = os.path.join(tmp, "dependency_cases", "upstream_no_root")
    _p8 = os.path.join(_r8, "page.xwl")
    _dump({"title": "no-root", "children": []}, _p8)
    rc8, out8 = _run_dependency_params(_p8, None, upstream=True)
    if (rc8 != 0 or "未找到模块根" not in out8 or "跳过跨页反查" not in out8
            or "反查成功" in out8):
        fail.append("dependency_read_completeness：未定位模块根未明确跳过（rc=%s）：\n%s" % (rc8, out8))

    if fail:
        return fail
    print("[ok]  dependency_read_completeness 依赖读取面：SQL 载体/反查扫描 读失败默认与 strict 均留缺口（2）；"
          "反查早返/末行出口均保留普通及双后缀文件的真实相对路径；"
          "早返悬空与读取失败按 2/1 汇总；上游候选不抵消缺参；"
          "未定位模块根明确跳过；部分失败不抵消；宽容写法载体可解析并报缺")
    return []

_REGISTRY_SINGLE_LOAD_FIXTURE = [
    {"id": "onlyinreg", "general": {"type": "Ext.form.field.text"},
     "configs": {"normalName": "x", "itemId": {"type": "str"}}},
    {"id": "onlynormal", "configs": {"normalName": "y"}},
]

def _registry_single_load_cases(tmp):
    """registry_single_load：注册表**一次命令上下文只加载一次**（强身份键）＋来源/身份/降级记录＋union 不回退。

    落 `new_guards` 块（含 `check --controls` / `itemids` 两面）；`params` 面另见 `_params_registry_single_load_cases`。
    返回失败文案列表（空 = 通过）；通过时单独打一行 `[ok]`。
    """
    fail: list = []
    r, ctrl, page = _registry_project(tmp)
    reg_json = json.dumps(_REGISTRY_SINGLE_LOAD_FIXTURE, ensure_ascii=False)

    def _one(nm):
        n0 = wb_controls._REG_LOADS
        if nm == "check":
            rc, out = _run_check_registry_single_load(ctrl, page)
        elif nm == "itemids":
            rc, out = _run_itemids_registry_single_load(ctrl, page)
        else:
            rc, out = _run_params_registry_single_load(ctrl, page)
        return rc, out, wb_controls._REG_LOADS - n0

    # ① 正常注册表：三命令各解析 **1 次**、基线码值不变、都打来源行
    _write_registry_fixture(ctrl, reg_json)
    for nm in ("check", "itemids", "params"):
        rc, out, n = _one(nm)
        if n != 1:
            fail.append("registry_single_load：正常注册表下 `%s` 应解析 1 次，实得 %d" % (nm, n))
        if rc != 0:
            fail.append("registry_single_load：正常注册表下 `%s` 应 rc=0，实得 %s\n%s" % (nm, rc, out))
        if "读注册表失败" in out:
            fail.append("registry_single_load：正常注册表下 `%s` 误报读失败：\n%s" % (nm, out))
        if "控件注册表:" not in out:
            fail.append("registry_single_load：`%s` 未打「控件注册表:」来源行：\n%s" % (nm, out))

    # ② 坏注册表：三命令**都看得到不可用＋降级**，各自解析 1 次；码值差异按**改前基线**（2/0/0）
    _write_registry_fixture(ctrl, "{ not json")
    expect = {"check": 2, "itemids": 0, "params": 2}
    for nm in ("check", "itemids", "params"):
        rc, out, n = _one(nm)
        if n != 1:
            fail.append("registry_single_load：坏注册表下 `%s` 应解析 1 次（不反复解析），实得 %d" % (nm, n))
        if rc != expect[nm]:
            fail.append("registry_single_load：坏注册表下 `%s` 的 rc 应保持改前基线 %s，实得 %s\n%s"
                        % (nm, expect[nm], rc, out))
        if nm == "check":
            if "取不到控件注册表" not in out:
                fail.append("registry_single_load：`check` 未说明「取不到控件注册表」（资源不可用）：\n%s" % out)
        elif nm == "params":
            if "[FAIL] 读注册表失败：" not in out:
                fail.append("registry_single_load：`params` 未打「[FAIL] 读注册表失败」：\n%s" % out)
        else:
            if "[warn] 读注册表失败：" not in out:
                fail.append("registry_single_load：`%s` 未打「读注册表失败」：\n%s" % (nm, out))
            if "已回退内置兜底" not in out:
                fail.append("registry_single_load：`%s` 未说明**据此降级**（已回退内置兜底）：\n%s" % (nm, out))
    st = wb_controls._registry_state(ctrl)
    if st["state"] != "failed" or not st["why"] or st["identity"] is None:
        fail.append("registry_single_load：坏注册表未记录「来源＋身份＋失败原因」：%r" % (st,))
    if st["path"] != os.path.abspath(ctrl):
        fail.append("registry_single_load：读取记录的来源路径不对：%r" % (st.get("path"),))

    # ③ 一次上下文内多次取用 ⇒ 只解析 1 次；第二次 `_registry_load` 不是新解析
    wb_controls._registry_reset()
    n0 = wb_controls._REG_LOADS
    r1 = wb_controls._registry_load(ctrl)
    r1_loaded = r1["loaded_now"]          # ⚠️ 记录是**同一对象**，r2 命中缓存会把 loaded_now 置 False
    wb_controls._registry_configs(ctrl)
    wb_controls.field_types(ctrl)
    wb_controls.normalname_types(ctrl)
    r2 = wb_controls._registry_load(ctrl)
    if wb_controls._REG_LOADS - n0 != 1:
        fail.append("registry_single_load：同一上下文内多入口取用应只解析 1 次，实得 %d"
                    % (wb_controls._REG_LOADS - n0))
    if r1_loaded is not True or r2["loaded_now"] is not False:
        fail.append("registry_single_load：`_registry_load` 的 loaded_now 语义不对：r1=%r r2=%r"
                    % (r1_loaded, r2.get("loaded_now")))

    # ④ 文件被改（身份变更）⇒ 新上下文重读，不沿用旧缓存
    old_ident = st["identity"]
    _write_registry_fixture(ctrl, json.dumps(_REGISTRY_SINGLE_LOAD_FIXTURE + [{"id": "onlynew2", "configs": {"normalName": "z"}}],
                                 ensure_ascii=False))
    rc, out, n = _one("itemids")
    if n != 1:
        fail.append("registry_single_load：注册表被改后新上下文应重读 1 次，实得 %d" % n)
    if "onlynew2" not in wb_controls.field_types(ctrl) and "onlynew2" not in wb_controls.normalname_types(ctrl):
        fail.append("registry_single_load：注册表被改后的新内容未被读到（onlynew2 缺失）")
    st2 = wb_controls._registry_state(ctrl)
    if st2["identity"] == old_ident:
        fail.append("registry_single_load：注册表被改后身份键未变化（mtime_ns/size 未进键）：%r" % (st2,))

    # ⑤ 跨命令不复用旧缓存：连续两次 `itemids` 各解析 1 次（入口 reset）
    d = []
    for _ in range(2):
        _rc, _out, _n = _one("itemids")
        d.append(_n)
    if d != [1, 1]:
        fail.append("registry_single_load：连续两命令应各解析 1 次（不跨命令复用），实得 %r" % (d,))

    # ⑥ union 回归：注册表里没有任何 Ext.form.field.* 时，`field_types` 仍含**全部内置兜底**；
    #    `normalname_types` 同理（只取注册表会整类丢 → 假阳 miss）。
    _write_registry_fixture(ctrl, json.dumps([{"id": "onlynormal", "configs": {"normalName": "y"}}],
                                 ensure_ascii=False))
    ft = set(wb_controls.field_types(ctrl))
    nt = set(wb_controls.normalname_types(ctrl))
    if not set(wb_controls._FIELD_FALLBACK) <= ft:
        fail.append("registry_single_load：`field_types` 丢了内置兜底（union 被破坏）：缺 %r"
                    % sorted(set(wb_controls._FIELD_FALLBACK) - ft)[:5])
    if not set(wb_controls._NORMALNAME_FALLBACK) <= nt:
        fail.append("registry_single_load：`normalname_types` 丢了内置兜底（union 被破坏）：缺 %r"
                    % sorted(set(wb_controls._NORMALNAME_FALLBACK) - nt)[:5])
    if "onlynormal" not in nt:
        fail.append("registry_single_load：`normalname_types` 未并进注册表里的 `onlynormal`")

    if fail:
        return fail
    print("[ok]  registry_single_load 注册表一次加载：三命令各解析 1 次、坏注册表三处可见「不可用＋降级」"
          "（rc 基线 2/0/0）、身份变更重读、一次上下文多入口共用、field_types/normalname union 未丢")
    return []

def _style_lex_cases() -> list:
    """代码可读性扫描器：词法阳性对照、定向负例与保守跳过（纯函数口径）。"""
    fail: list = []
    wide = "".join("foo%02d();" % n for n in range(21))
    long_concat = "var s = '" + "x" * 60 + "' + '" + "y" * 60 + "' + '" + "z" * 60 + "';"
    for_line = "for (var i = 0; i < n; i++) { total += i; } // " + "k" * 120
    sql_long = ("SELECT a.ID, CASE WHEN a.X = 1 THEN 'A' ELSE 'B' END AS T, b.NAME "
                "FROM TABLE_A a LEFT JOIN TABLE_B b ON a.ID = b.AID WHERE a.DEL = 0 ORDER BY a.ID, b.NAME, a.DEL")
    sql_nofrom = "SELECT 1 " + "+ 1 " * 60
    clean = (
        ("client", "app.grid1.store.load();"),
        ("client", "return value || '';"),
        ("client", "if (a) {\n  b();\n}\n"),
        ("client", "var s = \"if (a) b(); c();\";\nfoo(s);"),
        ("client", "var t = `x ${ a ? `if (b) c; ${d}` : 1 } y;`;\nfoo(t);"),
        ("client", "foo(); // a; b; c;\n/* x; y;\n z; */\nbar();"),
        ("client", "var o = { if: 1, else: 2 };\nuse(o.if, o.else);"),
        ("client", "x.if(1);"),
        ("client", "for (var i = 0; i < n; i++) {\n  s += i;\n}"),
        ("client", "for (var i = 0; i < n; i++) { s += i; }"),
        ("client", "var r = /a;b/g;\nfoo(r);"),
        ("client", "var q = a / 2;"),
        ("client", "if (!a) return;\nfoo();"),
        ("client", "if (a) return b;   // 行尾注释\nfoo();"),
        ("client", "for (var i = 0; i < n; i++) {\n  if (!a[i]) continue;\n  go(a[i]);\n}"),
        ("client", "if (a) {\n  x();\n} else if (b) {\n  y();\n} else {\n  z();\n}"),
        ("client", "var a = 1;\n" + long_concat),
        ("client", "go();\n" + for_line),
        ("tag", "{ [k]: function(){ a(); b(); }, x: 1 }"),
        ("tag", "{\n beforeedit: function(e) {\n  a();\n  b();\n },\n afteredit: function(e) {\n  c();\n }\n}"),
        ("tag", "{ \"beforeedit\": 1 }"),
        ("sql", "SELECT * FROM T WHERE ID = {?ID?}"),
        ("sql", "SELECT a.ID\nFROM T a\nWHERE a.ID = 1"),
        ("sql", sql_nofrom),
        ("sql", "-- " + sql_long + "\nSELECT 1 FROM DUAL"),
        ("server", "if (!a) {\n  return;\n}\nfoo();"),
    )
    for kind, code in clean:
        got, _sk = wb_style.style_scan_code(code, kind)
        if got:
            fail.append("词法阳性对照应零违规（%s）：%r → %s"
                        % (kind, code[:50], [v["rule"] for v in got]))
    skipped = (
        ("client", "var s = 'abc;\nif (a) b();"),
        ("client", "if (a) { b();\nc();"),
        ("client", "var t = `abc ${x;\nif (a) b();"),
        ("client", "foo(1;\nif (a) b();"),
        ("client", "a();} b();\nif (a) b();"),
    )
    for kind, code in skipped:
        got, sk = wb_style.style_scan_code(code, kind)
        if got or not sk:
            fail.append("未闭合引号/括号/模板须保守跳过：%r → skipped=%s %s"
                        % (code[:40], sk, [v["rule"] for v in got]))
    negative = (
        ("单行两语句", "client", "app.a.show();app.b.hide();", {"single-line-multi-stmt"}),
        ("单行块内两语句", "client", "if(a){b();c();}", {"single-line-multi-stmt"}),
        ("并列两控制块", "client", "if(a){b()}if(c){d()}", {"single-line-multi-stmt"}),
        ("var 并列", "client", "var a = 1; var b = 2;", {"single-line-multi-stmt"}),
        ("serverScript 三调用", "server", "a();b();c();", {"single-line-multi-stmt"}),
        ("renderer 函数体", "client", "function(v){var x=1;return x;}", {"single-line-multi-stmt"}),
        ("handler 单行", "client", "foo();bar();", {"single-line-multi-stmt"}),
        ("多行内压缩行", "client", "var a = 1;\n" + wide + "\nreturn a;", {"compressed-line"}),
        ("同行无括号 if", "client", "if (a) b();\nfoo();", {"braceless-if"}),
        ("换行无括号 if", "client", "if (a)\n  b();\nfoo();", {"braceless-if"}),
        ("else 无括号", "client", "if (a) {\n  b();\n} else\n  c();", {"braceless-if"}),
        ("else 同行两分支", "client", "if (a) b(); else c();",
         {"single-line-multi-stmt", "braceless-if"}),
        ("早退后接第二句", "client", "if (a) return; foo();",
         {"single-line-multi-stmt", "braceless-if"}),
        ("早退带 else", "client", "if (a) return;\nelse foo();", {"braceless-if"}),
        ("早退不独立成行", "client", "go(); if (a) return;\nfoo();", {"braceless-if"}),
        ("else if 早退", "client", "if (a) {\n  x();\n} else if (b) return;\nfoo();", {"braceless-if"}),
        ("服务端早退零豁免", "server", "if (!a) return;\nfoo();", {"braceless-if"}),
        ("服务端 continue 零豁免", "server", "while (x) {\n  if (a) continue;\n  go();\n}", {"braceless-if"}),
        ("嵌套无括号", "client", "if (a)\n  if (b) c();\nfoo();", {"braceless-if"}),
        ("tagEvents 单行多方法", "tag",
         "{beforeedit: function(){a();}, afteredit: function(){b();}}", {"single-line-multi-stmt"}),
        ("tagEvents 方法体单行多语句", "tag",
         "{\n beforeedit: function(e){ a(); b(); }\n}", {"single-line-multi-stmt"}),
        ("tagEvents 方法体无括号 if", "tag",
         "{\n beforeedit: function(e) {\n  if (a) b();\n  c();\n }\n}", {"braceless-if"}),
        ("单行复杂 SQL", "sql", sql_long, {"single-line-complex-sql"}),
        ("单行复杂 SQL 带注释", "sql", sql_long + " -- tail", {"single-line-complex-sql"}),
    )
    for label, kind, code, want in negative:
        got, sk = wb_style.style_scan_code(code, kind)
        rules = {v["rule"] for v in got}
        if rules != want:
            fail.append("定向负例「%s」规则集应为 %s，实得 %s（skipped=%s）"
                        % (label, sorted(want), sorted(rules), sk))
            continue
        for v in got:
            if not (isinstance(v.get("line"), int) and v["line"] >= 1
                    and 0 < len(v.get("excerpt", "")) <= 80 and v.get("fp")):
                fail.append("违规记录缺行号/摘录(≤80)/指纹：「%s」%r" % (label, v))
                break
    got, _sk = wb_style.style_scan_code("go();\n" + wide + "\nstop();", "client")
    if [v["line"] for v in got if v["rule"] == "compressed-line"] != [2]:
        fail.append("compressed-line 行号应为字段内 L2：%r" % [(v["rule"], v["line"]) for v in got])
    got, _sk = wb_style.style_scan_code("\n\nif (a) b();\nfoo();\n", "client")
    if [v["line"] for v in got if v["rule"] == "braceless-if"] != [3]:
        fail.append("braceless-if 行号应按原字段物理行（含前导空行）= L3：%r" % got)
    for operator in ("&&", "||", "??", "in", "instanceof"):
        hits, skipped = wb_style.style_scan_code(f"x {operator} /a;b/;", "client")
        if hits or skipped:
            fail.append(f"F1 正则二元运算符 {operator}：{hits} {skipped}")
    for operator in ("typeof", "void", "delete", "return"):
        hits, skipped = wb_style.style_scan_code(f"{operator} /a;b/.test(y);", "client")
        if hits or skipped:
            fail.append(f"F1 正则前置 token {operator}：{hits} {skipped}")
    for label, source, expected in (
        ("F1", "var ok = x && /a;b/.test(y);", []),
        ("F4", "{ x: 1, a: function(){ foo(); bar(); } }", ["single-line-multi-stmt"]),
        ("F5", "{ a: function(){ if (x) return; } }", ["braceless-if"]),
        ("F5", "{ a: function(){\n if (x) return;\n } }", []),
        ("F7", "{a:function(){x();},b:function(){y();},c:function(){z();}}", ["single-line-multi-stmt"]),
    ):
        hits, skipped = wb_style.style_scan_code(source, "client" if label == "F1" else "tag")
        if [hit["rule"] for hit in hits] != expected or skipped:
            fail.append(f"{label} 规则或计数不符：{source!r} {hits} {skipped}")
    hits, skipped = wb_style.style_scan_code("-- note\n" + sql_long, "sql")
    if skipped or len(hits) != 1 or hits[0]["line"] != 2 or not hits[0]["excerpt"].startswith("SELECT"):
        fail.append(f"F6 SQL 前导注释行号或摘录不符：{hits} {skipped}")
    regex = "/a;b/"
    prefixes = [f"var ok = x {op} " for op in ("+", "-", "*", "%", "&", "|", "^", "<")]
    prefixes += ["var ok = ~", "throw ", "yield ", "await ", "new ", "do ", "of "]
    for prefix in prefixes:
        hits, skipped = wb_style.style_scan_code(prefix + regex + ";", "client")
        if hits or skipped:
            fail.append(f"F1-ADJ 正则前置上下文 {prefix!r}：{hits} {skipped}")
    hits, skipped = wb_style.style_scan_code("if(x){go();}\nelse /a;b/.test(x);", "client")
    if skipped or [hit["rule"] for hit in hits] != ["braceless-if"]:
        fail.append(f"F1-ADJ else 正则只应保留无花括号告警：{hits} {skipped}")
    hits, skipped = wb_style.style_scan_code("switch(x){ case /a;b/: go(); }", "client")
    if hits or skipped:
        fail.append(f"F1-ADJ case 后的正则解析异常：{hits} {skipped}")
    for source in ("(a + b) / c / d", "a / b / c", "a++ / b / c", "a-- / b / c"):
        hits, skipped = wb_style.style_scan_code(source, "client")
        if hits or (skipped and not source.startswith("(")):
            fail.append(f"F1-ADJ 普通除法或自增自减识别异常：{source!r} {hits} {skipped}")

    for source, expected in (
        (sql_long.replace("CASE", "/* c1\nc2 */ CASE", 1), 1),
        ("/* c1\nc2 */\n" + sql_long, 3),
        (sql_long.replace("FROM", "\nFROM", 1), None),
        (sql_long.replace("CASE", "/* c1\nc2 */\nCASE", 1), None),
    ):
        hits, skipped = wb_style.style_scan_code(source, "sql")
        expected_rows = [] if expected is None else [("single-line-complex-sql", expected)]
        if skipped or [(hit["rule"], hit["line"]) for hit in hits] != expected_rows or (
                hits and not hits[0]["excerpt"].startswith("SELECT")):
            fail.append(f"F6-ADJ 块注释或真正换行处理不符：{source!r} {hits} {skipped}")
    return fail

def _style_collect_cases(tmp) -> list:
    """统一字段收集器：四类字段、tagEvents、注册表 [js] 键与 serverScript 类别。"""
    fail: list = []
    page = {"title": "t", "children": [
        {"type": "button", "expanded": False, "children": [],
         "configs": {"itemId": "btn", "renderer": "r();", "handler": "h();", "validator": "v();",
                     "text": "if (a) b();", "myScript": "m();"},
         "events": {"click": "c();", "tagEvents": "{ x: function(){ y(); } }"}},
        {"type": "dataprovider", "expanded": False, "children": [],
         "configs": {"itemId": "dp", "serverScript": "s();", "sql": "SELECT 1", "totalSql": "SELECT 2"}},
    ]}
    reg = {"children": [{"id": "button", "general": {"design": True, "xtype": "button"},
                         "configs": {"itemId": {"type": "string"},
                                     "myScript": {"type": "js"}},
                         "events": {}}]}
    ctl = os.path.join(tmp, "sty_collect_controls.json")
    with open(ctl, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(reg, fh, ensure_ascii=False)
    base = {(f["section"], f["field"]): f["cls"] for f in wb_style.style_collect_fields(page, None)}
    want = {("events", "click"): "client", ("events", "tagEvents"): "tag",
            ("configs", "renderer"): "client", ("configs", "handler"): "client",
            ("configs", "validator"): "client", ("configs", "serverScript"): "server",
            ("configs", "sql"): "sql", ("configs", "totalSql"): "sql"}
    if base != want:
        fail.append("字段收集器默认覆盖面不符：多出 %s / 缺少 %s"
                    % (sorted(set(base.items()) - set(want.items())),
                       sorted(set(want.items()) - set(base.items()))))
    withreg = {(f["section"], f["field"]): f["cls"] for f in wb_style.style_collect_fields(page, ctl)}
    if withreg.get(("configs", "myScript")) != "client" or ("configs", "text") in withreg:
        fail.append("注册表 [js] 键应并入且非 [js] 键不并入：%s" % sorted(withreg))
    return fail

def _new_slot_gate_cases(tmp):
    """段 32：`new --from-json` 三档、输出位置注册表与 --force 零副作用。"""
    fail = []

    def _ok(label, problems):
        if problems:
            fail.extend(label + ": " + item for item in problems)
        else:
            print("[ok]  " + label)

    root = os.path.join(tmp, "new_slot_gate")
    os.makedirs(root, exist_ok=True)

    def _write_json(path, payload):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
        return path

    def _candidate(path, *, parent="grid", child="store", child_id="wrongStore"):
        return _write_json(path, {
            "hidden": False,
            "children": [{
                "type": parent,
                "configs": {"itemId": "parent1"},
                "expanded": False,
                "children": [{
                    "type": child,
                    "configs": {"itemId": child_id},
                    "expanded": False,
                    "children": [],
                }],
            }],
            "roles": {"default": 1},
            "title": "slot",
            "iconCls": "",
            "inframe": False,
            "pageLink": "",
        })

    def _new(out, src, *, dry, force=False, mode="warn"):
        return _run(wb_editing.cmd_new, out=out, kind="page", from_json=src, title="",
                    roles=None, eol="lf", indent=1, force=force, dry_run=dry,
                    node=None, no_js=True,
                    slot_check=None if mode == "default" else mode)

    src = _candidate(os.path.join(root, "bad.json"))
    for dry in (True, False):
        out_path = os.path.join(root, "out_default_%s.xwl" % ("dry" if dry else "real"))
        rc, out = _new(out_path, src, dry=dry, mode="default")
        label = "预演" if dry else "实写"
        probs = []
        if rc != 1:
            probs.append("rc=%d（应 1）" % rc)
        if "[FAIL] ⑪" not in out or "wrongStore" not in out or "@parent1" not in out:
            probs.append("未给同路径 ⑪ FAIL:\n%s" % out)
        if os.path.exists(out_path):
            probs.append("default 拒绝时仍生成目标")
        _ok("new default/%s 拒绝且目标不存在" % label, probs)

    for dry in (True, False):
        out_path = os.path.join(root, "out_warn_%s.xwl" % (
            "dry" if dry else "real"))
        rc, out = _new(out_path, src, dry=dry, mode="warn")
        label = "预演" if dry else "实写"
        probs = []
        if rc != 0:
            probs.append("rc=%d（应 0）" % rc)
        if "[warn] ⑪" not in out or "wrongStore" not in out or "@parent1" not in out:
            probs.append("未给同路径 ⑪ 告警:\n%s" % out)
        if dry and os.path.exists(out_path):
            probs.append("预演生成了目标")
        if not dry and not os.path.exists(out_path):
            probs.append("warn 实写未生成目标")
        _ok("new warn/%s 告警且写侧合同保持" % label, probs)

    for dry in (True, False):
        out_path = os.path.join(root, "out_error_%s.xwl" % ("dry" if dry else "real"))
        rc, out = _new(out_path, src, dry=dry, mode="error")
        probs = []
        if rc != 1:
            probs.append("rc=%d（应 1）" % rc)
        if "[FAIL] ⑪" not in out or "wrongStore" not in out or "@parent1" not in out:
            probs.append("未给同路径 ⑪ FAIL:\n%s" % out)
        if os.path.exists(out_path):
            probs.append("error 拒绝时仍生成目标")
        _ok("new error/%s 拒绝且目标不存在" % ("预演" if dry else "实写"), probs)

    existing = os.path.join(root, "existing.xwl")
    with open(existing, "wb") as fh:
        fh.write(b"KEEP-EXACT\r\n")
    before = open(existing, "rb").read()
    rc, out = _new(existing, src, dry=False, force=True, mode="error")
    probs = []
    if rc != 1 or "[FAIL] ⑪" not in out:
        probs.append("--force error 未拒绝：rc=%d\n%s" % (rc, out))
    if open(existing, "rb").read() != before:
        probs.append("--force error 改动了既有目标字节")
    if os.path.exists(existing + ".bak"):
        probs.append("--force error 生成了备份")
    _ok("new --force 搭配 error 仍在写前拒绝且目标不变", probs)

    project = os.path.join(root, "project")
    out_slot = os.path.join(project, "wb", "modules", "demo", "slot.xwl")
    registry = os.path.join(project, "wb", "system", "controls.json")
    input_registry = os.path.join(root, "input-side", "wb", "system", "controls.json")
    _write_json(input_registry, {"children": [
        {"id": "customparent", "general": {"autoNames": {}},
         "configs": {"itemId": {"type": "string"}}},
        {"id": "customslot", "general": {"autoNames": {"customparent": "fixedSlot"}},
         "configs": {"itemId": {"type": "string"}}},
    ]})
    bad_custom = _candidate(os.path.join(root, "input-side", "bad-custom.json"),
                            parent="customparent", child="customslot", child_id="wrongSlot")
    rc, out = _new(out_slot, bad_custom, dry=True, mode="error")
    probs = []
    if rc != 0 or "[FAIL] ⑪" in out:
        probs.append("输入侧注册表被错误用于输出发现：rc=%d\n%s" % (rc, out))
    _ok("new 不读取输入侧注册表代替输出位置", probs)

    _write_json(registry, {"children": [
        {
            "id": "customparent",
            "general": {"autoNames": {}},
            "configs": {"itemId": {"type": "string"}},
        },
        {
            "id": "customslot",
            "general": {"autoNames": {"customparent": "fixedSlot"}},
            "configs": {"itemId": {"type": "string"}},
        },
    ]})
    rc, out = _new(out_slot, bad_custom, dry=True, mode="error")
    probs = []
    if rc != 1 or "[FAIL] ⑪" not in out or "fixedSlot" not in out:
        probs.append("输出侧注册表未参与发现：rc=%d\n%s" % (rc, out))
    if os.path.exists(out_slot):
        probs.append("输出侧 error 预演生成目标")
    _ok("new 从输出位置发现注册表并检查整树", probs)

    good_custom = _candidate(os.path.join(root, "input-side", "good-custom.json"),
                             parent="customparent", child="customslot",
                             child_id="fixedSlot")
    rc, out = _new(out_slot, good_custom, dry=True, mode="error")
    probs = []
    if rc != 0 or "[FAIL] ⑪" in out:
        probs.append("注册表派生槽位的正确候选被误拒：rc=%d\n%s" % (rc, out))
    _ok("new 注册表派生槽位正确候选通过", probs)
    return fail

def _check_folders_direct_parent_index(tmp):
    """folders_parent_index：直接父索引、缺索引 note、读不动/坏结构、祖先不继续上探。"""
    fail = []
    root = os.path.join(tmp, "folders_index")
    base = os.path.join(root, "managed")
    child = os.path.join(base, "child")
    grand = os.path.join(child, "grand")
    os.makedirs(grand, exist_ok=True)
    page = os.path.join(grand, "a.xwl")
    with open(page, "w", encoding="utf-8", newline="") as fh:
        fh.write(wb_codec.dumps_designer({"title": "t", "children": []}))

    def _folder(d, index):
        with open(os.path.join(d, "folder.json"), "w",
                  encoding="utf-8", newline="") as fh:
            fh.write(json.dumps({"hidden": False, "index": index,
                                 "title": "t", "iconCls": ""},
                                ensure_ascii=False))

    def _run_folder_check(path):
        return _run(wb_folders.cmd_folders, path=path, register=None, dry_run=False)

    _folder(base, [])
    _folder(child, ["grand"])
    _folder(grand, ["a.xwl"])
    rc, out = _run_folder_check(child)
    if rc != 0 or "未登记" not in out or "child" not in out:
        fail.append("folders_parent_index 目标目录未登记于直接父索引应可见且 rc=0，rc=%r\n%s"
                    % (rc, out))
    _folder(base, ["child"])
    rc, out = _run_folder_check(child)
    if rc != 0 or "[未登记] managed/" in out and "child" in out:
        fail.append("folders_parent_index 补齐直接父索引后该未登记结论应消失，rc=%r\n%s"
                    % (rc, out))

    # 不沿祖先链：中间索引正常时，远端祖先 base 不应再影响目标 child。
    _folder(base, [])
    rc, out = _run_folder_check(grand)
    if rc != 0 or "managed" in out and "未登记" in out:
        fail.append("folders_parent_index 检查 grand 时不得继续上探 base 的索引，rc=%r\n%s"
                    % (rc, out))

    os.remove(os.path.join(base, "folder.json"))
    rc, out = _run_folder_check(child)
    if rc != 0 or "[note] 直接父 folder.json 不存在，本次未执行父索引检查" not in out:
        fail.append("folders_parent_index 直接父索引不存在应固定 note 且 rc=0，rc=%r\n%s"
                    % (rc, out))

    os.makedirs(os.path.join(base, "folder.json"))
    rc, out = _run_folder_check(child)
    if rc != 2:
        fail.append("folders_parent_index 直接父索引读不动应 rc=2，实得 %r\n%s" % (rc, out))
    os.rmdir(os.path.join(base, "folder.json"))

    with open(os.path.join(base, "folder.json"), "w",
              encoding="utf-8", newline="") as fh:
        fh.write('{"hidden":false,"index":{},"title":"t"}')
    rc, out = _run_folder_check(child)
    if rc != 1:
        fail.append("folders_parent_index 直接父索引结构坏应 rc=1，实得 %r\n%s" % (rc, out))

    if fail:
        return fail
    print("[ok]  folders_parent_index folders 直接父索引：未登记可见、补名消失、缺索引固定 note＋rc0、"
          "读不动 2、结构坏 1，且不沿祖先链上探")
    return []

_REG_SRC_LINE_UNFOUND = "控件注册表: 未找到（normalName 白名单 = 注册表 ∪ 内置兜底）"

