# -*- coding: utf-8 -*-
"""docs 自检块薄编排入口（显式参数传递，无 _S 共享字典或 locals() 搬运）。"""
from __future__ import annotations

from tests.support.runtime import (
    SKILL_ROOT,
    WORKSPACE_ROOT,
    _XWL_IMPORT_ERROR,
)
from tests.support.guards import cap as _cap
from tests.selftest_suites.docs_contract import _contract_scan_fails, _docs_contract
from tests.selftest_suites.docs_layers import _docs_layers_and_distribution, _docs_tail_scaffold
from tests.selftest_suites.docs_numbers import (
    _COUNT_FORMS,
    _count_guard_cli,
    _count_guard_expected,
    _docs_numbers_and_tables,
)
from tests.selftest_suites.docs_xfile import _docs_xfile_consistency


@_cap
def _check_docs(tmp, node, failures, write) -> None:
    """文档一致性守卫（跨文件）：重复表格 / 引用可解析 / 格式 / 自称数字 / 索引与节号。"""
    count_issues, n_hit, n_slices = _count_guard_cli(SKILL_ROOT)
    failures.extend(count_issues)
    if not count_issues:
        chk_n = len(_count_guard_expected(SKILL_ROOT))
        print("[ok]  自称数字（check 判定项数）：代码 %d 项 ↔ %d 个声明切片 %d 处已登记句式，"
              "逐处覆盖无遗漏（%d 条句式；历史记录段精确豁免）"
              % (chk_n, n_slices, n_hit, len(_COUNT_FORMS)))
    if _XWL_IMPORT_ERROR is not None:
        failures.append(
            "XWL-STARTUP：xwl.py 无法导入或解析（%s）—— 数字臂已完成结构检查；"
            "其余 docs 守卫未执行，docs 结果记失败" % _XWL_IMPORT_ERROR)
        return
    root = SKILL_ROOT
    docs, doc_fail = _docs_xfile_consistency(root, tmp, node, failures)
    listed, on_disk, on_disk_ok = _docs_numbers_and_tables(root, docs, doc_fail, count_guard_done=True)
    nogit_arms = _docs_layers_and_distribution(root, tmp, docs, doc_fail, listed, on_disk, on_disk_ok)
    _docs_contract(root, docs, doc_fail)
    doc_fail.extend(_contract_scan_fails(str(WORKSPACE_ROOT)))
    _docs_tail_scaffold(root, tmp, docs, doc_fail, failures, nogit_arms)
