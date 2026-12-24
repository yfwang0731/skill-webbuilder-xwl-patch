#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest.py —— xwl.py 自测启动入口（运行器在 tests/runner/，共享助手在 tests/support/）。"""
from __future__ import annotations

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DEV_REPO_ROOT = os.path.dirname(HERE)
if DEV_REPO_ROOT not in sys.path:
    sys.path.insert(0, DEV_REPO_ROOT)

from tests.runner.blocks import (
    BLOCK_IDS,
    BLOCK_PRECONDITIONS,
    FAST_SKIP,
)
from tests.runner.execution import (
    JOB_TIMEOUT,
    resolve_block_fn,
    run_block,
    run_parallel,
    run_serial,
    skipped_record,
)
from tests.runner.reporting import (
    aggregate_gate,
    blocks_baseline_problem,
    blocks_unexecuted,
    is_incomplete_subcheck,
    summary_line,
)
from tests.support.runtime import (
    STATE,
    ensure_utf8_stdio,
    find_node,
)


def _parse_args(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(
        prog="selftest.py",
        description="xwl.py 的自检（内置样本，不依赖外部 xwl 文件）",
        allow_abbrev=False,
    )
    ap.add_argument("--jobs", type=int, default=None,
                    help="并行跑的自检块数（默认 min(6, CPU 数)；1 = 串行，做对照用）")
    ap.add_argument("--fast", action="store_true",
                    help="本地快回路：跳过最贵的两块（diffguard / eol_and_guards）")
    ap.add_argument("--allow-nogit", action="store_true",
                    help="允许在无 .git 时降级（不因 3 族 git 门控守卫没跑而判红；默认无此开关即判红）")
    ap.add_argument("--require-all", action="store_true",
                    help="启用必需范围门禁（与 --fast / --only / --list-blocks / --allow-nogit 互斥）")
    ap.add_argument("--only", default=None, metavar="<块名>",
                    help="只跑指定自检块（最小子集回归）；块名用 --list-blocks 查")
    ap.add_argument("--list-blocks", action="store_true",
                    help="按定义序逐行打印全部自检块名后退出")
    ap.add_argument("--result", default=None, metavar="<路径>",
                    help="配合 --only 额外导出本次结果 JSON（不改变基线校验与退出码）")
    ap.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--node", default=None, help=argparse.SUPPRESS)
    return ap.parse_args(argv)


def _collect_incomplete(recs):
    names = []
    for rec in recs:
        bid = rec.get("block_id")
        if rec.get("state") in ("未完成", "未选择") or any(
            is_incomplete_subcheck(s) for s in rec.get("subchecks") or []
        ):
            if bid not in names and not rec.get("failures"):
                names.append(bid)
    return names


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    raw_flags = {t.split("=", 1)[0] for t in raw_argv if t.startswith("--")}
    if "--profile" in raw_flags:
        sys.stderr.write("[FAIL] 参数已失效：--profile\n")
        sys.stderr.write("       请改用：python scripts/selftest.py --require-all\n")
        sys.stderr.write("       状态：未执行\n")
        return 2
    if "--write-baselines" in raw_flags:
        sys.stderr.write("[FAIL] 参数已失效：--write-baselines\n")
        sys.stderr.write("       请改用：python tests/write_baselines.py（加 --write 才实际写入）\n")
        sys.stderr.write("       状态：未写入\n")
        return 2

    args = _parse_args(raw_argv)
    STATE["ALLOW_NOGIT"] = bool(args.allow_nogit)
    STATE["REQUIRE_ALL"] = bool(args.require_all)

    usage_conflicts = []
    worker = bool(args.worker)
    if worker and (not args.only or not args.result):
        usage_conflicts.append("--worker 必须同时提供 --only 与 --result")
    if args.jobs is not None and args.jobs < 1:
        usage_conflicts.append("--jobs 必须是正整数（收到 %s）" % args.jobs)
    if not worker:
        modes = [n for n, on in (("--list-blocks", args.list_blocks),
                                 ("--only", bool(args.only)),
                                 ("--fast", args.fast)) if on]
        if len(modes) > 1:
            usage_conflicts.append("模式参数互斥：%s 不能同用" % "、".join(modes))
        if args.list_blocks and args.jobs is not None:
            usage_conflicts.append("--list-blocks 不接受 --jobs 参数")
        if args.only and args.jobs is not None and args.jobs > 1:
            usage_conflicts.append("--only 单块运行不接受 --jobs > 1（收到 %s）" % args.jobs)
        if args.result and not args.only:
            usage_conflicts.append("--result 仅配合 --only 使用")
    if args.require_all and not worker and (args.fast or args.only or args.list_blocks or args.allow_nogit):
        hit = [n for n, on in ((" --fast", args.fast), (" --only", args.only),
                               (" --list-blocks", args.list_blocks), (" --allow-nogit", args.allow_nogit)) if on]
        usage_conflicts.append("--require-all 与%s 冲突" % "、".join(x.strip() for x in hit))
    if usage_conflicts:
        for msg in usage_conflicts:
            sys.stderr.write("[usage] %s\n" % msg)
        return 2

    ensure_utf8_stdio()
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass

    if not worker and JOB_TIMEOUT <= 0:
        print("[note] XWL_SELFTEST_JOB_TIMEOUT=%s（≤ 0）⇒ 并行派发的单块兜底超时**已关闭**："
              "worker 若卡死将**无界挂住**（退回旧行为）。" % JOB_TIMEOUT, flush=True)

    if args.list_blocks:
        for bn in BLOCK_IDS:
            print(bn)
        sys.stderr.write(
            "[note] 以上 %d 个是**自检块**（`BLOCK_IDS` 定义序，供 `--only <块名>`）——"
            "区别于 `docs` 内部的 **守卫编号**（那些不是块名）。\n" % len(BLOCK_IDS)
        )
        lb_prob = blocks_baseline_problem()
        if lb_prob:
            sys.stderr.write("[warn] 本清单与基线**不一致**：%s\n" % lb_prob)
        return 0

    if args.only:
        if args.only not in BLOCK_IDS:
            sys.stderr.write("未知自检块：%s\n" % args.only)
            sys.stderr.write("可用自检块（共 %d 个，按定义序）：%s\n"
                             % (len(BLOCK_IDS), "，".join(BLOCK_IDS)))
            return 2
        if not worker:
            others = [n for n in BLOCK_IDS if n != args.only]
            print("[note] 只跑了 `%s`：1/%d 块；未跑 %d 块：%s"
                  % (args.only, len(BLOCK_IDS), len(others), "，".join(others)))
        only_skip = None
        pre = BLOCK_PRECONDITIONS.get(args.only)
        if pre is not None:
            root, why, fatal = pre()
            if root is None and not fatal:
                only_skip = why
        if only_skip is None:
            fn, mod = resolve_block_fn(args.only)
            failures, only_record = run_block(args.only, fn, args.node or None, mod=mod)
        else:
            failures = []
            only_record = skipped_record(args.only, only_skip)
            if not worker:
                print("[note] 本块未执行：%s（%s）" % (args.only, only_skip))
        if not worker:
            blk_prob = blocks_baseline_problem()
            if blk_prob:
                failures = [blk_prob] + list(failures)
            node_here = find_node()
            if args.result:
                with open(args.result, "w", encoding="utf-8") as fh:
                    json.dump({
                        "block_id": only_record.get("block_id"),
                        "state": only_record.get("state"),
                        "reason": only_record.get("reason"),
                        "subchecks": only_record.get("subchecks") or [],
                        "node": node_here,
                        "failures": failures,
                    }, fh, ensure_ascii=False)
                print("[note] 已导出结果 JSON：%s（node: %s）" % (args.result, node_here or "(未找到)"))
            else:
                print("[note] 未给 `--result` ⇒ 只跑并打印、不落 JSON；要落 JSON 才加 `--result <路径>`"
                      "（node: %s）" % (node_here or "(未找到)"))
            if failures:
                for f in failures:
                    print(f"[FAIL] {f}")
            only_unexecuted = [(args.only, only_skip)] if only_skip is not None else []
            only_ran = [] if only_skip is not None else [args.only]
            only_incomplete = _collect_incomplete([only_record]) if only_skip is None else []
            print(summary_line(BLOCK_IDS, only_ran, failures, only_unexecuted, incomplete=only_incomplete))
            return 1 if failures else 0
        with open(args.result, "w", encoding="utf-8") as fh:
            json.dump({
                "block_id": only_record.get("block_id"),
                "state": only_record.get("state"),
                "reason": only_record.get("reason"),
                "subchecks": only_record.get("subchecks") or [],
                "node": find_node(),
                "failures": failures,
            }, fh, ensure_ascii=False)
        return 0

    node = find_node()
    print(f"node: {node or '(未找到，跳过事件 JS 校验)'}", flush=True)

    blocks = list(BLOCK_IDS)
    if args.fast:
        print("[note] --fast：已跳过 diffguard / eol_and_guards"
              "（本地快回路用；CI 与默认档仍全跑）", flush=True)
        fast_skipped = [n for n in blocks if n in FAST_SKIP]
        blocks = [n for n in blocks if n not in fast_skipped]
    else:
        fast_skipped = []

    jobs = args.jobs if args.jobs is not None else min(6, os.cpu_count() or 4)
    failures, records = (
        run_serial(blocks, node) if jobs <= 1
        else run_parallel(blocks, node, jobs, entry_path=os.path.abspath(__file__))
    )
    blk_prob = blocks_baseline_problem()
    if blk_prob:
        failures = [blk_prob] + list(failures)

    print()
    if failures:
        for f in failures:
            print(f"[FAIL] {f}")
    unrun = blocks_unexecuted(BLOCK_IDS)
    ran_names = [n for n in blocks if n not in dict(unrun)]
    if not args.require_all:
        incomplete_names = _collect_incomplete(records)
        print(summary_line(BLOCK_IDS, ran_names, failures, unrun, incomplete=incomplete_names))
        return 1 if failures else 0
    if args.fast:
        for name in fast_skipped:
            records.append(skipped_record(name, "--fast 未选择"))
    rc, lines = aggregate_gate(records)
    incomplete_names = _collect_incomplete(records)
    print(summary_line(BLOCK_IDS, ran_names, failures, unrun, incomplete=incomplete_names))
    for line in lines:
        print(line)
    return rc


if __name__ == "__main__":
    sys.exit(main())
