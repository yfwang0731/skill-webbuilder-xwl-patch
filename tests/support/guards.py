"""文档守卫标记与函数行数纳管装饰器（无副作用，支持静态 AST 扫描）。"""
from __future__ import annotations

import ast
import collections
import os
import re
from pathlib import Path

_GUARD_RE = re.compile(r"^\s*#\s*guard:\s+([A-Za-z][A-Za-z0-9_.-]*)(?=\s|$)")
_CAP_FNS_REGISTRY: set[str] = set()


def cap(fn):
    """标记受函数行数上限纳管的真实实现。"""
    _CAP_FNS_REGISTRY.add(fn.__name__)
    return fn


def cap_fns() -> tuple[str, ...]:
    return tuple(sorted(_CAP_FNS_REGISTRY))


def scan_target_files(dev_repo_root: str | os.PathLike) -> list[Path]:
    """返回参与 `# guard:` 与 `@_cap` 静态扫描的文件列表（相对序固定）。"""
    root = Path(dev_repo_root)
    files: list[Path] = []
    entry = root / "scripts" / "selftest.py"
    if entry.is_file():
        files.append(entry)
    suite_dir = root / "tests" / "selftest_suites"
    if suite_dir.is_dir():
        for p in sorted(suite_dir.glob("*.py")):
            if p.name != "__init__.py":
                files.append(p)
    return files


def scan_doc_guard_blocks_static(
    dev_repo_root: str | os.PathLike,
) -> tuple[collections.Counter | None, list[tuple[str, int, str]]]:
    """纯静态扫描 `# guard: <id>` 标记，返回 (Counter或None, [(rel_path, lineno, id), ...])。"""
    root = Path(dev_repo_root)
    try:
        files = scan_target_files(root)
        counter: collections.Counter = collections.Counter()
        locations: list[tuple[str, int, str]] = []
        for path in files:
            rel = path.relative_to(root).as_posix()
            text = path.read_text(encoding="utf-8")
            for idx, line in enumerate(text.splitlines(), 1):
                m = _GUARD_RE.match(line)
                if m:
                    gid = m.group(1)
                    counter[gid] += 1
                    locations.append((rel, idx, gid))
        return counter, locations
    except OSError:
        return None, []


def _is_cap_decorator(dec: ast.expr) -> bool:
    if isinstance(dec, ast.Name) and dec.id in ("_cap", "cap"):
        return True
    if isinstance(dec, ast.Attribute) and dec.attr in ("_cap", "cap"):
        return True
    return False


def scan_cap_functions_static(dev_repo_root: str | os.PathLike) -> list[dict]:
    """纯静态 AST 扫描顶层带 `@_cap` / `@cap` 装饰器的函数。

    返回 [{"rel_path": ..., "name": ..., "lineno": ..., "end_lineno": ..., "lines": ...}, ...]。
    不执行任何测试模块即可核对装饰器覆盖与行数上限。
    """
    root = Path(dev_repo_root)
    found: list[dict] = []
    for path in scan_target_files(root):
        rel = path.relative_to(root).as_posix()
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=rel)
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and any(_is_cap_decorator(d) for d in node.decorator_list):
                end_ln = node.end_lineno or node.lineno
                found.append({
                    "rel_path": rel,
                    "name": node.name,
                    "lineno": node.lineno,
                    "end_lineno": end_ln,
                    "lines": end_ln - node.lineno + 1,
                })
    return found
