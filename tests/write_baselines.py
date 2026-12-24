#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立维护脚本：查看或更新 skill/tests/baseline.json。

默认仅打印差异（不写入），退出码 0（无差异）或 1（有差异）。
传入 `--write` 时显式写入并打印旧/新摘要。
"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEV_REPO_ROOT = os.path.dirname(HERE)
if DEV_REPO_ROOT not in sys.path:
    sys.path.insert(0, DEV_REPO_ROOT)

from tests.runner.blocks import BLOCK_IDS
from tests.runner.reporting import doc_guard_block_ids
from tests.support.runtime import BASELINE_PATH


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="write_baselines.py",
        description="查看或显式更新 skill/tests/baseline.json（默认只报告差异，不写入）",
        allow_abbrev=False,
    )
    ap.add_argument("--write", action="store_true", help="显式写入 tests/baseline.json")
    args = ap.parse_args(argv)

    new_data = {
        "blocks": list(BLOCK_IDS),
        "doc_guard_blocks": dict(sorted((doc_guard_block_ids() or {}).items())),
    }
    old_data = None
    if os.path.isfile(BASELINE_PATH):
        with open(BASELINE_PATH, "r", encoding="utf-8") as fh:
            old_data = json.load(fh)

    same = old_data == new_data
    if not args.write:
        if same:
            print(f"[ok]  基线无差异：{BASELINE_PATH} (blocks={len(new_data['blocks'])}, doc_guard={len(new_data['doc_guard_blocks'])})")
            return 0
        old_blocks = (old_data or {}).get("blocks") or []
        old_dg = (old_data or {}).get("doc_guard_blocks") or {}
        print(f"[diff] 基线存在差异：{BASELINE_PATH}")
        if old_blocks != new_data["blocks"]:
            print(f"  blocks old={old_blocks}")
            print(f"  blocks new={new_data['blocks']}")
        miss_dg = sorted(set(old_dg) - set(new_data["doc_guard_blocks"]))
        add_dg = sorted(set(new_data["doc_guard_blocks"]) - set(old_dg))
        chg_dg = sorted(k for k in set(old_dg) & set(new_data["doc_guard_blocks"]) if old_dg[k] != new_data["doc_guard_blocks"][k])
        if miss_dg or add_dg or chg_dg:
            print(f"  doc_guard missing={miss_dg} added={add_dg} changed={chg_dg}")
        print("  （未写入；确认有意变更后加 --write）")
        return 1

    os.makedirs(os.path.dirname(BASELINE_PATH), exist_ok=True)
    with open(BASELINE_PATH, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(new_data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(f"baseline written: {BASELINE_PATH}（blocks={len(new_data['blocks'])}, doc_guard={len(new_data['doc_guard_blocks'])}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
