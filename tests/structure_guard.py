#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""开发仓静态结构守卫（纯标准库 + AST）。

起因：入口壳、实现模块、自测套件与模块依赖关系若只靠人工评审约束，
新增代码容易重新堆回入口或超长模块，并引入隐蔽的顶层环或延迟导入蔓延。
"""
from __future__ import annotations

import argparse
import ast
import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ENTRY_CAPS: dict[str, int] = {
    "webbuilder-xwl-patch/scripts/xwl.py": 60,
    "scripts/selftest.py": 300,
}

WB_MODULE_DEFAULT_MAX = 600
WB_MODULE_RATCHETS: dict[str, int] = {
    "beforeload.py": 848,
    "params.py": 841,
    "diffguard.py": 756,
    "check.py": 718,
    "requests_xwl.py": 690,
    "codec.py": 679,
}

WB_FUNC_DEFAULT_MAX = 150
WB_FUNC_RATCHETS: dict[str, int] = {
    "beforeload.py:_beforeload_param_effect": 240,
    "check.py:cmd_check": 374,
    "cli.py:build_parser": 219,
    "diffguard.py:cmd_diffguard": 246,
    "inspect_fields.py:cmd_schema": 217,
    "patch.py:_cmd_patch_locked": 186,
    "patch.py:apply_ops": 300,
}

SUITE_MODULE_DEFAULT_MAX = 800
SUITE_MODULE_RATCHETS: dict[str, int] = {
    "new_guards_cli.py": 1256,
    "docs_xfile.py": 1197,
    "bc_contract.py": 818,
}

SUITE_FUNC_DEFAULT_MAX = 400
SUITE_FUNC_RATCHETS: dict[str, int] = {
    "diffguard.py::_check_diffguard": 558,
}

LAZY_IMPORT_RATCHETS: dict[tuple[str, str], int] = {
    ("cli", "files"): 1,
    ("requests_xwl", "beforeload"): 2,
    ("slots", "controls"): 6,
    ("tree", "controls"): 1,
    ("tree", "itemids"): 3,
    ("tree", "patch"): 1,
    ("tree", "slots"): 1,
}


def _collect_cap_bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    cap_names: set[str] = {"_cap"}
    mod_aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "tests.support.guards":
            for alias in node.names:
                if alias.name == "cap":
                    cap_names.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "tests.support.guards":
                    mod_aliases.add(alias.asname or alias.name)
    return cap_names, mod_aliases


def _is_cap_decorator(dec: ast.expr, cap_names: set[str], mod_aliases: set[str]) -> bool:
    if isinstance(dec, ast.Name) and dec.id in cap_names:
        return True
    if isinstance(dec, ast.Attribute) and dec.attr == "cap":
        try:
            owner = ast.unparse(dec.value)
        except Exception:  # noqa: BLE001
            return False
        return owner in mod_aliases
    return False


def _func_line_count(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    end_ln = node.end_lineno if node.end_lineno is not None else node.lineno
    return end_ln - node.lineno + 1


def _extract_wb_imports(node: ast.Import | ast.ImportFrom, valid_mods: set[str]) -> list[str]:
    targets: list[str] = []
    if isinstance(node, ast.ImportFrom):
        if node.level > 0:
            if node.module is None:
                for alias in node.names:
                    if alias.name in valid_mods:
                        targets.append(alias.name)
            else:
                head = node.module.split(".")[0]
                if head in valid_mods:
                    targets.append(head)
        elif node.module:
            parts = node.module.split(".")
            if parts[0] == "wb_xwl":
                if len(parts) == 1:
                    for alias in node.names:
                        if alias.name in valid_mods:
                            targets.append(alias.name)
                elif parts[1] in valid_mods:
                    targets.append(parts[1])
    else:
        for alias in node.names:
            parts = alias.name.split(".")
            if parts[0] == "wb_xwl" and len(parts) >= 2 and parts[1] in valid_mods:
                targets.append(parts[1])
    return targets


def _find_cycles(graph: dict[str, set[str]], nodes: list[str]) -> list[list[str]]:
    visited: set[str] = set()
    on_stack: set[str] = set()
    stack: list[str] = []
    cycles: list[list[str]] = []

    def dfs(current: str) -> None:
        visited.add(current)
        on_stack.add(current)
        stack.append(current)
        for nxt in sorted(graph.get(current, ())):
            if nxt not in visited:
                dfs(nxt)
            elif nxt in on_stack:
                start_idx = stack.index(nxt)
                cycles.append(stack[start_idx:] + [nxt])
        stack.pop()
        on_stack.remove(current)

    for node in nodes:
        if node not in visited:
            dfs(node)
    return cycles


def _read_and_parse(path: Path, rel: str, errors: list[str]) -> tuple[str, ast.Module] | None:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        errors.append(f"结构守卫读取失败：{rel}（{exc}）")
        return None
    try:
        tree = ast.parse(text, filename=rel)
    except SyntaxError as exc:
        errors.append(f"结构守卫解析失败：{rel}（{exc}）")
        return None
    return text, tree


def _collect_imports(
    tree: ast.Module,
    mod_name: str,
    valid_mods: set[str],
    top_graph: dict[str, set[str]],
    lazy_counts: dict[tuple[str, str], int],
) -> None:
    def walk(node: ast.AST, inside_deferred: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                walk(child, True)
            elif isinstance(child, (ast.Import, ast.ImportFrom)):
                for dst in _extract_wb_imports(child, valid_mods):
                    if dst == mod_name:
                        continue
                    if inside_deferred:
                        edge = (mod_name, dst)
                        lazy_counts[edge] = lazy_counts.get(edge, 0) + 1
                    else:
                        top_graph[mod_name].add(dst)
            else:
                walk(child, inside_deferred)

    walk(tree, False)


def check_structure(dev_repo_root: str | os.PathLike) -> list[str]:
    """检查开发仓静态结构上限、棘轮与依赖图，返回错误列表。"""
    errors: list[str] = []
    root = Path(dev_repo_root)
    if not root.is_dir():
        return [f"结构守卫输入无效：根目录不存在或不是目录：{root}"]

    for rel_entry, cap in ENTRY_CAPS.items():
        entry_path = root / rel_entry
        if not entry_path.is_file():
            errors.append(f"结构守卫缺入口文件：{rel_entry}")
            continue
        parsed = _read_and_parse(entry_path, rel_entry, errors)
        if parsed is None:
            continue
        line_count = len(parsed[0].splitlines())
        if line_count > cap:
            errors.append(f"入口壳超限：{rel_entry} 为 {line_count} 行，上限 {cap} 行")

    wb_dir = root / "webbuilder-xwl-patch" / "scripts" / "wb_xwl"
    suites_dir = root / "tests" / "selftest_suites"
    if not wb_dir.is_dir():
        errors.append("结构守卫缺实现包目录：webbuilder-xwl-patch/scripts/wb_xwl")
        wb_files: list[Path] = []
    else:
        wb_files = sorted(wb_dir.glob("*.py"))
        wb_modules = [path for path in wb_files if path.name != "__init__.py"]
        if not wb_modules:
            errors.append("结构守卫空扫描集合：webbuilder-xwl-patch/scripts/wb_xwl 无业务模块")

    if not suites_dir.is_dir():
        errors.append("结构守卫缺自测套件目录：tests/selftest_suites")
        suite_files: list[Path] = []
    else:
        suite_files = sorted(suites_dir.glob("*.py"))
        suite_modules = [path for path in suite_files if path.name != "__init__.py"]
        if not suite_modules:
            errors.append("结构守卫空扫描集合：tests/selftest_suites 无套件模块")

    valid_mods = {path.stem for path in wb_files}
    top_graph: dict[str, set[str]] = defaultdict(set)
    lazy_counts: dict[tuple[str, str], int] = {}

    for path in wb_files:
        rel = f"webbuilder-xwl-patch/scripts/wb_xwl/{path.name}"
        parsed = _read_and_parse(path, rel, errors)
        if parsed is None:
            continue
        text, tree = parsed
        line_count = len(text.splitlines())
        if path.name != "__init__.py":
            limit = WB_MODULE_RATCHETS.get(path.name, WB_MODULE_DEFAULT_MAX)
            if line_count > limit:
                kind = "存量模块突破棘轮" if path.name in WB_MODULE_RATCHETS else "实现模块超限"
                errors.append(f"{kind}：wb_xwl/{path.name} 为 {line_count} 行，上限 {limit} 行")
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                func_key = f"{path.name}:{node.name}"
                func_lines = _func_line_count(node)
                limit = WB_FUNC_RATCHETS.get(func_key, WB_FUNC_DEFAULT_MAX)
                if func_lines > limit:
                    kind = "存量函数突破棘轮" if func_key in WB_FUNC_RATCHETS else "顶层函数超限"
                    errors.append(f"{kind}：wb_xwl/{func_key} 为 {func_lines} 行，上限 {limit} 行")
        _collect_imports(tree, path.stem, valid_mods, top_graph, lazy_counts)

    if wb_files:
        for cycle in _find_cycles(top_graph, sorted(valid_mods)):
            errors.append(f"顶层导入环：{' -> '.join(cycle)}")
        for edge, count in sorted(lazy_counts.items()):
            src_mod, dst_mod = edge
            if edge not in LAZY_IMPORT_RATCHETS:
                errors.append(f"新增延迟导入边：{src_mod}->{dst_mod}（{count} 条）")
            elif count > LAZY_IMPORT_RATCHETS[edge]:
                errors.append(
                    f"延迟导入边次数超棘轮：{src_mod}->{dst_mod} 为 {count} 条，上限 {LAZY_IMPORT_RATCHETS[edge]} 条"
                )

    for path in suite_files:
        rel = f"tests/selftest_suites/{path.name}"
        parsed = _read_and_parse(path, rel, errors)
        if parsed is None:
            continue
        text, tree = parsed
        line_count = len(text.splitlines())
        if path.name != "__init__.py":
            limit = SUITE_MODULE_RATCHETS.get(path.name, SUITE_MODULE_DEFAULT_MAX)
            if line_count > limit:
                kind = "存量套件突破棘轮" if path.name in SUITE_MODULE_RATCHETS else "自测套件超限"
                errors.append(f"{kind}：{rel} 为 {line_count} 行，上限 {limit} 行")
        cap_names, cap_mod_aliases = _collect_cap_bindings(tree)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if any(_is_cap_decorator(dec, cap_names, cap_mod_aliases) for dec in node.decorator_list):
                    continue
                func_key = f"{path.name}::{node.name}"
                func_lines = _func_line_count(node)
                limit = SUITE_FUNC_RATCHETS.get(func_key, SUITE_FUNC_DEFAULT_MAX)
                if func_lines > limit:
                    kind = "存量未纳管测试函数突破棘轮" if func_key in SUITE_FUNC_RATCHETS else "未纳管测试函数超限"
                    errors.append(f"{kind}：{func_key} 为 {func_lines} 行，上限 {limit} 行")

    return errors


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_func(name: str, total_lines: int, indent: str = "") -> str:
    body_lines = max(1, total_lines - 1)
    lines = [f"{indent}def {name}():"]
    for _ in range(body_lines):
        lines.append(f"{indent}    pass")
    return "\n".join(lines) + "\n"


def _pad_module(content: str, target_lines: int) -> str:
    current = len(content.splitlines())
    if current >= target_lines:
        return content
    extra = "\n".join(["x = 1"] * (target_lines - current)) + "\n"
    return content + extra


def _make_compliant_tree(base: Path) -> None:
    _write_text(base / "webbuilder-xwl-patch/scripts/xwl.py", "def main():\n    return 0\n")
    _write_text(base / "scripts/selftest.py", "def main():\n    return 0\n")
    _write_text(base / "webbuilder-xwl-patch/scripts/wb_xwl/__init__.py", "")
    _write_text(base / "webbuilder-xwl-patch/scripts/wb_xwl/alpha.py", "def run():\n    return 1\n")
    _write_text(base / "webbuilder-xwl-patch/scripts/wb_xwl/beta.py", "def run():\n    return 2\n")
    _write_text(base / "tests/selftest_suites/__init__.py", "")
    _write_text(base / "tests/selftest_suites/sample.py", "def check():\n    return True\n")


def _run_selftest() -> int:
    failures: list[str] = []
    cases_run = 0

    def expect_hit(label: str, builder, expected_sub: str) -> None:
        nonlocal cases_run
        cases_run += 1
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            target = builder(root)
            errs = check_structure(target)
            if not any(expected_sub in err for err in errs):
                failures.append(f"{label} 未命中预期「{expected_sub}」，实际={errs}")

    def expect_clean(label: str, builder) -> None:
        nonlocal cases_run
        cases_run += 1
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            builder(root)
            errs = check_structure(root)
            if errs:
                failures.append(f"{label} 应通过，实际={errs}")

    # 1. 入口壳超限
    def case_entry_xwl(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "webbuilder-xwl-patch/scripts/xwl.py", _pad_module("x = 0\n", 61))
        return root

    def case_entry_selftest(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "scripts/selftest.py", _pad_module("x = 0\n", 301))
        return root

    expect_hit("1a-xwl-entry-over", case_entry_xwl, "入口壳超限：webbuilder-xwl-patch/scripts/xwl.py")
    expect_hit("1b-selftest-entry-over", case_entry_selftest, "入口壳超限：scripts/selftest.py")

    # 2. 新 wb_xwl 模块 > 600
    def case_new_wb_mod(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "webbuilder-xwl-patch/scripts/wb_xwl/gamma.py", _pad_module("", 601))
        return root

    expect_hit("2-new-wb-module-over", case_new_wb_mod, "实现模块超限：wb_xwl/gamma.py")

    # 3. 存量 wb_xwl 模块棘轮 +1
    def case_ratchet_wb_mod(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "webbuilder-xwl-patch/scripts/wb_xwl/codec.py", _pad_module("", 680))
        return root

    expect_hit("3-wb-module-ratchet-plus1", case_ratchet_wb_mod, "存量模块突破棘轮：wb_xwl/codec.py")

    # 4. 新 wb_xwl 顶层函数 > 150
    def case_new_wb_func(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "webbuilder-xwl-patch/scripts/wb_xwl/alpha.py", _make_func("big_fn", 151))
        return root

    expect_hit("4-new-wb-func-over", case_new_wb_func, "顶层函数超限：wb_xwl/alpha.py:big_fn")

    # 5. 存量 wb_xwl 顶层函数棘轮 +1
    def case_ratchet_wb_func(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "webbuilder-xwl-patch/scripts/wb_xwl/cli.py", _make_func("build_parser", 220))
        return root

    expect_hit("5-wb-func-ratchet-plus1", case_ratchet_wb_func, "存量函数突破棘轮：wb_xwl/cli.py:build_parser")

    # 6. 新套件模块 > 800
    def case_new_suite_mod(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "tests/selftest_suites/extra.py", _pad_module("", 801))
        return root

    expect_hit("6-new-suite-module-over", case_new_suite_mod, "自测套件超限：tests/selftest_suites/extra.py")

    # 7. 存量套件模块棘轮 +1
    def case_ratchet_suite_mod(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "tests/selftest_suites/bc_contract.py", _pad_module("", 819))
        return root

    expect_hit("7-suite-module-ratchet-plus1", case_ratchet_suite_mod, "存量套件突破棘轮：tests/selftest_suites/bc_contract.py")

    # 8. 未挂 @_cap 新测试函数 > 400
    def case_new_suite_func(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "tests/selftest_suites/sample.py", _make_func("big_test", 401))
        return root

    expect_hit("8-new-uncapped-suite-func", case_new_suite_func, "未纳管测试函数超限：sample.py::big_test")

    # 8b. 无关 @cap / @foo.cap 不得绕过 400 行限制
    def case_fake_cap_dec(root: Path) -> Path:
        _make_compliant_tree(root)
        body = "def cap(fn):\n    return fn\n@cap\n" + _make_func("big_fake_cap", 401)
        _write_text(root / "tests/selftest_suites/sample.py", body)
        return root

    expect_hit("8b-unrelated-cap-decorator", case_fake_cap_dec, "未纳管测试函数超限：sample.py::big_fake_cap")

    # 9. 存量 _check_diffguard 棘轮 +1
    def case_ratchet_suite_func(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "tests/selftest_suites/diffguard.py", _make_func("_check_diffguard", 559))
        return root

    expect_hit("9-diffguard-ratchet-plus1", case_ratchet_suite_func, "存量未纳管测试函数突破棘轮：diffguard.py::_check_diffguard")

    # 10. 顶层导入环
    def case_top_cycle(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "webbuilder-xwl-patch/scripts/wb_xwl/alpha.py", "from . import beta\n")
        _write_text(root / "webbuilder-xwl-patch/scripts/wb_xwl/beta.py", "from wb_xwl import alpha\n")
        return root

    expect_hit("10-top-import-cycle", case_top_cycle, "顶层导入环：")

    # 11. 新增未登记延迟导入边
    def case_new_lazy(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "webbuilder-xwl-patch/scripts/wb_xwl/alpha.py", "def run():\n    from . import beta\n    return beta\n")
        return root

    expect_hit("11-new-lazy-edge", case_new_lazy, "新增延迟导入边：alpha->beta")

    # 12. 既有延迟导入边次数 +1
    def case_lazy_plus1(root: Path) -> Path:
        _make_compliant_tree(root)
        _write_text(root / "webbuilder-xwl-patch/scripts/wb_xwl/files.py", "def f():\n    return 1\n")
        _write_text(
            root / "webbuilder-xwl-patch/scripts/wb_xwl/cli.py",
            "def a():\n    from . import files\n    return files\n"
            "def b():\n    from wb_xwl.files import f\n    return f\n",
        )
        return root

    expect_hit("12-lazy-edge-plus1", case_lazy_plus1, "延迟导入边次数超棘轮：cli->files 为 2 条，上限 1 条")

    # 13. 缺失根目录/目录/入口或空扫描 fail-closed
    expect_hit("13a-missing-root", lambda root: root / "missing", "根目录不存在")

    def case_missing_wb_dir(root: Path) -> Path:
        _make_compliant_tree(root)
        for path in (root / "webbuilder-xwl-patch/scripts/wb_xwl").glob("*"):
            path.unlink()
        (root / "webbuilder-xwl-patch/scripts/wb_xwl").rmdir()
        return root

    def case_missing_suites_dir(root: Path) -> Path:
        _make_compliant_tree(root)
        for path in (root / "tests/selftest_suites").glob("*"):
            path.unlink()
        (root / "tests/selftest_suites").rmdir()
        return root

    def case_missing_xwl(root: Path) -> Path:
        _make_compliant_tree(root)
        (root / "webbuilder-xwl-patch/scripts/xwl.py").unlink()
        return root

    def case_missing_selftest(root: Path) -> Path:
        _make_compliant_tree(root)
        (root / "scripts/selftest.py").unlink()
        return root

    def case_empty_wb(root: Path) -> Path:
        _make_compliant_tree(root)
        (root / "webbuilder-xwl-patch/scripts/wb_xwl/alpha.py").unlink()
        (root / "webbuilder-xwl-patch/scripts/wb_xwl/beta.py").unlink()
        return root

    def case_empty_suites(root: Path) -> Path:
        _make_compliant_tree(root)
        (root / "tests/selftest_suites/sample.py").unlink()
        return root

    expect_hit("13b-missing-wb-dir", case_missing_wb_dir, "缺实现包目录")
    expect_hit("13c-missing-suites-dir", case_missing_suites_dir, "缺自测套件目录")
    expect_hit("13d-missing-xwl", case_missing_xwl, "缺入口文件：webbuilder-xwl-patch/scripts/xwl.py")
    expect_hit("13e-missing-selftest", case_missing_selftest, "缺入口文件：scripts/selftest.py")
    expect_hit("13f-empty-wb", case_empty_wb, "空扫描集合：webbuilder-xwl-patch/scripts/wb_xwl")
    expect_hit("13g-empty-suites", case_empty_suites, "空扫描集合：tests/selftest_suites")

    # 14. 合规合成树阳性对照
    expect_clean("14-compliant-tree", _make_compliant_tree)

    if failures:
        for line in failures:
            print(f"[FAIL] {line}")
        return 1
    print(f"[ok] structure_guard --selftest 全部通过（{cases_run}/{cases_run} 断言）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="开发仓静态结构守卫")
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parent.parent),
        help="开发仓根目录（默认 skill/）",
    )
    parser.add_argument(
        "--selftest",
        action="store_true",
        help="在临时目录运行合成树自测",
    )
    args = parser.parse_args(argv)
    if args.selftest:
        return _run_selftest()
    errors = check_structure(args.root)
    if errors:
        for err in errors:
            print(f"[FAIL] {err}")
        return 1
    print("[ok] structure_guard 静态结构检查通过（入口壳/模块/函数/套件/依赖图/延迟导入）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
