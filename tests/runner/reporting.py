"""自测基线读取、子检查状态机、汇总与门禁聚合。"""
from __future__ import annotations

import collections
import io
import json
import os
import re

from tests.runner.blocks import (
    BLOCK_IDS,
    BLOCK_PRECONDITIONS,
    BLOCK_SUBCHECKS,
    COMPLETION_STATES,
    REQUIRED_GIT_SUBCHECKS,
)
from tests.support.guards import scan_doc_guard_blocks_static
from tests.support.runtime import BASELINE_PATH, DEV_REPO_ROOT, SKILL_ROOT, STATE


def baseline_read():
    if not os.path.isfile(BASELINE_PATH):
        return None, "missing"
    try:
        with io.open(BASELINE_PATH, encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return None, "badjson"
    if not isinstance(d, dict):
        return None, "notdict"
    return d, None


def load_blocks_baseline():
    data, err = baseline_read()
    if err is None and not (isinstance(data.get("blocks"), list) and data.get("blocks")):
        err = "empty:blocks"
    return list((data or {}).get("blocks") or []), err


def load_doc_guard_baseline():
    data, err = baseline_read()
    if err is not None:
        return collections.Counter(), err
    b = data.get("doc_guard_blocks")
    if not isinstance(b, dict) or not b:
        return collections.Counter(), "empty:doc_guard_blocks"
    if not all(isinstance(k, str) and isinstance(v, int) for k, v in b.items()):
        return collections.Counter(), "badshape:doc_guard_blocks"
    return collections.Counter(b), None


def blk_declared(k: str, txt: str) -> bool:
    return re.search(r"(?<![0-9A-Za-z_-])" + re.escape(k) + r"(?![0-9A-Za-z_-])", txt) is not None


def doc_guard_block_ids():
    counter, _locs = scan_doc_guard_blocks_static(DEV_REPO_ROOT)
    return counter


def doc_guard_block_mismatch():
    base, base_err = load_doc_guard_baseline()
    if base_err is not None:
        return (
            "文档守卫块基线**不可用**（%s）⇒ 无法比对，判红（⛔ 不回退当前源码自举当通过）。"
            "请修复/重建 `%s`。" % (base_err, BASELINE_PATH)
        )
    ids = doc_guard_block_ids()
    if ids is None:
        return "文档守卫块清单跑不起来（读不出自测源文件）—— 本项无法判定，判红"
    miss = sorted(k for k in base if ids.get(k, 0) < base[k])
    if miss:
        return (
            "文档守卫块份数低于基线：%s —— 有守卫被整块删掉 / 被注释 / 同名副本被删"
            "（丢块必须响）；确系**有意退役**时，请显式更新基线，"
            "并在 `CHANGELOG.md` 写明退役项与被撤下的判据。" % miss
        )
    base_total = sum(base.values())
    total = sum(ids.values())
    if total < base_total:
        return "文档守卫块总数 %d < 基线 %d —— 有守卫被删（丢块必须响）。" % (total, base_total)
    new = sorted(k for k in ids if k not in base)
    if new:
        try:
            with open(os.path.join(SKILL_ROOT, "CHANGELOG.md"), encoding="utf-8", newline="") as cf:
                cl_txt = cf.read()
        except OSError as exc:
            return (
                "新增了基线外的守卫块 %s，但读不出 `CHANGELOG.md`（%s）"
                "—— 无法判定是否已声明，判红" % (new, exc)
            )
        undeclared = [k for k in new if not blk_declared(k, cl_txt)]
        if undeclared:
            return (
                "新增了**未在 `CHANGELOG.md` 声明**的守卫块：%s —— 新增＝显式"
                "（在 CHANGELOG 里写一行含**该块名**的话即可；按**独立词**匹配，"
                "`docs.sections.index_contract` 不会被 `docs.examples.schema_address` 顶替）。" % undeclared
            )
    return None


def blocks_baseline_problem(cur_ids=None):
    base, base_err = load_blocks_baseline()
    if base_err is not None:
        return (
            "自检块基线**不可用**（%s）⇒ 无法比对，判红（⛔ 不回退当前块表自举当通过）。"
            "请修复/重建 `%s`。" % (base_err, BASELINE_PATH)
        )
    cur = list(BLOCK_IDS if cur_ids is None else cur_ids)
    miss = [n for n in base if n not in cur]
    if miss:
        return (
            "自检块少于基线：缺 %s —— 有自检块被整块删掉 / 从注册表摘除"
            "（丢块必须响）。确系**有意退役**时，按 `--list-blocks` 现取重抄基线，"
            "并在 `CHANGELOG.md` 写明退役项与被撤下的判据。" % "，".join(miss)
        )
    extra = [n for n in cur if n not in base]
    if extra:
        try:
            with open(os.path.join(SKILL_ROOT, "CHANGELOG.md"), encoding="utf-8", newline="") as cf:
                cl = cf.read()
        except OSError as exc:
            return "自检块多了基线外的 %s，但读不出 `CHANGELOG.md`（%s）—— 判红" % ("，".join(extra), exc)
        und = [n for n in extra if ("`%s`" % n) not in cl]
        if und:
            return (
                "新增了**未在 `CHANGELOG.md` 声明**的自检块：%s —— 新增＝显式"
                "（写一行含 `` `该块名` ``（反引号包裹）的话即可；词边界不算，"
                "否则常见单词会白送声明）。" % "，".join(und)
            )
        proj = [n for n in cur if n in base]
        if proj != base:
            return (
                "自检块**顺序**与基线不一致（块序 ＝ 输出序，重排会让逐行 diff 对照失效）："
                "按基线名投影后为 %s" % "，".join(proj)
            )
        return None
    if cur != base:
        return (
            "自检块**顺序**与基线不一致（块序 ＝ 输出序，重排会让逐行 diff 对照失效）：现序 %s"
            % "，".join(cur)
        )
    return None


def fresh_subchecks(block_id: str) -> dict:
    return {
        sid: {"id": sid, "name": name, "state": "未选择", "reason": "尚未执行"}
        for sid, name in BLOCK_SUBCHECKS.get(block_id, ())
    }


def mark_sub(checks: dict, sid: str, state: str, reason: str) -> None:
    if state not in COMPLETION_STATES:
        raise ValueError("未知完成状态：%s" % state)
    active = STATE["SUBCHECKS"]
    target = active if active else checks
    if sid not in target and sid in checks:
        target = checks
    cur = target.get(sid)
    if cur is None:
        target[sid] = {"id": sid, "name": sid, "state": state, "reason": reason}
        return
    cur["state"] = state
    cur["reason"] = reason


def is_incomplete_subcheck(sub: dict) -> bool:
    st = sub.get("state")
    if st in ("未完成", "未选择"):
        return True
    return sub.get("id") in REQUIRED_GIT_SUBCHECKS and st == "不适用"


def completion_of(failures, checks: dict) -> tuple:
    if failures:
        return "失败", "断言失败 %d 条" % len(failures)
    pending = [c for c in checks.values() if c.get("state") in ("未完成", "未选择")]
    if pending:
        return "未完成", "；".join("%s：%s" % (c["id"], c.get("reason") or c["state"]) for c in pending)
    disallowed_na = [c for c in checks.values() if c.get("id") in REQUIRED_GIT_SUBCHECKS and c.get("state") == "不适用"]
    if disallowed_na:
        return "未完成", "；".join("%s：必需 Git 子检查不得标为不适用" % c["id"] for c in disallowed_na)
    bad = [c for c in checks.values() if c.get("state") not in ("通过", "不适用")]
    if bad:
        return "未完成", "；".join("%s：%s" % (c["id"], c.get("state")) for c in bad)
    return "通过", "必需子检查均已通过"


def block_record(block_id: str, failures, checks: dict) -> dict:
    state, reason = completion_of(failures, checks)
    return {
        "block_id": block_id,
        "state": state,
        "reason": reason,
        "failures": list(failures),
        "subchecks": [checks[sid] for sid, _name in BLOCK_SUBCHECKS.get(block_id, ()) if sid in checks]
        + [checks[sid] for sid in checks if sid not in dict(BLOCK_SUBCHECKS.get(block_id, ()))],
    }


def blocks_unexecuted(block_names) -> list:
    out = []
    for bn in block_names:
        pre = BLOCK_PRECONDITIONS.get(bn)
        if pre is None:
            continue
        root, why, fatal = pre()
        if root is None and not fatal:
            out.append((bn, why))
    return out


def summary_line(registered_names, ran_names, failures, unexecuted, incomplete=()) -> str:
    denom = len(registered_names)
    ran = set(ran_names)
    skipped = dict(unexecuted)
    inc_list = list(dict.fromkeys(n for n in incomplete if n))
    ran_count = sum(1 for n in registered_names if n in ran and n not in skipped)
    missing = [n for n in registered_names if n not in ran and n not in skipped]
    parts = ["%d/%d 块" % (ran_count, denom)]
    if missing:
        parts.append("未跑：" + "、".join(missing))
    if skipped:
        parts.append("未执行：" + "、".join("%s（%s）" % (n, skipped[n]) for n in registered_names if n in skipped))
    if inc_list:
        parts.append("未完成：" + "、".join(inc_list))
    detail = "；".join(parts)
    if failures:
        return "=== selftest FAIL（%s）" % detail
    if inc_list:
        return "=== selftest 未完成（%s）" % detail
    if missing or skipped:
        return "=== selftest OK（%s）" % detail
    return "=== selftest ALL OK"


def as_subchecks(raw) -> dict:
    out = {}
    if not isinstance(raw, list):
        return out
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        out[item["id"]] = {
            "id": item["id"],
            "name": item.get("name") or item["id"],
            "state": item.get("state") or "未选择",
            "reason": item.get("reason") or "",
        }
    return out


def take_worker_record(name: str, payload, proto_fail) -> dict:
    extra = []
    if not isinstance(payload, dict):
        extra.append("块 %s 的 worker JSON 不可用" % name)
        payload = {}
    got_id = payload.get("block_id")
    if got_id != name:
        extra.append("块 %s 的 worker JSON 身份不符（block_id=%r）" % (name, got_id))
    fails = payload.get("failures")
    if not isinstance(fails, list) or any(not isinstance(x, str) for x in fails):
        extra.append("块 %s 的 failures 不是字符串列表" % name)
        fails = []
    checks = as_subchecks(payload.get("subchecks"))
    expected = [sid for sid, _nm in BLOCK_SUBCHECKS.get(name, ())]
    missing = [sid for sid in expected if sid not in checks]
    if missing:
        extra.append("块 %s 缺子检查：%s" % (name, "、".join(missing)))
        for sid in missing:
            mark_sub(checks, sid, "未完成", "worker 未交回该子检查")
    for sid, cur in checks.items():
        if cur.get("state") not in COMPLETION_STATES:
            extra.append("块 %s 的子检查 %s 状态非法：%r" % (name, sid, cur.get("state")))
            mark_sub(checks, sid, "未完成", "worker 交回的完成状态非法")
    if payload.get("state") not in COMPLETION_STATES or not isinstance(payload.get("reason"), str):
        extra.append("块 %s 缺完成状态或理由" % name)
    record = block_record(name, fails, checks)
    if extra or proto_fail:
        record["state"] = "未完成"
        record["reason"] = "；".join([x for x in [proto_fail, *extra, record.get("reason")] if x])
    record["_parent_failures"] = extra
    return record


def aggregate_gate(records) -> tuple:
    base, _base_err = load_blocks_baseline()
    baseline = base if base else list(BLOCK_IDS)
    lines = []
    by_id = {}
    dup = []
    for rec in records:
        bid = rec.get("block_id")
        if bid in by_id:
            dup.append(bid)
        by_id.setdefault(bid, []).append(rec)
    if dup:
        lines.append("[require-all] 重复块：%s" % "、".join(dup))
    missing = [bid for bid in baseline if bid not in by_id]
    extra = [bid for bid in by_id if bid not in baseline]
    if missing:
        lines.append("[require-all] 缺块：%s" % "、".join(missing))
    if extra:
        lines.append("[require-all] 基线外的块：%s" % "、".join(extra))
    failed, undone, proto = [], [], []
    for bid in list(baseline) + [bid for bid in by_id if bid not in baseline]:
        for rec in by_id.get(bid, []):
            subs = "，".join("%s=%s" % (s.get("id"), s.get("state")) for s in rec.get("subchecks") or [])
            lines.append("[block] %s %s：%s%s" % (
                rec.get("block_id"), rec.get("state"), rec.get("reason"),
                ("；子检查 " + subs) if subs else ""))
            if rec.get("_parent_failures") or "worker" in str(rec.get("reason")):
                proto.append(bid)
            if rec.get("state") == "失败" or rec.get("failures"):
                failed.append(bid)
            elif rec.get("state") != "通过":
                undone.append(bid)
            for sub in rec.get("subchecks") or []:
                if sub.get("state") == "失败" and bid not in failed:
                    failed.append(bid)
                elif is_incomplete_subcheck(sub) and bid not in undone and bid not in failed:
                    undone.append(bid)
    if failed:
        lines.append("[require-all] 失败块：%s" % "、".join(dict.fromkeys(failed)))
    if undone:
        lines.append("[require-all] 未完成块：%s" % "、".join(dict.fromkeys(undone)))
    if failed:
        if undone:
            lines.append("[require-all] 同时有断言失败与未完成，按断言失败")
        return 1, lines
    if proto or missing or extra or dup:
        lines.append("[require-all] 门禁未完成：协议、缺块或重复")
        return 2, lines
    if undone:
        lines.append("[require-all] 门禁未完成")
        return 2, lines
    lines.append("[require-all] 必需范围已完整执行")
    return 0, lines
