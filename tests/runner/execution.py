"""自测块加载、串行与并行调度（含超时与协议异常检测）。"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import traceback

from tests.runner.blocks import BLOCK_PRECONDITIONS, BLOCK_SUITE_FILES
from tests.runner.reporting import (
    block_record,
    fresh_subchecks,
    mark_sub,
    take_worker_record,
)
from tests.support.runtime import (
    SELFTEST_ENTRY_PATH,
    STATE,
    SUITE_DIR,
    rmtree_force,
)

JOB_TIMEOUT = 1800
try:
    JOB_TIMEOUT = int(os.environ.get("XWL_SELFTEST_JOB_TIMEOUT") or JOB_TIMEOUT)
except ValueError:
    pass

_SUITE_MODULES: dict[str, object] = {}


def load_suite(suite_name: str):
    """按套件名加载 tests/selftest_suites/<suite_name>.py 并缓存。"""
    mod = _SUITE_MODULES.get(suite_name)
    if mod is not None:
        return mod
    path = os.path.join(str(SUITE_DIR), suite_name + ".py")
    spec = importlib.util.spec_from_file_location("xwl_selftest_suite_" + suite_name, path)
    if spec is None or spec.loader is None:
        raise ImportError("读不到自检套件：%s" % path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    sync_module_state(mod, STATE["SUBCHECKS"])
    spec.loader.exec_module(mod)
    sync_module_state(mod, STATE["SUBCHECKS"])
    _SUITE_MODULES[suite_name] = mod
    return mod


def sync_module_state(mod, checks: dict) -> None:
    """将当前块的门禁与子检查表显式同步到套件模块（无 globals() 复制）。"""
    mod.REQUIRE_ALL = STATE["REQUIRE_ALL"]
    mod._SUBCHECKS = checks
    mod._mark_sub = mark_sub


def resolve_block_fn(block_id: str):
    suite_name, fn_name = BLOCK_SUITE_FILES[block_id]
    mod = load_suite(suite_name)
    fn = getattr(mod, fn_name, None)
    if not callable(fn):
        raise AttributeError("自检套件 %s 没有可调用的 %s" % (suite_name, fn_name))
    return fn, mod


def skipped_record(name: str, reason: str) -> dict:
    checks = fresh_subchecks(name)
    for sid in checks:
        mark_sub(checks, sid, "未完成", reason)
    return {
        "block_id": name,
        "state": "未完成",
        "reason": reason,
        "failures": [],
        "subchecks": list(checks.values()),
    }


def _activate_block(name: str, mod) -> dict:
    checks = fresh_subchecks(name)
    STATE["SUBCHECKS"] = checks
    if mod is not None:
        sync_module_state(mod, checks)
    return checks


def _close_block(checks: dict, failures) -> None:
    if failures:
        if checks.get("block", {}).get("state") == "未选择":
            mark_sub(checks, "block", "失败", "块内断言失败 %d 条" % len(failures))
    else:
        if checks.get("block", {}).get("state") == "未选择":
            mark_sub(checks, "block", "通过", "整块执行完毕且无断言失败")
    for sid, cur in list(checks.items()):
        if sid != "block" and cur.get("state") == "未选择":
            mark_sub(checks, sid, "未完成", "块结束时该子检查未给出状态")


def run_block(name: str, fn, node, mod=None):
    checks = _activate_block(name, mod)
    block_failures: list[str] = []
    tmp = tempfile.mkdtemp(prefix=f"xwl_selftest_{name}_")

    def write(rel: str, text: str, bom: bool = False) -> str:
        p = os.path.join(tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            if bom:
                fh.write(b"\xef\xbb\xbf")
            fh.write(text.encode("utf-8"))
        return p

    try:
        try:
            fn(tmp, node, block_failures, write)
        except KeyboardInterrupt:
            raise
        except (MemoryError, SystemError):
            raise
        except BaseException as exc:  # noqa: BLE001
            tb = traceback.format_exc(limit=6)
            block_failures.append(f"块 {name} 内抛出 {type(exc).__name__}: {exc}\n{tb.rstrip()}")
    finally:
        rmtree_force(tmp)
    _close_block(checks, block_failures)
    return block_failures, block_record(name, block_failures, checks)


def run_serial(block_ids, node):
    failures: list[str] = []
    records = []
    for name in block_ids:
        pre = BLOCK_PRECONDITIONS.get(name)
        if pre is not None:
            root, why, fatal = pre()
            if root is None and not fatal:
                print("[note] 本块未执行：%s（%s）" % (name, why))
                records.append(skipped_record(name, why))
                continue
        fn, mod = resolve_block_fn(name)
        fails, rec = run_block(name, fn, node, mod=mod)
        failures.extend(fails)
        records.append(rec)
    return failures, records


def run_parallel(block_ids, node, jobs: int, entry_path: str | None = None):
    rdir = tempfile.mkdtemp(prefix="xwl_selftest_res_")
    try:
        return run_parallel_dispatch(rdir, block_ids, node, jobs, entry_path=entry_path)
    finally:
        rmtree_force(rdir)


def run_parallel_dispatch(rdir: str, block_ids, node, jobs: int, entry_path: str | None = None):
    norm_ids = [b[0] if isinstance(b, tuple) else b for b in block_ids]
    procs: dict[str, tuple] = {}
    started: dict[str, float] = {}
    timed_out: set[str] = set()
    skipped_names: dict[str, str] = {}
    for name in norm_ids:
        pre = BLOCK_PRECONDITIONS.get(name)
        if pre is None:
            continue
        root, why, fatal = pre()
        if root is None and not fatal:
            print("[note] 本块未执行：%s（%s）" % (name, why))
            skipped_names[name] = why
    pending = [n for n in norm_ids if n not in skipped_names]
    active: list[str] = []
    entry = os.environ.get("XWL_SELFTEST_ENTRY") or entry_path or SELFTEST_ENTRY_PATH
    while pending or active:
        while pending and len(active) < jobs:
            name = pending.pop(0)
            result = os.path.join(rdir, name + ".json")
            cmd = [sys.executable, "-B", entry, "--worker", "--only", name, "--result", result, "--node", node or ""]
            if STATE["ALLOW_NOGIT"]:
                cmd.append("--allow-nogit")
            if STATE["REQUIRE_ALL"]:
                cmd.append("--require-all")
            outlog = os.path.join(rdir, name + ".out")
            errlog = os.path.join(rdir, name + ".err")
            fout = open(outlog, "w", encoding="utf-8")
            ferr = open(errlog, "w", encoding="utf-8")
            proc = subprocess.Popen(
                cmd,
                env={**os.environ, "PYTHONIOENCODING": "utf-8:backslashreplace"},
                stdout=fout,
                stderr=ferr,
            )
            procs[name] = (proc, result, fout, ferr, outlog, errlog)
            started[name] = time.monotonic()
            active.append(name)
        time.sleep(0.1)
        now = time.monotonic()
        for name in list(active):
            if procs[name][0].poll() is not None:
                active.remove(name)
            elif JOB_TIMEOUT > 0 and started[name] + JOB_TIMEOUT < now:
                p = procs[name][0]
                p.kill()
                try:
                    p.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    pass
                timed_out.add(name)
                active.remove(name)

    failures: list[str] = []
    records = []
    for name in norm_ids:
        if name in skipped_names:
            records.append(skipped_record(name, skipped_names[name]))
            continue
        proc, result, fout, ferr, outlog, errlog = procs[name]
        fout.close()
        ferr.close()
        if name in timed_out:
            print("[note] 块 %s 已被兜底超时终止（超过 %ss 未退出）⇒ 以下为**截断**的捕获输出，"
                  "不是该块的完整结果" % (name, JOB_TIMEOUT))
        for path, sink, lbl in ((outlog, sys.stdout, "stdout"), (errlog, sys.stderr, "stderr")):
            try:
                with open(path, "rb") as fh:
                    raw = fh.read()
            except OSError as exc:
                print("[note] 块 %s 的 %s 展示输出读不到（%s）：%s"
                      % (name, lbl, os.path.basename(path), exc))
                continue
            if not raw:
                continue
            try:
                raw.decode("utf-8")
                undecodable = None
            except UnicodeDecodeError as exc:
                undecodable = exc
            text = io.TextIOWrapper(io.BytesIO(raw), encoding="utf-8", errors="replace").read()
            if undecodable is not None:
                print("[note] 块 %s 的 %s 展示输出含非法/被截断的 UTF-8（%s）"
                      "⇒ 已按 U+FFFD 替换后照常回放；判据不受影响（failures 仍据 JSON）"
                      % (name, lbl, undecodable))
            try:
                sink.write(text)
            except Exception as exc:  # noqa: BLE001
                print("[note] 块 %s 的 %s 展示输出写不到目标流：%s" % (name, lbl, exc))
        proto_fail = None
        if name in timed_out:
            proto_fail = "块 %s 的子进程超过 %d 秒未退出（worker 卡住）⇒ 已终止" % (name, JOB_TIMEOUT)
            failures.append(proto_fail)
        elif proc.returncode != 0:
            proto_fail = "块 %s 的子进程异常退出（rc=%s）" % (name, proc.returncode)
            failures.append(proto_fail)
        payload = None
        if not (name in timed_out and not os.path.exists(result)):
            try:
                with open(result, encoding="utf-8") as fh:
                    payload = json.load(fh)
            except Exception as exc:  # noqa: BLE001
                proto_fail = "块 %s 的失败清单读不到：%s" % (name, exc)
                failures.append(proto_fail)
        rec = take_worker_record(name, payload, proto_fail)
        failures.extend(rec.pop("_parent_failures", []))
        failures.extend(rec.get("failures") or [])
        records.append(rec)
    return failures, records
