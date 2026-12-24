# -*- coding: utf-8 -*-
"""共享 CLI 参数组、互斥校验与废弃参数迁移提示。"""
from __future__ import annotations

import argparse
import sys


def add_js_options(parser: argparse.ArgumentParser, *, default_no_js: bool = False) -> None:
    """添加互斥的 `--node` 与 `--no-js`。"""
    grp = parser.add_mutually_exclusive_group()
    grp.add_argument("--node", help="node 可执行文件路径（缺省从 NODE_BIN 与 PATH 找）")
    grp.add_argument("--no-js", action="store_true", default=default_no_js,
                     help="跳过事件 JS 语法校验")


def add_style_option(parser: argparse.ArgumentParser, *, default: str | None, choices: list[str], help_text: str) -> None:
    parser.add_argument("--style-check", choices=choices, default=default, help=help_text)


def add_slot_option(parser: argparse.ArgumentParser, *, default: str, help_text: str) -> None:
    parser.add_argument("--slot-check", choices=["warn", "error"], default=default, help=help_text)


def add_eol_option(parser: argparse.ArgumentParser, *, choices: list[str], default: str, help_text: str) -> None:
    parser.add_argument("--eol", choices=choices, default=default, help=help_text)


def add_indent_option(parser: argparse.ArgumentParser, *, help_text: str = "缩进因子（设计器固定用 1，一般不用改）") -> None:
    parser.add_argument("--indent", type=int, default=1, help=help_text)


def add_controls_option(parser: argparse.ArgumentParser, *, help_text: str) -> None:
    parser.add_argument("--controls", metavar="CONTROLS", help=help_text)


def emit_deprecated(flag: str, replacement: str, *, written: bool = False) -> int:
    """打印废弃参数提示（失效项、替代写法、是否已写入）并返回 rc=2。"""
    state = "已写入" if written else "未写入"
    sys.stderr.write(f"[FAIL] 参数已失效：{flag}\n")
    sys.stderr.write(f"       请改用：{replacement}\n")
    sys.stderr.write(f"       状态：{state}\n")
    return 2


def reject_usage(message: str, hint: str | None = None, *, stream=None) -> int:
    out = stream if stream is not None else sys.stderr
    out.write(f"[FAIL] {message}\n")
    if hint:
        out.write(f"       请改用：{hint}\n")
    return 2


def scan_raw_flags(argv: list[str]) -> set[str]:
    """提取 `--` 之前出现的所有显式长选项名（剥离 `=value`）。"""
    found: set[str] = set()
    for tok in argv:
        if tok == "--":
            break
        if tok.startswith("--") and len(tok) > 2:
            found.add(tok.split("=", 1)[0])
    return found


def check_deprecated_and_raw_conflicts(argv: list[str]) -> int | None:
    """在 argparse 解析前检查已删除选项及被默认值遮蔽的显式冲突。"""
    if not argv:
        return None
    cmd = argv[0]
    rest = argv[1:]
    raw_flags = scan_raw_flags(rest)

    if cmd == "check" and "--strict" in raw_flags:
        return emit_deprecated(
            "check --strict",
            "xwl.py check <file...> --slot-check error",
            written=False,
        )

    if cmd == "folders" and "--register" in rest:
        idx = rest.index("--register")
        if idx + 1 < len(rest):
            nxt = rest[idx + 1]
            if nxt != "--" and not nxt.startswith("-"):
                pos_before = [t for t in rest[:idx] if not t.startswith("-")]
                if pos_before:
                    return emit_deprecated(
                        f"folders <path> --register {nxt}",
                        f"xwl.py folders {pos_before[0]} --register",
                        written=False,
                    )

    if cmd == "new" and "--from-json" in raw_flags:
        conflicts = [f for f in ("--kind", "--title", "--roles") if f in raw_flags]
        if conflicts:
            joined = "、".join(conflicts)
            return reject_usage(
                f"参数冲突：--from-json 不能与 {joined} 同用（未写入）",
                "使用模板时只传 --from-json；要改标题/角色请先改输入 JSON 或建好后再 patch",
            )

    if cmd == "params" and "--list-fields" in raw_flags:
        conflicts = [f for f in ("--module-root", "--upstream", "--strict") if f in raw_flags]
        if conflicts:
            joined = "、".join(conflicts)
            return reject_usage(
                f"参数冲突：--list-fields 不能与 {joined} 同用",
                "列类型用 `xwl.py params --list-fields [--controls CONTROLS]`；核对页面请另跑 `xwl.py params <page.xwl> ...`",
            )

    return None
