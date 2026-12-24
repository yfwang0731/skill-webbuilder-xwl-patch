# -*- coding: utf-8 -*-
"""subcommands 自检块薄入口与三跳链守卫。"""
from __future__ import annotations

import io
import os

from tests.support.runtime import (
    STATE,
    CRLF,
    cli_text as _cli_text,
    run as _run,
    run_cli as _run_cli,
)
from tests.runner.reporting import (
    mark_sub as _mark_sub,
)
from tests.support.guards import (
    cap as _cap,
)
from wb_xwl import codec as wb_codec
from wb_xwl import inspect_fields as wb_inspect_fields
from wb_xwl import itemids as wb_itemids
from wb_xwl import params as wb_params
from wb_xwl import sqlrefs as wb_sqlrefs
from tests.selftest_suites.subcommands_events_folders import _check_events_and_expand, _check_request_identity_sqlrefs_and_empty_results

@_cap
def _check_subcommands(tmp, node, failures, write) -> None:
    """子命令冒烟 paths/sqlrefs/params + new + folders + paths 原路径 + schema 骨架（第 12~16 组）"""

    # ---- 12. 子命令冒烟：paths / sqlrefs / params 真跑一遍（防“改了内部函数名漏改调用”）----
    page_obj = {"title": "参数页", "children": [
        {"configs": {"itemId": "viewport"}, "expanded": False, "type": "viewport", "children": [
            {"configs": {"itemId": "tbar"}, "expanded": False, "type": "toolbar", "children": [
                {"configs": {"itemId": "kw", "fieldLabel": "关键字"}, "expanded": False,
                 "children": [], "type": "text"},
                {"configs": {"itemId": "queryBtn", "text": "查询"}, "expanded": False,
                 "children": [], "type": "button",
                 "events": {"click": "app.grid1.store.load({ out: app.tbar });"}},
            ]},
            {"configs": {"itemId": "grid1"}, "expanded": False, "type": "grid", "children": [
                {"configs": {"itemId": "gridStore", "url": "m?xwl=demo/xxxSql/demoSql"},
                 "expanded": False, "children": [], "type": "store"},
            ]},
        ]},
    ]}
    page_path = os.path.join(tmp, "page_smoke.xwl")
    with open(page_path, "w", encoding="utf-8", newline="") as f:
        f.write(wb_codec.dumps_designer(page_obj, 1, CRLF))

    smoke_fail = []
    for label, fn, kw, want, want_rc in (
        ("paths",   wb_inspect_fields.cmd_paths,   {"file": page_path}, "原路径", 0),
        # 本夹具只有 store url、无 module/dataprovider ⇒ **无适用检查内容** ⇒ rc=1
        #   （公开退出码表「空结果判 1」真实落在此断言；want="" 且不断言 rc 时契约无人守）。
        ("sqlrefs", wb_sqlrefs.cmd_sqlrefs, {"file": page_path}, "无适用检查内容", 1),
        ("params",  wb_params.cmd_params,  {"file": page_path, "module_root": tmp,
                                      "controls": None, "list_fields": False}, "kw", 0),
        ("itemids", wb_itemids.cmd_itemids, {"file": page_path, "name": None, "dups_only": True,
                                      "suggest": False, "fix": "auto", "controls": None,
                                      "json": False}, "重名组", 0),
        # dump 曾是 14 个子命令里唯一没被冒烟覆盖的（评审发现）
        ("dump",    wb_inspect_fields.cmd_dump,    {"file": page_path}, "itemId", 0),
    ):
        try:
            _code, out = _run(fn, **kw)
        except Exception as exc:  # noqa: BLE001
            smoke_fail.append("%s 抛异常: %s: %s" % (label, type(exc).__name__, exc))
            continue
        if want and want not in out:
            smoke_fail.append("%s 输出里没有 %r" % (label, want))
        if want_rc is not None and _code != want_rc:
            smoke_fail.append("%s rc=%r（应 %r）" % (label, _code, want_rc))
    if smoke_fail:
        failures.extend(smoke_fail)
    else:
        print("[ok]  子命令冒烟：paths / sqlrefs / params / itemids 均可直接调用（含真实 rc 断言）")

    # ---- 12c. 序1-3 具名正反例（请求级归属 / 真实供给识别 / 判空与逐项诊断）----
    #   定向负例：改坏判据即可被这些断言检出（旧全局 provided、裸 setAttribute 正则、空结果 rc）。
    _s13_fail = _check_request_identity_sqlrefs_and_empty_results(tmp)
    if _s13_fail:
        failures.extend(_s13_fail)
    else:
        print("[ok]  序1-3 具名正反例：请求级归属 / 真实供给识别 / 判空与逐项诊断（定向矩阵）")

    # ---- 12b. sql / events / dump 的**命令级**断言（原来 sql/events 无任何断言、dump 仅冒烟）----
    # 起因（仪表审计实测三例"全绿但行为已坏"）：判据收紧 ⇒ `sql` 漏抽 `totalSql`（`[1/2]`→`[1/1]`）；
    #   `events --outdir` 不再自建目录 ⇒ 导出到新目录直接 rc=2；`dump` 去掉美化缩进 ⇒ 多行变 1 行。
    #   三者旧自检**零信号**（`sql`/`events` 完全无断言、`dump` 只查"输出含 itemId"）。
    #   ⇒ 补命令级断言：`sql` 必须抽全（含键名含 `sql` 的 `totalSql`）、`events --outdir` 指向
    #   **不存在的新目录**须自建并成功、`dump` 必须**多行**（保"按加载器规则美化输出"的用途）。
    #   ⚠️ 三条一律经 `_run_cli(...)`（**子进程跑真 CLI**）取值 —— **不许**直调 `_run(xwl.cmd_*)`：
    #     直调时被测行为一旦抛异常，异常冲出 `_run` ⇒ 下面那条**定向断言根本没跑到**
    #     （实测：`events --outdir` 不自建目录 ⇒ `XwlWriteError`）。
    #     ⚠️ 机制纠偏：`_run_block` 有兜底 ⇒ 普通异常／`SystemExit` 被兜住、红行**点名该块**
    #       （「块 X 内抛出 …」；并行档 worker 硬崩／re-raise 则记「块 X 的子进程异常退出（rc=N）」）；
    #       但 `KeyboardInterrupt`／`MemoryError`／`SystemError` 仍 re-raise ⇒ **串行档**下整进程退出、
    #       连汇总行都没有（异常不落地成失败条目，只剩调用栈）⇒ ⛔ 别读成"所有异常都被兜住"。
    #       而"定向断言仍未跑到"照旧成立 —— 兜底只让失败可读，⛔ 不替你跑断言。
    #     经 CLI 则拿**真实退出码**、异常被进程隔离 ⇒ 红行**必落在定向断言上**（见 `_run_cli` docstring）。
    ce_fail: list[str] = []
    _ce_obj = {"title": "ce页", "children": [
        {"configs": {"itemId": "dp", "sql": "select 1 from dual",
                     "totalSql": "select count(1) from dual"},
         "type": "dataprovider", "expanded": False, "children": []},
        {"configs": {"itemId": "btn"}, "type": "button", "expanded": False, "children": [],
         "events": {"click": "app.btn.setDisabled(true);"}},
    ]}
    _ce_page = os.path.join(tmp, "ce_page.xwl")
    with open(_ce_page, "w", encoding="utf-8", newline="") as f:
        f.write(wb_codec.dumps_designer(_ce_obj, 1, CRLF))
    _rc_s, _out_s, _err_s = _run_cli(["sql", _ce_page])
    if _rc_s != 0:
        ce_fail.append("sql 对含 2 条 SQL 的页面 rc=%s（应 0）：\n%s" % (_rc_s, _cli_text(_out_s, _err_s)))
    if "[1/2]" not in _out_s or "[2/2]" not in _out_s:
        ce_fail.append("sql 未把两条 SQL 都抽出（应见 [1/2] 与 [2/2]）：\n%s" % _out_s)
    if "totalSql" not in _out_s or "select count(1) from dual" not in _out_s:
        ce_fail.append("sql 漏抽 totalSql（判据是「键名**含** sql」，不是「以 sql 开头」）：\n%s" % _out_s)
    _ev_new = os.path.join(tmp, "ce_events_out")     # 故意指向**不存在**的新目录
    _rc_e, _out_e, _err_e = _run_cli(["events", _ce_page, "--outdir", _ev_new])
    if _rc_e != 0:
        ce_fail.append("events --outdir 指向新目录 rc=%s（应 0：工具须自建目录）：\n%s"
                       % (_rc_e, _cli_text(_out_e, _err_e)))
    if not os.path.isdir(_ev_new):
        ce_fail.append("events --outdir 未创建导出目录")
    elif not [n for n in os.listdir(_ev_new) if n.endswith(".js")]:
        ce_fail.append("events --outdir 目录里没有导出任何 .js")
    _rc_d, _out_d, _err_d = _run_cli(["dump", _ce_page])
    if _rc_d != 0:
        ce_fail.append("dump rc=%s（应 0）" % _rc_d)
    if len(_out_d.splitlines()) <= 1:
        ce_fail.append("dump 输出只有 %d 行（应 >1：dump 的用途是**美化**输出）" % len(_out_d.splitlines()))
    if ce_fail:
        failures.extend(ce_fail)
    else:
        print("[ok]  sql / events / dump 命令级：sql 抽全 2 条（含 totalSql）、"
              "events --outdir 自建新目录并落文件、dump 多行美化")

    # ---- 12c/12d/12e：events 落点与命名、expand --backup、--outdir 前置错误 ----
    #   这三段合起来约 280 行；`_check_subcommands` 已顶到 399/400（上限 400，⛔ 不许调高）
    #   ⇒ 单独成函数。⚠️ 判据文本逐字未改，只换了宿主。
    _check_events_and_expand(tmp, failures)
    # 跳链护栏：三跳里任一跳被删，下游断言会整段静默消失（行为面查不出来）⇒ 只能守形状。
    failures.extend(_block_chain_fails())
    # 尾段能执行到这里，才算这一跳完成。中途 return 时父进程会保持「未选择」，门禁下不得当通过。
    _mark_sub(STATE["SUBCHECKS"], "chain.tail", "通过", "subcommands 尾段已执行")

def _block_chain_fails() -> list[str]:
    """三跳调用链形状断言（跨拆分文件 AST 检查）。"""
    import ast as _ast
    here = os.path.dirname(os.path.abspath(__file__))
    checks = (
        ("subcommands.py", "_check_subcommands", "_check_events_and_expand"),
        ("subcommands_events_folders.py", "_check_events_and_expand", "_check_subcommands_tail"),
    )
    out = []
    for fname, fn_name, target in checks:
        fpath = os.path.join(here, fname)
        try:
            tree = _ast.parse(io.open(fpath, encoding="utf-8", newline="").read(), filename=fname)
        except (OSError, SyntaxError) as exc:
            return ["块间跳链：读不出/解析不了 %s（%s）" % (fname, exc)]
        bodies = {n.name: n for n in tree.body if isinstance(n, _ast.FunctionDef)}
        fn_node = bodies.get(fn_name)
        hit = fn_node is not None and any(
            isinstance(c, _ast.Call) and isinstance(c.func, _ast.Name) and c.func.id == target
            for c in _ast.walk(fn_node)
        )
        if not hit:
            out.append("块间跳链断了：`%s`（%s）里没有 `%s(...)` 调用" % (fn_name, fname, target))
    return out

