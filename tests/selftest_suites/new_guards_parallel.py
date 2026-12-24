# -*- coding: utf-8 -*-
"""new_guards 并行派发异常与超时协议测试。"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from unittest import mock as _umock


def _parallel_failure_cases(tmp) -> list:
    """并行派发不得吞掉 worker 块内失败：顶层 failures、退出码与门禁优先级。"""
    fail: list[str] = []
    root = os.path.join(tmp, "parallel_failure_cases")
    os.makedirs(root, exist_ok=True)
    worker = os.path.join(root, "fake_worker.py")
    with open(worker, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(
            "import json, os, sys, time\n"
            "def _arg(flag):\n"
            "    argv = sys.argv\n"
            "    if flag in argv:\n"
            "        i = argv.index(flag)\n"
            "        if i + 1 < len(argv):\n"
            "            return argv[i + 1]\n"
            "    return None\n"
            "name = _arg('--only')\n"
            "result = _arg('--result')\n"
            "with open(os.environ['XWL_FAKE_WORKER_SPEC'], encoding='utf-8') as fh:\n"
            "    spec = json.load(fh)\n"
            "cfg = spec.get(name, {'failures': [], 'exit': 0})\n"
            "if cfg.get('sleep'):\n"
            "    time.sleep(cfg['sleep'])\n"
            "if cfg.get('raw') is not None:\n"
            "    with open(result, 'w', encoding='utf-8') as fh:\n"
            "        fh.write(cfg['raw'])\n"
            "    sys.exit(cfg.get('exit', 0))\n"
            "fails = list(cfg.get('failures') or [])\n"
            "payload = {\n"
            "    'block_id': name,\n"
            "    'state': '失败' if fails else '通过',\n"
            "    'reason': ('断言失败 %d 条' % len(fails)) if fails else 'ok',\n"
            "    'subchecks': [],\n"
            "    'node': '',\n"
            "    'failures': fails,\n"
            "}\n"
            "with open(result, 'w', encoding='utf-8') as fh:\n"
            "    json.dump(payload, fh, ensure_ascii=False)\n"
            "sys.exit(cfg.get('exit', 0))\n"
        )

    def _write_spec(tag, spec):
        path = os.path.join(root, "spec_%s.json" % tag)
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(spec, fh, ensure_ascii=False)
        return path

    @contextlib.contextmanager
    def _temp_env(values):
        saved = {key: (key in os.environ, os.environ.get(key)) for key in values}
        try:
            for key, val in values.items():
                os.environ[key] = val
            yield
        finally:
            for key, (had, old) in saved.items():
                if had:
                    os.environ[key] = old if old is not None else ""
                else:
                    os.environ.pop(key, None)

    def _run_main(tag, names, spec, argv, timeout_override=None):
        import importlib.util as _ilu
        from tests.runner import execution as _exec, reporting as _rep
        from tests.support.runtime import SELFTEST_ENTRY_PATH as _SEP, STATE as _STATE
        _st_mod = sys.modules.get("_ng_selftest_entry")
        if _st_mod is None:
            _sp = _ilu.spec_from_file_location("_ng_selftest_entry", _SEP)
            _st_mod = _ilu.module_from_spec(_sp)
            sys.modules["_ng_selftest_entry"] = _st_mod
            _sp.loader.exec_module(_st_mod)
        spec_path = _write_spec(tag, spec)
        env = {"XWL_SELFTEST_ENTRY": worker, "XWL_FAKE_WORKER_SPEC": spec_path}
        patches = [
            _temp_env(env),
            _umock.patch.object(_st_mod, "BLOCK_IDS", tuple(names)),
            _umock.patch.object(_rep, "BLOCK_IDS", tuple(names)),
            _umock.patch.object(_rep, "load_blocks_baseline", lambda: (list(names), None)),
            _umock.patch.dict(_STATE, dict(_STATE)),
        ]
        if timeout_override is not None:
            patches.append(_umock.patch.object(_exec, "JOB_TIMEOUT", timeout_override))
        buf = io.StringIO()
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            with contextlib.redirect_stdout(buf):
                rc = _st_mod.main(list(argv))
        return rc, buf.getvalue()

    def _check(label, problems):
        if problems:
            fail.extend("%s: %s" % (label, item) for item in problems)
        else:
            print("[ok]  " + label)

    names = ["__p_alpha__", "__p_beta__", "__p_gamma__"]
    spec = {
        "__p_alpha__": {"failures": [], "exit": 0},
        "__p_beta__": {"failures": ["块内失败甲"], "exit": 0},
        "__p_gamma__": {"failures": ["块内失败乙", "块内失败丙"], "exit": 0},
    }
    spec_path = _write_spec("dispatch", spec)
    rdir = os.path.join(root, "dispatch_results")
    os.makedirs(rdir, exist_ok=True)
    probs = []
    from tests.runner import execution as _exec_mod
    with _temp_env({"XWL_SELFTEST_ENTRY": worker,
                    "XWL_FAKE_WORKER_SPEC": spec_path}):
        top_failures, records = _exec_mod.run_parallel_dispatch(
            rdir, [(n, None) for n in names], "", len(names))
    want = ["块内失败甲", "块内失败乙", "块内失败丙"]
    if top_failures != want:
        probs.append("顶层 failures 应 %r，实得 %r" % (want, top_failures))
    got_recs = [r.get("failures") for r in records]
    want_recs = [[], ["块内失败甲"], ["块内失败乙", "块内失败丙"]]
    if got_recs != want_recs:
        probs.append("记录 failures 应原样保留 %r，实得 %r" % (want_recs, got_recs))
    if [r.get("block_id") for r in records] != names:
        probs.append("记录块序应 %r，实得 %r"
                     % (names, [r.get("block_id") for r in records]))
    _check("并行派发顶层 failures 按块序收齐且记录原样保留", probs)

    names_mix = ["__p_one__", "__p_two__"]
    spec_mix = {
        "__p_one__": {"failures": [], "exit": 0},
        "__p_two__": {"failures": ["并存断言失败"], "exit": 3},
    }
    spec_mix_path = _write_spec("dispatch_mix", spec_mix)
    rdir_mix = os.path.join(root, "dispatch_mix_results")
    os.makedirs(rdir_mix, exist_ok=True)
    probs = []
    with _temp_env({"XWL_SELFTEST_ENTRY": worker,
                    "XWL_FAKE_WORKER_SPEC": spec_mix_path}):
        mix_failures, mix_records = _exec_mod.run_parallel_dispatch(
            rdir_mix, [(n, None) for n in names_mix], "", 2)
    if "并存断言失败" not in mix_failures:
        probs.append("顶层 failures 缺块内断言失败：%r" % (mix_failures,))
    if not any("子进程异常退出" in x for x in mix_failures):
        probs.append("顶层 failures 缺协议错条目：%r" % (mix_failures,))
    if [r.get("failures") for r in mix_records] != [[], ["并存断言失败"]]:
        probs.append("记录 failures 被破坏：%r"
                     % ([r.get("failures") for r in mix_records],))
    _check("块内断言失败与协议错并存时两类均入顶层且记录原样", probs)

    names2 = ["__p_pass__", "__p_fail__"]
    spec_fail = {"__p_pass__": {"failures": [], "exit": 0},
                 "__p_fail__": {"failures": ["并行失败探针"], "exit": 0}}
    spec_ok = {"__p_pass__": {"failures": [], "exit": 0},
               "__p_fail__": {"failures": [], "exit": 0}}
    for tag, argv in (("default", []), ("jobs2", ["--jobs", "2"])):
        probs = []
        rc, out = _run_main("nonreq_fail_" + tag, names2, spec_fail, argv)
        if rc != 1:
            probs.append("失败档 rc 应 1，实得 %s" % rc)
        if "[FAIL] 并行失败探针" not in out:
            probs.append("失败档未打印 [FAIL] 并行失败探针：%r" % out)
        if "=== selftest ALL OK" in out:
            probs.append("失败档仍打印裸 === selftest ALL OK：%r" % out)
        _check("非 --require-all %s 失败统一 rc=1 且不假绿" % tag, probs)
        probs = []
        rc, out = _run_main("nonreq_ok_" + tag, names2, spec_ok, argv)
        if rc != 0:
            probs.append("全通过档 rc 应 0，实得 %s" % rc)
        if "=== selftest ALL OK" not in out:
            probs.append("全通过档未打印 === selftest ALL OK：%r" % out)
        _check("非 --require-all %s 全通过 rc=0" % tag, probs)

    req_argv = ["--require-all", "--jobs", "2"]
    probs = []
    rc, out = _run_main("req_ok", names2, spec_ok, req_argv)
    if rc != 0:
        probs.append("全通过 rc 应 0，实得 %s" % rc)
    if "[require-all] 必需范围已完整执行" not in out:
        probs.append("全通过缺门禁完成行：%r" % out)
    _check("--require-all 全通过 rc=0", probs)

    spec_proto = {"__p_pass__": {"failures": [], "exit": 0},
                  "__p_fail__": {"failures": [], "exit": 3}}
    probs = []
    rc, out = _run_main("req_proto", names2, spec_proto, req_argv)
    if rc != 2:
        probs.append("纯协议错 rc 应 2，实得 %s" % rc)
    if "[FAIL] 块 __p_fail__ 的子进程异常退出（rc=3）" not in out:
        probs.append("纯协议错未点名协议失败：%r" % out)
    _check("--require-all 纯协议错 rc=2", probs)

    _timeout = 2
    spec_timeout = {"__p_pass__": {"failures": [], "exit": 0},
                    "__p_fail__": {"failures": [], "exit": 0, "sleep": 15}}
    probs = []
    rc, out = _run_main("req_timeout", names2, spec_timeout, req_argv,
                        timeout_override=_timeout)
    if rc != 2:
        probs.append("纯超时 rc 应 2，实得 %s" % rc)
    _want_timeout = "[FAIL] 块 __p_fail__ 的子进程超过 %d 秒未退出" % _timeout
    if _want_timeout not in out:
        probs.append("纯超时未点名超时块：%r" % out)
    _check("--require-all 纯超时 rc=2", probs)

    names3 = ["__p_a__", "__p_b__", "__p_c__"]
    spec_mixed = {
        "__p_a__": {"failures": [], "exit": 0},
        "__p_b__": {"failures": ["并存断言失败乙"], "exit": 0},
        "__p_c__": {"failures": ["并存断言失败丙"], "exit": 3},
    }
    probs = []
    rc, out = _run_main("req_mixed", names3, spec_mixed, req_argv)
    if rc != 1:
        probs.append("断言失败与协议错并存 rc 应 1，实得 %s" % rc)
    if ("[require-all] 失败块：" not in out
            or "__p_b__" not in out or "__p_c__" not in out):
        probs.append("并存未点名失败块：%r" % out)
    if "[FAIL] 块 __p_c__ 的子进程异常退出（rc=3）" not in out:
        probs.append("并存未点名协议错：%r" % out)
    _check("--require-all 断言失败与协议错并存 rc=1 且两类均点名", probs)

    # R3-01 双向回归：① 已记「通过」的子检查在非 --require-all 模式不得被误报「未完成」；
    # ② 未完成/未选择的子检查在非 --require-all 与 --require-all 两种模式均不得冒充 ALL OK。
    _pass_payload = json.dumps({
        "block_id": "__p_pass__",
        "state": "通过",
        "reason": "ok",
        "subchecks": [{"id": "block", "name": "block", "state": "通过", "reason": "ok"},
                      {"id": "sub.ok", "name": "sub.ok", "state": "通过", "reason": "已执行"}],
        "node": "",
        "failures": [],
    }, ensure_ascii=False)
    _inc_payload = json.dumps({
        "block_id": "__p_inc__",
        "state": "未完成",
        "reason": "sub.miss：尚未执行",
        "subchecks": [{"id": "block", "name": "block", "state": "通过", "reason": "ok"},
                      {"id": "sub.miss", "name": "sub.miss", "state": "未完成", "reason": "尚未执行"}],
        "node": "",
        "failures": [],
    }, ensure_ascii=False)
    probs = []
    rc, out = _run_main("sub_ok_default", ["__p_pass__"],
                        {"__p_pass__": {"raw": _pass_payload, "exit": 0}}, ["--jobs", "2"])
    if rc != 0 or "=== selftest ALL OK" not in out or "未完成" in out:
        probs.append("默认模式已通过子检查被误报：rc=%s out=%r" % (rc, out))
    _check("R3-01 正向：默认模式已通过子检查不得误报未完成", probs)

    probs = []
    rc_d, out_d = _run_main("sub_inc_default", ["__p_inc__"],
                            {"__p_inc__": {"raw": _inc_payload, "exit": 0}}, ["--jobs", "2"])
    if rc_d != 0 or "ALL OK" in out_d or "=== selftest 未完成" not in out_d or "__p_inc__" not in out_d:
        probs.append("默认模式未完成子检查冒充 ALL OK：rc=%s out=%r" % (rc_d, out_d))
    rc_r, out_r = _run_main("sub_inc_req", ["__p_inc__"],
                            {"__p_inc__": {"raw": _inc_payload, "exit": 0}}, ["--require-all", "--jobs", "2"])
    if rc_r != 2 or "ALL OK" in out_r or "=== selftest 未完成" not in out_r or "__p_inc__" not in out_r:
        probs.append("完整模式未完成子检查未阻断：rc=%s out=%r" % (rc_r, out_r))
    _check("R3-01 反向：未完成子检查在默认与完整模式均不得冒充 ALL OK", probs)

    # R4-01 回归：① 必需 Git 子检查误标「不适用」不得判通过/ALL OK；
    # ② 混合真实失败与未完成时仍以失败优先（rc=1）；③ 实际全部通过时 --allow-nogit 仍可 ALL OK。
    from tests.runner import reporting as _rep
    probs = []
    _na_checks = {
        "block": {"id": "block", "name": "block", "state": "通过", "reason": "ok"},
        "git.chron": {"id": "git.chron", "name": "git.chron", "state": "不适用", "reason": "mis-marked"},
        "git.dist": {"id": "git.dist", "name": "git.dist", "state": "通过", "reason": "ok"},
        "git.contract_scan": {"id": "git.contract_scan", "name": "git.contract_scan", "state": "通过", "reason": "ok"},
    }
    _st_na, _rsn_na = _rep.completion_of([], _na_checks)
    if _st_na != "未完成":
        probs.append("必需 Git 子检查误标不适用未拦截：state=%r reason=%r" % (_st_na, _rsn_na))
    _na_rec = _rep.block_record("docs", [], _na_checks)
    if _na_rec.get("state") != "未完成":
        probs.append("block_record 未拦截不适用：rec=%r" % (_na_rec,))
    _all_recs = [_rep.block_record(b, [], {"block": {"id": "block", "name": "block", "state": "通过", "reason": "ok"}})
                 for b in _rep.BLOCK_IDS if b != "docs"]
    _all_recs.append(_na_rec)
    _g_rc, _g_lines = _rep.aggregate_gate(_all_recs)
    if _g_rc != 2 or "必需范围已完整执行" in "\n".join(_g_lines):
        probs.append("aggregate_gate 未拦截 docs git 不适用：rc=%s lines=%r" % (_g_rc, _g_lines))
    _check("R4-01 回归：必需 Git 子检查误标不适用不得判为完整", probs)

    probs = []
    _st_mix, _ = _rep.completion_of(["真实断言失败"], _na_checks)
    _mix_rec = _rep.block_record("docs", ["真实断言失败"], _na_checks)
    _inc_other = _rep.block_record("platform", [], {"block": {"id": "block", "name": "block", "state": "通过", "reason": "ok"},
                                                    "js.node_check_many": {"id": "js.node_check_many", "name": "js.node_check_many", "state": "未完成", "reason": "无 node"}})
    _mix_recs = [_rep.block_record(b, [], {"block": {"id": "block", "name": "block", "state": "通过", "reason": "ok"}})
                 for b in _rep.BLOCK_IDS if b not in ("docs", "platform")]
    _mix_recs.extend([_mix_rec, _inc_other])
    _m_rc, _m_lines = _rep.aggregate_gate(_mix_recs)
    if _st_mix != "失败" or _m_rc != 1 or "按断言失败" not in "\n".join(_m_lines):
        probs.append("混合失败与未完成未失败优先：st=%r rc=%s lines=%r" % (_st_mix, _m_rc, _m_lines))
    _check("R4-01 回归：失败与必需 Git 未完成并存时失败优先（rc=1）", probs)

    probs = []
    _ok_payload = json.dumps({
        "block_id": "__p_pass__",
        "state": "通过",
        "reason": "ok",
        "subchecks": [{"id": "block", "name": "block", "state": "通过", "reason": "ok"}],
        "node": "",
        "failures": [],
    }, ensure_ascii=False)
    _rc_ok, _out_ok = _run_main("real_allow_nogit", ["__p_pass__"],
                                {"__p_pass__": {"raw": _ok_payload, "exit": 0}},
                                ["--allow-nogit", "--jobs", "2"])
    if _rc_ok != 0 or "=== selftest ALL OK" not in _out_ok:
        probs.append("真实通过加 --allow-nogit 被误判未完成：rc=%s out=%r" % (_rc_ok, _out_ok))
    _check("R4-01 回归：未发生降级时 --allow-nogit 仍可 ALL OK", probs)

    return fail

