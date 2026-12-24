# -*- coding: utf-8 -*-
"""new_guards 自检块薄入口。"""
from __future__ import annotations

from tests.selftest_suites.new_guards_cli import (
    _ng_check_controls,
    _ng_cli_readonly,
    _ng_contract_and_unit,
    _ng_params_defaults,
    _ng_platform,
    _ng_write_overwrite,
)
from tests.selftest_suites.new_guards_controls import (
    _check_folders_direct_parent_index,
    _dependency_read_cases,
    _new_slot_gate_cases,
    _registry_single_load_cases,
    _style_collect_cases,
    _style_lex_cases,
)
from tests.selftest_suites.new_guards_parallel import _parallel_failure_cases
from tests.selftest_suites.new_guards_requests import (
    _beforeload_matrix,
    _beforeload_perkey_regression,
    _repair_regression_cases,
    _request_completion_cases,
    _request_identity_matrix,
    _request_identity_shape_cases,
)

def _check_new_guards(tmp, node, failures, write) -> None:
    """新近落地、**尚无守卫**的行为点 —— **薄壳**（按判据族拆分，行为逐字未变）。

    ⭐ 子函数按**文件内的连续区间**切：块内输出顺序也是行为（`--jobs` 并行档按块定义序
    回放各块的 stdout）⇒ ⛔ 不许重排调用顺序、⛔ 不许把同一段判据拆到两个族里。
    `_dump`／`_store` 已上提为模块级助手（四个族共用）。
    """
    _ng_cli_readonly(tmp, node, failures, write)
    _ng_check_controls(tmp, node, failures, write)
    _ng_contract_and_unit(tmp, node, failures, write)
    _ng_write_overwrite(tmp, node, failures, write)
    _ng_params_defaults(tmp, node, failures, write)
    _ng_platform(tmp, node, failures, write)
    failures.extend(_new_slot_gate_cases(tmp))
    # dependency_read_completeness：读依赖失败不得被吞（依赖面：SQL 载体／反查扫描；`var.json` 三态在 params_paths 块）
    failures.extend(_dependency_read_cases(tmp))
    # registry_single_load：注册表事实源一次加载（check --controls／itemids 两面；params 面在 params_paths 块）
    failures.extend(_registry_single_load_cases(tmp))
    # parameter_request_identity 序1：四类请求身份的 default/strict 真实 rc 与 stdout
    failures.extend(_request_identity_matrix(tmp))
    failures.extend(_request_identity_shape_cases(tmp))
    # beforeload_effective_keys 序2：直属 beforeload 后的有效键（含与序1身份隔离的组合）
    failures.extend(_beforeload_matrix(tmp))
    # beforeload_effective_keys 同请求多键：确定缺参与未知并存 / 仅未知
    failures.extend(_beforeload_perkey_regression(tmp))
    # request_supply_boundary_regressions 返修：请求目标/供给边界与 beforeload 未知不得假绿
    failures.extend(_repair_regression_cases(tmp))
    # 请求完成状态：目标未知即使需求集为空也不得打印请求级 ok，并进入 strict 码值
    failures.extend(_request_completion_cases(tmp))
    # 1.9.2 folders_parent_index：folders 检查目标/传入目录与其直接父索引的链接
    failures.extend(_check_folders_direct_parent_index(tmp))
    failures.extend(_style_lex_cases())
    failures.extend(_style_collect_cases(tmp))
    failures.extend(_parallel_failure_cases(tmp))

