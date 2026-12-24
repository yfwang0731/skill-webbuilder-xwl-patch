# -*- coding: utf-8 -*-
"""Node 探测、JS 语法单段/批量校验、注释剥离与错误摘要。"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile

from wb_xwl.diffguard import _cap_run

def _norm_exe(p: str) -> str:
    """把 MSYS/Git-Bash 风格路径（/c/Users/...）转成 Windows 原生路径。"""
    if os.name == "nt" and re.match(r"^/[a-zA-Z]/", p):
        p = p[1] + ":" + p[2:]
    return p

def find_node(explicit: str | None = None) -> str | None:
    if explicit:
        p = _norm_exe(explicit)
        return p if os.path.exists(p) else None
    env = os.environ.get("NODE_BIN")
    if env:
        p = _norm_exe(env)
        if os.path.exists(p):
            return p
    return shutil.which("node") or shutil.which("node.exe")

_NODE_PROBE_CACHE: dict = {}

def _probe_node(exe) -> bool:
    """执行器是不是 node：跑 `--version`，首行须是 v 加数字再加一个点。

    跑不起来或不匹配 ⇒ False。`None` 由调用方另判（那是「不可用」，不是「不是 node」）。
    同一进程、同一路径只跑一次，结果放 `_NODE_PROBE_CACHE`（测试可清空）。
    """
    if not exe:
        return False
    cached = _NODE_PROBE_CACHE.get(exe)
    if cached is not None:
        return cached
    ok = False
    try:
        proc = _cap_run([exe, "--version"], timeout=30)
        text = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
        ok = bool(re.match(r"^v\d+\.", text))
    except Exception:  # noqa: BLE001
        ok = False
    _NODE_PROBE_CACHE[exe] = ok
    return ok

_NODE_BATCH_PROBE_JS = """
let raw = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', d => { raw += d; });
process.stdin.on('end', () => {
  let segs;
  try { segs = JSON.parse(raw); } catch (e) { process.exit(3); }
  const out = [];
  for (const s of segs) {
    let rc = 0, err = '';
    try { new Function(s.code); }
    catch (e) {
      rc = 1;
      const name = (e && e.name) ? e.name : 'Error';
      err = name + ': ' + ((e && e.message) ? e.message : String(e));
    }
    out.push({ rc: rc, err: err });
  }
  process.stdout.write(JSON.stringify(out));
});
"""

def _probe_kind(rc, err) -> tuple[str, str]:
    """把一次编译的返回码与诊断收成 ok／syntax／error，口径与单段探针一致。"""
    text = (err or "").strip()
    if rc == 0:
        return "ok", ""
    if rc == 1 and "SyntaxError" in text:
        return "syntax", text
    if not text:
        text = "rc=%s" % rc
    return "error", text

def _node_probe_batch(node, codes) -> list:
    """一次 node 进程验多段。返回与 `codes` 等长的 `(kind, err)`。

    进程起不来、输出不是等长数组 ⇒ 整批 `error`（与单段「不是 syntax 即 error」同口径）。
    """
    if not codes:
        return []
    try:
        proc = _cap_run([node, "-e", _NODE_BATCH_PROBE_JS],
                        input=json.dumps([{"code": c} for c in codes]), timeout=300)
        if proc.returncode == 0:
            got = json.loads(proc.stdout)
            if isinstance(got, list) and len(got) == len(codes):
                return [_probe_kind(g.get("rc"), g.get("err") or "") for g in got]
        err = ((proc.stderr or "") or (proc.stdout or "")).strip() or "rc=%s" % proc.returncode
    except Exception as exc:  # noqa: BLE001
        err = "node 调用失败: %s" % exc
    return [("error", err) for _c in codes]

def _js_verdicts(node_exe, codes) -> list:
    """多段事件一次判定。返回与 `codes` 等长的状态串。

    对象字面量复验只对「裸验是 syntax 且 strip 后以 `{` 开头以 `}` 结尾」的那些发第二批。
    """
    if not codes:
        return []
    if node_exe is None:
        return ["unavailable" for _c in codes]
    if not _probe_node(node_exe):
        return ["error:不是 node 可执行" for _c in codes]
    first = _node_probe_batch(node_exe, list(codes))
    retry = [i for i, ((kind, _err), code) in enumerate(zip(first, codes))
             if kind == "syntax" and code.strip().startswith("{") and code.strip().endswith("}")]
    second = {}
    if retry:
        again = _node_probe_batch(node_exe, ["(" + codes[i] + ")" for i in retry])
        second = dict(zip(retry, again))
    out = []
    for i, (kind, err) in enumerate(first):
        if kind == "ok":
            out.append("ok")
            continue
        if kind == "error":
            out.append("error:" + (err or ""))
            continue
        if i in second:
            kind2, err2 = second[i]
            if kind2 == "ok":
                out.append("ok")
            elif kind2 == "error":
                out.append("error:" + (err2 or ""))
            else:
                out.append("bad:" + ((err2 or err) or ""))
            continue
        out.append("bad:" + (err or ""))
    return out

def _js_verdict(node_exe, code) -> str:
    """单个事件的状态：`ok`／`bad:<诊断>`／`error:<诊断>`／`unavailable`。

    四层，按结构化事实分，⛔ 不许只看诊断前缀：
      1. 执行器身份：`None` ⇒ unavailable；`--version` 对不上 ⇒ error（都不得进 bad）；
      2. `--check` 返回码：ok／syntax／error；
      3. 对象字面量复验：裸验 `syntax` 且 `strip` 后 `{…}` ⇒ 包一层括号再验；
         裸验 `error` ⇒ 直接 error，⛔ 不重试；形态不匹配的 syntax ⇒ bad；
      4. 异常已在第 2 层收成 error。
    """
    got = _js_verdicts(node_exe, [code])
    return got[0] if got else "error:node 调用失败"

def node_check(node: str, code: str) -> tuple[bool, str]:
    """用 node --check 校验一段 JS 语法。返回 (ok, 错误信息)。

    注意：某些事件（如 tagEvents）的值是 **JSON 对象字面量字符串**
    （形如 `{"beforeedit": function(e){...}}`）。`node --check` 在"语句位置"看到
    以 `{` 开头的代码会当成块语句 → 误报。故先裸验，失败且形如对象字面量时，
    再包一层括号（表达式位置）复验，通过即视为合法。
    """
    candidates = [code]
    stripped = code.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        candidates.append("(" + code + ")")

    last_err = ""
    for cand in candidates:
        ok, err = _node_check_once(node, cand)
        if ok:
            return True, ""
        last_err = err
    return False, last_err

def _node_check_once(node: str, code: str) -> tuple[bool, str]:
    fd, tmp = tempfile.mkstemp(suffix=".js", prefix="xwl_ev_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(code)
        proc = _cap_run(
            [node, "--check", tmp],
            timeout=60,
        )
        if proc.returncode == 0:
            return True, ""
        return False, (proc.stderr or proc.stdout).strip()
    except Exception as exc:  # noqa: BLE001
        return False, f"node 调用失败: {exc}"
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass

_NODE_BATCH_JS = """
let raw = '';
process.stdin.setEncoding('utf8');
process.stdin.on('data', d => { raw += d; });
process.stdin.on('end', () => {
  let segs;
  try { segs = JSON.parse(raw); } catch (e) { process.exit(3); }
  const out = [];
  for (const s of segs) {
    let ok = false, err = '';
    const tries = [s.code];
    const t = (s.code || '').trim();
    if (t.startsWith('{') && t.endsWith('}')) tries.push('(' + s.code + ')');
    for (const c of tries) {
      try { new Function(c); ok = true; err = ''; break; }
      catch (e) { err = (e && e.message) ? e.message : String(e); }
    }
    out.push({ ok: ok, err: err });
  }
  process.stdout.write(JSON.stringify(out));
});
"""

def node_check_many(node: str, codes: list) -> list:
    """批量校验多段 JS，返回与 `codes` 等长的 [(ok, err)]。

    **为什么批量**：逐段调 `node --check` 每次都要付 node 冷启动；事件段多时，逐段校验
    会让进程启动开销占主导。批量后同样内容一次进程搞定。

    **正确性怎么保证**：批量结果只用来**证明「合法」** —— 能让 `new Function` 编译过就一定
    也能过 `node --check`（后者是把 .js 包一层函数体编译，与 `new Function` 同语义）。
    凡是批量判**不合法**的，一律回到权威路径 `node_check`（真的 `node --check`）逐段复核。
    代价只在"确实有报错"时才付，而那种情况本来就很少。

    这条复核不能省：`new Function` 比 `node --check` **更严** —— Node 22 的 `--check`
    在 CJS 解析失败时会**自动按 ESM 重试**（`--experimental-detect-module` 默认开），
    因此接受**顶层 `await` / `import` / `export`**，而 `new Function` 不接受。
    实测：漏掉复核会让批量驱动的误报无法回落到权威结论。
    """
    if not codes:
        return []
    results = None
    try:
        proc = _cap_run(
            [node, "-e", _NODE_BATCH_JS],
            input=json.dumps([{"code": c} for c in codes]),
            timeout=300,
        )
        if proc.returncode == 0:
            got = json.loads(proc.stdout)
            if isinstance(got, list) and len(got) == len(codes):
                results = [(bool(g.get("ok")), (g.get("err") or "").strip()) for g in got]
    except Exception:  # noqa: BLE001
        results = None
    if results is None:
        return [node_check(node, c) for c in codes]
    for i, (ok, _err) in enumerate(results):
        if not ok:
            results[i] = node_check(node, codes[i])
    return results

def _js_err_head(err: str) -> str:
    """从 node `--check` 的 stderr 里取**真正的诊断行**（供 ⑥ / ⑥-ext 报错正文用）。

    ⚠️（诊断首行）stderr 首行形如 `<临时文件>:<行>` —— 那临时文件由本工具写、跑完即删
    ⇒ 它是**死链、无信息量**，真正的 `SyntaxError: …` 在后面。
    ⚠️（批 C·C3）取「**行首**是错误类名」的那一行 —— ⛔ 不能只判「含 `Error`」，否则**路径**里带
    `Error` 的行（如 `C:\\Error\\xwl_ev_ab.js:1`）会被误当诊断；「含 `Error`」降为**次级**判据；
    再取不到 ⇒ 退化为「去掉首行后的首个非空行」；仍取不到 ⇒ `语法错误`。
    ⛔ 调用方**必须保留** `[FAIL] ⑥ … JS 语法错误: ` 前缀（守卫 ⑤ 按 `[FAIL] ⑥ configs.` 计条数）。
    """
    lines = (err or "").splitlines()
    for ln in lines:
        s = ln.strip()
        if re.match(r"^[A-Za-z_$][\w$]*Error\b", s):
            return s
    for ln in lines:
        s = ln.strip()
        if "Error" in s:
            return s
    for ln in lines[1:]:
        if ln.strip():
            return ln.strip()
    return "语法错误"

def strip_js_comments(js: str) -> str:
    """去掉 JS 的 `//` 行注释与 `/* */` 块注释（引号内不动）。

    目的：注释掉的 `out:` / `params:` 不该被当成有效传参点。注意只按**行**删注释、
    保留换行，避免把后面的代码粘到注释行上。
    """
    out: list[str] = []
    i, n, quote = 0, len(js), None
    while i < n:
        ch = js[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(js[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and js[i + 1] == "/":
            while i < n and js[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and js[i + 1] == "*":
            i += 2
            while i + 1 < n and not (js[i] == "*" and js[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)

def _js_of(node):
    """收集节点上的全部 JS 文本（configs 的字符串值 + events）。"""
    out = []
    c = node.get("configs")
    if isinstance(c, dict):
        out += [v for v in c.values() if isinstance(v, str)]
    ev = node.get("events")
    if isinstance(ev, dict):
        out += [v for v in ev.values() if isinstance(v, str)]
    return out

def _js_fields(node):
    """按页面结构列出 JS 文本及其配置/事件字段身份。"""
    fields = []
    configs = node.get("configs")
    if isinstance(configs, dict):
        for key, value in configs.items():
            if isinstance(value, str):
                fields.append(("configs.%s" % key, value))
    events = node.get("events")
    if isinstance(events, dict):
        for key, value in events.items():
            if isinstance(value, str):
                fields.append(("events.%s" % key, value))
    return fields

