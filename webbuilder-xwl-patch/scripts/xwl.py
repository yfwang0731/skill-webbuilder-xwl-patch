#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WebBuilder XWL Patch 命令行启动入口。

外部 CLI 入口保持不变：`python <SKILL_ROOT>/scripts/xwl.py <command> ...`。
核心实现位于同级 `wb_xwl/` 包中；本文件不转导内部函数。
"""
from __future__ import annotations

import os
import sys


def main(argv=None) -> int:
    scripts_dir = os.path.dirname(os.path.abspath(__file__))
    pkg_init = os.path.join(scripts_dir, "wb_xwl", "__init__.py")
    if not os.path.isfile(pkg_init):
        sys.stderr.write(
            f"[FAIL] 安装不完整：缺少 {pkg_init}。请重新安装或确认完整复制 scripts/wb_xwl/ 目录。\n"
        )
        return 2
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from wb_xwl.cli import main as cli_main
    return cli_main(argv)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except BrokenPipeError:
        # 下游提前关管道（如 `xwl.py dump big.xwl | head -1`）：不吐 traceback、按 0 退出。
        # 仅捕获 BrokenPipeError，不扩到 OSError，避免吞掉真实 IO 错误。
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except OSError:
            pass
        raise SystemExit(0)
