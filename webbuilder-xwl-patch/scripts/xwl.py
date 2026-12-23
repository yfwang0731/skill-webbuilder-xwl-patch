#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""xwl.py —— WebBuilder .xwl 文件处理工具（纯标准库）

设计目标：把「安全编辑 + 格式校验」从"凭记忆手工做"固化成可复跑的命令。

子命令（15 个）：
  check   <file...>                              十项校验：8 项判定 + 2 项默认只提示（⑧ 加载链完整性 / ⑪ 槽位供给与重复列；⑪ --strict 升级）
  new     <out.xwl> [--kind page|sql]            **从零生成** xwl（内置设计器骨架）
  patch   <file> --ops ops.json                  结构级编辑（改对象 → 按设计器规则重建）
  edit    <file> --old-file O --new-file N       文本级安全替换（锚点按目标换行归一、断言出现次数、拍平多行时警示）
  expand  <file> [--safe]                        单行源 → 设计器同款多行（写盘前语义等价比对）
  diffguard <path...> [--strict]                 相对 git 基线检测「多行内容被压平」（check 查不出的那类）
  paths   <file>                                 列出 sql / serverScript / url 等字段位置
  params  <page.xwl>                             核对「页面 → store → SQL」的传参链路
  itemids <file>                                 注册键重名报告（分级 + 候选清单 + 建议改名）
  sqlrefs <file>                                 校验 {#名字#} 与 serverScript 是否自洽
  folders <path> [--register [NAME]]             folder.json（导航树索引）一致性检查 / 登记
  schema  [<type>] --controls <…controls.json>   查控件注册表（合法 configs / events / 骨架）
  dump    <file>                                 按加载器规则解析后美化输出
  sql     <file>                                 抽取 SQL 文本（正确反转义）
  events  <file> [--outdir DIR]                  抽取事件 JS 到文件

关键实现说明（勿改错）：
  xwl 磁盘形态 = 「字面反斜杠 + 真实换行」的多行字符串。
  加载器先做 text.replaceAll("\\\\(\r\n|\r|\n)", "\\\\n")，即把「反斜杠 + 真实换行」
  替换成 **两个字符**：反斜杠 + 字母 n（JSON 的 \n 转义），再按严格 JSON 解析。
  所以本模块的 loader_text() 必须复刻这一点，且替换目标是 2 个字符而不是换行符。
"""
from __future__ import annotations

import argparse
import collections
import difflib
import functools
import errno
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

BOM = b"\xef\xbb\xbf"
CRLF = "\r\n"
# 任意一种换行（加载器接受三种：`\r\n` / `\r` / `\n`）。
# **切行必须用它，不能用 `text.split(CRLF)`** —— 后者在纯 LF 文件上切不出行
# （整份文件成一个元素），会让逐行检查静默退化成"只看最后一行"。
# 纯 LF 是设计器写在 Linux 服务器上的产物形态，也是 `new` 的默认产出；
# 它在**检出形态**下很稀少，所以这条长期没被测到。
ANY_EOL_RE = re.compile(r"\r\n|\r|\n")

# 风格名 → 真实换行串（`--eol` 的两层规则用**风格名**表达，避免 CR/LF 在字符串里肉眼难辨）
_EOL_CHAR = {"crlf": CRLF, "lf": "\n", "cr": "\r"}
_EOL_NAME = {"crlf": "CRLF", "lf": "LF", "cr": "CR"}


def eol_name(eol: str) -> str:
    """把真实换行串翻回可读风格名（给运行时的换行提示用）。"""
    for _k, _c in _EOL_CHAR.items():
        if eol == _c:
            return _EOL_NAME[_k]
    return "LF"


def eol_styles(text: str) -> set:
    """按「风格集合」返回文本里出现过的换行风格：`{"crlf"}` / `{"lf"}` / `{"cr"}` 的任意子集。

    判据与 `check ②` 同源 —— 混用 = 集合里有 ≥2 个元素；纯 CR = 集合恰为 `{"cr"}`。
    """
    n_crlf = text.count(CRLF)
    n_lf = text.count("\n") - n_crlf
    n_cr = text.count("\r") - n_crlf
    styles: set = set()
    if n_crlf:
        styles.add("crlf")
    if n_lf:
        styles.add("lf")
    if n_cr:
        styles.add("cr")
    return styles


def pick_eol_for_auto(text: str) -> str:
    """`--eol auto` 的两层规则（`patch/expand` 执行整文件 EOL 时共用），返回风格名。

    ① 源**只有一种**风格 → **沿用它**（含纯 CR）；
    ② 源 **≥2 种** → **只在 CRLF/LF 里取多数**；等量（含两者皆 0）取 **CRLF**；**CR 不参与投票**；
    ③ 源**一个换行符都没有** → 回退 **LF**（无从"沿用"；patch/expand 在输出里写明，edit 不打印整文件换行选择）。
    `edit` 不提供 `--eol`：它只为锚点和替换片段选择内部归一风格，未命中区域保持原字节。
    """
    styles = eol_styles(text)
    if not styles:
        return "lf"
    if len(styles) == 1:
        return next(iter(styles))
    n_crlf = text.count(CRLF)
    n_lf = text.count("\n") - n_crlf
    return "crlf" if n_crlf >= n_lf else "lf"


def ensure_utf8_stdio() -> None:
    """把 stdout / stderr 切到 UTF-8，并尽量把 Windows 控制台也切过去。

    本工具的输出**全是中文**，而 Windows 上 Python 的标准流默认跟随控制台代码页
    （实测 GitHub 的 `windows-latest` runner 是 **cp1252**），一 `print` 中文就
    `UnicodeEncodeError: 'charmap' codec can't encode ...` —— 直接崩，且**第一行输出就崩**。
    ubuntu / git-bash 都是 UTF-8，所以这个坑只在 Windows 上炸，很容易漏。
    这里显式切到 UTF-8 + `errors="replace"`：**编码问题不该让工具崩掉**。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001  （流被替换过 / 不支持 reconfigure 时忽略）
            pass
    if os.name == "nt":
        # 让 cmd.exe / PowerShell 也按 UTF-8 解释这些字节，否则中文显示为乱码（等价于 chcp 65001）
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:  # noqa: BLE001
            pass


def safe_relpath(path: str, start: str | None = None) -> str:
    """`os.path.relpath` 的安全版：拿不到相对路径就退回原路径，**绝不抛**。

    Windows 上 `os.path.relpath(p)` 不带 `start` 时会以**当前工作目录**为基准；
    只要 `p` 与 cwd **不在同一个盘符**就抛
    `ValueError: path is on mount 'C:', start on mount 'D:'`。
    实测 GitHub 的 `windows-latest` runner 正好命中：仓库签出在 `D:\\a\\...`、
    而 `TEMP` 在 `C:\\...` —— 一句"提示用户怎么登记"的 print 就把命令打死了。

    相对路径在这里只是**给人看的**（缩短显示），所以拿不到就用绝对路径，不要崩。
    """
    try:
        return os.path.relpath(path, start)
    except ValueError:
        return path


# --------------------------------------------------------------------------- #
# 读写
# --------------------------------------------------------------------------- #
def read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def decode(path: str) -> tuple[str, bool]:
    """返回 (text, has_bom)。"""
    raw = read_bytes(path)
    has_bom = raw[:3] == BOM
    if has_bom:
        raw = raw[3:]
    return raw.decode("utf-8"), has_bom


class XwlWriteError(Exception):
    """写盘失败（目标只读 / 目录不存在 / 路径过长 / 磁盘只读等）。

    单独一个类型，是为了让 `main()` 统一转成可读的 `[FAIL]` + 退出码 2；
    也方便自检脚本断言「写不进去时不冒裸 OSError」。
    """


def _write_file(path: str, data, binary: bool = False) -> None:
    """**所有写盘动作的唯一出口** —— 写不进去时抛 `XwlWriteError`，不冒裸 `OSError`。

    为什么要有这一层：`open(..., "w")` 失败会抛 `OSError`（`PermissionError` /
    `FileNotFoundError` / 路径过长…），使用者看到的会是一段 Python traceback。
    而"目标只读 / 父目录不存在"属于**前置条件不满足**，该给可读提示 + 退出码 2。
    兜在这一层，等于 6 个写盘调用点全部兜住。

    `UnicodeError` 一并兜：它**不是** `OSError` 的子类，所以原来漏在外面。
    正常路径下 `_quote` 已把孤立代理项转义掉，这里是第二道防线
    （写盘出口不该有任何一类"裸异常"漏出去）。
    """
    # 目标已存在但不可写 → 直接报。理由：`os.replace` 在 POSIX 上只受**目录**写权限约束，
    # 目录可写就能把**只读文件**悄悄换掉（`chmod 444` 的目标照样被覆盖）—— 那会让
    # 「目标只读 ⇒ rc=2」这条既有承诺在 Linux 上失效。`os.access` 同时认 Windows 只读属性与 POSIX 权限位。
    if os.path.exists(path) and not os.access(path, os.W_OK):
        raise XwlWriteError(f"无法写入 {path}：目标不可写（只读）")
    tmp = None
    try:
        # 原子写：先写**同目录**临时文件、再 `os.replace()` 覆盖目标。
        # 中途失败（磁盘满 / 进程被杀）只会留下临时文件，**目标内容不变**（不再被截断）。
        d = os.path.dirname(os.path.abspath(path)) or "."
        fd, tmp = tempfile.mkstemp(prefix=".xwlw_", suffix=".tmp", dir=d)
        if binary:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        else:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(data)
        if os.path.exists(path):        # mkstemp 建的是 0600，替换前恢复目标原有权限位
            try:
                os.chmod(tmp, os.stat(path).st_mode & 0o777)
            except OSError:
                pass
        os.replace(tmp, path)
        tmp = None
    except (OSError, UnicodeError) as exc:
        # UnicodeError 没有 .strerror，所以用 getattr 取
        raise XwlWriteError(f"无法写入 {path}：{getattr(exc, 'strerror', None) or exc}") from None
    finally:
        if tmp is not None:
            try:
                os.remove(tmp)
            except OSError:
                pass


def write_text(path: str, text: str) -> None:
    """按给定的文本**原样**落盘（UTF-8 无 BOM；newline='' 关掉自动换行转换）。

    注意**不做换行转换** —— 落盘后的换行完全由调用方给的字符串决定。
    """
    _write_file(path, text)


def write_bytes(path: str, data: bytes) -> None:
    """二进制落盘（目前只用于 `.bak` 备份），失败同样抛 `XwlWriteError`。"""
    _write_file(path, data, binary=True)


def normalize_eol(text: str, eol: str = CRLF) -> str:
    """把任意换行统一成 `eol`（用于 old/new 片段的归一化，便于用 LF 书写片段）。

    ⚠️ 调用方必须传**目标文件的实际换行**（见 `cmd_edit`）。写死 CRLF 会引出两个缺陷：
    **LF 文件上跨行锚点永远匹配不到**（报「锚点出现次数: 0」，
    看着像用户写错了锚点）；**单行锚点 + 多行 new 会把 LF 文件写成 CRLF/LF 混用**。
    两者都已改为按目标换行归一。
    """
    return re.sub(r"\r\n|\r|\n", eol, text)


# 续行符 = 反斜杠 + 真实换行，是多行字符串在磁盘上的形态（见 SKILL.md 2.1）
CONT_RE = re.compile(r"\\(?:\r\n|\r|\n)")


def count_cont(text: str) -> int:
    """数片段里「续行符」的个数 —— 用于识别「把多行拍平」这种静默语义损坏。"""
    return len(CONT_RE.findall(text))


def _byte_len(s: str) -> int:
    """字符串落盘后的字节数（**只用于打印进度**）。

    为什么不能直接 `len(s.encode("utf-8"))`：值里若含孤立代理项会抛
    UnicodeEncodeError —— 而"打印一行进度"绝不该是崩溃点。实测这在
    `patch` 的半途（已打印 `[ok] 已应用 N 个 op`、还没写盘）就把进程打崩，
    退出码 1、并附一段 Python traceback。这里兜住：代理项按 WTF-8 的 3 字节计。
    """
    try:
        return len(s.encode("utf-8"))
    except UnicodeEncodeError:
        return len(s.encode("utf-8", "surrogatepass"))


# --------------------------------------------------------------------------- #
# 加载器等价解析
# --------------------------------------------------------------------------- #
def loader_text(text: str) -> str:
    """复刻加载器：把「反斜杠 + 真实换行」转成「反斜杠 + 字母 n」。"""
    return re.sub(r"\\(?:\r\n|\r|\n)", r"\\n", text)


def _finite_float(s: str) -> float:
    """`json.loads` 的 `parse_float`：拒绝**溢出**成非有限值的字面量（`1e999` → `inf`）。

    `parse_constant` 只接 `NaN`/`Infinity` 这两个 **token**，接不到字面量溢出。这里与
    `_reject_nonfinite` 同族文案：不是有限浮点 ⇒ `ValueError`，否则原样返回。
    """
    v = float(s)
    if not math.isfinite(v):
        raise ValueError("非有限数值 `%s` 不是合法 xwl（org.json 会把它当字符串，且工具写不回）" % s)
    return v


def _reject_nonfinite(name: str):
    """`json.loads` 的 `parse_constant` 回调：**拒绝** `NaN` / `Infinity` / `-Infinity`。

    Python 的 `json.loads` 默认接受这三个 token（`allow_nan=True`），而它们**不是合法 JSON**：
    工具会把 `NaN` 读成 `float nan`、再用 `repr()` 写出小写 `nan`（非法）⇒ 往返必失败；
    而框架的 `org.json` 把 `NaN` 当**字符串** `"NaN"`（`stringToValue` 只对数字/`-` 开头转数字）
    ⇒ 「工具放行、框架读到另一种类型」。故这里显式抛错，让 `check` ④ 直接判失败（假阴性转真报）。
    """
    raise ValueError("非有限数值 `%s` 不是合法 xwl（org.json 会把它当字符串，且工具写不回）" % name)


def _strip_trailing_commas(t: str) -> str:
    """删掉**字符串之外**的「尾随逗号」（`,` 之后只剩空白、再遇 `}` 或 `]`）。

    起因（为什么要对齐尾随逗号）：加载器是 org.json，它**接受** `{"a":1,}` 这种尾随逗号；
    而 Python 的 `json.loads` 会报 `Illegal trailing comma` ⇒ 若直接拿后者下结论，
    **框架明明能加载**的文件会被 ④ 判 FAIL。「工具比框架还严」会破坏 ④ 的保真承诺
    （④ 只说明解析阶段接受该文本；`patch/expand` 另需可安全整份重建，页面可用性另看结构检查和设计器验收），
    故在解析前先把这类逗号归一掉。

    字符串感知（安全边界）：逐字符扫描，用**未转义**的 `"` 翻转「在字符串内」标志、用 `\\`
    跟踪转义态，**只在字符串外**删逗号 ⇒ `{"s":"a,}"}` 里字符串内的 `,}` 原样保留、取值不变。

    已知未对齐面（本轮**只做尾随逗号**）：加载器还接受单引号键 / 未引号键 / 未引号值 / 相邻的贪婪
    `{...}{...}`（只取第一个）—— 这些**不在本函数**做，由 `loader_normalize` ＋ `loader_parse`
    处理（`check`／`params`／`dump` 共用）；⛔ 本函数只管尾随逗号，别再往里塞别的。
    而 `\\x` 非标准转义**不在任何宽容面之内**：加载器**同样拒绝** ⇒ 工具报 ④ FAIL 是正确的。
    ⚠️ **不等于全等价**：加载器比工具的宽容面更宽（键名含 `-` 的未引号键仍不认），见 `references/faq.md` ④。
    """
    out = []
    in_str = False
    esc = False
    n = len(t)
    for i, c in enumerate(t):
        if in_str:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
            out.append(c)
            continue
        if c == ",":
            j = i + 1
            while j < n and t[j] in " \t\r\n":
                j += 1
            if j < n and t[j] in "}]":
                continue            # 尾随逗号 ⇒ 丢弃（其后只剩空白 + 闭括号）
        out.append(c)
    return "".join(out)


def loader_normalize(t: str) -> str:
    """把加载器（org.json）接受、但 Python `json` 拒绝的形态归一到标准 JSON。

    四类（⛔ 不扩面）：
      · 单引号串（键 / 值）⇒ 双引号串；
      · `{` 或**对象内** `,` 之后「未加引号的标识符紧跟 `:`」⇒ 给该标识符补双引号（**键**）；
      · `:` / `[` / **数组内** `,` 之后的**未引号「值」**（裸 token）⇒ 补双引号；
      · 相邻贪婪 `{...}{...}` —— ⚠️ 本条**不在这里处理**：由 `loader_parse` 用 `raw_decode`
        量出第一个对象的右边界（加载器读到第一个闭括号就收工）。

    字符串感知：字符串内部的 `{` `}` `[` `]` `,` `:` 一律不参与判定（只在串外换引号 / 补引号）。
    ⚠️ **转义原样透传**：`\\x` 这类非标准转义**不修**，交给 `json` 判错 —— 加载器同样拒绝它，
    ⇒ ④ 该 FAIL，这一条是**故意**不宽松的。

    起因（为什么它在解析层、而不是 ④ 的私有函数）：它原名 `_check_wide_normalize`，只被 `check`
    的 ④ 调用 ⇒ 同一份文件 `check` 说"能加载"、`params`／`dump` 说"不能"（**同一事实两套结论**，
    就是本段要修的病）。提成公共层后由 `loader_parse` 统一调用，三条命令共用一份归一化
    ⇒ 结构上不可能再各说一套。
    ⛔ `patch`／`edit`／`expand` **仍走 `parse_xwl`**（`load_xwl` 的 `loader` 开关默认关）——
    把"加载器能读"的文件当成**可安全重排**的对象是另一件事，本段不做。

    ⚠️ **token 面在两处有意不对称**：
      · 键：`[A-Za-z0-9_$.]` —— ⛔ **不含 `-`**：`{ a-b: 1 }` 这类未引号键**仍判 ④ FAIL**
        （加载器接受、工具不认 = **已知能力边界**，见 `references/faq.md` ④）。⛔ 别为了让它过
        而把 `-` 加进**键**的 token 面 —— 那会把"键名拼错"变成"静默补引号"。
      · 值：`[A-Za-z_$][A-Za-z0-9_$.-]*` —— **含 `-`**（值可能是 `abc-def`）；且**必须字母/`_`/`$` 开头**
        ⇒ `85` / `-8.5` / `1e5` 这类合法 JSON 数字**不补引号**。
    裸 token 的判定与 org.json 的 `stringToValue` 对齐：`true`／`false`／`null`（精确匹配）与
    数字原样输出，其余裸 token 一律当**字符串**补引号（`truex` 也会被补 —— 与加载器一致）。
    ⚠️ 已知未覆盖：`-abc` 这种以 `-` 开头但**不是数字**的裸值不补引号（仍判错）；当前语料零实例。
    """
    out: list[str] = []
    i = 0
    n = len(t)
    in_quote = ""
    want = ""                  # "" ＝ 不期待；`key` ＝ 期待键；`val` ＝ 期待值
    stack: list[str] = []      # 容器栈（`obj` / `arr`）—— 决定 `,` 之后是键还是值
    while i < n:
        c = t[i]
        if in_quote:
            if c == "\\":
                out.append(t[i:i + 2])      # 转义对原样透传（`\x` 就此保留，交给 json 判错）
                i += 2
                continue
            if c == in_quote:
                out.append('"')
                in_quote = ""
                i += 1
                continue
            out.append('\\"' if c == '"' else c)   # 单引号串里的裸 `"` 需转义后才能放进双引号串
            i += 1
            continue
        if c == '"' or c == "'":
            in_quote = c
            out.append('"')
            i += 1
            want = ""
            continue
        if c == "{":
            out.append(c)
            stack.append("obj")
            i += 1
            want = "key"
            continue
        if c == "[":
            out.append(c)
            stack.append("arr")
            i += 1
            want = "val"
            continue
        if c == "}" or c == "]":
            if stack:
                stack.pop()
            out.append(c)
            i += 1
            want = ""
            continue
        if c == ",":
            out.append(c)
            i += 1
            # 对象里的 `,` 后面是**键**，数组里的 `,` 后面是**值** —— 靠容器栈分辨
            want = "val" if (stack and stack[-1] == "arr") else "key"
            continue
        if c == ":":
            out.append(c)
            i += 1
            want = "val"
            continue
        # ---- 裸 token（键位 / 值位，两套 token 面）----
        if want == "key" and (c.isalnum() or c in "_$."):
            j = i
            while j < n and (t[j].isalnum() or t[j] in "_$."):
                j += 1
            k = j
            while k < n and t[k] in " \t\r\n":
                k += 1
            if k < n and t[k] == ":":
                out.append('"' + t[i:j] + '"')     # 未引号键 ⇒ 补引号
            else:
                out.append(t[i:j])
            i = j
            want = ""
            continue
        if want == "val" and (c.isalnum() or c in "_$.-"):
            j = i
            while j < n and (t[j].isalnum() or t[j] in "_$.-"):
                j += 1
            tok = t[i:j]
            # ⚠️ `NaN` / `Infinity`（及 `-Infinity`，它以 `-` 开头、下面这条正则本来就不匹配）**不补引号**：
            #   它们是 `_reject_nonfinite` 专门要拒绝的非有限数值 token，属**另一条**既有判断
            #   （"工具放行、框架读到另一种类型"⇒ 假阴性转真报）。本段只补「加载器当字符串读的裸值」，
            #   ⛔ 不顺手改这条；否则 `{"a":NaN}` 会被归一成 `"NaN"`、④ 由红转绿 —— 那是**另一个决定**。
            if (tok in ("true", "false", "null", "NaN", "Infinity")
                    or re.match(r"-?\d", tok)
                    or not re.match(r"[A-Za-z_$][A-Za-z0-9_$.-]*$", tok)):
                out.append(tok)                     # 字面量 / 非有限值 / 数字 / 面外形态 ⇒ 原样
            else:
                out.append('"' + tok + '"')         # 未引号值 ⇒ 补引号（当字符串，与加载器一致）
            i = j
            want = ""
            continue
        if c not in " \t\r\n":
            want = ""
        out.append(c)
        i += 1
    return "".join(out)


def loader_parse(text: str):
    """**按加载器的宽容面**解析 xwl —— `check ④`、`params`、`dump`、上游/观测扫描及
    `edit` 写后提示共用同一套归一化与解析规则。

    与 `parse_xwl` 只差一步：解析前多跑一次 `loader_normalize`。
    ⭐ **取值一律交回 `parse_xwl`**：这里只用 `raw_decode` **量出第一个对象的右边界**
    （相邻贪婪 `{...}{...}` 时加载器读到第一个闭括号就收工），再把 `{` 起的那段前缀原文交给
    `parse_xwl` 重新解析。
    起因（不这么做会漏什么）：若在这里自己 `json.loads` 一遍，"取值"就有了**两份实现**；
    将来有人把 `parse_xwl` 收严（修 bug / 堵漏洞）时，这条宽容入口会变成**第二次机会**、
    把变异**救活** ⇒ 守卫形同虚设。故边界可以在这里量，**取值必须回落公共入口**。

    已知边界（与 ④ 的历史行为一致）：前导内容里含**未配对引号**时，归一化会被那个引号带偏
    ⇒ 仍判解析失败（加载器本身接受）—— 见 `references/faq.md` ④。
    """
    t = _strip_trailing_commas(loader_normalize(loader_text(text)))
    pos = t.find("{")
    if pos < 0:
        raise ValueError("文件里找不到 `{` —— 不是 xwl 内容（空文件或纯文本）")
    end = json.JSONDecoder(strict=False,
                           parse_constant=_reject_nonfinite,
                           parse_float=_finite_float).raw_decode(t[pos:])[1]
    return parse_xwl(t[:pos + end])


def loader_parse_or_none(text: str):
    """`loader_parse` 的**薄包装**：任何异常 ⇒ `None`（**不抛**）。

    ⚠️ 它里面**没有**解析逻辑，只是 try/except —— ⛔ 别在这里补归一化或补解析：
    两份实现一出现，就又回到"同一文件两套结论"的老路。
    `check` 为保留可诊断的宽入口异常，直接调用 `loader_parse`；本包装供只需
    "能不能读"布尔结论的调用方使用。
    """
    try:
        return loader_parse(text)
    except Exception:  # noqa: BLE001
        return None


_STRING_CONTROL_LABELS = {
    "\x00": "裸 NUL",
    "\r\n": "裸 CRLF",
    "\r": "裸 CR",
    "\n": "裸 LF",
}

_STRING_CONTROL_ACTIONS = {
    "裸 NUL": r"请改用 `\u0000` 转义",
    "裸 CR": r"请改用 `\r` 转义",
    "裸 LF": r"请删除该裸换行，或改用 `\n` 转义",
    "裸 CRLF": r"请删除该空行；若要保留换行，请在每行末写反斜杠续行",
}


class XwlBareStringControlError(ValueError):
    """可诊断的裸 CR/LF/CRLF/NUL 错误，供宽容解析回退优先保留。"""


def _preferred_parse_error(strict_error: Exception, wide_error: Exception | None) -> Exception:
    """明确裸字符诊断优先；其余错误继续使用严格入口的首个异常。"""
    if isinstance(wide_error, XwlBareStringControlError):
        return wide_error
    return strict_error


def _normalized_position(text: str, offset: int) -> tuple[int, int]:
    """返回 `loader_text` 换算后文本中的 1-based 行、列。"""
    line = 1
    column = 1
    index = 0
    while index < offset:
        if text.startswith("\r\n", index):
            line += 1
            column = 1
            index += 2
        elif text[index] in "\r\n":
            line += 1
            column = 1
            index += 1
        else:
            column += 1
            index += 1
    return line, column


def _reject_bare_string_controls(t: str, object_start: int) -> None:
    """拒绝第一个实际对象字符串内的裸 CR/LF/CRLF/NUL。

    扫描发生在 `loader_text` 把合法物理续行换算成 `\\n` 之后，且边界只取
    第一个由加载器规则读出的对象。诊断坐标以完整规范化文本为原点，避免把
    前导内容丢掉；该坐标不冒充磁盘物理行号。
    """
    if object_start < 0:
        return
    decoder = json.JSONDecoder(
        strict=False,
        parse_constant=_reject_nonfinite,
        parse_float=_finite_float,
    )
    try:
        _value, relative_end = decoder.raw_decode(t[object_start:])
    except Exception:  # noqa: BLE001
        # 既有解析错误由 json.loads 原样报告；这里只负责给可解析对象补充控制字符诊断。
        return

    in_string = False
    escaped = False
    for relative_index, char in enumerate(t[object_start:object_start + relative_end]):
        if not in_string:
            if char == '"':
                in_string = True
            continue
        if escaped:
            escaped = False
            continue
        if char == "\\":
            escaped = True
            continue
        if char == '"':
            in_string = False
            continue
        kind = _STRING_CONTROL_LABELS.get(char)
        if (
            char == "\r"
            and relative_index + 1 < relative_end
            and t[object_start + relative_index + 1] == "\n"
        ):
            kind = _STRING_CONTROL_LABELS["\r\n"]
        if kind is None:
            continue
        offset = object_start + relative_index
        line, column = _normalized_position(t, offset)
        raise XwlBareStringControlError(
            "字符串内出现%s（规范化坐标：续行换算后第 %d 行第 %d 列）；%s"
            % (kind, line, column, _STRING_CONTROL_ACTIONS[kind])
        )


def parse_xwl(text: str):
    """按加载器规则解析 xwl，并拒绝第一个实际对象字符串内的裸 CR/LF/NUL。

    注意 `strict=False`：加载器用的是 org.json，它**允许字符串里出现裸控制字符**
    中的 Tab，而 Python 的 `json` 默认会报 `Invalid control character`。Java
    边界实测同时确认裸 CR、LF、NUL 会被 org.json 拒绝，故 `parse_xwl` 在解析前
    于公共取值层显式拒绝这三类；合法物理续行先由 `loader_text` 换算，不误拒。

    另注意 `_strip_trailing_commas`：org.json 还**接受尾随逗号**（`{"a":1,}`），
    解析前先按「字符串感知」规则归一掉它，使 ④ 与加载器的宽容面一致（详见该函数）。
    """
    t = _strip_trailing_commas(loader_text(text))
    i = t.find("{")
    if i < 0:
        raise ValueError("文件里找不到 `{` —— 不是 xwl 内容（空文件或纯文本）")
    # ④ 对齐加载器宽容面：org.json 接受尾随逗号 ⇒ 解析前先归一（只删字符串外的尾随逗号）。
    _reject_bare_string_controls(t, i)
    return json.loads(t[i:], strict=False,
                      parse_constant=_reject_nonfinite,
                      parse_float=_finite_float)


# --------------------------------------------------------------------------- #
# 设计器等价序列化（单行 → 多行；与设计器写回逐字节一致）
# --------------------------------------------------------------------------- #
# 写回逻辑位于 WebBuilder 的 com.wb.interact.IDE#updateModule（Webplatform-1.0.jar）：
#     String s = json.toString(1);                                        // ← org.json
#     s = s.replaceAll("\\n", "\\\n");                                    // 字符串内转义 \n → 反斜杠+换行
#     s = s.replaceAll(System.getProperty("line.separator", "\n"), "\n"); // 换行归一
#     FileUtil.syncSave(file, s, "utf-8");
# 所以这里复刻的是 **老版 org.json 的 JSONObject.toString(1)** 排版规则，不是标准 JSON 美化。
# 两者差异（必须还原，否则与设计器输出对不齐）：
#   · 每级缩进 1 个空格（indentFactor=1）
#   · 只有 0 或 1 个元素的容器**不换行**（`{"itemId": "x"}` / `[3]` 内联在一行）
#   · 单元素容器在递归时传的是**当前缩进**而不是加过一层的缩进
_CTRL = {"\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _quote(s: str) -> str:
    """复刻 org.json 的 quote。

    四条容易被忽略的规则：
      1. 只转义 `"`、`\\` 与 <0x20 的控制符；**非 ASCII 原样保留**（中文不转成 \\uXXXX）。
      2. `</`（斜杠紧跟左尖括号之后）会写成 `\\/` —— org.json 防 `</script>` 的经典行为。
      3. 其余 `/` 不转义。
      4. **孤立代理项（U+D800–U+DFFF）转成 `\\uXXXX`**（见下方注释）。
    """
    out = ['"']
    prev = ""
    for ch in s:
        if ch in ('"', "\\"):
            out.append("\\" + ch)
        elif ch == "/":
            out.append("\\/" if prev == "<" else "/")
        elif ch in _CTRL:
            out.append(_CTRL[ch])
        elif ord(ch) < 0x20 or 0xD800 <= ord(ch) <= 0xDFFF:
            # 孤立代理项：Python 3 的 str 里 astral 字符（如 emoji）**就是一个字符**，
            # 不会拆成代理对 ⇒ 值里出现 U+D800–U+DFFF 必然是**未配对**的。
            # 原样输出的话任何 .encode("utf-8") 都会抛 UnicodeEncodeError；
            # 实测 `patch` 会在打印字节数时就冒 traceback（rc=1，违反 4.1 的承诺）。
            # 转义成 \uXXXX 后：JSON 合法、能被加载器原样读回、语义等价比对仍成立。
            out.append("\\u%04x" % ord(ch))
        else:
            out.append(ch)
        prev = ch
    out.append('"')
    return "".join(out)


def _number(v) -> str:
    """复刻 org.json 的 numberToString —— **但整数值浮点保真写出 `.0`**。

    与老版 org.json 的唯一差异：它把 `1.0` 写成 `1`（走 longValue），那会让
    `equivalent(parse_xwl(dumps(obj)), obj)` 判**不一致**（写回后值类型从 float 漂成 int）。
    本工具改为**保留 float 的 `.0`**（含 `0.0` / `2.0` …），让往返等价成立 —— 真实工程里
    **整数值浮点 0 例**（全量 24933 文件零例外），所以改动对外无副作用。
    解析侧拒 token 与溢出；序列化侧再兜一次（防绕过解析的对象）。
    """
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float) and not math.isfinite(v):
        raise XwlWriteError("非有限数值不能写入 xwl：%r" % (v,))
    if isinstance(v, float) and v == 0 and str(v).startswith("-"):
        # 负零：**保留 `-0.0`**（不可折叠成 `-0`/`0`）。虽与下面的 float 分支同效，
        # 但单列出来是为了钉住这条"不可折叠"的语义（与 `0.0` 保真写出的情形同型参照）。
        return "-0.0"
    if isinstance(v, float):
        # repr(float) 天然给出最短的、能唯一读回该值的十进制写法（`1.0` → `"1.0"`、
        # `0.25` → `"0.25"`、`1e20` → `"1e+20"`）；**不再 rstrip 掉 `.0`** —— 那正是**整数值浮点丢掉 `.0`** 的病灶。
        return repr(v)
    return repr(v)


def _value_to_string(v, f: int, ind: int) -> str:
    if isinstance(v, dict):
        return _obj_to_string(v, f, ind)
    if isinstance(v, list):
        return _arr_to_string(v, f, ind)
    if v is None:
        return "null"
    if isinstance(v, (bool, int, float)):
        return _number(v)
    if isinstance(v, str):
        return _quote(v)
    return _quote(str(v))


def _obj_to_string(o, f: int, ind: int) -> str:
    if not o:
        return "{}"
    # 只有一个键 → 不换行；且传 ind（不是 newind），与老版 org.json 一致
    if len(o) == 1:
        k, v = next(iter(o.items()))
        return "{" + _quote(str(k)) + ": " + _value_to_string(v, f, ind) + "}"
    newind = ind + f
    sb = "{"
    for k, v in o.items():
        if len(sb) > 1:
            sb += ","
        sb += "\n" + " " * newind + _quote(str(k)) + ": " + _value_to_string(v, f, newind)
    sb += "\n" + " " * ind
    return sb + "}"


def _arr_to_string(a, f: int, ind: int) -> str:
    if not a:
        return "[]"
    if len(a) == 1:
        return "[" + _value_to_string(a[0], f, ind) + "]"
    newind = ind + f
    sb = "["
    for i, x in enumerate(a):
        if i > 0:
            sb += ","
        sb += "\n" + " " * newind + _value_to_string(x, f, newind)
    sb += "\n" + " " * ind
    return sb + "]"


# 完整的 JSON 字符串 token（含转义），用于「只在引号内做换行改写」
_STRING_RE = re.compile(r'"(?:[^"\\]|\\.)*"')


def _reline_string_token(tok: str, eol: str) -> str:
    """把字符串 token 里的 `\\n` 转义换成「反斜杠 + 换行」，其余转义原样保留。

    逐转义对扫描 —— 直接对整段文本 replace 会误伤 `\\\\n`（值是字面反斜杠 + n）。
    事实上 WebBuilder 自己就踩了这个坑（根因与后果见 SKILL.md §2.5），这里做的是**安全版**。
    """
    body = tok[1:-1]
    out = ['"']
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append("\\" + eol if nxt == "n" else c + nxt)
            i += 2
        else:
            out.append(c)
            i += 1
    out.append('"')
    return "".join(out)


def equivalent(a, b) -> bool:
    """**规范化文本**等价判据 —— 比 `==` 严，用来替掉三处写盘前的等价比对。

    为什么不能用 `==`：Python 的 `==` 把 `1`/`1.0`/`True` 视为相等、把 `0`/`-0.0` 视为相等，
    并且**完全忽略 dict 的键序** ⇒ ① 值的**类型漂移**（float↔int、bool↔int）发现不了；
    ② **键序写错发现不了** —— 而"键序与设计器一致"正是本工具的核心卖点
    （`references/anti-patterns.md` 明写"键序写错，产出即与设计器不一致"）。
    `json.dumps(..., ensure_ascii=False)` 恰好**保留键序**，且能区分 `true`/`1`、`1.0`/`1`、`-0.0`/`0`。

    实测爆炸半径 = **0**：全量 24933 个可解析文件「dump → 再解析」往返，**用 `==` 与用
    `json.dumps` 得到的结论完全一致、零例外**（`-0.0` 只出现在合成样本里）⇒ 本判据的定位是
    "**防手写 / 防外部生成**"，不是修真实工程里的现存问题。
    """
    return json.dumps(a, ensure_ascii=False) == json.dumps(b, ensure_ascii=False)


def dumps_designer(obj, indent_factor: int = 1, eol: str = CRLF, safe: bool = False) -> str:
    """序列化成 xwl 的多行磁盘形态，与设计器写回（`IDE.updateModule`）一致。

    eol：设计器**写在服务器上**，产物换行 = 那台服务器的 `line.separator`（Linux 上就是 LF）；
    Windows 工作区因为 git `autocrlf` 看到的是 CRLF。默认按 CRLF 输出以贴合 Windows 工作区形态，
    要还原设计器原始产物用 `eol="\\n"`。

    两个模式**语义等价**（往返解析实测全部等价），**差异只在字节形态**：
    safe=False（默认）：复刻设计器的写回规则 —— 值里那处「字面反斜杠 + n」会被改写成
      「反斜杠 + 换行」（同一段文本的另一种写法，加载器还原回同一个值）。
      产出与设计器**逐字节一致**，要提交就用它。
    safe=True：逐转义对处理，值里那处保持原样，人读更直观；但产出与设计器**不一致**。

    两个模式都**语义无损**（往返解析后键序与值都不变）；选哪个**按"给谁看"决定** ——
    要提交 / 给设计器继续编辑就用默认（产出与设计器**逐字节相同**），只想人读一遍才用 `safe=True`。
    """
    t = _value_to_string(obj, indent_factor, 0)
    if safe:
        parts: list[str] = []
        pos = 0
        for m in _STRING_RE.finditer(t):
            parts.append(t[pos:m.start()].replace("\n", eol))   # 引号外：结构换行
            parts.append(_reline_string_token(m.group(0), eol))  # 引号内：转义 \n → 反斜杠+换行
            pos = m.end()
        parts.append(t[pos:].replace("\n", eol))
        return "".join(parts)
    # 忠实复刻 IDE.updateModule 的第一步 replaceAll（正则 = 字面反斜杠 + n）
    t = re.sub(r"\\n", lambda m: "\\\n", t)
    if eol != "\n":
        t = t.replace("\n", eol)
    return t  # 设计器不加尾换行


_UESC_RE = re.compile(r"\\u[0-9a-fA-F]{4}")


def _numeric_value_tokens(text: str) -> list[str]:
    """返回有效 xwl 对象正文中的数字值 token，保留原始字面量。

    `parse_xwl` 先按加载器口径确认整份文本有效，再复用同一份
    `loader_text`／`_strip_trailing_commas` 口径读取第一个对象。第二次解码只收集
    `parse_int`／`parse_float` 回调收到的正文 token；字符串键与字符串值不进入回调，
    加载器忽略的前导文本也在对象起点之前排除。
    """
    parse_xwl(text)
    normalized = loader_text(text)
    start = normalized.find("{")
    payload = _strip_trailing_commas(normalized[start:])
    tokens: list[str] = []

    def _keep_int(token: str) -> int:
        int(token)
        tokens.append(token)
        return 0

    def _keep_float(token: str) -> float:
        value = _finite_float(token)
        tokens.append(token)
        return value

    decoder = json.JSONDecoder(
        strict=False,
        parse_constant=_reject_nonfinite,
        parse_int=_keep_int,
        parse_float=_keep_float,
    )
    decoder.raw_decode(payload)
    return tokens


def rewrite_counts(text: str, out: str) -> tuple:
    """估「重排会顺带改写」的三类**处数**：缩进 / `\\uXXXX` 转义 / 数字形态。

    只为一个目的：把「非原样排版」这句泛泛提示**具体化**（给用户一个量级），
    **不追求逐字节等价、也不进任何判定**（`equivalent` 才是判定）。三类各返回一个整数：
      · 缩进   = 两版**行首空白长度不同**的行数（按行号对齐，够用）；
      · `\\uXXXX` = 两版里 `\\uXXXX` 转义**个数之差的绝对值**（被展开或反过来收拢）；
      · 数字形态 = 两版有效对象正文里数字值 token 的**方向性多重集之差**
        （如 `1.0`→`1` 算 1 处）；字符串键/值、字符串内 SQL/JS/转义及前导文本不计。
        结果只是估算，0 仅表示本方向多重集无差异，不证明数字写法或位置未变化。
    """
    la, lb = text.splitlines(), out.splitlines()
    indent = sum(1 for x, y in zip(la, lb)
                 if (len(x) - len(x.lstrip())) != (len(y) - len(y.lstrip())))
    uesc = abs(len(_UESC_RE.findall(text)) - len(_UESC_RE.findall(out)))
    numdiff = sum((collections.Counter(_numeric_value_tokens(text))
                   - collections.Counter(_numeric_value_tokens(out))).values())
    return indent, uesc, numdiff


class XwlLoadError(Exception):
    """读文件 / 解析 xwl 失败 —— 消息面向用户，可直接打印。"""


#: 非 UTF-8 的**唯一一份**可读文案 —— `read_xwl_text`（抛 `XwlLoadError`）与 `check`（`[FAIL]`）都引用它。
#: 公共读取入口覆盖 `check` / `edit` / `patch` / `expand` / `itemids` / `paths` / `sqlrefs` /
#: `params` / `dump` / `sql` / `events`，以及 `schema --observed` / `params --upstream` 的依赖扫描；
#: 各入口必须继续引用同一份文案，避免甩出 Python codec 原文。
_NOT_UTF8_HINT = ("不是 UTF-8 文本（xwl 必须是无 BOM 的 UTF-8）。**工具不猜编码** —— "
                  "猜错会写成乱码，而乱码文件本身是合法 UTF-8、会一路放行；"
                  "请另存为 UTF-8 或用 `iconv` 转换后覆盖")


def read_xwl_text(path: str):
    """**只读 + 解码**（不解析），返回 `(text, has_bom)`；失败抛 `XwlLoadError`。

    文本级 `edit` 用它 —— 它必须能处理**已经坏掉**的文件（那正是 `edit` 存在的意义），
    所以这条路径**不做解析**。
    """
    try:
        return decode(path)
    except OSError as exc:
        raise XwlLoadError("无法读取 %s：%s" % (path, exc)) from exc
    except UnicodeDecodeError as exc:
        raise XwlLoadError("%s（原始错误：%s）" % (_NOT_UTF8_HINT, exc)) from exc


def load_xwl(path: str, loader: bool = False):
    """**读 + 解码 + 解析**，返回 `(text, has_bom, obj)`；失败抛 `XwlLoadError`。

    各子命令统一走它，避免把 `FileNotFoundError` / `JSONDecodeError` 冒到顶层变成裸 Traceback。

    `loader=True` ⇒ 走**宽容面** `loader_parse`（多认单引号键／未引号键／未引号值／相邻 `{...}{...}`）。
    它用于 `params`／`dump`、`params --upstream` 与 `schema --observed` 的只读扫描，也用于
    `edit` 写后回读的能力提示；`check ④` 另有同一宽容面的独立入口。`patch`／`expand` 只借
    宽容面识别输入，随后按设计器格式拒写，不会把宽容写法整份重排。
    起因（为什么做成**显式开关**、⛔ 不做成默认）：`load_xwl` 被十几个命令共用 —— 把默认行为切到
    宽容面，等于连带把 `patch`／`edit`／`expand`／`sqlrefs`／`itemids`／`paths` 全切过去；
    而"重排/写回一个文件"与"只读地看它"是两件事：加载器能读**不等于**可以安全重排
    （缩进/转义/数字形态都可能被改写）⇒ 必须逐个命令显式开，写盘路径本段一律不开。

    ⚠️ **报错文案一般保持"第一次 `parse_xwl` 的错"**：宽容面也失败且未命中可诊断的
    裸字符串控制字符时，抛的仍是 strict 那次异常。只有宽入口产生
    `XwlBareStringControlError` 才优先保留它，否则 `dump` 会丢失裸字符类型、
    规范坐标与修复动作；其余历史错误文案保持不变。
    """
    text, has_bom = read_xwl_text(path)
    try:
        return text, has_bom, parse_xwl(text)
    except Exception as exc:  # noqa: BLE001
        if not loader:
            raise XwlLoadError("无法按加载器规则解析 %s：%s" % (os.path.basename(path), exc)) from exc
        try:
            return text, has_bom, loader_parse(text)
        except Exception as wide_exc:  # noqa: BLE001
            shown = _preferred_parse_error(exc, wide_exc)
            cause = wide_exc if shown is wide_exc else exc
            raise XwlLoadError(
                "无法按加载器规则解析 %s：%s" % (os.path.basename(path), shown)
            ) from cause


# --------------------------------------------------------------------------- #
# 遍历
# --------------------------------------------------------------------------- #
def walk(obj):
    """深度遍历 dict/list，产出 (dict, key, value) 与裸值。"""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield obj, k, v
            yield from walk(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from walk(v)


def collect_events(obj) -> list[tuple[str, str]]:
    """抽取所有 events.<type> 的 JS 代码，返回 [(事件名, JS)]。"""
    out: list[tuple[str, str]] = []
    for _parent, key, value in walk(obj):
        if key == "events" and isinstance(value, dict):
            for ev_name, code in value.items():
                if isinstance(code, str):
                    out.append((str(ev_name), code))
    return out


def _iter_events(obj, path=None):
    """与 `collect_events` 同口径的全树事件扫描，额外带上位置。

    遍历规则逐字对齐 `collect_events`：凡 `key == "events"` 且值为 dict 即收，
    **全树**（含根级、含 `configs` 内部）。产出 `(path, ev_name, code)`：
    `path` 是到达该 `events` 容器的键序列（dict 键原样、list 用下标）。
    ⛔ 不用 `_iter_controls` —— 它跳过 `configs`、只收带字符串 `type` 的节点，比 ⑥ 窄。
    """
    if path is None:
        path = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "events" and isinstance(v, dict):
                for ev_name, code in v.items():
                    if isinstance(code, str):
                        yield list(path), ev_name, code
            yield from _iter_events(v, path + [k])
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_events(v, path + [i])


def _event_map(obj) -> dict | None:
    """事件身份 → 源码。身份是 `(tuple(path), ev_name)`，元素保留原类型。

    同一结构体出现两次 ⇒ 返回 `None`（键冲突，身份不可证，不得据此豁免）。
    `obj is None` ⇒ `None`（原文解析失败，身份不可证）。
    """
    if obj is None:
        return None
    out: dict = {}
    for path, name, code in _iter_events(obj):
        key = (tuple(path), name)
        if key in out:
            return None
        out[key] = code
    return out


def _event_labels(keys) -> tuple:
    """给人看的显示串。两个不同结构体渲染成同一串时加 `#2`／`#3`，并记下冲突说明。"""
    raw = {}
    for key in keys:
        path, name = key
        shown = _fmt_keypath(path) + "#" + str(name)
        raw.setdefault(shown, []).append(key)
    labels = {}
    notes = []
    for shown, group in raw.items():
        if len(group) == 1:
            labels[group[0]] = shown
        else:
            notes.append("两处同名同渲染：%s" % shown)
            for i, key in enumerate(group, 1):
                labels[key] = shown if i == 1 else "%s#%d" % (shown, i)
    return labels, notes


def collect_sql(obj) -> list[tuple[str, str]]:
    """抽取所有键名含 'sql' 的字符串值，返回 [(键名, SQL)]。"""
    out: list[tuple[str, str]] = []
    for _parent, key, value in walk(obj):
        if isinstance(value, str) and "sql" in str(key).lower() and value.strip():
            out.append((str(key), value))
    return out


# --------------------------------------------------------------------------- #
# node 定位
# --------------------------------------------------------------------------- #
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


# 同一进程同一 exe 的 `--version` 结论。测试注入前可 `clear()`。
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


# 批量 JS 校验驱动：一次 node 进程里把 N 段代码全验完。
#
# **编译语义必须与 `node --check <x.js>` 对齐** —— 后者把 .js 当 **CommonJS 模块**
# （包一层函数），所以顶层 `return` 是**合法**的；而 `vm.Script` 是当**脚本**编译的，
# 会把 `return` 判成 Illegal return statement。
# 实测教训：用 `vm.Script` 写这版时，大批合法事件段会变成误报。
# 所以这里用 `new Function(code)`（函数体语义），才与 CommonJS 行为一致。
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


# --------------------------------------------------------------------------- #
# check
# --------------------------------------------------------------------------- #
def bare_nul_in_strings(text: str) -> int:
    """统计字符串字面量里的裸 NUL（`\x00`），供定点回归使用。

    公共解析现已直接拒绝裸 NUL，`check` 不再走“只告警、仍 rc=0”的分支。
    写成 `\u0000` 的转义不算；真实 NUL 的拒绝边界由 Java 加载器实测确认。
    """
    n = 0
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            elif ch == "\x00":
                n += 1
        elif ch == '"':
            in_str = True
    return n


# 设计器模板变量标记（`dev/template/**` 里那些 `#{…}`）—— 用来把「模板文件」与「真坏文件」分开报。
_TEMPLATE_RE = re.compile(r"#\{")


# 第 ⑧ 维「加载链完整性」的判据（**只提示、不进 rc**）。出处＝框架 `XwlBuffer` 的取键方式：
#   `root.getJSONArray("children").getJSONObject(0).getJSONObject("configs")`、`root.getJSONObject("roles")`
#   —— `getJSONArray` / `getJSONObject` **缺失即抛、类型不符即抛**（不是 `opt` 系），故判据是
#   「存在 ＋ 类型（＋ `children` 非空）」。三条都在**加载期**抛 ⇒ 文件能被 ④ 解析、页面却打不开。
#   ⚠️ 官方定位「防手写 / 半成品」（`new` 的产物一定完整）⇒ 只 `[warn]`、**不进 rc**（否则 CI 恒红）。
def _load_chain_issues(obj) -> list:
    """返回「加载链完整性」的问题清单（空 = 无异常）；`obj` 非对象时返回空。"""
    issues: list = []
    if not isinstance(obj, dict):
        return issues
    children = obj.get("children")
    if "children" not in obj:
        issues.append("children 缺失（框架按数组取，缺失即抛）")
    elif not isinstance(children, list):
        issues.append("children 不是数组（期望数组，实为 %s）" % type(children).__name__)
    elif not children:
        issues.append("children 为空数组（框架取 children[0]，下标 0 必须存在）")
    else:
        first = children[0]
        if not isinstance(first, dict):
            issues.append("children[0] 不是对象（框架取 children[0] 为对象，否则即抛）")
        elif "configs" not in first:
            issues.append("children[0].configs 缺失（框架按对象取，缺失即抛）")
        elif not isinstance(first.get("configs"), dict):
            issues.append("children[0].configs 不是对象（期望对象，实为 %s）"
                          % type(first.get("configs")).__name__)
    roles = obj.get("roles")
    if "roles" not in obj:
        issues.append("roles 缺失（框架按对象取，缺失即抛）")
    elif not isinstance(roles, dict):
        issues.append("roles 不是对象（期望对象，实为 %s）" % type(roles).__name__)
    return issues


# ⑧ 的**第二类**判据 —— **数据加载链**：①按值扫、逐段剥注释；②`store.reload(` 算；
#   ③`Wb.request` 不算。
#   ⚠️ 与上面三条的**性质不同**：那三条是「加载期必抛」的硬结构；本条是**负向断言**
#      （「结果表**永不**加载」）—— 静态文本证不了「永不」⇒ 同样只 `[warn]`、不进 rc，
#      且文案必须带"人工确认"提示（父页以窗口/子页方式打开本页时由父页 load，本页文件里看不到）。
def _store_load_chain_issues(obj) -> list:
    """返回「数据加载链」问题清单（空 ＝ 有加载通路 / 无 store / `obj` 非对象）。

    判据（⚠️ **取页口径**：`check` 面对**任意** `.xwl`，按**内容级**认页，页内有 `type == "store"` 就查；见 `references/faq.md` ⑧）：
      ① 页内有 `store`，且**没有任何** `configs.autoLoad` ∈ {`True`, `"true"`, `"1"`}；
      ② 且**承载 JS 的字符串**（带 `type` 的节点的 `events.*` 值 ＋ `configs` 字符串值）里
         扫不到 `.load(` / `store.reload(` —— ⚠️ 逐段过 `strip_js_comments`（注释里的不算）；
         ⚠️ 裸 `reload(` 不算（会误命中 `Wb.reload(`）、`Wb.request` 也不算；
      ③ ①② 同时成立 ⇒ 报一条。

    ⚠️ **遍历只走 `children`**（⛔ 不下钻 `configs`）——
       `configs` 里的内联对象会成"幻影控件"（同 `_iter_controls` 的用途边界）。
    """
    issues: list = []
    if not isinstance(obj, dict):
        return issues

    stores: list = []
    chunks: list = []

    def walk(o) -> None:
        if isinstance(o, list):
            for v in o:
                walk(v)
            return
        if not isinstance(o, dict):
            return
        if isinstance(o.get("type"), str):
            if o.get("type") == "store":
                stores.append(o)
            evs = o.get("events")
            if isinstance(evs, dict):
                for v in evs.values():
                    if isinstance(v, str) and v.strip():
                        chunks.append(v)
            cfgs = o.get("configs")
            if isinstance(cfgs, dict):
                for v in cfgs.values():
                    if isinstance(v, str) and v.strip():
                        chunks.append(v)
        walk(o.get("children"))

    walk(obj)
    if not stores:
        return issues
    for st in stores:
        cfg = st.get("configs")
        val = cfg.get("autoLoad") if isinstance(cfg, dict) else None
        # `strip()` 必须与「主 grid 的 store.autoLoad」提示（`_main_grid_autoload_note`）**同口径**：
        #   只 `lower()` 时 `" true "` 会在这里判「无加载通路」、在那边判「命中」⇒ 同一文件同时
        #   得到两条**互相矛盾**的结论（`[warn] ⑧` ＋ `[note] 主 grid … autoLoad`）。
        if val is True or (isinstance(val, str) and val.strip().lower() in ("true", "1")):
            return issues
    scan = "\n".join(strip_js_comments(c) for c in chunks)
    if ".load(" in scan or "store.reload(" in scan:
        return issues
    issues.append(
        "store 无加载通路：%d 个 store 既无 `autoLoad`，页内也扫不到 `.load(` / `store.reload(`"
        " —— 结果表可能永不加载。⚠️ 本项是**负向断言**：窗口内嵌 / 窗口子页（由父页 load）、"
        "运行时动态绑定时不适用，须结合**源页语义**与**引入方式**人工确认" % len(stores)
    )
    return issues


# ⑩「configs 值类型」的判据（**FAIL、进 rc**；`--no-cfgtype` 可关）。**只在 `check` 生效** ——
#   `_post_check`（写盘后自检）传 `checks={1..6}` ⇒ 本项不在其中，否则既有坏文件会让 `patch`
#   写盘失败，属**行为突变**。
#   依据：加载器按 **String** 取值 ⇒ `configs` 里任一值不是 `str`，**取值处拿到的就不是字符串**
#     （生成脚本漏 `str()` 是主因）。⚠️ 措辞边界：**是否在加载期就崩，取决于取值处怎么用** ——
#     把值当长度/样式用（如 `width`）会当场炸，只是透传则不炸 ⇒ ⛔ 别把这句写成"一定会崩"那种过强断言。
#   ⚠️ **只判类型、不判语义**：`"300px"` 仍是 `str` ⇒ 不报 —— 判语义会把注释 / 表达式误杀。
#   ⚠️ 遍历面 = 所有节点的 `configs`；`configs` **本身不是 dict** 的情形**本项不判** ——
#      `_iter_controls` 取 `configs` 时已把非 dict 归一成 `{}` ⇒ 这类节点在这里看不到；
#      而 ⑧ 的「`configs` 不是对象」那条**只覆盖 `children[0]`**（首个控件），中段节点不判
#      ⇒ 中段节点的"`configs` 是字符串/数组"目前**无人判**（有意不扩 ⑧ 的射程：那会改 ⑧ 的
#      既有结论面；要扩是另一件事，需先量存量语料）。
def _scan_cfg_types(obj) -> tuple:
    """⑩：逐节点扫 `configs` 的**值类型**。

    返回 `(hits, n_nodes)`：`hits` ＝ `[(节点路径, itemId, 键, 值展示串, python 类型名)]`
    （空 = 无命中）；`n_nodes` ＝ **实际扫过的 `configs` 为 dict 的节点数**（供 `[ok]` 行的量纲）。
    **纯数据、不打印**。
    · 节点路径 —— 与 `sqlrefs` 的落点同一种写法（`"/".join(str(x) for x in path)`，根为空串）；
    · 值展示串 —— JSON 形态（`300` / `true`）并**截断到 80 字符**（避免 `pickList` 那种大数组刷屏），
      转不出时退 `repr()`；
    · 迭代序 —— `_iter_controls` 的文档序 ＋ `configs` 的插入序 ⇒ 输出确定、可 diff。
    """
    hits: list = []
    n_nodes = 0
    for _n, _t, cfg, path, _anc, _cont, _key in _iter_controls(obj):
        if not isinstance(_n.get("configs"), dict):
            continue          # `configs` 缺失 / 非 dict ⇒ 没有"值类型"可判（口径见上方注释）
        n_nodes += 1
        for k, v in cfg.items():
            if isinstance(v, str):
                continue
            hits.append(("/".join(str(x) for x in path), cfg.get("itemId"), k,
                         _cfg_val_text(v), type(v).__name__))
    return hits, n_nodes


def _cfg_val_text(v, limit: int = 80) -> str:
    """把 `configs` 的非 str 值渲染成**有界**的展示串（供 ⑩ 的明细行）。"""
    try:
        s = json.dumps(v, ensure_ascii=False)
    except (TypeError, ValueError):
        s = repr(v)
    return s if len(s) <= limit else s[:limit] + "…"


# 主 grid 的 `autoLoad` 提示（**无编号、`[note]`、不进 rc**）。出处＝实例反馈 §1.2（行为事实）：
#   `autoLoad` 的初始化加载**不经过**查询条件面板 ⇒ 即使页面赋了默认查询条件也不会被带上
#   ⇒ 默认筛选形同虚设（审核页默认「待审批」却把已审批全查出来）。
#   ⛔ 不是这三件事：① 不是「存在 `panelCondition`」（查询条可能就是一条 `toolbar`）；
#   ② 不是「任意 `grid` 的 store」（`combo`／`tree` 的 store 用 `autoLoad:"true"` 合法且常见）；
#   ③ 不要求先证明「页面设了默认条件」才报 —— 规范本身就是「所有页面的主 grid 都不该 autoLoad:"true"」。
_MAIN_GRID_UNKNOWN = "主 grid 未识别，请人工确认"
# 主 grid 认出来了、但它的 `store` **不在直接子节点**（`grid > panel > store` 这类）⇒ 判不了
#   `autoLoad`，同样只 note。⛔ 别为此下钻：主 grid 的 store 按设计器惯例是直接子节点，
#   深层 store 可能是列 / 内嵌面板自己的 store ⇒ 下钻会判错对象（少报胜过误报）。
_MAIN_GRID_STORE_NOT_CHILD = ("主 grid 未识别（store 不在主 grid 的直接子节点），请人工确认"
                              "（主 grid `%s` 下无直接子 `store`，深层有 %d 个；"
                              "本次未判 store.autoLoad）")


def _first_control_of_type(o, want: str):
    """在 `o` 的**子树（含自身）**里按文档序找第一个 `type == want` 的控件节点；没有 ⇒ `None`。

    走 `_iter_controls` ⇒ 与 `patch` 的 `@itemId` 寻址**同一口径**（跳过 `configs`、不造幻影控件）。
    """
    if not isinstance(o, dict):
        return None
    for n, t, _cfg, _p, _a, _c, _k in _iter_controls(o):
        if t == want:
            return n
    return None


def _first_descendant_of_type(o, want: str):
    """在 `o` 的**真子孙**（不含自身）里按文档序找第一个 `type == want` 的控件；没有 ⇒ `None`。"""
    if not isinstance(o, dict):
        return None
    for n, t, _cfg, _p, _a, _c, _k in _iter_controls(o):
        if n is o:
            continue
        if t == want:
            return n
    return None


def _main_grid_node(obj):
    """机械识别「页面主 grid」；判不出 ⇒ `None`（调用方须打印「主 grid 未识别，请人工确认」）。

    识别规则（**顺序即优先级**）：
      ① 页内有 `viewport`，且它之下（`_first_descendant_of_type`，**含更深分支**）能取到 `grid`
         ⇒ **取它**；
      ② 否则页内有 `tab` ⇒ 取**第一个 `tab` 之内**（同为后代序）的第一个 `grid`；
      ③ 都没有 ⇒ `None`。

    ⚠️ 为什么 `viewport` 先于 `tab`、且 `tab` 那一支**不再**先找「子 tab」：`tab` 在业务页里
      常是**编辑区的明细签页**（形态 `panelEdit > tab > panel > grid`）。按「第一个 tab ⇒ 其
      首个子 tab ⇒ 首个 grid」取，会把**明细表**当成主列表 —— 实测 `FeeCommVer.xwl` 会被指到
      `gridFeeCommRateF`（编辑签页里的费率明细），而真列表是 `viewport > tab(mainTab) > … >
      gridFeeCommVer`。`viewport` 是页面可视根、主列表必在其内 ⇒ 有 `viewport` 就先信它。
    """
    if not isinstance(obj, dict):
        return None
    vp = _first_control_of_type(obj, "viewport")
    if vp is not None:
        in_vp = _first_descendant_of_type(vp, "grid")
        if in_vp is not None:
            return in_vp
    tab1 = _first_control_of_type(obj, "tab")
    if tab1 is not None:
        return _first_descendant_of_type(tab1, "grid")
    return None


def _main_grid_autoload_note(obj) -> str:
    """页面主 grid 的子 `store` 用 `autoLoad` 自动加载 ⇒ 返回 `[note]` 正文；否则返回空串。

    ⭐ 本判据有**四种**情形（⛔ 别把它们混成一种）：
      ① **文件里一个 `grid` 都没有** ⇒ **不适用、不打**（片断页 / 数据载体 / SQL 文件，没有"主 grid"
         这个对象 ⇒ 没有 `store.autoLoad` 可判）。⚠️ 这一支**不是**「静默跳过一条可判的缺陷」：
         没有 grid 就没有可判对象。实测该仓 400 份随机抽样里 **337 份没有 grid**，若在这里也报
         一句，note 会在 **84%** 的文件上恒亮、把真命中（12 份）淹掉 —— 与本仓「恒亮 ⇒ 淹没真问题」
         同型，故必须区分；
      ② **有 `grid` 但判不出主 grid** ⇒ 返回 `_MAIN_GRID_UNKNOWN` ＋ 说明（**⛔ 不静默、⛔ 不判红**）；
      ③ **定位到主 grid，但它没有直接子 `store` 而后代里有** ⇒ 返回
         `_MAIN_GRID_STORE_NOT_CHILD`（**⛔ 不静默放过** —— 本轮修的就是「`grid > panel > store`
         完全静默」这条漏报；也⛔ 不下钻判深层 store，理由见该常量的注释）；
      ④ **定位到主 grid 且有直接子 `store`** ⇒ 判**全部**直接子 `store` 的 `autoLoad`
         （**任一**为真即命中；⛔ 只看第一个 —— 多 store 时结论不该取决于文档序）：
         · 都没写 `autoLoad`（或写了假值）⇒ 空串（无从判、也无需提示）；
         · 任一 ∈ `{True, "true", "1"}`（字符串**去首尾空白**后按小写比，与 ⑧ 同一判据）⇒ 一条提示。
    """
    grid = _main_grid_node(obj)
    if grid is None:
        if _first_control_of_type(obj, "grid") is None:
            return ""
        return (_MAIN_GRID_UNKNOWN
                + "（本页有 grid，但按「① `viewport` 下首个 `grid`」"
                  " / 「② 首个 `tab` 之内首个 `grid`」都定位不到主 grid；本次未判 store.autoLoad）")
    # **全部**直接子 store —— 任一 `autoLoad` 命中即算（⛔ 不 break 在第一个）。
    stores: list = []
    kids = grid.get("children")
    if isinstance(kids, list):
        for c in kids:
            if isinstance(c, dict) and c.get("type") == "store":
                stores.append(c)
    if not stores:
        deep = sum(1 for _n, _t, *_rest in _iter_controls(grid) if _t == "store")
        if deep <= 0:
            return ""
        gid = (grid.get("configs") or {}).get("itemId") if isinstance(grid.get("configs"), dict) else None
        return _MAIN_GRID_STORE_NOT_CHILD % (gid or "itemId 未命名", deep)
    hit = False
    for st in stores:
        cfg = st.get("configs")
        val = cfg.get("autoLoad") if isinstance(cfg, dict) else None
        if val is True or (isinstance(val, str) and val.strip().lower() in ("true", "1")):
            hit = True
            break
    if not hit:
        return ""
    gid = (grid.get("configs") or {}).get("itemId") if isinstance(grid.get("configs"), dict) else None
    return ("主 grid（%s）的 store 用了 `autoLoad` 自动加载：初始化加载**不经过**查询条件面板 ⇒ "
            "页面赋的默认查询条件不会被带上、默认筛选形同虚设。规范：主 grid 一律 "
            "`autoLoad:\"false\"`；需要首屏就查 ⇒ 在加载逻辑里先赋默认查询条件、再代码触发"
            "「查询」按钮的点击事件" % (gid or "itemId 未命名"))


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


_EXEC_STATES = ("通过", "失败", "未完成", "不适用", "未选择")


def artifact_assess(items, *, call_ok, object_ok):
    """把一次成果物检查拆成调用、对象、覆盖三个维度。

    执行状态仍用通过／失败／未完成／不适用／未选择。三个维度可同时成立。
    必需项上的「未选择」是缺口，保持原词，不改成不适用。
    """
    rows = []
    gaps = []
    failed = False
    for it in items:
        state = it["state"]
        if state not in _EXEC_STATES:
            raise ValueError("未知执行状态：%s" % state)
        required = bool(it.get("required"))
        rows.append({"id": it["id"], "state": state, "required": required})
        if state == "失败":
            failed = True
        if required and state != "通过":
            gaps.append(it["id"])
    coverage = "完成" if not gaps else "未完成"
    qualified = _artifact_qualified(bool(call_ok), bool(object_ok), coverage, failed)
    return {
        "call_ok": bool(call_ok),
        "object_ok": bool(object_ok),
        "coverage": coverage,
        "qualified": qualified,
        "items": rows,
        "gaps": gaps,
    }


def _artifact_qualified(call_ok, object_ok, coverage, failed):
    """覆盖未完成时结论不是合格。对象合格不能代替覆盖完成。"""
    if coverage != "完成":
        return False
    return bool(call_ok and object_ok and not failed)


def format_artifact(view) -> str:
    """三个维度各占一行，结论单独一行。"""
    lines = [
        "调用成功：%s" % ("是" if view["call_ok"] else "否"),
        "对象合格：%s" % ("是" if view["object_ok"] else "否"),
        "覆盖完成：%s" % view["coverage"],
        "结论：%s" % ("合格" if view["qualified"] else "不合格"),
    ]
    for row in view["items"]:
        lines.append("执行状态 %s：%s" % (row["id"], row["state"]))
    if view["gaps"]:
        lines.append("必需范围缺口：%s" % "、".join(view["gaps"]))
    return "\n".join(lines)


class ArtifactSnapshots:
    """同一快照只采用一份证据。摘要不变则复用；变了则旧证据作废。"""

    def __init__(self):
        self._saved = {}

    def run(self, key, digest, producer):
        prev = self._saved.get(key)
        if prev is not None and prev[0] == digest:
            view = dict(prev[1])
            view["reuse"] = True
            view["note"] = "同一快照，复用既有证据"
            return view
        view = dict(producer())
        if prev is not None:
            view["reuse"] = False
            view["stale"] = True
            view["note"] = "文件或依赖已变，旧证据失效"
        else:
            view["reuse"] = False
            view["note"] = "本次执行"
        self._saved[key] = (digest, dict(view))
        return view


def js_artifact(*, node_found, js_required, object_ok, call_ok=True):
    """未声明 JS 必需时返回 None，调用方保持原有 check 结论。

    声明必需且 node 缺失时，覆盖为未完成，结论不是合格。
    """
    if not js_required:
        return None
    state = "通过" if node_found else "未完成"
    return artifact_assess(
        [{"id": "js", "state": state, "required": True}],
        call_ok=call_ok,
        object_ok=object_ok,
    )


def cmd_check(args) -> int:
    # 注册表事实源：一次命令上下文只加载一次 —— 入口清身份缓存（跨命令不复用旧缓存）。
    _registry_reset()
    # ⚠️ `no_js` 一律 `getattr(..., False)` 取：本仓惯用「手工 Namespace」（`selftest._run_check`
    #    只带 `{files,node,no_js}`、`_post_check` 自带该键）⇒ 属性缺失时按 False，⛔ 别改回直取。
    no_js = getattr(args, "no_js", False)
    node = find_node(args.node)
    if node is None and not no_js:
        print("[warn] 未找到 node，事件 JS 语法校验被跳过（用 --node 指定，或 --no-js 静音）")

    # `--controls` **取不到注册表 ⇒ 记标志、全部文件照跑，末了 `rc=2`**（⛔ 不再早早 `return`）。
    #   契约：路径不存在 / 读不了 / 不是可解析的 JSON（含"是 JSON 但里面一个控件 type 都没有"）
    #   属**调用方配置错**，⛔ 不是被检文件的内容缺陷 ⇒ 走 `rc=2` 的**用法错**契约（与 `patch --ops`
    #   读不动、`edit --old-file` 指向不存在同一种"参数给错即 rc=2"，⛔ 不新造标记）。
    #   ⚠️ 为什么必须进 rc：原行为只 `[warn]`、不进 rc ⇒ 路径写错时「校验过」**恒真**（假绿）。
    #   ⚠️ **为什么不再早退**（本轮修）：早退会把 `①②③④⑤⑥⑦⑧⑩⑪` 的**逐文件结论整段吞掉**
    #      （实测带 2 个文件时输出从 10 行缩到 3 行、连 `=== check:` 段都没有）—— 用户拿不到
    #      任何"文件本身好不好"的信息，而注册表只影响 ⑨ 与 ⑥-ext 两项。故改为：**只跳过那两项**，
    #      其余照跑；全部跑完后打一行 `[note]` 说明 + `=== 结果: FAIL` + `rc=2`。
    #   ⚠️ ⛔ 这一行**不用 `[FAIL]` 标记**：本仓行首标记是**闭集**（`[ok]/[note]/[warn]/[FAIL]`），
    #      而 `[FAIL]` 一律指「被检**文件**有缺陷」；本条是**调用方把参数给错**（文件本身可能
    #      完全正常）⇒ 用既有语义最贴的 `[note]`（＝不做判定、只告知），免得用户去改文件。
    #      ⛔ 也**不新造标记**（如 `[拒跑]`）：那会新开一个对外文案面、语料面也得跟着长。
    #   ⚠️ 不影响写盘路径：`_post_check` 的 Namespace 没有 `controls` 键（getattr ⇒ None）。
    #   ⚠️ **注册表只读一次**：入口这里解析一次、结果 `_reg` 传给 `_check_registry_dims`
    #      （大注册表不能被重复解析）。
    _controls = getattr(args, "controls", None)
    _reg = None
    _ctl_bad = False
    if _controls:
        _reg = _registry_configs(_controls)
        _ctl_bad = _reg is None

    failed = False
    # ⑨「键不在注册表」的运行级汇总计数（**warn、不进 rc**）—— 跨 `args.files` 累计，
    # 供循环末尾打**一行汇总**（明细随各文件段打印）。
    reg_hits_all = 0
    reg_files_all = 0
    # ⑩「configs 值类型」的运行级汇总计数（**FAIL、进 rc**）—— 同 ⑨ 的形态：明细随各文件段
    # 打印（进 `errors`）、循环末尾打**一行跨文件汇总**。
    cfg_nodes_all = 0
    cfg_hits_all = 0
    cfg_files_all = 0
    # 判定集合（**内部机制、不改 CLI 面貌**）：调用方显式给 `checks` 时优先；没给则由
    # `--no-js` / `--no-itemid` / `--no-cfgtype` 回退到「全量 1–9 与 ⑪」。起因：第 ⑧ 维只该在 `check`
    # 出现、**不进写盘后自检**（`_post_check` 传 1–6）—— 由调用方说"跑哪几项"，而非让 ⑧ 猜"是不是自检"。
    # ⚠️ 第 ⑨ 个编号（`9`）＝ `⑩ configs 值类型`（判据与注册表无关，故 `--controls` 不影响它）。
    # ⚠️ 必须 `getattr(..., None)`：本仓惯用「手工 Namespace」，`selftest` 的 `_run_check`
    #    只带 `{files,node,no_js}`；直接取 `args.checks` 会让十余条 check 断言齐 `AttributeError`。
    checks = getattr(args, "checks", None)
    if checks is None:
        checks = {1, 2, 3, 4, 5, 6, 7, 8, 9, 11}
        if no_js:
            checks.discard(6)
        if getattr(args, "no_itemid", False):
            checks.discard(7)
        if getattr(args, "no_cfgtype", False):
            checks.discard(9)
    for path in args.files:
        print(f"=== check: {path}")
        errors: list[str] = []
        try:
            text, has_bom = decode(path)
        except UnicodeDecodeError as exc:
            # 与 `decode` 的 `XwlLoadError` **同一段**文案（同一个常量）—— 两处必须同源。
            print("  [FAIL] " + _NOT_UTF8_HINT)
            print(f"         （原始错误：{exc}）")
            failed = True
            continue
        except Exception as exc:  # noqa: BLE001
            print(f"  [FAIL] 无法读取: {exc}")
            failed = True
            continue

        # ① BOM
        if has_bom:
            errors.append("① 文件带 UTF-8 BOM（必须无 BOM）")

        # ② 换行：按**风格集合**判 —— 混用（≥2 种）判 FAIL；**纯 CR 降为 [warn]**
        #    （加载器接受 CR，但设计器/仓库从不产出这种形态 ⇒ 值得注意、不算格式错）。
        eol_warns: list[str] = []
        n_crlf = text.count(CRLF)
        bare_lf = text.count("\n") - n_crlf
        bare_cr = text.count("\r") - n_crlf
        styles = eol_styles(text)
        if len(styles) > 1:
            errors.append(
                f"② 换行混用：{n_crlf} 个 CRLF + {bare_lf} 个裸 LF + {bare_cr} 个裸 CR"
                f"（同一文件必须一致）"
            )
        elif styles == {"cr"}:
            eol_warns.append(
                "该文件是 CR 换行（加载器接受，但设计器/仓库从不产出这种形态；改动它会整份 diff）"
            )

        notes: list[str] = []
        # 「单行形态」的判据 = **任何换行都没有** —— 用 `ANY_EOL_RE` 判真·无换行，
        # 而不是只数 `\n`/`\r\n`（那样纯 CR 文件会同时得到「单行形态」note 与纯 CR 提示，自相矛盾）。
        if text.strip() and not ANY_EOL_RE.search(text):
            notes.append(
                "该文件是单行形态（无任何换行）。可用 `xwl.py expand` 转成规范多行；"
                "**不要**把多行文件改成单行。"
            )
        elif styles == {"lf"}:
            notes.append("该文件是 LF 换行（设计器在服务器上的产物形态），合法。")

        lines = ANY_EOL_RE.split(text)

        # ③ 反斜杠 + 空白
        bad_ws = [i + 1 for i, ln in enumerate(lines) if re.search(r"\\[ \t]+$", ln)]
        if bad_ws:
            errors.append(
                f"③ 第 {bad_ws[:10]} 行以「反斜杠+空白」结尾（续行符后不能有空格/Tab）"
            )

        # ⑤ 末行不得以续行符结尾。⚠️（行尾续行符检查）先**剥净尾空**再判 —— `ANY_EOL_RE.split` 对「以换行
        #   结尾」的文本**每多一个尾空行就多切出一个空串** ⇒ **只剥一层仍会漏判**（+1 / +2 尾空行
        #   都不命中）⇒ 改「去掉末尾换行后取最后一段」。
        _txt = text.rstrip("\r\n")
        _last = ANY_EOL_RE.split(_txt)[-1] if _txt else ""
        if _last.endswith("\\"):
            errors.append("⑤ 末行以反斜杠结尾（最后一行不能加续行符）")

        # ④ 加载器等价解析 —— 三类「不能加载」分开说：空文件 / 设计器模板 / 真坏。
        #    三者 rc 都是 1（确实加载不了），但把三句混成一句会让用户误判成"格式错误"，
        #    尤其空文件（尚未建内容）与 dev/template 下的模板（本就不是可加载页面）。
        obj = None
        try:
            obj = parse_xwl(text)
        except Exception as exc:  # noqa: BLE001
            # 宽容面（加载器接受、`json` 拒绝的那几类）由**公共入口** `loader_parse` 负责，
            #   `check`／`params`／`dump` 共用同一份 ⇒ 三条命令不可能再对同一文件给出两套结论。
            #   ⚠️ 一般仍用第一次 `parse_xwl` 的错；只有宽入口命中明确的裸字符串
            #      控制字符异常时才优先保留，避免丢类型、坐标和修复动作。
            #   ⚠️ 这里调的是 `loader_parse`（内部**最后仍交回 `parse_xwl` 取值**）—— 所以把
            #      `parse_xwl` 收严/改坏时，④ 会跟着红，不会被宽容面救活。
            wide_exc = None
            try:
                wide = loader_parse(text)
            except Exception as candidate_exc:  # noqa: BLE001
                wide_exc = candidate_exc
                wide = None
            if wide is not None:
                obj = wide
            elif not text.strip():
                errors.append("④ 这是空文件（尚未建内容），不是格式错误 —— 但它无法被加载器加载")
                notes.append("空文件常**集中出现**、不是均匀形态（多半是脚本只建了文件、"
                             "没填内容）。")
            elif _TEMPLATE_RE.search(text):
                errors.append("④ 疑似设计器模板 / 含模板变量（结构位有 `#{…}`），本就不是可加载页面")
            else:
                shown = _preferred_parse_error(exc, wide_exc)
                errors.append(f"④ 加载器等价解析失败: {shown}")

        bad_events = set()
        # ⑥ 事件 JS 语法
        events: list[tuple[str, str]] = []
        _js_box = getattr(args, "js_detail", None)
        if obj is not None and node and not no_js and 6 in checks:
            if isinstance(_js_box, dict):
                # 写后采集：与写前门禁同一套逐事件判定（拿得到 error/syntax）。
                # 对外错误行仍按 events.<名> 报，集合与判定不变。
                events = [(str(n), c) for _p, n, c in _iter_events(obj)]
                _ev_keys = []
                for _p, name, code in _iter_events(obj):
                    _ev_keys.append((tuple(_p), name))
                _ev_labels, _ev_notes = _event_labels(_ev_keys)
                _ev_rows = list(_iter_events(obj))
                _ev_verdicts = _js_verdicts(node, [code for _p, name, code in _ev_rows])
                for (_p, name, code), verdict in zip(_ev_rows, _ev_verdicts):
                    if verdict == "ok":
                        continue
                    if verdict.startswith("bad:"):
                        bad_events.add((tuple(_p), name))
                    head = verdict.split(":", 1)[-1].splitlines()[0] if ":" in verdict else verdict
                    head = _js_err_head(head) if verdict.startswith("bad:") else head
                    errors.append("⑥ events.%s JS 语法错误: %s" % (name, head or "语法错误"))
                    _st = "error" if verdict.startswith("error:") else "syntax"
                    _slot = _js_box.setdefault("js", {"state": _st, "events": []})
                    if _st == "error":
                        _slot["state"] = "error"
                    _shown = _ev_labels.get((tuple(_p), name), _fmt_keypath(_p) + "#" + str(name))
                    _slot["events"].append("%s %s" % (_shown, head))
            else:
                rows = list(_iter_events(obj))
                events = [(name, code) for _, name, code in rows]
                results = node_check_many(node, [code for _name, code in events])
                for (event_path, name, _code), (ok, err) in zip(rows, results):
                    if not ok:
                        bad_events.add((tuple(event_path), name))
                        head = _js_err_head(err)
                        errors.append(f"⑥ events.{name} JS 语法错误: {head}")

        style_mode = getattr(args, "style_check", None)
        style_rc, style_lines = _style_gate(style_mode, obj, _controls, bad_events=bad_events)
        for line in style_lines:
            print(line)

        # ⑦ 注册键重名（分级）—— 按 `normalName || itemId` 分组；只有「重名 **且** 已被
        #    事件 JS 引用」才算 FAIL（**只两级**：被引用 error / 未被引用 benign）
        itemid_warns: list[str] = []
        itemid_note = ""
        no_itemid = bool(getattr(args, "no_itemid", False))
        ctl_c = None
        if obj is not None and ((not no_itemid and 7 in checks) or 11 in checks):
            ctl_c = discover_controls(path)
        if obj is not None and not no_itemid and 7 in checks:
            rep = audit_itemids(obj, controls_path=ctl_c)
            for _reserved in rep.get("reserved_notes") or []:
                notes.append(_reserved)
            # 注册表来源 —— 与 `itemids` / `params` 逐字同一句（三处复用 controls_source_line）
            print("  " + controls_source_line(ctl_c))
            for m in rep["errors"]:
                errors.append(f"⑦ {m}")
            itemid_warns = rep["warns"]
            n_g = len(rep["groups"])
            if n_g:
                itemid_note = (f"⑦ 注册键重名 {n_g} 组（error {len(rep['errors'])} / "
                               f"benign {rep['n_benign']}）"
                               f" —— 明细: `xwl.py itemids {os.path.basename(path)}`")

        slot_warns: list[str] = []
        if obj is not None and 11 in checks:
            _slot_msgs = scan_slot_issues(obj, ctl_c)
            if getattr(args, "strict", False):
                errors.extend("⑪ " + msg for msg in _slot_msgs)
            else:
                slot_warns = _slot_msgs

        # ⑨ 校 configs 键合法性＋ ⑥ 扩到 configs 内标 [js] 的键
        #    ⚠️ **只在显式给 `--controls` 时跑**（判据来源是注册表）⇒ 默认整段不跑、输出逐字节不变。
        #    ⚠️ 必须落在 `if errors`（下面）**之前**：⑥-ext 的**语法错**是**进 rc** 的判定，
        #       若放在汇总行/⑧ 之后再判，会出现「先打 `-> OK`、再打 `[FAIL] ⑥`」的自相矛盾。
        #       （⑨ 已改 **warn**、本就不再进 rc；它仍在此处算，只为与 ⑥-ext 同源取注册表。）
        reg_show: list[str] = []
        reg_warn: list[str] = []
        # 注册表取不到时（`_ctl_bad`）**只跳过本块**（⑨ 与 ⑥-ext）—— 其余各项照跑，
        # 理由见函数入口那段注释（早退会吞掉逐文件结论）。
        if obj is not None and _controls and _reg is not None:
            _rf, reg_show, reg_warn, _nh = _check_registry_dims(obj, _controls, node, no_js,
                                                              reg=_reg)
            errors.extend(_rf)      # 仅 ⑥-ext（configs 内联 [js] 语法错）进 rc；⑨ 已降为 warn
            if _nh:
                reg_hits_all += _nh
                reg_files_all += 1

        # ⑩ configs 值类型（**FAIL、进 rc**）—— 明细进 `errors`（随 `[FAIL]` 打印），
        #    跨文件的汇总行在循环末尾打（与 ⑨ 的运行级汇总同形态）。
        #    ⚠️ 判据与注册表**无关** ⇒ 给了 `--controls` 也不改结论；`--no-js` 亦无关。
        #    ⚠️ 只判**类型**：`"300px"` 仍是 str ⇒ 不报（判语义会把注释 / 表达式误杀）。
        cfg_n_nodes = 0             # 本文件扫过的 `configs` dict 节点数（供 `[ok]` 行的量纲）
        if obj is not None and 9 in checks:
            _cfg_hits, cfg_n_nodes = _scan_cfg_types(obj)
            if _cfg_hits:
                # 量纲：**节点数按"真有命中的节点"去重**（一个节点多键命中只算 1 个节点），
                # 处数 = 命中条数 —— 与 ⑨ 的「N 个节点」同义，⛔ 别拿"每文件加 1"充节点数。
                cfg_nodes_all += len({h[0] for h in _cfg_hits})
                cfg_hits_all += len(_cfg_hits)
                cfg_files_all += 1
                for _pth, _iid, _ck, _cv, _ct in _cfg_hits:
                    errors.append("⑩ %s %s.%s = %s (%s)"
                                  % (_pth or "<根>", _iid or "?", _ck, _cv, _ct))

        if errors or style_rc:
            for e in errors:
                print(f"  [FAIL] {e}")
            print("  -> FAIL")
            failed = True
        else:
            print("  [ok]   ① BOM  ② 换行一致  ③ 续行空白  ④ 解析  ⑤ 末行结构")
            # ⑥⑦ 无论跑没跑都要留一行 —— 否则通过态下这两项会整段消失，用户只看到
            # `[ok] ①–⑤` 那一行，分不清 ⑥⑦ 是**真跑了**还是**被跳过**；
            # 而且 `--no-js` 与 `--no-js --no-itemid` 的输出会长得一模一样。
            if no_js:
                print("  [note] ⑥ 事件 JS 语法校验：已按 `--no-js` 跳过")
            elif node is None:
                print("  [note] ⑥ 事件 JS 语法校验：未找到 node，已跳过（见上方 warn）")
            elif events:
                print(f"  [ok]   ⑥ {len(events)} 个事件 JS 语法全部通过")
            else:
                print("  [ok]   ⑥ 无 events 节点")
            if no_itemid:
                print("  [note] ⑦ 注册键重名分级：已按 `--no-itemid` 跳过")
            elif itemid_note:
                print("  [ok]   " + itemid_note)
            else:
                print("  [ok]   ⑦ 无重名")
            for _ln in reg_show:
                print("  " + _ln)
            # ⑩ 与 ⑥⑦ 同一条纪律：**通过态也要留一行** —— 否则"跑了且干净"与"根本没跑"
            #   在输出上无法区分（`--no-cfgtype` 静音后更是完全一样）。
            #   ⚠️ 判据用 `args.no_cfgtype` 而**不是** `9 in checks`：写盘后自检
            #      （`_post_check`）传的是 `checks={1..6}`、根本没带这个开关 ⇒ 若按 `9 in checks`
            #      判，`patch` 的输出会凭空多出一行（正常文件 stdout 必须逐字节不变）。
            if getattr(args, "no_cfgtype", False):
                print("  [note] ⑩ configs 值类型：已按 `--no-cfgtype` 跳过")
            elif 9 in checks and obj is not None:
                print(f"  [ok]   ⑩ configs 值类型：{cfg_n_nodes} 个节点、0 个非字符串值")
            print("  -> OK")
        for w in eol_warns:
            print(f"  [warn] {w}")
        for w in itemid_warns:
            print(f"  [warn] {w}")
        for w in slot_warns:
            print(f"  [warn] ⑪ {w}")
        for w in reg_warn:
            print(f"  [warn] {w}")
        for n in notes:
            print(f"  [note] {n}")
        # ⑧ 加载链完整性（**只提示、不进 rc**）—— 判据见 `_load_chain_issues`（结构位三条）
        #    ＋ `_store_load_chain_issues`（数据加载链；同为 warn、不进 rc）。
        #    ⚠️ 必须打在 `if errors … else …`（916–939）**之外**：④ 失败（`obj is None`）时
        #       也要留一行"因解析失败跳过"，塞进 `else` 会让 FAIL 时 ⑧ 消失。
        if 8 in checks:
            if obj is None:
                print("  [note] ⑧ 加载链完整性：因解析失败跳过")
            else:
                _chain = _load_chain_issues(obj) + _store_load_chain_issues(obj)
                if _chain:
                    for _cw in _chain:
                        print(f"  [warn] ⑧ 加载链完整性：{_cw}")
                else:
                    print("  [note] ⑧ 加载链完整性：无异常")

        # 主 grid 的 `store.autoLoad` 提示（**无编号、`[note]`、不进 rc**；判据见
        # `_main_grid_autoload_note`）。位置与 ⑧ 并列、同在 `if errors … else …` **之外**
        # ⇒ 文件本身 FAIL 时这句照样打得出来。
        # ⚠️ 闸写的是 `8 in checks`，但 **本项不属于 ⑧**：只是**借用 ⑧ 的闸**来复用本仓已有的
        #     「只在 `check` 出现、不进写盘后自检」机制 —— `_post_check` 传 `checks={1..6}`
        #     是它**不进写盘路径的唯一原因**（⛔ 别把 `8` 改成 `9`：那会被 `--no-cfgtype` 顺带关掉；
        #     也⛔ 别改成无条件执行：那会给 `patch` 的输出加行＝行为突变）。
        # ⚠️ ⛔ 不受 `--no-cfgtype` 管：那个开关的名字与射程都是 `configs` **值类型**（⑩），
        #     与自动加载语义无关 ⇒ 本项**常开、只 note**（有意不为它单设开关：它不进 rc，
        #     静音需求可用 `grep -v '\[note\]'` 满足）。
        if 8 in checks and obj is not None:
            _mg_note = _main_grid_autoload_note(obj)
            if _mg_note:
                print(f"  [note] {_mg_note}")

    # ⑨「键不在注册表」的**运行级一行汇总**（warn、不进 rc）—— 明细已随各文件段打印。
    #    独立成行是为便于人读（一次 `check` 可能带多个文件 ⇒ 需要跨文件总数）。
    if reg_hits_all:
        print(f"  [warn] ⑨ configs 键不在注册表：{reg_hits_all} 个节点（涉及 {reg_files_all} 个文件）"
              " —— 明细见上方各文件段")
    # ⑩「configs 值类型」的**运行级一行汇总**（FAIL、进 rc）—— 明细已随各文件段打 `[FAIL]`。
    #    量纲与 ⑨ 对齐（"N 个节点（涉及 M 个文件）"），并额外给**处数**：一个节点可能多键命中。
    if cfg_hits_all:
        print(f"  [FAIL] ⑩ configs 值类型：{cfg_nodes_all} 个节点 / {cfg_hits_all} 处"
              f"（涉及 {cfg_files_all} 个文件） —— 明细见上方各文件段")
    # `--controls` 取不到的**运行级说明**（`[note]`、但**进 rc=2**：属调用方用法错）。
    #   打在**全部文件跑完之后** —— 上面 ①②③④⑤⑥⑦⑧⑩⑪ 的逐文件结论已经完整产出，
    #   这句只解释"为什么没有 ⑨ / ⑥-ext"以及"为什么 rc=2"。
    if _ctl_bad:
        print("  [note] --controls 取不到控件注册表: %s"
              "（这属**调用方配置错**：路径不存在 / 不可读 / 不是可解析的 JSON；"
              "⛔ 不是被检文件的内容缺陷。①②③④⑤⑥⑦⑧⑩⑪ 已照常判定，⑨ 与 configs 内联 [js] 未校）"
              % _controls)
        failed = True
        print("=== 结果:", "FAIL")
        return 2
    _js_view = js_artifact(
        node_found=node is not None,
        js_required=bool(getattr(args, "js_required", False)),
        object_ok=not failed,
    )
    if _js_view is not None and _js_view["coverage"] != "完成":
        print(format_artifact(_js_view))
        print("=== 结论: 不合格")
        return 1 if failed else 0
    print("=== 结果:", "FAIL" if failed else "ALL OK")
    return 1 if failed else 0


# 写盘后自检里那条 `configs` 非字符串值 `[warn]` 的**列名上限**（⛔ 别放开：一个大 `pickList`
#   能列几十个键 ⇒ 一条 warn 变成刷屏）。
_CFG_WARN_LIST_MAX = 8


def _cfg_nonstr_warn_line(obj) -> str:
    """写盘后自检用：本次写入的对象含 `configs` 非字符串值 ⇒ 一行 `[warn]` **正文**；否则空串。

    ⛔ **不进 rc、不改值、不阻断写盘** —— 只做"可见性"：`check` 的 ⑩ 会把这种写法判 FAIL
    （加载器按 String 取值），而 `_post_check` 有意不判 ⑩（判了会让存量坏文件突然无法 `patch`）。
    两件事叠在一起时用户会看到"patch rc=0、紧接着 check rc=1" ⇒ 这条 warn 就是那个缺口的说明。
    ⚠️ **`configs` 全为字符串时返回空串** —— 正常文件的 stdout 必须**逐字节不变**（既有承诺）。
    """
    if not isinstance(obj, dict):
        return ""
    hits, _n_nodes = _scan_cfg_types(obj)
    if not hits:
        return ""
    shown = ["%s.%s" % (h[1] or "?", h[2]) for h in hits[:_CFG_WARN_LIST_MAX]]
    more = "…" if len(hits) > len(shown) else ""
    return ("本次写入含 %d 处 configs 非字符串值（%s%s）：check 的 ⑩ 会判 FAIL，请改成字符串"
            % (len(hits), ", ".join(shown), more))


def _load_obj_quiet(file: str):
    """尽力把文件解析成对象；失败 ⇒ `None`（**静默** —— 调用方只拿它做"顺带提示"，不判对错）。

    ⚠️ 走**宽容面**（`load_xwl(..., loader=True)`）：本函数只给 `_post_check` 的 `edit` 回读用，
    而 `edit` 是**文本级**命令、合法地接受"非设计器产物"写法（单引号键等）——若这里仍用 strict，
    那些文件写入后就读不回来 ⇒ 「本次写入含 `configs` 非字符串值」那条提示会**静默消失**。
    ⛔ 它不参与任何判定（`patch`／`expand` 都显式传 `obj`，不会走到这里）。
    """
    try:
        _text, _has_bom, obj = load_xwl(file, loader=True)
        return obj
    except Exception:  # noqa: BLE001
        return None


def load_xwl_write(path: str):
    """**写盘命令**（`patch`／`expand`）的读入口：先 strict，失败才探宽容面。

    返回 `(text, has_bom, obj, wide)`：
      · `wide=False` —— `parse_xwl` 就能读（**设计器产物**形态）⇒ 与改前**完全同一条路**，
        后续重排/写回的字节一律不变；
      · `wide=True`  —— 只有 `loader_parse` 能读（用了单引号键／未引号键／未引号值／相邻 `{...}{...}`
        这类**非设计器产物**写法）⇒ 调用方**必须拒写**（见 `_reject_non_designer`）；
      · 两边都读不了 ⇒ 抛 `XwlLoadError`，**文案取 strict 那次异常**（与改前逐字一致）。

    起因（不这么做会漏什么）：`patch`／`expand` 是**整份重建**（解析 → 按设计器算法重排 → 写回）。
    若把宽容面直接接进写盘路径，对这类文件"能读"就会变成"能写" ⇒ 写回时**顺带把格式全改了**，
    `git diff` 被格式变更淹掉，真正的改动反而看不见 —— 那正是 diffguard 存在要防的那类事故。
    ⚠️ 判据**按结果**取（先 `parse_xwl` 试成功、失败才 fallback），⛔ 不用正则猜"看起来像单引号键"。
    """
    text, has_bom = read_xwl_text(path)
    try:
        return text, has_bom, parse_xwl(text), False
    except Exception as exc:  # noqa: BLE001
        try:
            obj = loader_parse(text)
        except Exception:  # noqa: BLE001
            raise XwlLoadError("无法按加载器规则解析 %s：%s" % (os.path.basename(path), exc)) from exc
        return text, has_bom, obj, True


def _wide_kinds(text: str) -> str:
    """归因：这个文件**靠宽容面的哪几类写法**才读得动（**只用于拒写文案**，⛔ 不参与"是否需要"的判定）。

    做法：把 `loader_normalize` 归一**前后**的文本做字符级 diff，按差异形态归类 ——
    所以它同样**是结果判据**（没被改动过的文本不会凭空出现在归因里）：
      · `'` → `"`：单引号键／值；
      · 插入 `"` 且该 token 后面是 `:` ⇒ 未引号键；否则 ⇒ 未引号值；
      · 归一后**第一个对象之后还有内容** ⇒ 相邻贪婪 `{...}{...}`（加载器只取第一个）。
    归不出类时返回"未归类"，⛔ 不编一个好看的名字。

    ⚠️ **两个踩过的坑**（都会把归因归错类／数错数量，而拒写本身照样生效 ⇒ 只有文案在骗人）：
      1. **token 终止集必须含 `,`**。原集合是 `" \\t\\r\\n:}]"` —— 漏了逗号 ⇒ 扫
         `{"title":abc,"iconCls":"x"}` 里那个未引号值 `abc` 时会**越过逗号一路吃到下个键的 `:`**，
         于是把「未引号**值**」误报成「未引号**键**」（实测：`未引号键 ×2`）。同理补上 `[`／`{`
         （它们出现在 token 之后只可能来自坏输入，但"扫飞"这个错误性质与逗号完全相同）。
      2. **只数「开引号」那一次插入**。归一给一个未引号 token 补的是**一对**引号 ⇒ 字符级 diff 里
         是**两次** insert 操作；两次都按"插入 `\"`"数 ⇒ 每个 token 被数两遍（实测 `×2`）。
         开引号与闭引号靠**左侧字符**分辨：左侧是分隔符（`{ [ : , 空白` 或串首）⇒ 开引号；
         左侧是 token 的末字符 ⇒ 闭引号，跳过。
    """
    src = loader_text(text)
    try:
        dst = loader_normalize(src)
    except Exception:  # noqa: BLE001
        return "未归类"
    n_sq = n_key = n_val = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, src, dst, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        old, new = src[i1:i2], dst[j1:j2]
        if old == "'" and new == '"':
            n_sq += 1
        elif not old and new == '"':
            # 只数「开引号」：闭引号那一次插入的左侧是 token 的**末字符**（非分隔符）⇒ 跳过，
            # 否则每个未引号 token 会被数成两处（见 docstring ⚠️ 第 2 条）。
            _pv = src[i1 - 1] if i1 > 0 else "{"      # 串首视同分隔符（裸 token 文档）
            if _pv not in " \t\r\n:,[{":
                continue
            j = i1
            # 终止集必须含 `,`（见 docstring ⚠️ 第 1 条）；`]`/`}` 是原有的，`[`/`{` 一并收口。
            while j < len(src) and src[j] not in " \t\r\n:,}]{}[":
                j += 1
            k = j
            while k < len(src) and src[k] in " \t\r\n":
                k += 1
            if k < len(src) and src[k] == ":":
                n_key += 1
            else:
                n_val += 1
    labels = []
    if n_sq:
        labels.append("单引号键／值 ×%d" % n_sq)
    if n_key:
        labels.append("未引号键 ×%d" % n_key)
    if n_val:
        labels.append("未引号值 ×%d" % n_val)
    # 相邻贪婪 `{...}{...}`：归一后第一个对象之后仍有内容
    pos = dst.find("{")
    if pos >= 0:
        try:
            end = json.JSONDecoder(strict=False, parse_constant=_reject_nonfinite,
                                   parse_float=_finite_float).raw_decode(
                dst[pos:])[1]
            if dst[pos + end:].strip():
                labels.append("相邻贪婪 `{...}{...}`（只取第一个）")
        except Exception:  # noqa: BLE001
            pass
    return "、".join(labels) if labels else "未归类"


def _reject_non_designer(cmd_name: str, path: str, text: str) -> int:
    """写盘命令对「只有宽容面能读」的文件**拒写**：`[FAIL]` ＋ `rc=2`，目标文件一个字节都不动。

    文案必须点明三件事（否则用户会以为工具坏了）：
      ① 这文件用了**非设计器产物**的写法，并**点名是哪几类**；
      ② 为什么拒 —— `patch`／`expand` 会**整份重建**，写回等于按设计器格式重排，
         `git diff` 会被格式变更淹掉、真正改动反而看不见；
      ③ 两条出路 —— 用文本级的 `xwl.py edit`，或先手工补引号再用本命令。
    """
    print("[FAIL] 拒绝写盘：`%s` 用了**非设计器产物**的写法（%s）"
          % (os.path.basename(path), _wide_kinds(text)))
    print("       为什么拒：`%s` 是**整份重建**（解析 → 按设计器算法重排 → 写回）；"
          "对这些写法写回等于**顺带把格式全改了**" % cmd_name)
    print("       ⇒ `git diff` 会被格式变更淹掉，真正的改动反而看不出来。")
    print("       两条出路：")
    print("         ① 用 `xwl.py edit`（**文本级**替换，本版已支持这类写法，不会重排文件）；")
    print("         ② 先手工把键／值补上双引号（变成设计器产物写法），再用 `%s`。" % cmd_name)
    print("       ⚠️ 该文件**没有**被写入（md5 不变）。")
    return 2


def _prewrite_gate(orig_obj, cand_obj, node_exe, no_js, bad_events=None):
    """写盘前 ⑥。返回 `(verdict, notes)`，`verdict ∈ {write, reject2, reject1}`。

    ⑥-a（`--no-js` 或 node 找不到）⇒ `write` ＋ 一条 `[note]`（原因二选一）。
    ⑥-b（探针报 error）⇒ `reject2`，不并入「既有失败」。
    文件级：一个不能合法保留的失败 ⇒ `reject1`。
    """
    notes: list[str] = []
    # 撞名说明与执行器无关：它是「两个不同结构体渲染成同一串」这个**身份事实**。
    #   ⇒ 必须在两条提前返回**之前**算，否则 `--no-js` / 无 node 时这条提示会整条消失。
    cand = _event_map(cand_obj)
    labels: dict = {}
    if cand is not None:
        labels, clashes = _event_labels(list(cand))
        for line in clashes:
            notes.append("[note] " + line)
    if no_js:
        notes.append("[note] ⑥ 事件 JS 未执行：显式 --no-js")
        return "write", notes
    if node_exe is None:
        notes.append("[note] ⑥ 事件 JS 未执行：Node 不可用")
        return "write", notes

    if cand is None:
        notes.append("[FAIL] ⑥ 无法证明是既有失败：候选事件身份冲突")
        return "reject1", notes
    orig = _event_map(orig_obj)          # orig_obj is None ⇒ None（身份不可证，不因此拒写）

    bad_new = []
    bad_old = []
    unprovable = []
    _keys = list(cand)
    _verdicts = _js_verdicts(node_exe, [cand[k] for k in _keys])
    for key, verdict in zip(_keys, _verdicts):
        code = cand[key]
        if verdict == "ok":
            continue
        if bad_events is not None and verdict.startswith("bad:"):
            bad_events.add(key)
        label = labels.get(key, str(key))
        head = verdict.split(":", 1)[-1].splitlines()[0] if ":" in verdict else verdict
        if verdict.startswith("error:"):
            notes.append(
                "[FAIL] ⑥ 未能执行（node 调用失败：%s）；要跳过请显式 --no-js" % (head or label))
            return "reject2", notes
        # bad
        old = None if orig is None else orig.get(key, _MISSING)
        if orig is None or old is _MISSING:
            unprovable.append("%s %s" % (label, head))
        elif old == code:
            bad_old.append("%s %s" % (label, head))
        else:
            bad_new.append("%s %s" % (label, head))

    if unprovable:
        notes.append("[FAIL] ⑥ 无法证明是既有失败：" + "；".join(unprovable))
        return "reject1", notes
    if bad_new:
        notes.append("[FAIL] ⑥ 新增或改过的事件语法失败：" + "；".join(bad_new))
        return "reject1", notes
    if bad_old:
        notes.append("[FAIL] 已写入；该失败为既有：" + "；".join(bad_old))
    return "write", notes


_MISSING = object()


def _slot_gate_snapshot(obj, controls_path=None):
    """保留问题父对象引用及种类计数；删除父后引用仍存活，避免 id 复用误放行。"""
    return [{"kind": issue["kind"], "parent": issue.get("_parent"),
             "message": issue["message"]}
            for issue in _analyze_slots_impl(obj, controls_path)["issues"]]


def _slot_gate_new_issues(snapshot, obj, controls_path=None):
    current = _analyze_slots_impl(obj, controls_path)["issues"]
    seen = {}
    added = []
    for issue in current:
        token = (issue["kind"], id(issue.get("_parent")))
        seen[token] = seen.get(token, 0) + 1
        baseline_count = sum(
            1 for old in snapshot
            if old["kind"] == issue["kind"]
            and old["parent"] is issue.get("_parent"))
        if seen[token] > baseline_count:
            added.append(issue)
    return added, current


def _slot_write_gate(snapshot, obj, controls_path, mode, quiet_clean=False):
    """写前槽位门禁：默认与 error 拒绝本次新增；显式 warn 只报告。"""
    mode = mode or "error"
    added, current = _slot_gate_new_issues(snapshot, obj, controls_path)
    lines = []
    if added:
        marker = "[FAIL] ⑪" if mode == "error" else "[warn] ⑪"
        shown = []
        for issue in added:
            message = issue["message"]
            if message not in shown:
                shown.append(message)
                lines.append(marker + " " + message)
        if mode == "error":
            return 1, lines
        return 0, lines
    if current:
        shown = []
        for issue in current:
            if issue["message"] not in shown:
                shown.append(issue["message"])
                lines.append("[warn] ⑪ 既有槽位问题：" + issue["message"])
    if not current and not quiet_clean:
        lines.append("[ok]   ⑪ 写前槽位检查通过（无新增问题）")
    return 0, lines


def _bak_stamp() -> str:
    """备份轮换用的时间戳前缀（`%Y%m%d-%H%M%S`）。

    单独成函数只为**可注入**：测试 monkeypatch 它就能把两次轮换压进同一秒。
    """
    import datetime
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def _rotate_bak(target: str, bak: str) -> list[str]:
    """`.bak` 已存在则先改名保全（同目录、不删、不覆盖），再由调用方写新 `.bak`。

    名字 `<file>.bak.<YYYYmmdd-HHMMSS>`，时间戳只作可读前缀；撞名试 `-2`…上限 20。
    返回要打印的行。失败抛 `XwlWriteError`（⑦：备份失败，调用方不得再写目标）。
    """
    notes = []
    if not os.path.exists(bak):
        return notes
    stamp = _bak_stamp()
    base = bak + "." + stamp
    last = None
    for n in range(1, 21):
        dest = base if n == 1 else "%s-%d" % (base, n)
        # 「不覆盖」在两个平台上都成立：POSIX 的 os.rename 对已存在目标是**静默替换**
        # （Windows 才抛 FileExistsError），只靠异常分支会把已保全的历史备份悄悄换掉
        # （CI 实证：ubuntu 四格全红「同秒两次轮换历史不对」）。先显式判存在，
        # Windows 的 FileExistsError 分支保留作竞态兜底。
        if os.path.exists(dest):
            last = "目标名已存在"
            continue
        try:
            os.rename(bak, dest)
        except FileExistsError:
            last = "目标名已存在"
            continue
        except OSError as exc:
            if getattr(exc, "winerror", None) == 183 or exc.errno == errno.EEXIST:
                last = str(exc)
                continue
            raise XwlWriteError("备份失败：%s" % exc) from None
        notes.append("旧备份已保全：%s → %s" % (os.path.basename(bak), os.path.basename(dest)))
        return notes
    raise XwlWriteError("备份失败：同秒轮换 20 次仍冲突（%s）" % (last or base))


def _emit_post_detail(detail) -> None:
    """写后 ⑥ 的汇报。只认 `detail` 里的结构化事实，不靠 rc 反推、不再跑 node。"""
    if not isinstance(detail, dict):
        return
    js = detail.get("js") or {}
    state = js.get("state")
    if state == "error":
        ev = "；".join(js.get("events") or []) or "（未点名事件）"
        print("[FAIL] 已写入；写后校验未完成（node 调用失败：%s）" % ev)
    elif state == "syntax":
        ev = "；".join(js.get("events") or []) or "（未点名事件）"
        print("[FAIL] 已写入；写后校验失败：%s" % ev)


def _post_check(file: str, args, obj=None, detail=None) -> int:
    """写盘后的**格式**自检 —— 只回答「这次改动有没有破坏格式」。

    **判定面 = ①–⑥**（BOM / 换行 / 续行空白 / 解析 / 末行 / 事件 JS）—— 越过 ①–⑥ 的都不进这里：
    · 注册键重名（第 ⑦ 项）是**文件既有的质量属性**，不是本次改动造成的；
    · 加载链完整性（第 ⑧ 项）是**只提示**项、本来就不进 rc；
    · `configs` 值类型（第 ⑩ 项）是**文件既有的内容属性**（写盘只搬字节、不改值），
      且它对存量判 FAIL ⇒ 若在这里判，会让**本来能写盘**的坏文件突然 `patch` 失败（行为突变）。
    · 错槽位（第 ⑪ 项）只在 `check` 出现，不进写盘后自检。
    若把 ⑦/⑧/⑩/⑪ 一并判定，会出现"写盘成功却返回非 0"的误导。故这里只传 ①–⑥（`checks`）。

    ⭐ 唯一的 ⑩ 相关输出是**一条 `[warn]`**（`_cfg_nonstr_warn_line`）：本次写入的对象若含
      `configs` 非字符串值 ⇒ 明说"check 的 ⑩ 会判 FAIL"。⛔ 不进 rc、⛔ 不改值、⛔ 不阻断写盘；
      `configs` 全为字符串时**一行都不打**（正常文件 stdout 逐字节不变）。

    `obj` —— 调用方手上**已解析**的对象（`patch` / `expand` / `new` 都传）：省一次读盘解析。
      不传（如 `edit` 只改文本层、手上没有对象）⇒ 由 `_load_obj_quiet` 读回自检写完的文件；
      读不回来也不影响 rc（`cmd_check` 已经就"读不动/解析不了"给出 `[FAIL]`）。
    """
    print("--- 自动校验（本次改动是否破坏格式）---")
    _no_js = getattr(args, "no_js", False)
    ns = argparse.Namespace(files=[file], node=getattr(args, "node", None),
                            no_js=_no_js, no_itemid=True,
                            checks={1, 2, 3, 4, 5} | ({6} if not _no_js else set()))
    if detail is not None:
        ns.js_detail = detail
    rc = cmd_check(ns)
    if detail is not None and "rc" not in detail:
        detail["rc"] = rc
    _w_obj = obj if obj is not None else _load_obj_quiet(file)
    _w_line = _cfg_nonstr_warn_line(_w_obj)
    if _w_line:
        print("[warn] " + _w_line)
    print("提示：注册键重名不在本步判定范围；要连它一起体检，跑 "
          "`xwl.py itemids %s`" % os.path.basename(file))
    return rc


# ⑨/⑥ 扩展的**恒许 configs 键**：`itemId` 是工具寻址用的每节点占位键（见 `schema` 骨架），
# 注册表即使没列也恒合法 —— 否则每个节点都误报。（「内置恒许键」都放这个常量。）
_CHECK_IMMUTABLE_CFG_KEYS = frozenset({"itemId"})


# --------------------------------------------------------------------------- #
# 注册表事实源：一次命令上下文只加载一次（以文件强身份为键）
# --------------------------------------------------------------------------- #
# 起因：`field_types` / `normalname_types` / `_registry_configs` 各读各的 ⇒ 一次判定里同一份
#   注册表可能被 `json` 解析多次，且同一读取失败在三个命令里
#   三种去向、三种文案。这里改成：**同一强身份（realpath, mtime_ns, size）只解析一次**，
#   记录来源路径／身份／状态（ok / absent / failed）／人读原因；调用方按各自成功条件解释。
# ⚠️ 缓存**不跨命令上下文**：`cmd_check` / `cmd_itemids` / `cmd_params` 入口各调一次
#   `_registry_reset()`；文件被改（mtime_ns / size / realpath 变）时身份键不同 ⇒ 自动重读，
#   ⛔ 不会复用到过期数据。
_REG_LOADS = 0                 # 实际 `json` 解析次数（自检/探针钩子）
_REG_CACHE: dict = {}          # 身份键 → 读取记录
_REG_LAST: dict = {}           # 绝对路径 → 最近一次读取记录（供报告"来源/降级"）


def _registry_reset() -> None:
    """开始一次命令上下文：清空身份缓存（保留累计计数），保证命令间不共享旧缓存。"""
    _REG_CACHE.clear()


def _registry_identity(path: str):
    """`(realpath, mtime_ns, size)` 强身份；路径不存在/不可 stat ⇒ `None`。"""
    try:
        st = os.stat(path)
        return (os.path.normcase(os.path.realpath(path)), st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _registry_load(controls) -> dict:
    """读注册表（一次上下文内按强身份**只解析一次**），返回读取记录。

    记录字段：`path`（绝对路径）、`identity`、`state ∈ {"absent","ok","failed"}`、
    `why`（失败原因）、`data`（解析出的对象）、`types`/`types_done`（派生缓存）、`loaded_now`。
    `absent`（没给 / 文件不存在）**不是失败**；`failed`（读不动 / JSON 坏）由调用方按各自成功条件解释。
    """
    global _REG_LOADS
    rec_path = os.path.abspath(controls) if controls else ""
    if not controls:
        rec = {"path": "", "identity": None, "state": "absent", "why": None,
               "data": None, "types": None, "types_done": False, "loaded_now": False}
        _REG_LAST[rec_path] = rec
        return rec
    identity = _registry_identity(rec_path)
    if identity is None:
        rec = {"path": rec_path, "identity": None, "state": "absent", "why": None,
               "data": None, "types": None, "types_done": False, "loaded_now": False}
        _REG_LAST[rec_path] = rec
        return rec
    rec = _REG_CACHE.get(identity)
    if rec is not None:
        rec["loaded_now"] = False
        _REG_LAST[rec_path] = rec
        return rec
    _REG_LOADS += 1
    try:
        with open(rec_path, "rb") as fh:
            text = fh.read().decode("utf-8-sig")
        data = json.loads(text)
        rec = {"path": rec_path, "identity": identity, "state": "ok", "why": None,
               "data": data, "types": None, "types_done": False, "loaded_now": True}
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        rec = {"path": rec_path, "identity": identity, "state": "failed",
               "why": "%s: %s" % (type(exc).__name__, exc),
               "data": None, "types": None, "types_done": False, "loaded_now": True}
    _REG_CACHE[identity] = rec
    _REG_LAST[rec_path] = rec
    return rec


def _registry_state(controls) -> dict:
    """返回某路径最近一次读取记录的**副本**（来源路径／身份／状态／原因／本次是否新解析）。"""
    rec = _REG_LAST.get(os.path.abspath(controls) if controls else "")
    if rec is None:
        rec = _registry_load(controls) if controls else None
    if rec is None:
        return {"path": "", "identity": None, "state": "absent", "why": None,
                "loaded_now": False}
    return {k: rec[k] for k in ("path", "identity", "state", "why", "loaded_now")}


def _registry_configs(controls: str):
    """读注册表 → `{type: {"configs": {键…}, "js": {标 [js] 的键}}}`；读不了 / **解析出空** ⇒ `None`。

    ⚠️ **「解析出空」也算取不到**（`{}` / `[]` / `{"foo":1}` 这类"是 JSON 但不是控件注册表"）：
       `cmd_check` 拿到 `None` ⇒ 只跳过 ⑨ / ⑥-ext、其余各项照跑，末了 `rc=2`。若只把"读不了"当
       失败，`--controls` 指到形状不对的文件时 `_registry_configs` 会返回**空 dict** ⇒ ⑨ 一个节点都不校、
       `[ok] ⑨ … 0 个非法键` 照打、rc=0 —— **假绿只是从"路径错"换成了"形状错"**。
    ⚠️ 读取统一走 `_registry_load`（`utf-8-sig`、**一次上下文按强身份只解析一次**，BOM 也能读）；
       本函数只做**派生**（不重复解析），派生结果按身份缓存。
    """
    rec = _registry_load(controls)
    if rec["state"] != "ok":
        return None
    if not rec["types_done"]:
        types: dict = {}

        def walk(o):
            if isinstance(o, dict):
                i = o.get("id")
                if isinstance(i, str) and i not in types:
                    cfg = o.get("configs") if isinstance(o.get("configs"), dict) else {}
                    types[i] = {
                        "configs": set(cfg.keys()),
                        "js": {k for k, v in cfg.items()
                               if isinstance(v, dict) and v.get("type") == "js"},
                    }
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(rec["data"])
        rec["types"] = types or None       # 空 ⇒ `None`（见 docstring 第一条 ⚠️）
        rec["types_done"] = True
    return rec["types"]


def _scan_configs_keys(obj, reg_types):
    """⑨：逐控件节点校 `configs` 键合法性。返回 `(非法键消息, 已校节点数, 未登记类型数)`。"""
    msgs: list = []
    n_nodes = 0
    unknown: set = set()
    for _node, t, cfg, *_ in _iter_controls(obj):
        if t not in reg_types:
            unknown.add(t)          # 注册表覆盖不到 ⇒ 不判（少报不误报）
            continue
        n_nodes += 1
        legal = reg_types[t]["configs"]
        bad = sorted(k for k in cfg if k not in legal and k not in _CHECK_IMMUTABLE_CFG_KEYS)
        if bad:
            msgs.append("⑨ %s 的 configs 键不在注册表：%s" % (t, ", ".join(bad)))
    return msgs, n_nodes, len(unknown)


def _scan_configs_js(obj, reg_types):
    """⑥ 扩展：收集 configs 里注册表标 `[js]` 的键的源码。返回 `[("type.itemId.键", 源码)]`。"""
    job: list = []
    for _node, t, cfg, *_ in _iter_controls(obj):
        if t not in reg_types:
            continue
        # 确定性排序：迭代 **`sorted(...)`**（原为裸 `set`）。`set` 的迭代序随 `PYTHONHASHSEED` 变
        #   （CPython 默认开 str hash 随机化）⇒ 同一节点 **≥2 个坏 `[js]` 键**时，`[FAIL]` 行的
        #   **顺序不确定**，破坏本仓「确定 / 可 diff」命门（多处验收靠逐字节比对）。
        for k in sorted(reg_types[t]["js"]):
            v = cfg.get(k)
            if isinstance(v, str) and v.strip():
                loc = "%s.%s.%s" % (t, cfg.get("itemId") or "?", k)
                job.append((loc, v))
    return job


def _check_registry_dims(obj, controls: str, node, no_js: bool, reg=None):
    """⑨ 校 configs 键合法性＋ ⑥ 扩到 configs 内联 `[js]` 的键。

    返回 `(fail_bodies, show_lines, warn_bodies, n_key_hits)`（**纯数据、不打印**）：
    · `fail_bodies` —— 进 rc 的失败正文（**仅 ⑥-ext 的语法错**；调用方以 `[FAIL] ` 前缀并入 `errors`）；
    · `show_lines` —— 成功/跳过的展示行（含 `[ok]`/`[note]` 标记，调用方原样打印）；
    · `warn_bodies` —— 只告警项（含 ⑨「键不在注册表」**明细**；调用方以 `[warn] ` 前缀打印）；
    · `n_key_hits` —— 本文件 ⑨「键不在注册表」命中的**节点数**（供调用方打**运行级**汇总行）。

    `reg` —— **已解析**的注册表（`_registry_configs` 的返回值）。`cmd_check` 在入口探测时已解析过
       一次，直接传下来 ⇒ **一次 `check` 只读一次注册表**（大注册表实测量级逐次累积，
       原来"探测 + 本函数"各读一次）。⚠️ 不传（`None`）时本函数自己读 —— 供其它调用方直接调，
       语义与从前一致。

    ⚠️ ⑨「键不在注册表」取 **warn（⛔ 不进 rc）** —— 实测存量语料里这类命中**几乎都是
       「注册表未收录的既有键」**（`column.keyNameExp` 576／`array.height/width/x/y` 316／
       平台自身错拼 `text.lableAlign` 240／`check.returnNumber` 只在缺该键的根报 276…），
       若判 FAIL 会**开开关即 466 文件红**，与「警告不应阻断」的稳定性要求**同型** ⇒ 不能取。
       改 warn 后**仍"能被检出"**（warn 也是检出）⇒ 不影响「注册表键校验」的验收意图（"工具能报出来"，
       而非"必须阻塞"）。⚠️ **白名单本轮不做**（降 warn 后误报不再阻塞，紧迫性下降）——
       登记为「将来若要开严格档（进 rc）⇒ 白名单是前置」。
    ⚠️ ⑥-ext（configs 内联 `[js]` 的**语法错**）仍判 **FAIL（进 rc）** —— 那是**真坏**、
       非"未收录"，与 ⑥ 事件 JS 同一类。
    ⚠️ **只在显式给 `--controls` 时由 `cmd_check` 调用** —— 这两条的判据来源是注册表；
       默认（不给 `--controls`）整个函数不跑 ⇒ 输出与判定**逐字节不变**（承重墙）。
    """
    if reg is None:
        reg = _registry_configs(controls)
    if reg is None:
        # 正常路径不可达：`cmd_check` 入口探测到注册表取不到时**只跳过本函数**（照常跑其余各项），
        # 并在全部文件跑完后打 `[note] --controls 取不到控件注册表: …` ＋ `rc=2`。
        # 本分支**保留**只为防**其它调用方**直接调本函数踩空（⛔ 别删、⛔ 别把它改成恒真/静默 ——
        # 静默就是那条假绿的成因；`rc=2` 的契约与入口那处一致：属**调用方用法错**，
        # 不是被检文件的缺陷 ⇒ 只 `[warn]` 一行、不进 `[FAIL]`）。
        return [], [], [f"⑨ 读注册表失败（{controls}），configs 键 / 内联 [js] 校验跳过"], 0
    fails: list = []
    show: list = []
    warns: list = []
    bad_keys, n_nodes, n_unknown = _scan_configs_keys(obj, reg)
    if bad_keys:
        warns.extend(bad_keys)          # 明细（运行级汇总行由调用方打）
    else:
        tail = f"，跳过 {n_unknown} 个未登记类型" if n_unknown else ""
        show.append(f"[ok]   ⑨ configs 键合法性：{n_nodes} 个节点、0 个非法键{tail}")
    job = _scan_configs_js(obj, reg)
    if job:
        if node and not no_js:
            res = node_check_many(node, [code for _loc, code in job])
            js_fail = ["⑥ configs.%s JS 语法错误: %s"
                       % (loc, _js_err_head(err))
                       for (loc, _code), (ok, err) in zip(job, res) if not ok]
            if js_fail:
                fails.extend(js_fail)
            else:
                show.append(f"[ok]   ⑥ configs 内联 [js] {len(job)} 个语法通过")
        else:
            show.append(f"[note] ⑥ configs 内联 [js] {len(job)} 个：已跳过（"
                        + ("`--no-js`" if no_js else "未找到 node") + "）")
    return fails, show, warns, len(bad_keys)


# --------------------------------------------------------------------------- #
# edit
# --------------------------------------------------------------------------- #
def cmd_edit(args) -> int:
    try:
        text, has_bom = read_xwl_text(args.target)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    if has_bom:
        print("[FAIL] 目标文件带 BOM，本工具不处理；请先确认它本来就不该有 BOM")
        return 2

    # 锚点按**目标文件的实际换行**归一化 —— 否则 LF 文件上跨行锚点永远匹配不到
    # （写死 CRLF 时，跨行锚点在 LF 文件上必然失配，而失败信息是误导性的
    #   「锚点出现次数: 0」，会让人以为锚点写错）
    # 只复用 `pick_eol_for_auto` 为锚点和替换片段选择归一风格；不重建整文件，
    # 未命中区域保持原字节。`edit` 不提供 `--eol`。
    styles = eol_styles(text)
    eol = _EOL_CHAR[pick_eol_for_auto(text)]
    if len(styles) > 1:
        n_crlf = text.count(CRLF)
        n_lf = text.count("\n") - n_crlf
        n_cr = text.count("\r") - n_crlf
        print(f"[warn] 目标文件换行混用（{n_crlf} 个 CRLF + {n_lf} 个裸 LF + {n_cr} 个裸 CR）："
              f"锚点按 {eol_name(eol)} 归一化；若匹配不到，先修文件换行（`check` 第 ② 项）")

    # 文件参数读取失败：两个 `--*-file` 的**值**指向不存在（或不可读）的文件时，直接 `open()` ⇒ **裸 traceback**、
    #   `rc=1`；而 `patch --ops`／`new --from-json` 对同族情形是"**可读 `[FAIL]` ＋ `rc=2`**" ⇒ 口径不一。
    #   ⚠️ 缺 **flag** 本就是 argparse `rc=2`（两参数 `required=True`，`xwl.py:5866-5867`）⇒ 本条只管
    #   「**值**指向不存在文件」这一路。形态照 `cmd_patch` 的「读 ops 失败」。
    try:
        with open(args.old_file, "r", encoding="utf-8", newline="") as f:
            old = normalize_eol(f.read(), eol)
        with open(args.new_file, "r", encoding="utf-8", newline="") as f:
            new = normalize_eol(f.read(), eol)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 读锚点/替换文件失败: {exc}")
        return 2

    count = text.count(old)
    print(f"锚点出现次数: {count} (期望 {args.expect})")
    if count != args.expect:
        print("[FAIL] 锚点出现次数与期望不符，未写文件（防止改错位置）")
        return 2

    # 「把多行拍平」是一种**静默**语义损坏：压平后文件仍是合法 JSON，`check` 全绿，
    # 只能靠 git diff 发现。这里手上同时有 old / new 两端，是唯一能主动提示的地方。
    c_old, c_new = count_cont(old), count_cont(new)
    if c_old > c_new:
        print(f"[warn] 锚点里的续行符从 {c_old} 个减到 {c_new} 个 —— 多行内容被拍平，"
              f"换行会丢失（语义已变，`check` 查不出来）")
        print("       若本意是改内容、同时保留换行，请改用结构级 `patch`（不碰文本层）")

    cand_text = text.replace(old, new)
    try:
        cand_obj = loader_parse(cand_text)
    except Exception as exc:  # noqa: BLE001
        print("[FAIL] 候选不可解析: %s" % exc)
        return 2
    try:
        orig_obj = loader_parse(text)
    except Exception:  # noqa: BLE001
        orig_obj = None
    node_exe = None if getattr(args, "no_js", False) else find_node(getattr(args, "node", None))
    bad_events = set()
    verdict, notes = _prewrite_gate(orig_obj, cand_obj, node_exe, getattr(args, "no_js", False), bad_events)
    style_mode = getattr(args, "style_check", None)
    if verdict == "write" and style_mode is not None:
        controls = discover_controls(args.target)
        if orig_obj is None and style_mode != "off":
            style_rc, style_lines = 0, ["[note] style 原文件无法解析，已跳过"]
        else:
            baseline = _style_snapshot(orig_obj, controls) if style_mode != "off" else None
            style_rc, style_lines = _style_gate(style_mode, cand_obj, controls, baseline,
                                                pairing="path", bad_events=bad_events)
        for line in style_lines:
            print(line)
        if style_rc:
            return 1
    if args.dry_run:
        for line in notes:
            shown = line
            if verdict == "write" and "已写入；该失败为既有" in line:
                shown = line.replace("已写入；该失败为既有", "预计保留该既有失败；未写入", 1)
            print(shown)
        if verdict == "reject2":
            return 2
        if verdict == "reject1":
            return 1
        print("[dry-run] 未写入。变更后长度:", len(cand_text))
        return 0
    for line in notes:
        if verdict != "write":
            print(line)
    if verdict == "reject2":
        return 2
    if verdict == "reject1":
        return 1

    if args.backup:
        bak = args.target + ".bak"
        for line in _rotate_bak(args.target, bak):
            print(line)
        write_bytes(bak, read_bytes(args.target))
        print(f"备份 -> {bak}")

    try:
        write_text(args.target, cand_text)
    except XwlWriteError as exc:
        print("[FAIL] 写盘失败：%s" % exc)
        return 2
    print(f"已写入: {args.target}")
    for line in notes:
        if ("已写入；该失败为既有" in line or line.startswith("[note] ⑥")
                or line.startswith("[note] 两处同名同渲染")):
            print(line)

    # 立即自检（只判格式；注册键重名见 _post_check 注释）
    # ⚠️ `edit` 只改文本层、手上没有对象 ⇒ **不传** `obj`，由 `_post_check` 读回刚写完的文件
    #    做那条「本次写入含 configs 非字符串值」的提示（读不回来也不影响 rc）。
    detail: dict = {}
    rc = _post_check(args.target, args, detail=detail)
    _emit_post_detail(detail)
    return rc


# --------------------------------------------------------------------------- #
# expand
# --------------------------------------------------------------------------- #
def _same_file(a: str, b: str) -> bool:
    """两个路径是否指向**同一个文件**（不是"两个字符串相等"）。

    起因（不这么做会漏什么）：`--out` 给同一文件的**别名**（同一路径里多一段 `./`、大小写差异、
    硬链接、符号链接）时，字符串相等判不出来 ⇒ 该拍的 `.bak` 不拍，原文件被就地覆盖、
    丢掉唯一的恢复点。

    ⚠️ 先判**存在**再 `samefile`：`samefile` 在目标不存在时抛 `FileNotFoundError`
    （`OSError` 子类），只靠 `except` 会把"目标不存在"错判成"不同文件"。
    任一不存在 ⇒ `False` —— 这与 `--out` 指向一个**别的、还不存在**的文件时的语义一致。
    """
    if not (os.path.exists(a) and os.path.exists(b)):
        return False
    try:
        return os.path.samefile(a, b)
    except OSError:
        # 文件系统不支持 `samefile`（或权限受限）⇒ 退到规范化路径比较；大小写按平台折叠。
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def cmd_expand(args) -> int:
    """把（通常是单行的）xwl 规范成设计器同款多行形态。

    默认忠实模式的布局算法与 WebBuilder 的 `IDE.updateModule` 一致（换行符按 --eol 决定）。
    `--safe` 或非 1 缩进属于排版实验，不承诺设计器布局。
    """
    try:
        # 写盘读入口：只有**宽容面**读得动 ⇒ `wide=True` ⇒ 拒写（`expand` 同样是整份重建，
        #   "单行源 → 设计器多行"对非设计器产物也会顺带把键/值写法全改掉）。
        text, has_bom, obj, _wide = load_xwl_write(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}（先修格式再转换）")
        return 2
    if _wide:
        return _reject_non_designer("expand", args.file, text)
    if has_bom:
        print("[FAIL] 目标文件带 BOM；本工具不处理，请先确认它本来就不该有 BOM")
        return 2

    # patch/expand 的整文件 EOL：auto = **两层规则**（① 源只有一种风格 → 沿用它（含纯 CR）；② 源 ≥2 种 →
    # 只在 CRLF/LF 取多数、等量取 CRLF、**CR 不投票**；③ 无换行 → 回退 LF）。
    # 这条整文件规则只属于 patch/expand。`edit` 不提供 --eol，只归一锚点/替换片段的内部风格。
    # ⇒ 无换行源回退 LF、这一步**不静默**（patch/expand 在输出里写明选了哪个换行；edit 常规不打印）。
    styles = eol_styles(text)
    if args.eol == "auto":
        eol = _EOL_CHAR[pick_eol_for_auto(text)]
    else:
        eol = _EOL_CHAR[args.eol]
    if args.indent != 1:
        print(f"[warn] --indent {args.indent} ≠ 设计器缩进（1 个空格）：产出与设计器不一致，"
              f"设计器下次保存会产生整份 diff。除非在做排版复刻实验，否则用默认值")
    if args.safe:
        print("[warn] --safe 的产出与设计器不一致（值里那处「字面反斜杠 + n」保持原样）："
              "两个模式**语义等价**、只差字节形态，但设计器下次保存会产生整份 diff —— "
              "只想人读一遍请用 `xwl.py sql` / `events`，别用它覆盖要提交的文件")

    out = dumps_designer(obj, args.indent, eol, safe=args.safe)
    # 换行统计要和 `check` 的 ② 用**同一口径**：`n_lf - n_crlf` 才是"裸 LF"个数。
    # 打成 `LF=text.count("\n")` 会把 CRLF 里的 `\n` 也算进去 ——
    # 一份纯 CRLF 文件会显示成「CRLF=17101, LF=17101」，读者极易误读成"混用了"。
    n_crlf = text.count(CRLF)
    bare_lf = text.count(chr(10)) - n_crlf
    bare_cr = text.count(chr(13)) - n_crlf
    print(f"原文件: {_byte_len(text)} B, CRLF={n_crlf}, 裸LF={bare_lf}, 裸CR={bare_cr}")
    print(f"规范化后: {_byte_len(out)} B, 换行={eol_name(eol)}"
          f"{', 安全模式(--safe)' if args.safe else ''}")
    # 换行混用必须报（与 patch / edit 对齐）—— 重排会把整份统一成一种。
    if len(styles) > 1:
        print(f"[warn] 源文件换行混用（{n_crlf} 个 CRLF + {bare_lf} 个裸 LF + {bare_cr} 个裸 CR，"
              f"见 `check` 第 ② 项）：重排后整份统一为 {eol_name(eol)}，diff 会含换行差异")
    # 把「非原样排版」具体化（只提示、不改行为）—— 三类改写各给一个整数处数。
    if out != text and ANY_EOL_RE.search(text):
        _ci, _cu, _cn = rewrite_counts(text, out)
        print("[note] 本次还会顺带改写：缩进 %d 处 / \\uXXXX 转义 %d 处 / 数字形态 %d 处"
              "（估算；0 仅表示本方向多重集无差异）；建议先 --dry-run 看 diff"
              % (_ci, _cu, _cn))

    # 语义等价比对（**规范化文本**，必须过，否则不写）
    try:
        if not equivalent(parse_xwl(out), obj):
            print("[FAIL] 重新序列化后语义不一致，已中止（不写文件）")
            return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 重新序列化结果无法解析，已中止: {exc}")
        return 2
    print("[ok]   语义等价比对通过（规范化文本一致：含键序与值类型）")

    if args.dry_run:
        print("[dry-run] 未写入")
        return 0

    dest = args.out or args.file
    # 「同文件」按**路径 + 文件身份**判，不按字符串相等 —— 同一路径里多一段 `./` 仍是同一个文件。
    if args.backup and _same_file(dest, args.file):
        bak = args.file + ".bak"
        write_bytes(bak, read_bytes(args.file))
        print(f"备份 -> {bak}")
    write_text(dest, out)
    print(f"已写入: {dest}")

    rc = _post_check(dest, args, obj)     # 传已解析对象：省一次读盘（用于那条 ⑩ 预告 warn）
    if rc == 0:
        if out == text:
            print("[ok]   候选与源文本逐字节相同（本次未发生重排）。")
        else:
            print("[note] 候选与源文本不同：本次发生了重排或格式变化。")
        if not args.safe and args.indent == 1:
            print("> 当前为忠实模式：排版与设计器 `IDE.updateModule` 一致（org.json toString(1) 布局）。")
    return rc


# --------------------------------------------------------------------------- #
# patch（结构级编辑：改对象 + 按设计器规则重建，不碰文本层）
# --------------------------------------------------------------------------- #
# 「注册键重名」的严重度（**只两级**）—— 按**注册键** `normalName || itemId` 分组。
# 注册键与框架注册语义一致（`if(appScope && (normalName||itemId))`，normalName 优先、
# 空串视同缺失）⇒ **各自有唯一 normalName 的同名节点天然落到不同组**，无需再"豁免"。
#
#   error  — 真隐患：该注册键**已被事件 JS 引用**
#            （框架注册是普通赋值、后注册的覆盖先注册的，且任一重复项销毁时 `unregister`
#             会把整个名字 `delete` ⇒ `app.<键>` 取到的随时可能不是你要的那个）
#   benign — 未被事件 JS 引用：实践中无害
#            · 列控件 column / tcolumn：实测 3393 组重名、**0 组**被事件 JS 引用
#              （取数走 `app.<grid>.getSelection(0).data.*`，不会去取列控件本身）
#            · 名字不是合法 JS 标识符（含中文 / 空格 / `.` 等）：只能 `app.get('名')` / `app['名']` 取
#            · 按钮 / 面板 / 数据承载… 等其余类型重名：老代码可暂留，但新代码应区分
_IID_COL_TYPES = frozenset({"column", "tcolumn"})
# 网格容器类型 —— 供「同页是否多网格」的判据用：列 `itemId` 默认 = 字段名，
# 仅同页多网格（字段名可能跨网格重复）时才需 `Col` 后缀区分。
_IID_GRID_TYPES = frozenset({"grid", "tgrid"})
_IID_JS_IDENT_RE = re.compile(r"^[A-Za-z_$][\w$]*$")
_IID_INDEX_RE = re.compile(r"^(?P<name>.+)#(?P<idx>\d+)$")
_APP_REF_BARE = re.compile(r"\bapp\.([A-Za-z_$][\w$]*)")
_APP_REF_GET = re.compile(r"""app\.get\(\s*['"]([^'"]+)['"]""")
# `app['名']` / `app["名"]` —— **要求闭合 `]`**：键内不许出现引号/加号/模板串，
# 故 `app['a' + b]`（动态）、`app[`x`]`（模板）**都不认**（它们本就不是静态可判的引用）。
_APP_REF_BRACKET = re.compile(r"""app\[\s*['"]([^'"]+)['"]\s*\]""")
# `app.<名字>` 里属于方法/框架成员而非「控件名（注册键）」的名字 —— 统计引用时排除
_APP_REF_RESERVED = frozenset({
    "get", "set", "add", "remove", "insert", "down", "up", "query", "queryBy", "find",
    "fireEvent", "on", "un", "suspendEvents", "resumeEvents", "getId", "getCmp",
    "getViewModel", "getController", "getStore", "getSelection", "getWidget",
    "ownerCt", "items", "store", "el", "body", "id", "is", "callParent",
})

# 合法接受 `normalName` 的控件类型 —— 权威来源是控件注册表（wb/system/controls.json）里
# 该控件 `configs` 是否含 `normalName` 键。下面这份内置清单取自样本工程实测
# （注册表 133 个节点，其中 **89 个**接受 normalName、44 个不接受）。给了 --controls 就从注册表现算。
_NORMALNAME_FALLBACK = (
    "axis button buttongroup chart chartlabel check checkgroup colorfield column combo comp "
    "container datamodel dataview date datetime displayfield echart editing feature fieldcontainer "
    "fieldset file form grid hidden htmleditor image item label menu month number panel picker "
    "propertygrid radiogroup series slider store tab tableview taxis tbutton tchart tchartlabel "
    "tcheck tcolumn tcomp tcontainer tdataview tdate tdatetime text textarea tfieldset tfile "
    "tform tgrid thidden timage time tlabel tlist tmenu tnavigate tnlist tnumber toolbar tpanel "
    "tradio tree treestore tscroller tselect tseries tslider tspacer tspinner tstore ttab ttext "
    "ttitlebar ttoggle ttoolbar ttreestore tviewport viewport window"
).split()


def _read_optional_json(path, what: str):
    """可选资源的**三分**读入：`(state, data, why)`，`state ∈ {"absent","ok","failed"}`。

    `absent` ＝ 未发现可选资源（**不是失败**，退回兜底即可）；
    `failed` ＝ 存在但读不动／JSON 解析失败（带人读原因）。
    ⛔ 「没有」不升级为失败、⛔ 「读不出」也不静默当成没有 —— 两种事实都要能传到调用方。
    """
    if not path or not os.path.isfile(path):
        return "absent", None, None
    try:
        with open(path, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        return "failed", None, "%s: %s" % (type(exc).__name__, exc)
    return "ok", data, None


def _find_upward(start_file: str, rel: str) -> str | None:
    """从文件位置向上找工程内的 `wb/<rel>`（最多上溯 12 层）。"""
    d = os.path.dirname(os.path.abspath(start_file))
    for _ in range(12):
        for cand in (os.path.join(d, rel), os.path.join(d, "wb", rel)):
            if os.path.isfile(cand):
                return cand
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    return None


def discover_controls(start_file: str) -> str | None:
    """从文件位置向上找设计器控件注册表 `wb/system/controls.json`。"""
    return _find_upward(start_file, os.path.join("system", "controls.json"))


def controls_source_line(ctl: str | None) -> str:
    """注册表来源提示 —— **`itemids` / `params` / `check ⑦` 三处复用同一句**。

    只改一处会让三个入口的措辞漂移（A 组同款陷阱），所以做成一个函数、逐字复用。
    未找到分支：`控件注册表: 未找到（normalName 白名单 = 注册表 ∪ 内置兜底）`。
    """
    return "控件注册表: %s（normalName 白名单 = 注册表 ∪ 内置兜底）" % (ctl or "未找到")


def normalname_types(controls_path: str | None = None) -> tuple:
    """合法接受 `normalName` 的控件类型 = **注册表推导 ∪ 内置兜底**。

    为什么必须并集（与 `field_types` 同构）：只取注册表时，**老工程会整类丢掉**
    实测新注册表有、老工程没有的类型（`month` / `colorfield` / `echart`）
    ⇒ 明明合法的类型被判"不在白名单里"，修法建议跟着错。并集只会**少报**，是安全方向。
    """
    ids: set[str] = set(_NORMALNAME_FALLBACK)
    rec = _registry_load(controls_path)
    if rec["state"] == "ok":
        reg = rec["data"]

        def walk(o):
            if isinstance(o, dict):
                if (isinstance(o.get("id"), str) and isinstance(o.get("configs"), dict)
                        and "normalName" in o["configs"]):
                    ids.add(o["id"])
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(reg)
    return tuple(sorted(ids))


_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def _distinguisher(parent_itemid: str) -> str:
    """取父级 itemId 的"区分段" —— 末个驼峰/下划线段（`gridW`→`W`、`gridUser`→`User`）。"""
    p = parent_itemid
    if "_" in p:
        tail = [x for x in p.split("_") if x]
        return tail[-1] if tail else p
    parts = _CAMEL_RE.findall(p)
    if len(parts) >= 2:
        return parts[-1]
    return p


def suggest_normalname(own, cfg, anc, taken) -> tuple:
    """给一个**缺 normalName** 的节点提建议值。返回 `(建议值, 依据)`。

    沿用项目实测惯例：**原名 + 父级 itemId 的区分段**（`tbar` 在 `gridW`/`grid2`/`gridUser` 下
    分别是 `tbarW` / `tbar2` / `tbarUser`）。
    """
    for _t, pi in reversed(anc):
        if not (isinstance(pi, str) and pi and pi != own):
            continue
        d = _distinguisher(pi)
        # 区分段 == 父级全名（说明没切出片段）→ 用下划线；原名是 DB 字段风格也统一用下划线
        sep = "" if (d != pi and own.upper() != own) else "_"
        for cand in ("%s%s%s" % (own, sep, d), "%s_%s" % (own, pi)):
            if cand != own and cand not in taken:
                return cand, "沿用项目惯例：原名 + 父级 '%s' 的区分段" % pi
    for k in ("dataIndex", "name", "text", "fieldLabel"):
        v = cfg.get(k)
        if isinstance(v, str) and v and _IID_JS_IDENT_RE.match(v):
            for cand in (own + v, "%s_%s" % (own, v)):
                if cand not in taken:
                    return cand, "后缀取自 %s=%r" % (k, v)
    n = 2
    while "%s%d" % (own, n) in taken:
        n += 1
    return "%s%d" % (own, n), "无更好线索，退化为序号"


def _iter_controls(obj, path=None, anc=None, container=None, key=None):
    """深度遍历控件节点，产出 `(node, type, configs, path, ancestors, container, key)`。

    ⚠️ **用途边界（与 `iter_nodes` 的分工，别混用）**：
    - **本函数 = 控件树语义**（**跳过 `configs`**）—— 一切"这是不是一个控件 / 它的 itemId
      是什么 / 能不能被 `@itemId` 寻址到"的判断都用它。`patch` 的 `@` 寻址、`itemids`、
      `paths` 都走这条口径。
    - `iter_nodes`（下钻 `configs`）只在**确实需要看 `configs` 内嵌套结构**时用
      （如 `sqlrefs` 找 `serverScript` / `dataprovider`）。
    - ⚠️ **两处的 `path` 必须同源**：`paths` 推荐给 `patch` 的路径若来自另一条口径，
      就会出现"推荐了 `patch` 解不开的路径"。

    `ancestors` 是由外到内的 `[(type, itemId), ...]`（不含自身）——
    这是重名时判断"哪个同名控件才是目标"的关键依据。
    `container` / `key` 是父容器与键（键可能是数组下标），供原地改写。
    """
    if path is None:
        path = []
    if anc is None:
        anc = []
    if isinstance(obj, dict):
        t = obj.get("type")
        if isinstance(t, str):
            cfg = obj.get("configs") if isinstance(obj.get("configs"), dict) else {}
            yield obj, t, cfg, list(path), list(anc), container, key
            anc = anc + [(t, cfg.get("itemId"))]
        for k, v in obj.items():
            # 不深入 `configs` —— 控件只挂在 `children` 下；`configs` 里偶尔会有带 `type` 键的
            # 内联配置对象（实测全项目 128 个），进来就成了"幻影控件"，`@itemId` 可能误指到它。
            if k == "configs":
                continue
            yield from _iter_controls(v, path + [k], anc, obj, k)
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _iter_controls(v, path + [i], anc, obj, i)


def _find_all_by_itemid(o, name, parent=None, key=None, acc=None):
    """收集子树里所有 `configs.itemId == name` 的节点位置 `(容器, 键)`。"""
    if acc is None:
        acc = []
    for _n, _t, cfg, _p, _a, cont, k in _iter_controls(o):
        if cfg.get("itemId") == name:
            acc.append((cont, k))
    return acc


def registry_key(cfg) -> str | None:
    """节点的**注册键** = `normalName || itemId`（normalName 优先；空串视同缺失）。

    与框架 `if(appScope && (normalName||itemId))` 的注册语义一致 —— 重名判定按它分组。
    两者都缺（含空串）⇒ `None`（该节点不进注册键分组）。
    """
    nn = cfg.get("normalName")
    if isinstance(nn, str) and nn:
        return nn
    iid = cfg.get("itemId")
    if isinstance(iid, str) and iid:
        return iid
    return None


def itemid_hits(o, name, by: str = "itemid"):
    """节点详情（重名时用来列候选）。

    `by="itemid"`（默认）：匹配 `configs.itemId == name` —— `@itemId` 寻址走它；
    `by="registry"`：匹配**注册键** `normalName || itemId` —— `itemids --name` 走它
    （这样 `--name` 也能用注册键点名，见 `--json` 契约）。
    """
    if by == "registry":
        return [h for h in _iter_controls(o) if registry_key(h[2]) == name]
    return [h for h in _iter_controls(o) if h[2].get("itemId") == name]


def js_refs_of(obj, filtered: bool = True) -> set:
    """文件内**事件 JS** 里引用到的控件名（`app.X` / `app.get('X')` / `app['X']`）。

    - 先 `strip_js_comments` 剔注释 —— 注释里的 `app.X` 不是引用（否则会误报）。
    - 三种写法都认：`app.X`、`app.get('X')`、`app['X']`（`_APP_REF_BRACKET`）。
    - `filtered=True`（默认）：再滤掉 `_APP_REF_RESERVED` 里的方法名/框架成员。
      判定"某个 itemId 是否被引用"时**应传 `filtered=False`** —— 那个名字既已确认是文件内的
      `itemId`，保留表那层"可能只是方法"的歧义就不存在了（`store` / `add` / `items` / `id`
      都是真实存在的 itemId，滤掉会漏判）。
    """
    per_event = [
        _extract_app_refs(code, filtered=filtered)
        for _name, code in collect_events(obj)
    ]
    return set().union(*per_event) if per_event else set()


def _anc_str(anc) -> str:
    """祖先链 → `panel1 › form1`；没有带 itemId 的祖先时给「顶层」。"""
    named = ["%s[%s]" % (t, i) for t, i in anc if isinstance(i, str) and i]
    return " › ".join(named) if named else "顶层（无带 itemId 的祖先）"


_HINT_KEYS = ("dataIndex", "text", "header", "fieldLabel", "name", "boxLabel",
              "tooltip", "displayField", "value", "url")


def _node_hint(cfg) -> str:
    """挑几个能区分同名节点的短字段，拼成一行提示。"""
    bits = []
    for k in _HINT_KEYS:
        v = cfg.get(k)
        if isinstance(v, str) and v:
            bits.append("%s=%r" % (k, v[:36]))
        if len(bits) >= 3:
            break
    return "  ".join(bits) if bits else "（无可辨识的文本字段）"


def _children_summary(node) -> str:
    """子节点类型摘要（如 `3×column, 1×toolbar`）—— "其下有什么控件"这一线索。"""
    ch = node.get("children") if isinstance(node, dict) else None
    if not isinstance(ch, list):
        return ""
    cnt: dict = {}
    for c in ch:
        k = c.get("type") if isinstance(c, dict) else None
        if isinstance(k, str):
            cnt[k] = cnt.get(k, 0) + 1
    if not cnt:
        return ""
    return ", ".join("%d×%s" % (v, k) for k, v in sorted(cnt.items(), key=lambda x: (-x[1], x[0])))


def suggest_itemid(own, cfg, anc, taken) -> tuple:
    """给一个重名节点提**建议 itemId**（只建议，不自动改）。返回 `(建议值, 依据)`。

    优先级：父级 itemId 前缀（项目里 `panelCustomRecord_ID` 这类既有命名）
            → 自身可辨识字段 → 序号兜底。
    """
    for _t, pi in reversed(anc):
        if isinstance(pi, str) and pi and pi != own:
            cand = "%s_%s" % (pi, own)
            if cand not in taken:
                return cand, "父级 itemId '%s' 作前缀（项目已有此类命名）" % pi
    for k in ("dataIndex", "name", "text", "fieldLabel"):
        v = cfg.get(k)
        if isinstance(v, str) and v and _IID_JS_IDENT_RE.match(v):
            cand = "%s_%s" % (own, v)
            if cand not in taken:
                return cand, "后缀取自 %s=%r" % (k, v)
    n = 2
    while "%s_%d" % (own, n) in taken:
        n += 1
    return "%s_%d" % (own, n), "无更好线索，退化为序号"


class ItemIdError(KeyError):
    """itemId 定位失败（找不到 / 重名需点名）。

    继承 `KeyError` 以兼容旧调用方的 `except KeyError`；
    `str()` 返回可读原文，不带 `KeyError` 那层引号与 `\\n` 转义。
    """

    def __str__(self) -> str:
        return self.args[0] if self.args else ""


def script_entry() -> str:
    """本脚本的**绝对**路径（尾段 `scripts/xwl.py`，统一正斜杠）—— 提示文案里给人照抄的入口形态。"""
    return os.path.abspath(__file__).replace("\\", "/")


_SAFE_ARG_RE = re.compile(r"\A[A-Za-z0-9_./:@%+=,-]+\Z")


def quote_arg(s) -> str:
    """把一个命令行参数包成**可直接粘进 shell** 的形态。三档：

    ① 全是不带歧义的字符 ⇒ **原样**（不无谓加引号）；
    ② 含 `"` ／ `$` ／ 反引号 ／ **以反斜杠结尾** ⇒ 用 **POSIX 单引号**（`shlex.quote`）；
    ③ 其余（空格／中文／中途反斜杠）⇒ **双引号包裹**（bash／cmd／PowerShell 三处都认）。

    起因：失败提示里的"重跑"命令是现场**唯一自救手段**，拼错就等于没有。
    ⛔ 别写成"一套引号通吃三个 shell"——两类输入会当场坏：
      · `x\\` 用双引号包成 `"x\\"` ⇒ **闭引号被尾反斜杠吃掉**（POSIX 解析直接报未闭合）；
      · `a"b` 用"双引号 + 把 `"` 翻倍"成 `"a""b"` ⇒ 在 bash 里被拼成 `ab`（`""` 是拼接、不是转义）。
    ⚠️ 档 ② 的产物是 POSIX 形态：**cmd 里请改用双引号**（或先把参数里的引号去掉）。
    """
    t = "" if s is None else str(s)
    if not t:
        return '""'
    if _SAFE_ARG_RE.match(t):
        return t
    if '"' in t or "$" in t or "`" in t or t.endswith("\\"):
        return shlex.quote(t)
    return '"%s"' % t


def cmd_hint(tail: str) -> str:
    """`python -B <本脚本绝对路径> <tail>` —— 提示里的**可粘贴**命令（⛔ 不写裸相对路径）。

    起因：调用方的 cwd 多半是**业务工程**（不是 skill 根），裸 `scripts/xwl.py` 在那种 cwd 下
    必然找不到脚本；而提示恰好出现在失败现场，走不通就等于没有自救手段。
    """
    return "python -B %s %s" % (quote_arg(script_entry()), tail)


def format_itemid_candidates(name, hits, scope_desc="当前范围", all_names=None,
                              controls_path=None) -> str:
    """重名时输出「候选清单 + 建议值」——把选择权交回给用户，工具不猜顺序。

    命中节点本身是槽位三元组时，不生成「建议改名」。普通重名仍保留该块。
    """
    taken = set(all_names or ())
    taken |= {h[2].get("itemId") for h in hits if isinstance(h[2].get("itemId"), str)}
    lines = [
        "configs.itemId == %r 在%s有 %d 个节点 —— `@%s` 不猜顺序。三种出路：" % (
            name, scope_desc, len(hits), name),
        "  ① 点名第 N 个：`@%s#N`（N 从 1 起）" % name,
        "  ② 点明父级作用域：路径里串联 `@` 段，如 [\"@panel1\", \"@%s\"]（后一段只在上一段子树里找）" % name,
        "  ③ 只改真正要改的那个 —— 由下面的父子关系判断",
        "",
        "候选清单：",
    ]
    sug = []
    auto_map = _auto_names_map(controls_path)
    editor_ty = editor_types(auto_map=auto_map)
    for i, (node, t, cfg, path, anc, _c, _k) in enumerate(hits, 1):
        loc = "[" + ", ".join(json.dumps(x) if isinstance(x, str) else str(x) for x in path) + "]"
        lines.append("  #%d  %-12s 祖先: %s" % (i, t, _anc_str(anc)))
        lines.append("      位置: %s" % loc)
        lines.append("      特征: %s" % (_node_hint(cfg) or "（无）"))
        ch = _children_summary(node)
        lines.append("      其下: %s" % (ch or "（无子控件）"))
        if i > 1:
            parent_type, _parent_item, parent_is_root = _parent_info(anc)
            iid = cfg.get("itemId") if isinstance(cfg.get("itemId"), str) else ""
            if is_reserved_slot(parent_type, t, iid, parent_is_root=parent_is_root,
                                editor_ty=editor_ty, auto_map=auto_map):
                continue
            s, why = suggest_itemid(name, cfg, anc, taken)
            sug.append((i, t, s, why))
            taken.add(s)
    if sug:
        lines.append("")
        lines.append("建议改名（**确认后再改**；改名前先确认该名字没有被 JS 引用）——只动 #2 起，#1 保持原名"
                     "（旧代码里 `app.%s` 若已存在，改 #1 才有风险）：" % name)
        for i, t, s, why in sug:
            lines.append("  #%d %-12s → %-28r 依据: %s" % (i, t, s, why))
        lines.append("")
        lines.append("  若采纳，可写成 ops（改完请跑 `xwl.py itemids` 复核，并同步改 JS 里的引用）：")
        for i, t, s, _w in sug[:3]:
            p = hits[i - 1][3] + ["configs", "itemId"]
            lines.append('    {"op":"set","path":%s,"value":%s}' % (
                "[" + ", ".join(json.dumps(x) if isinstance(x, str) else str(x) for x in p) + "]",
                json.dumps(s, ensure_ascii=False)))
    lines.append("")
    lines.append("全量重名报告（含分级与建议）：" + cmd_hint("itemids <file> --dups-only"))
    return "\n".join(lines)


def _pick_itemid(cur, name, scope_desc="当前范围"):
    """按 itemId 定位唯一节点。

    支持 `名字#N`（N 从 1 起）在重名时点名第 N 个。
    重名且未给序号时**不猜** —— 抛出带「候选清单 + 建议值」的错误，由用户挑。
    """
    idx = None
    m = _IID_INDEX_RE.match(name)
    if m:
        name, idx = m.group("name"), int(m.group("idx"))
    hits = itemid_hits(cur, name)
    if not hits:
        raise ItemIdError("找不到 configs.itemId == %r 的节点" % name)
    if idx is not None:
        if not 1 <= idx <= len(hits):
            raise ItemIdError("itemId %r 在%s只有 %d 个节点，`#%d` 越界（序号从 1 起）"
                              % (name, scope_desc, len(hits), idx))
        return hits[idx - 1][5], hits[idx - 1][6]
    if len(hits) > 1:
        raise ItemIdError(format_itemid_candidates(
            name, hits, scope_desc,
            all_names={h[2].get("itemId") for h in _iter_controls(cur)
                       if isinstance(h[2].get("itemId"), str)},
            controls_path=_SLOT_CTL))
    return hits[0][5], hits[0][6]


def _step(cur, seg, *, op_index=None, kind=None, seg_index=None):
    """走一段路径；`@itemId` / `@itemId#N` 段在当前范围内按 itemId 定位。

    `ItemIdError` 必须先原样透传（它继承 `KeyError`，重名候选清单与改名建议不能被模板吞掉）；
    普通 `IndexError` / `KeyError` / `TypeError` 转成统一中文模板 `ValueError`。
    """
    where = ("path 第 %d 段 %r" % (seg_index, seg)) if seg_index is not None else "path 段 %r" % (seg,)
    try:
        if isinstance(seg, str) and seg.startswith("@"):
            loc = _pick_itemid(cur, seg[1:])
            return loc[0][loc[1]]
        if isinstance(cur, (list, tuple)) and (isinstance(seg, bool) or not isinstance(seg, int)):
            raise _op_error(
                op_index, kind,
                "%s 走不下去：当前数组（list，长度 %d）的下标必须是整数，不能用 %r（%s）"
                % (where, len(cur), seg, type(seg).__name__),
                "数组只能用整数下标；字符串/布尔值不能作为下标")
        return cur[seg]
    except ItemIdError:
        raise
    except (IndexError, KeyError, TypeError) as exc:
        if isinstance(exc, KeyError):
            if isinstance(cur, dict):
                detail = "当前对象类型 dict（%d 个键），缺少键 %r" % (len(cur), seg)
            else:
                detail = "当前容器类型 %s，无法按键 %r 取值" % (type(cur).__name__, seg)
        elif isinstance(exc, IndexError):
            if isinstance(cur, (list, tuple)):
                detail = "下标 %r 越界，当前数组长度 %d" % (seg, len(cur))
            else:
                detail = "当前容器类型 %s，无法用下标 %r 取值" % (type(cur).__name__, seg)
        else:
            if isinstance(cur, (list, tuple)):
                detail = ("当前数组（list，长度 %d）的下标必须是整数，不能用 %r（%s）"
                          % (len(cur), seg, type(seg).__name__))
            elif isinstance(cur, dict):
                detail = "当前对象类型 dict（%d 个键），无法用 %r（%s）取值" % (
                    len(cur), seg, type(seg).__name__)
            else:
                detail = "当前容器类型 %s（不是对象或数组），无法继续走 %r" % (type(cur).__name__, seg)
        raise _op_error(op_index, kind, "%s 走不下去：%s" % (where, detail),
                        "path 该段写错，或那一层没有对应的键/下标") from None


def resolve_path(obj, path, *, op_index=None, kind=None):
    """按路径取值。支持 `@itemId` 段 —— 不必知道嵌套层级。"""
    cur = obj
    for seg_index, seg in enumerate(path, 1):
        cur = _step(cur, seg, op_index=op_index, kind=kind, seg_index=seg_index)
    return cur


def resolve_parent(obj, path, *, op_index=None, kind=None):
    """返回 (容器, 键)；键可能是下标。末段是 `@itemId` 时返回该节点所在的容器与键。"""
    cur = obj
    for seg_index, seg in enumerate(path[:-1], 1):
        cur = _step(cur, seg, op_index=op_index, kind=kind, seg_index=seg_index)
    last = path[-1]
    if isinstance(last, str) and last.startswith("@"):
        return _pick_itemid(cur, last[1:])
    return cur, last


def _fmt_keypath(path) -> str:
    """把 path 列表渲染成 `children[0].serverScript` 这种紧凑写法（给 `[warn]` / 报错里的人看）。"""
    out = ""
    for seg in path:
        if isinstance(seg, int):
            out += "[%d]" % seg
        else:
            out += ("." if out else "") + str(seg)
    return out


def _is_new_object_key(parent, key) -> bool:
    """末段是不是「一个尚不存在的对象键」（按**末段单键**粒度）。

    **仅当容器是 dict 且该键缺失**才算新建键；末段是数组下标（容器是 list）**不算** ——
    那走**末段数组下标越界**的判据（加数组元素用 append/insert，本就不是「新建键」）。
    """
    return isinstance(parent, dict) and key not in parent


def _is_container(v) -> bool:
    """`v` 是不是**容器**（对象 / 数组）——容器覆盖守卫用它判「把整个容器覆盖成标量」这种结构损坏。

    标量 = 既不是 `dict` 也不是 `list`（含 `str`/`int`/`float`/`bool`/`None`）。
    """
    return isinstance(v, (dict, list))


_OP_FIELDS = {
    "set": frozenset({"op", "path", "value", "create"}),
    "insert": frozenset({"op", "path", "index", "value"}),
    "append": frozenset({"op", "path", "value"}),
    "delete": frozenset({"op", "path", "index"}),
    "insertKey": frozenset({"op", "path", "value", "before", "after", "index"}),
    "strReplace": frozenset({"op", "path", "old", "new", "expect"}),
}


def _op_error(index, kind, symptom, cause):
    """op 统一中文报错模板；不改既有 `op[K]`/裸异常口径。"""
    head = "第 %d 个 op（%s）" % (index, kind) if index is not None else "path 解析"
    return ValueError("%s：%s —— %s；用 paths / dump 核对 path" % (head, symptom, cause))


def _check_op_types(ops, unknown=None):
    """`apply_ops` 执行前的入参类型门禁。类型错抛 `ValueError`；未知字段只记 `unknown`。"""
    for i, op in enumerate(ops, 1):
        if not isinstance(op, dict):
            continue
        if op.get("op") == "strReplace" and "create" in op:
            raise _op_error(
                i, "strReplace",
                "`create` 只用于 `set`；`strReplace` 不支持（收到 %r）" % (op.get("create"),),
                "`strReplace` 只改已存在的字符串字段，不接受 `create` 键（含 false）")
        if "create" in op and not isinstance(op["create"], bool):
            raise ValueError("第 %d 个 op：`create` 必须是 true/false，收到 %s"
                             % (i, type(op["create"]).__name__))
        if "index" in op and (isinstance(op["index"], bool) or not isinstance(op["index"], int)):
            raise ValueError("第 %d 个 op：`index` 必须是整数下标，收到 %s"
                             % (i, type(op["index"]).__name__))
        path = op.get("path")
        if path is not None and path != []:
            if not isinstance(path, list):
                raise ValueError("第 %d 个 op：`path` 必须是数组，收到 %s"
                                 % (i, type(path).__name__))
            for seg in path:
                if isinstance(seg, bool) or not isinstance(seg, (str, int)):
                    raise ValueError("第 %d 个 op：`path` 必须是数组，元素只许字符串或整数下标，"
                                     "收到 %s" % (i, type(seg).__name__))
        kind = op.get("op")
        allowed = _OP_FIELDS.get(kind)
        if allowed is not None and unknown is not None:
            for extra in op.keys() - allowed:
                unknown.append("第 %d 个 op：字段 `%s` 不生效（未识别）" % (i, extra))


def apply_ops(obj, ops, created=None, warned=None, allow_new_key=False, inserted=None,
              overwrites=None, unknown=None):
    """按 ops 就地修改对象。

    path 是「键 / 数组下标」列表；**以 `@` 开头的段按 `configs.itemId` 寻址**
    （例：`["@dataprovider", "configs", "sql"]`），所以不用关心嵌套层级。

    op 形态：
      {"op":"set",    "path":[...], "value":...}
      {"op":"set",    "path":[...], "value":..., "create": true}   ← 显式声明「新建键」
      {"op":"insert", "path":[...], "index":n, "value":...}   缺省 index = 末尾
      {"op":"append", "path":[...], "value":...}
      {"op":"delete", "path":[...], "index":n}                给 index 删数组元素；否则删键
      {"op":"insertKey","path":[...],"value":...,
       "before"|"after":"<兄弟键>" | "index":n}               对象键**定位插入/改位**（详见下）
      {"op":"strReplace","path":[...],"old":"...","new":"...","expect":1|"all"}
                                                             已存在字符串字段的局部替换

    `create` 是**逐 op 字段、只挂在 `set` 上**（不是 CLI 开关）：给「原本不存在的对象键」
    写值时用它显式放行；写到已存在的键上它是**幂等保护**（既不报错也不告警）。
    用在 `insertKey`/`insert`/`append`/`delete` 上属**用法错误**，抛 `ValueError`（调用方据此
    返回 rc=2）—— `insertKey` 与加减数组元素**本就不算"新建键"**（op 名即已声明意图）。

    ⚠️ **不带 `create` 的 `set` 新建键默认被拒绝**（抛 `ValueError`，文案直接教两条出路：
    逐条给该 op 加 `"create": true`，或全局加 `--allow-new-key`）。

    `allow_new_key` 是**全局逃生开关**（对应 CLI 的 `--allow-new-key`）：`True` ⇒ 放行不带
    `create` 的新建键（恢复"全允许"）；默认 `False` ⇒ 拒绝。

    `created` / `warned` / `inserted` 是**可选的收集列表**（默认 `None` = 不收集）——调用方传
    列表即可拿到「本次新建了哪些键」（`<path>` 紧凑写法）：
      · `created` ：带 `"create": true` 的新建键；
      · `warned`  ：**不带** `create`、但在 `allow_new_key=True` 下被放行的新建键；
      · `inserted`：`insertKey` **新建**的键（自授权 ⇒ 无 `create`，但**必须可见**，见下）。
      · `overwrites`（容器覆盖守卫）：`set`/`insertKey` **把已存在的容器键**（旧值是 `dict`/`list`）
        覆盖成**标量**（新值不是 `dict`/`list`）的键 —— 这是**结构损坏**级动作 ⇒ 调用方据此打
        `[warn]` 让人看见（⚠️ 只是**加信号**：⛔ 不改 `rc`、⛔ 不改既有 `create`/`--allow-new-key`
        的默认拒绝语义）。
    四者都是**向后兼容的可选关键字**，既有 `apply_ops(obj, ops)` 调用不受影响。

    **`insertKey`（对象键的定位插入/改位）** —— 补 `set` 的缺口：`set`+`create` 只能把
    新键**追加到末尾**（实测键序 `[…, value, itemId]`），而设计器要的是 `itemId→hidden→…`
    （`dumps_designer` **不排序键** ⇒ 插入序直接进产物、与 `equivalent` 的「含键序」比对相关）。
      · `path` 末段 = 要放的**键名**（字符串），`path[:-1]` 指到**父对象**（支持 `@itemId` 段）；
        末段是数组下标 / 父不是对象 ⇒ 抛 `ValueError`（**只管对象**，数组用 `insert`/`append`）。
      · 锚点**三选一、缺省末尾**：`"before":"<现存兄弟键>"`／`"after":"<…>"`／`"index":n`
        （0 起；n==该对象键数 ⇒ 末尾）。
      · 键**已存在** ⇒ 改值 **并移到锚点位置**（"确定性放置"、**幂等**：跑两次结果一致）；
        键**不存在** ⇒ 建在该位置（**自授权**，不要 `create`；新建的键由 `inserted` 收集、可见）。

    越界 / 缺失键等用法错误统一抛 `ValueError`，文案走**统一模板**
    （`第 K 个 op（<kind>）：<现象> —— <可能原因>；用 paths / dump 核对 path`），**不冒裸异常类型名**；
    `insertKey` 的锚点越界 / 兄弟键不存在也走此模板。

    **`strReplace`（局部字符串替换）**：`path` 指向**已存在**的 `str` 字段（不存在或非 `str` 抛
    `ValueError`）；`old` 为非空 `str`、`new` 为 `str`（允许 `""` 删除）；`expect` 缺省 `1`，只接受
    正整数（显式拦截 `bool` / `float` / `<= 0`）或字面量 `"all"`（要求至少命中 1 次），⛔ 禁止
    `expect: 0`。匹配按内存真实文本的 `str.count` / `str.replace` 非重叠单遍语义，**不做隐式
    `\\r\\n → \\n` 改写**；精确匹配失败且归一 `\\r\\n → \\n` 后可命中时，报错会明确提示换行差异。
    `old == new` 且命中次数符合 `expect` 时幂等放行（零改动）；单条失败不改目标字段（CLI
    `cmd_patch` 失败不写盘不动 `.bak`；库调用不承诺回滚前序 op）。
    """
    _check_op_types(ops, unknown)
    for i, op in enumerate(ops, 1):
        if not isinstance(op, dict):
            raise ValueError("第 %d 个 op 不是对象" % i)
        kind = op.get("op")
        path = op.get("path") or []
        if not path:
            raise ValueError("第 %d 个 op 的 path 为空" % i)
        want_create = bool(op.get("create"))
        if want_create and kind != "set":
            # ⚠️ 既有 op（insert/append/delete）的报错文案**保持逐字不变**（默认面承重墙）；
            #    `insertKey` 是新 op ⇒ 给它单独的文案（自授权、不需要 create）。
            if kind == "insertKey":
                raise ValueError(
                    "第 %d 个 op：`create` 只用于 `set`；`insertKey` 不支持"
                    "（它自授权定位插入，不需要 `create`）" % i)
            raise ValueError(
                "第 %d 个 op：`create` 只用于 `set`；`insert`/`append`/`delete` 不支持"
                "（加数组元素用 append/insert，本就不算新建键）" % i)
        for _req in {"set": ("value",), "insert": ("value",), "append": ("value",),
                     "insertKey": ("value",), "strReplace": ("old", "new")}.get(kind, ()):
            if _req not in op:
                raise _op_error(i, kind, "缺少必填字段 `%s`" % _req,
                                "%s 必须给出 `%s`" % (kind, _req))
        if kind == "set":
            parent, key = resolve_parent(obj, path, op_index=i, kind=kind)
            if not isinstance(parent, (dict, list)):
                _seg = path[-2] if len(path) >= 2 else path[-1]
                raise _op_error(
                    i, kind,
                    "path 第 %d 段 %r 定位到的容器类型为 %s，不能写入子键 %r"
                    % (max(1, len(path) - 1), _seg, type(parent).__name__, key),
                    "path 只能穿过对象或数组，末段父级必须是对象或数组")
            if _is_new_object_key(parent, key):
                where = _fmt_keypath(path)
                if want_create:
                    if created is not None:
                        created.append(where)
                elif allow_new_key:
                    if warned is not None:
                        warned.append(where)
                else:
                    raise ValueError(
                        "第 %d 个 op（set）：%s 是**新建键**，默认被拒绝 —— 两条出路："
                        "① 给该 op 加 \"create\": true（逐条放行）；"
                        "② 命令行加 --allow-new-key（全局放行）。"
                        "（写到已存在的键上不受影响）" % (i, where))
            if isinstance(parent, list):
                try:
                    idx = int(key)
                except (TypeError, ValueError):
                    raise _op_error(i, kind, "末段 %r 不是合法的数组下标" % (key,),
                                    "数组下标必须是整数（或整数字符串）") from None
                if not 0 <= idx < len(parent):
                    raise ValueError(
                        "第 %d 个 op（set）：下标 %d 越界 —— 数组长度 %d，合法区间 [0, %d]"
                        "；用 paths / dump 核对 path（末段是数组下标，不是对象键）"
                        % (i, idx, len(parent), len(parent) - 1))
                # 容器覆盖守卫：数组下标命中**已存在的容器元素**（`dict`/`list`）而新值是**标量**
                #   ⇒ 与 dict 分支同款结构损坏（把整个容器静默替换成标量）⇒ 收进 `overwrites`
                #   （下标已在上面的越界检查里保证存在 ⇒ 直接读 `parent[idx]` 拿旧值）。
                if (_is_container(parent[idx]) and not _is_container(op["value"])
                        and overwrites is not None):
                    overwrites.append(_fmt_keypath(path))
                parent[idx] = op["value"]
            else:
                # 容器覆盖守卫：末段命中**已存在的容器键**（`configs`/`children` …）而新值是**标量**
                #   ⇒ 既不是"新建键"、也不是普通改键：它会把**整个容器静默替换成标量**（结构损坏）
                #   ⇒ 收进 `overwrites` 供调用方打 `[warn]`（⛔ 只加信号：不改 rc、不改默认拒绝语义）。
                if (key in parent and _is_container(parent[key])
                        and not _is_container(op["value"]) and overwrites is not None):
                    overwrites.append(_fmt_keypath(path))
                parent[key] = op["value"]
        elif kind in ("insert", "append"):
            arr = resolve_path(obj, path, op_index=i, kind=kind)
            if not isinstance(arr, list):
                raise ValueError("第 %d 个 op：path 指向的不是数组" % i)
            if kind == "append":
                arr.append(op["value"])
            else:
                idx = op["index"] if "index" in op else len(arr)
                if not 0 <= idx <= len(arr):
                    raise ValueError(
                        "第 %d 个 op（insert）：下标 %d 越界 —— 数组长度 %d，合法区间 [0, %d]"
                        "；用 paths / dump 核对 path" % (i, idx, len(arr), len(arr)))
                arr.insert(idx, op["value"])
        elif kind == "delete":
            if "index" in op:
                arr = resolve_path(obj, path, op_index=i, kind=kind)
                if not isinstance(arr, list):
                    raise ValueError("第 %d 个 op：path 指向的不是数组" % i)
                idx = op["index"]
                if not 0 <= idx <= len(arr) - 1:
                    raise ValueError(
                        "第 %d 个 op（delete）：下标 %d 越界 —— 数组长度 %d，合法区间 [0, %d]"
                        "；用 paths / dump 核对 path" % (i, idx, len(arr), len(arr) - 1))
                del arr[idx]
            else:
                parent, key = resolve_parent(obj, path, op_index=i, kind=kind)
                if isinstance(parent, list):
                    ok = isinstance(key, int) and -len(parent) <= key < len(parent)
                elif isinstance(parent, dict):
                    ok = key in parent
                else:
                    ok = False
                if not ok:
                    raise ValueError(
                        '第 %d 个 op（delete）：键 "%s" 不存在 —— 无法删除'
                        "；用 paths / dump 核对 path" % (i, _fmt_keypath(path)))
                del parent[key]
        elif kind == "insertKey":
            # 对象键的**定位插入/改位** —— 只管对象；数组用 insert/append。
            parent, key = resolve_parent(obj, path, op_index=i, kind=kind)
            if not isinstance(parent, dict):
                raise ValueError(
                    "第 %d 个 op（insertKey）：path 指向的不是对象 —— 末段须是**键名**、"
                    "其父须是对象（给数组元素请用 insert/append）"
                    "；用 paths / dump 核对 path" % i)
            if not isinstance(key, str):
                raise ValueError(
                    "第 %d 个 op（insertKey）：末段须是**键名**（字符串），实为 %r" % (i, key))
            anchors = [a for a in ("before", "after", "index") if a in op]
            if len(anchors) > 1:
                raise ValueError(
                    "第 %d 个 op（insertKey）：锚点 before/after/index 只能给一个，实给了 %s"
                    "；用 paths / dump 核对" % (i, "/".join(anchors)))
            existed = key in parent
            # 先按「去掉自身」的次序取一份 ⇒ 已存在的键也能**改值并移位**（幂等）。
            items = [(k, v) for (k, v) in parent.items() if k != key]
            order = [k for k, _v in items]
            if "before" in op:
                sib = op["before"]
                if not (isinstance(sib, str) and sib in order):
                    raise ValueError(
                        '第 %d 个 op（insertKey）：before 的兄弟键 %r 不在该对象里'
                        "；用 paths / dump 核对" % (i, sib))
                pos = order.index(sib)
            elif "after" in op:
                sib = op["after"]
                if not (isinstance(sib, str) and sib in order):
                    raise ValueError(
                        '第 %d 个 op（insertKey）：after 的兄弟键 %r 不在该对象里'
                        "；用 paths / dump 核对" % (i, sib))
                pos = order.index(sib) + 1
            elif "index" in op:
                pos = op["index"]
                if not 0 <= pos <= len(order):
                    raise ValueError(
                        "第 %d 个 op（insertKey）：下标 %d 越界 —— 该对象去掉自身后共 %d 个键"
                        "，合法区间 [0, %d]；用 paths / dump 核对 path"
                        % (i, pos, len(order), len(order)))
            else:
                pos = len(order)            # 缺省 = 末尾（与 set+create 的落点一致）
            if not existed and inserted is not None:
                inserted.append(_fmt_keypath(path))
            # 容器覆盖守卫：键**已存在**且旧值是容器、新值是标量 ⇒ 与 `set` 同款结构损坏 ⇒ 收进 `overwrites`
            #   （仍在 `parent.clear()` 之前读 `parent[key]` ⇒ 取到的还是旧值）。
            if (existed and _is_container(parent[key])
                    and not _is_container(op["value"]) and overwrites is not None):
                overwrites.append(_fmt_keypath(path))
            items.insert(pos, (key, op["value"]))
            parent.clear()                  # 就地重建 ⇒ 保持调用方的对象引用不变
            parent.update(items)
        elif kind == "strReplace":
            old = op["old"]
            new = op["new"]
            if not isinstance(old, str) or old == "":
                raise _op_error(i, kind, "`old` 必须是非空字符串，收到 %r" % (old,),
                                "局部替换需要一段非空的待替换文本")
            if not isinstance(new, str):
                raise _op_error(i, kind, "`new` 必须是字符串（可为空串表示删除），收到 %s"
                                % type(new).__name__, "删除请把 `new` 写成空字符串 \"\"")
            expect = op.get("expect", 1)
            expect_all = expect == "all"
            if not expect_all and (isinstance(expect, bool) or not isinstance(expect, int) or expect <= 0):
                raise _op_error(
                    i, kind,
                    "`expect` 只接受正整数或字面量 \"all\"，收到 %r（类型 %s）"
                    % (expect, type(expect).__name__),
                    "bool 不接受（True/False 不是次数）；禁止 expect: 0；"
                    "正整数按命中次数精确匹配，\"all\" 要求至少命中一次")
            parent, key = resolve_parent(obj, path, op_index=i, kind=kind)
            if not isinstance(parent, (dict, list)):
                _seg = path[-2] if len(path) >= 2 else path[-1]
                raise _op_error(
                    i, kind,
                    "path 第 %d 段 %r 定位到的容器类型为 %s，无法读取字段 %r"
                    % (max(1, len(path) - 1), _seg, type(parent).__name__, key),
                    "path 只能穿过对象或数组")
            if isinstance(parent, list):
                try:
                    idx = int(key)
                except (TypeError, ValueError):
                    raise _op_error(i, kind, "末段 %r 不是合法的数组下标" % (key,),
                                    "数组下标必须是整数（或整数字符串）") from None
                if not 0 <= idx < len(parent):
                    raise _op_error(i, kind, "下标 %d 越界，数组长度 %d" % (idx, len(parent)),
                                    "path 末段超出当前数组范围")
                container, key = parent, idx
            else:
                container = parent
                if key not in container:
                    raise _op_error(i, kind, "字段 %s 不存在" % _fmt_keypath(path),
                                    "path 必须指向已存在的字符串字段（strReplace 不新建字段）")
            current = container[key]
            if not isinstance(current, str):
                raise _op_error(
                    i, kind,
                    "字段 %s 的类型是 %s，不是字符串" % (_fmt_keypath(path), type(current).__name__),
                    "strReplace 只接受已存在的字符串字段；非字符串改用 set")
            hits = current.count(old)

            def _newline_hint():
                norm = current.replace("\r\n", "\n").count(old.replace("\r\n", "\n"))
                if norm:
                    return ("；归一 CRLF→LF 后可命中 %d 处 —— 存在换行差异"
                            "（字段与 old 的 CRLF/LF 不一致），strReplace 不做隐式换行改写" % norm)
                return ""

            if expect_all:
                if hits < 1:
                    raise _op_error(
                        i, kind,
                        "`old` 在当前字段命中 0 次（expect: \"all\" 要求至少命中 1 次）%s" % _newline_hint(),
                        "old 与字段真实文本不一致，或该字段根本没有这段内容")
            elif hits != expect:
                raise _op_error(
                    i, kind,
                    "`old` 命中 %d 次，与 expect=%d 不符%s" % (hits, expect, _newline_hint()),
                    "expect 必须等于实际命中次数；多处替换用 --expect 对应的正整数或 \"all\"")
            if old != new:
                container[key] = (current.replace(old, new) if expect_all
                                  else current.replace(old, new, expect))
        else:
            raise ValueError("第 %d 个 op 类型未知: %r" % (i, kind))
    return obj



_SLOT_PARENT_TYPES = frozenset({"grid", "tree", "propertygrid"})
_SLOT_BAR_PARENTS = _SLOT_PARENT_TYPES
_SLOT_BAR_NAMES = frozenset({"tbar", "bbar", "lbar", "rbar", "fbar"})
_SLOT_ROOT_TYPES = frozenset({"module", "folder"})
_SLOT_KNOWN_BY_PARENT = {
    "grid": frozenset({
        "store", "tbar", "bbar", "lbar", "rbar", "fbar",
        "columns", "features", "dockedItems", "viewConfig",
    }),
    "tree": frozenset({
        "store", "tbar", "bbar", "lbar", "rbar", "fbar",
        "columns", "features", "dockedItems", "viewConfig",
    }),
    "propertygrid": frozenset({
        "store", "tbar", "bbar", "lbar", "rbar", "fbar",
        "dockedItems", "viewConfig",
    }),
    "panel": frozenset({"dockedItems"}),
}
_EDITOR_FALLBACK = frozenset({
    "text", "number", "textarea", "combo", "date", "month", "time", "datetime",
    "file", "check", "radio", "displayfield", "colorfield", "picker",
})
# `patch` 的 `@itemId` 歧义文案与 `itemids` 共用槽位判断；命令入口写入，结束时恢复。
_SLOT_CTL = None


def _parent_info(anc):
    """直接父控件 `(type, itemId, 是否 module/folder 根)`。

    没有带 type 的父级时按根处理：`autoNames.any` 不生效。
    """
    if not anc:
        return None, None, True
    parent_type, parent_item = anc[-1]
    if not isinstance(parent_type, str) or not parent_type:
        return None, None, True
    if not (isinstance(parent_item, str) and parent_item):
        parent_item = None
    return parent_type, parent_item, parent_type in _SLOT_ROOT_TYPES


def _auto_names_map(controls_path) -> dict:
    """`{子 type: {父 type 或 any: 首选 itemId}}`。没有注册表时返回空表。

    读不动注册表只当没有，不因此让 `check` 返回 2。
    """
    if not controls_path:
        return {}
    rec = _registry_load(controls_path)
    if rec.get("state") != "ok" or not isinstance(rec.get("data"), (dict, list)):
        return {}
    cached = rec.get("auto_names")
    if isinstance(cached, dict):
        return cached
    out: dict = {}

    def walk(o):
        if isinstance(o, dict):
            general = o.get("general")
            cid = o.get("id")
            if (isinstance(cid, str) and isinstance(general, dict)
                    and isinstance(general.get("autoNames"), dict)):
                names = {key: val for key, val in general["autoNames"].items()
                         if isinstance(key, str) and isinstance(val, str) and val}
                if names:
                    out[cid] = names
            for val in o.values():
                walk(val)
        elif isinstance(o, list):
            for val in o:
                walk(val)

    walk(rec["data"])
    rec["auto_names"] = out
    return out


def _preferred_names(child_type, parent_type, parent_is_root, auto_map) -> set:
    names = auto_map.get(child_type) or {}
    if parent_type and parent_type in names:
        raw = names[parent_type]
    elif parent_type and not parent_is_root and "any" in names:
        raw = names["any"]
    else:
        return set()
    return {part.strip() for part in str(raw).split(",") if part.strip()}


def _iter_slot_controls(obj):
    """遍历控件并携带**直接父控件对象引用**，供写侧按同树身份比较。"""
    def walk(value, path, anc, parent_control, container, key):
        if isinstance(value, dict):
            current_parent = parent_control
            current_anc = anc
            typ = value.get("type")
            if isinstance(typ, str):
                cfg = value.get("configs") if isinstance(value.get("configs"), dict) else {}
                yield value, typ, cfg, list(path), list(anc), parent_control, container, key
                current_parent = value
                current_anc = anc + [(typ, cfg.get("itemId"))]
            for child_key, child_value in value.items():
                if child_key == "configs":
                    continue
                yield from walk(child_value, path + [child_key], current_anc,
                                current_parent, value, child_key)
        elif isinstance(value, list):
            for index, child_value in enumerate(value):
                yield from walk(child_value, path + [index], anc,
                                parent_control, value, index)

    yield from walk(obj, [], [], None, None, None)


def editor_types(controls_path=None, auto_map=None) -> set:
    """editor 类型 = 内置兜底 ∪ 注册表里父类型 column/tcolumn 的首选名是 editor 的类型。"""
    ids = set(_EDITOR_FALLBACK)
    amap = _auto_names_map(controls_path) if auto_map is None else auto_map
    for cid, names in amap.items():
        for parent, pref in names.items():
            if parent in ("column", "tcolumn") and pref == "editor":
                ids.add(cid)
    return ids


def _desc_has_column(node) -> bool:
    for cur, typ, _cfg, _path, _anc, _container, _key in _iter_controls(node):
        if cur is node:
            continue
        if typ in ("column", "tcolumn"):
            return True
    return False


def _sibling_has_itemid(container, node, expected) -> bool:
    if not isinstance(container, list):
        return False
    for sib in container:
        if sib is node or not isinstance(sib, dict):
            continue
        cfg = sib.get("configs") if isinstance(sib.get("configs"), dict) else {}
        if cfg.get("itemId") == expected:
            return True
    return False


def _slot_loc(parent_item, parent_type, item_id) -> str:
    parent = parent_item or parent_type or ""
    return "@%s/@%s" % (parent, item_id)


def is_reserved_slot(parent_type, child_type, item_id, *, parent_is_root=False,
                     editor_ty=None, auto_map=None) -> bool:
    """保留名是父 type、子 type、子 itemId 三元组。禁止按 itemId 字符串全局抑制。"""
    if not isinstance(item_id, str) or not item_id:
        return False
    if parent_type in _SLOT_BAR_PARENTS and child_type in ("toolbar", "ttoolbar"):
        if item_id in _SLOT_BAR_NAMES and child_type == "toolbar":
            return True
    if parent_type in _SLOT_BAR_PARENTS and child_type in ("store", "treestore"):
        if item_id == "store":
            return True
    if parent_type == "grid" and child_type == "array" and item_id == "columns":
        return True
    if parent_type == "grid" and child_type == "feature" and item_id == "features":
        return True
    if child_type == "tableview" and parent_type in _SLOT_BAR_PARENTS and item_id == "viewConfig":
        return True
    if child_type == "array" and item_id == "dockedItems" and not parent_is_root:
        return True
    if parent_type in _SLOT_PARENT_TYPES and child_type == "array" and item_id in {
            "columns", "features", "viewConfig"}:
        return True
    types = _EDITOR_FALLBACK if editor_ty is None else editor_ty
    if parent_type in ("column", "tcolumn") and child_type in types and item_id == "editor":
        return True
    if auto_map and item_id in _preferred_names(child_type, parent_type, parent_is_root, auto_map):
        return True
    return False


def is_bad_slot(parent_type, child_type, item_id, node, editor_ty) -> bool:
    """⑪ 的三条错槽位。允许的工具条名、已叫 columns、已叫 editor 都不是错槽位。"""
    iid = item_id if isinstance(item_id, str) else ""
    if parent_type in _SLOT_BAR_PARENTS and child_type == "toolbar" and iid not in _SLOT_BAR_NAMES:
        return True
    if (parent_type == "grid" and child_type == "array" and iid != "columns"
            and _desc_has_column(node)):
        return True
    if parent_type in ("column", "tcolumn") and child_type in editor_ty and iid != "editor":
        return True
    return False


def _known_slot_keys(parent_type, parent_is_root, auto_map) -> set:
    keys = set(_SLOT_KNOWN_BY_PARENT.get(parent_type, ()))
    if not auto_map or not parent_type or parent_is_root:
        return keys
    for child_type, mapping in auto_map.items():
        if child_type == "array":
            continue
        raw = mapping.get(parent_type)
        if raw is None and "any" in mapping:
            raw = mapping["any"]
        if isinstance(raw, str):
            keys.update(part.strip() for part in raw.split(",") if part.strip())
    return keys


def _classify_slot(parent_type, child_type, item_id, node, anc, editor_ty, auto_map):
    """返回 `(槽位名, 状态)`；状态为 `ok`、`wrong`，非槽位返回 `(None, None)`。"""
    if not isinstance(parent_type, str) or not parent_type:
        return None, None
    _pt, _pi, parent_is_root = _parent_info(anc)
    iid = item_id if isinstance(item_id, str) else ""

    if parent_type in _SLOT_BAR_PARENTS and child_type == "toolbar":
        if iid in _SLOT_BAR_NAMES:
            return iid, "ok"
        return "tbar", "wrong"
    if parent_type in _SLOT_BAR_PARENTS and child_type in ("store", "treestore"):
        return ("store", "ok") if iid == "store" else ("store", "wrong")
    if parent_type == "grid" and child_type == "feature":
        return ("features", "ok") if iid == "features" else ("features", "wrong")
    if parent_type in _SLOT_BAR_PARENTS and child_type == "tableview":
        return ("viewConfig", "ok") if iid == "viewConfig" else ("viewConfig", "wrong")
    if child_type == "array" and not parent_is_root:
        if iid == "dockedItems":
            return "dockedItems", "ok"
        if parent_type in _SLOT_PARENT_TYPES and iid in {
                "columns", "features", "viewConfig"}:
            return iid, "ok"
        if parent_type in ("grid", "tree") and _desc_has_column(node):
            return "columns", "ok" if iid == "columns" else "wrong"

    preferred = _preferred_names(child_type, parent_type, parent_is_root, auto_map)
    if preferred and iid in preferred:
        return iid, "ok"
    if preferred and child_type != "array":
        expected = sorted(preferred)
        return expected[0], "wrong"

    types = _EDITOR_FALLBACK if editor_ty is None else editor_ty
    if parent_type in ("column", "tcolumn") and child_type in types:
        return ("editor", "ok") if iid == "editor" else ("editor", "wrong")
    return None, None


def _slot_display(parent_type, parent_item, slot):
    parent = parent_item or parent_type or "?"
    return "@%s/@%s" % (parent, slot)


def _fmt_control_path(path) -> str:
    return "[" + ", ".join(json.dumps(x, ensure_ascii=False)
                           if isinstance(x, str) else str(x) for x in path) + "]"


def _fmt_structure_path(path) -> str:
    """对象路径 → 可照文件层级核对的点/下标链，如 `children[0].configs.itemId`。"""
    out = ""
    for part in path:
        if isinstance(part, int):
            out += "[%d]" % part
        elif isinstance(part, str) and _IID_JS_IDENT_RE.match(part):
            out += ("." if out else "") + part
        else:
            out += "[%s]" % json.dumps(part, ensure_ascii=False)
    return out


def _slot_config_path(occurrence) -> list:
    path = list(occurrence["path"])
    if len(path) >= 2 and path[-2] == "configs":
        return path
    return path + ["configs", "itemId"]


def _column_issues_for_grid(node, parent_item):
    """同 Grid 内的完全重复列 / 重复列 itemId；只读，不按 dataIndex 判用途。"""
    columns = []

    def walk(value, path):
        if isinstance(value, dict):
            if value is not node and value.get("type") in _IID_GRID_TYPES:
                return
            if value.get("type") in _IID_COL_TYPES:
                columns.append((value, path))
                return
            children = value.get("children")
            if isinstance(children, list):
                for index, child in enumerate(children):
                    walk(child, path + ["children", index])
        elif isinstance(value, list):
            for index, child in enumerate(value):
                walk(child, path + [index])

    walk(node, [])
    issues = []
    by_id = {}
    by_exact = {}
    for column, path in columns:
        cfg = column.get("configs") if isinstance(column.get("configs"), dict) else {}
        item_id = cfg.get("itemId")
        if isinstance(item_id, str) and item_id:
            by_id.setdefault(item_id, []).append(path)
        exact = json.dumps(column, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        by_exact.setdefault(exact, []).append(path)
    for item_id, paths in sorted(by_id.items()):
        if len(paths) < 2:
            continue
        for _extra in paths[1:]:
            issues.append({
                "kind": "duplicate_column_id", "slot": "columns",
                "parent": parent_item, "item_id": item_id,
                "path": _extra,
                "message": "同 Grid 重复列 itemId %r：%s 的 %s"
                           % (item_id, "@%s" % (parent_item or "?"),
                              "、".join(_fmt_structure_path(p + ["configs", "itemId"])
                                       for p in paths)),
            })
    for paths in by_exact.values():
        if len(paths) < 2:
            continue
        for _extra in paths[1:]:
            issues.append({
                "kind": "duplicate_column_exact", "slot": "columns",
                "parent": parent_item, "path": _extra,
                "message": "同 Grid 完全重复列：%s 的 %s"
                           % ("@%s" % (parent_item or "?"),
                              "、".join(_fmt_structure_path(p + ["configs", "itemId"])
                                       for p in paths)),
            })
    return issues


def _analyze_slots_impl(obj, controls_path=None) -> dict:
    auto_map = _auto_names_map(controls_path)
    editor_ty = editor_types(auto_map=auto_map)
    occurrences = []
    issues = []
    controls = list(_iter_slot_controls(obj))
    parents_seen = set()
    for node, typ, cfg, path, anc, parent, _container, _key in controls:
        parent_type, parent_item, _root = _parent_info(anc)
        item_id = cfg.get("itemId") if isinstance(cfg.get("itemId"), str) else ""
        slot, state = _classify_slot(parent_type, typ, item_id, node, anc,
                                     editor_ty, auto_map)
        if slot:
            occurrences.append({
                "kind": "node", "slot": slot, "state": state,
                "parent": parent_item or parent_type, "parent_type": parent_type,
                "parent_key": id(parent) if parent is not None else 0,
                "child_type": typ, "item_id": item_id, "path": path,
                "_parent": parent,
            })
            if state == "wrong":
                expected = slot
                loc = _slot_display(parent_type, parent_item, item_id or "?")
                struct_path = _fmt_structure_path(path + ["configs", "itemId"])
                if typ == "toolbar" and expected == "tbar":
                    msg = ("槽位 itemId 应为 tbar：%s %s。按工具条硬规则改用 tbar；"
                           "需要多个工具条时外置，不另造带前缀的名字；"
                           "结构路径 %s" % (typ, loc, struct_path))
                else:
                    msg = "槽位 itemId 应为 %s：%s %s；结构路径 %s" % (
                        expected, typ, loc, struct_path)
                issues.append({
                    "kind": "wrong_slot", "slot": expected, "state": "wrong",
                    "parent": parent_item or parent_type, "parent_type": parent_type,
                    "parent_key": id(parent) if parent is not None else 0,
                    "child_type": typ, "item_id": item_id, "path": path,
                    "message": msg, "_parent": parent,
                })
        if parent is not None and id(parent) not in parents_seen:
            parents_seen.add(id(parent))
            known = _known_slot_keys(parent_type, _root, auto_map)
            parent_cfg = (parent.get("configs")
                          if isinstance(parent.get("configs"), dict) else {})
            for key in parent_cfg:
                if key not in known:
                    continue
                occurrences.append({
                    "kind": "configs", "slot": key, "state": "ok",
                    "parent": parent_item or parent_type, "parent_type": parent_type,
                    "parent_key": id(parent), "child_type": "configs",
                    "item_id": key, "path": path + ["configs", key],
                    "_parent": parent,
                })

    by_parent_slot = {}
    for occurrence in occurrences:
        by_parent_slot.setdefault(
            (occurrence["parent_key"], occurrence["slot"]), []).append(occurrence)
    for (_parent_key, slot), items in sorted(by_parent_slot.items(),
                                              key=lambda kv: (str(kv[0][0]), kv[0][1])):
        if len(items) < 2:
            continue
        for occurrence in items:
            occurrence["state"] = "duplicate"
        parent = items[0].get("_parent")
        loc = _slot_display(items[0]["parent_type"], items[0]["parent"], slot)
        msg = "同一直接父级重复供给 %s：%s；结构路径：%s" % (
            slot, loc, "、".join(_fmt_structure_path(_slot_config_path(i))
                                for i in items))
        for extra in items[1:]:
            issues.append({
                "kind": "duplicate_slot", "slot": slot, "state": "duplicate",
                "parent": items[0]["parent"], "parent_type": items[0]["parent_type"],
                "parent_key": items[0]["parent_key"], "child_type": "supply",
                "item_id": slot, "path": extra["path"], "message": msg,
                "_parent": parent,
            })

    for node, typ, cfg, path, anc, _parent, _container, _key in controls:
        if typ not in _IID_GRID_TYPES:
            continue
        parent_type, parent_item, _root = _parent_info(anc)
        for issue in _column_issues_for_grid(node, cfg.get("itemId") or parent_item):
            issue.update({
                "parent_key": id(node), "parent_type": typ,
                "_parent": node, "path": path + issue.get("path", []),
            })
            issues.append(issue)

    reserved = []
    seen_reserved = set()
    for occurrence in occurrences:
        if occurrence["state"] != "ok":
            continue
        loc = _slot_display(occurrence["parent_type"], occurrence["parent"],
                            occurrence["item_id"] or occurrence["slot"])
        if loc not in seen_reserved:
            seen_reserved.add(loc)
            reserved.append(loc)
    return {
        "occurrences": occurrences,
        "issues": issues,
        "reserved_notes": (["保留名 " + "、".join(reserved)] if reserved else []),
    }


def analyze_slots(obj, controls_path=None) -> dict:
    """统一槽位事实：合法复用、同父重复供给、错名与同 Grid 重复列。"""
    data = _analyze_slots_impl(obj, controls_path)
    public_occurrences = []
    for occurrence in data["occurrences"]:
        public_occurrences.append({k: v for k, v in occurrence.items()
                                   if k != "_parent"})
    public_issues = []
    for issue in data["issues"]:
        public_issues.append({k: v for k, v in issue.items()
                              if k != "_parent"})
    return {"occurrences": public_occurrences, "issues": public_issues,
            "reserved_notes": list(data["reserved_notes"])}


def _slot_state(node, child_type, cfg, anc, editor_ty, auto_map):
    parent_type, _parent_item, _root = _parent_info(anc)
    item_id = cfg.get("itemId") if isinstance(cfg.get("itemId"), str) else ""
    _slot, state = _classify_slot(parent_type, child_type, item_id, node, anc,
                                  editor_ty, auto_map)
    if state == "ok":
        return "ok"
    if state == "wrong":
        return "bad"
    return None


def _reserved_note(items) -> str:
    locs = []
    seen = set()
    for _node, _typ, cfg, _path, anc in items:
        parent_type, parent_item, _root = _parent_info(anc)
        item_id = cfg.get("itemId") if isinstance(cfg.get("itemId"), str) and cfg.get("itemId") else ""
        loc = _slot_loc(parent_item, parent_type, item_id or "?")
        if loc not in seen:
            seen.add(loc)
            locs.append(loc)
    return "保留名 " + "、".join(locs)


def scan_slot_issues(obj, controls_path=None) -> list:
    """⑪：错名槽位、同父重复供给、同 Grid 重复列。"""
    messages = []
    for issue in _analyze_slots_impl(obj, controls_path)["issues"]:
        if issue["message"] not in messages:
            messages.append(issue["message"])
    return messages


def _slot_skeleton_children(type_name):
    """`schema --skeleton` 的槽位占位。column 不塞空 editor。"""
    def child(item_id, type_id):
        node = collections.OrderedDict()
        node["configs"] = collections.OrderedDict([("itemId", item_id)])
        node["expanded"] = False
        node["children"] = []
        node["type"] = type_id
        return node

    if type_name == "grid":
        return [child("store", "store"), child("tbar", "toolbar"), child("columns", "array")]
    if type_name == "tree":
        return [child("store", "treestore"), child("tbar", "toolbar")]
    return []


def audit_itemids(obj, js_refs=None, controls_path=None) -> dict:
    """给文件里每个**注册键** `normalName || itemId` 重建组并定级（**只两级**），给出候选清单与两种修法。

    判据：
      ① 分组键 = **注册键** `normalName || itemId`（normalName 优先、空串视同缺失）——
         各自有唯一 normalName 的同名节点**天然分到不同组**（不再需要"豁免"）。
      ② 节点集纳入「只有 normalName、没有 itemId」的节点。
      ③ 组内 ≥2：该注册键**已被事件 JS 引用 → error**；未被引用 → **benign**（`warn` 级已取消）。

    返回 dict：nodes / js_refs / groups / errors / warns / n_benign
    """
    if js_refs is None:
        js_refs = js_refs_of(obj)
    # 判定"是否被引用"用**未过滤**集合：名字既已确认是文件内的控件名，
    # 就不该再被 `_APP_REF_RESERVED`（为区分方法名而设）滤掉 —— 否则 `store`/`add`/`items`/`id` 会漏判。
    refs_all = js_refs_of(obj, filtered=False)
    nodes = [(n, t, cfg, p, anc) for n, t, cfg, p, anc, _c, _k in _iter_controls(obj)
             if registry_key(cfg) is not None]
    # 去重集合 = 全文件所有 `itemId` ∪ 所有非空 `normalName`（`taken` 换口径）
    taken_all: set = set()
    for _n, _t, _cfg, _p, _a in nodes:
        for _v in (_cfg.get("itemId"), _cfg.get("normalName")):
            if isinstance(_v, str) and _v:
                taken_all.add(_v)
    field_ty = set(field_types(controls_path))
    nn_ty = set(normalname_types(controls_path))
    auto_map = _auto_names_map(controls_path)
    editor_ty = editor_types(auto_map=auto_map)
    slot_rep = _analyze_slots_impl(obj, controls_path)
    slot_state_by_path = {
        tuple(occurrence["path"]): occurrence["state"]
        for occurrence in slot_rep["occurrences"] if occurrence["kind"] == "node"
    }
    state_of = {}
    for item in nodes:
        state = slot_state_by_path.get(tuple(item[3]))
        if state == "ok":
            state_of[id(item)] = "ok"
        elif state in ("wrong", "duplicate"):
            state_of[id(item)] = "bad"
    reserved_notes = list(slot_rep["reserved_notes"])
    by_key_all: dict = {}
    for it in nodes:
        by_key_all.setdefault(registry_key(it[2]), []).append(it)
    by_key = by_key_all

    groups = []
    for name, items in sorted(by_key.items()):
        if len(items) < 2:
            continue
        slot_items = [it for it in items if id(it) in state_of]
        if len(slot_items) == len(items):
            continue
        types = {x[1] for x in items}
        # 运行时模块根级控件有 `app._X` **孪生键**（服务端生成：`app.X = app._X = …`）；
        # `app._X` 抽名会带下划线 ⇒ 只按原名判就**看不见这条引用**，⑦ 会把该判 error 的组判成 benign。
        # 前提：真实控件名以 `_` 开头的情况 = 0（全量实测）⇒ `_名字` 只可能是某控件 `名字` 的配置孪生体；
        # 若将来真出现名为 `_w` 的控件，两种解释会撞，届时再收紧。
        referenced = (name in refs_all) or ("_" + name in refs_all)
        have_nn = [isinstance(x[2].get("normalName"), str) and x[2].get("normalName") for x in items]

        # 措辞按组成分：纯列控件 / 非 JS 标识符 / 纯取值控件 / 含列控件的跨类型 / 其它
        if types <= _IID_COL_TYPES:
            head = "列控件注册键重名（取数走 `<grid>.getSelection(0).data.*`）"
        elif not _IID_JS_IDENT_RE.match(name):
            head = "注册键不是合法 JS 标识符（含中文/空格/点等）"
        elif types <= field_ty:
            miss = [i + 1 for i, x in enumerate(have_nn) if not x]
            head = "字段控件注册键重名、normalName %s" % (
                ("缺失的序号 %s" % miss) if miss else "彼此重复")
        elif types & _IID_COL_TYPES:
            head = ("**跨类型同名冲突**（组内含列控件：%s）—— 列本身可重名，"
                    "但它与另一种控件撞了同一个注册键" % "/".join(sorted(types)))
        else:
            head = "应唯一的类型（按钮/面板/数据承载…）注册键重名"

        if referenced:
            level = "error"
            access = ("app.%s" % name if _IID_JS_IDENT_RE.match(name)
                      else "app.get(%r) / app[%r]" % (name, name))
            reason = (head + "，且该注册键**已被事件 JS 引用**。框架注册键是 `normalName || itemId`、"
                      "是**普通赋值**（后注册的覆盖先注册的），且**任一重复项销毁时会把整个名字删掉**"
                      "（`unregister` 里 `delete`），所以 `%s` 随时可能不是你要的那个" % access)
            short = "注册键重名且被事件 JS 引用 —— `%s` 取值不确定" % access
        else:
            level = "benign"
            reason = head + "，但未被事件 JS 引用 —— 实践中无害（老代码可暂留，新代码宜区分）"
            short = "注册键重名但未被 JS 引用"

        # 修法 A：补/改 `normalName`（只补「缺」的，不动 itemId —— 零破坏）
        fix_nn = []
        if any(not x for x in have_nn):
            taken_nn = set(taken_all)
            for i, it in enumerate(items):
                if id(it) in state_of:
                    continue
                n, t, cfg, p, anc = it
                if isinstance(cfg.get("normalName"), str) and cfg.get("normalName"):
                    continue
                own = cfg.get("itemId") or name
                s, why = suggest_normalname(own, cfg, anc, taken_nn)
                taken_nn.add(s)
                fix_nn.append({"index": i + 1, "type": t, "suggest": s, "why": why,
                               "type_ok": t in nn_ty,
                               "path": p + ["configs", "normalName"]})
        # 修法 B：改 `itemId`（#1 保持原名，动 #2 起；须同步改 JS 里的引用）
        # `taken` = 全文件所有 `itemId` ∪ 所有非空 `normalName` ∪ 本组已建议值
        # 错槽位不生成带前缀的新名，由 ⑪ 直接写应使用的 itemId。
        taken = set(taken_all)
        fix_id = []
        for i, it in enumerate(items):
            if i == 0 or id(it) in state_of:
                continue
            n, t, cfg, p, anc = it
            own = cfg.get("itemId")
            if not (isinstance(own, str) and own):
                continue        # 只有 normalName 的节点没有 itemId 可改
            s, why = suggest_itemid(own, cfg, anc, taken)
            taken.add(s)
            fix_id.append({"index": i + 1, "type": t, "suggest": s, "why": why,
                           "type_ok": True, "path": p + ["configs", "itemId"]})

        groups.append({
            "name": name, "registryName": name, "level": level, "reason": reason,
            "short": short, "count": len(items), "types": sorted(types), "referenced": referenced,
            "itemIds": sorted({x[2].get("itemId") for x in items
                               if isinstance(x[2].get("itemId"), str) and x[2].get("itemId")}),
            "fix_normalname": fix_nn, "fix_itemid": fix_id,
            "nodes": [{"index": i + 1, "type": t, "path": p, "anc": anc,
                       "ancestor": _anc_str(anc), "hint": _node_hint(cfg),
                       "children": _children_summary(n), "normalName": cfg.get("normalName"),
                       "itemId": cfg.get("itemId")}
                      for i, (n, t, cfg, p, anc) in enumerate(items)],
        })

    order = {"error": 0, "warn": 1, "benign": 2}
    groups.sort(key=lambda g: (order[g["level"]], -g["count"], g["name"]))
    fmt = lambda g: "注册键 %r ×%d（%s）：%s" % (g["name"], g["count"], "/".join(g["types"]), g["short"])
    return {
        "nodes": nodes, "js_refs": sorted(js_refs), "groups": groups,
        "errors": [fmt(g) for g in groups if g["level"] == "error"],
        "warns": [fmt(g) for g in groups if g["level"] == "warn"],
        "n_benign": sum(1 for g in groups if g["level"] == "benign"),
        "nn_ty": sorted(nn_ty),
        "reserved_notes": reserved_notes,
        "slot_issues": [{k: v for k, v in issue.items() if k != "_parent"}
                        for issue in slot_rep["issues"]],
    }


def recommend_fixes(rep, mode="auto", skipped=None) -> list:
    """把「建议改名」整理成可 `patch` 的 ops 草稿（**需人工确认**）。

    `mode`：`auto` = 能补 `normalName` 就补（不动 `itemId`，零破坏），否则改 `itemId`；
            `normalName` = 只补 `normalName`；`itemId` = 只改 `itemId`。

    **类型不接受 `normalName` 的项永不写入** —— 那些类型（`array` / `dataprovider` / `query` 等 44 个）
    的 `configs` 里没有这个键，写了就是非法配置。`skipped` 给定时，被跳过的项会追加进去供调用方提示。
    """
    ops: list = []
    for g in rep["groups"]:
        if g["level"] not in ("error", "warn"):
            continue
        nn_ok = [s for s in g.get("fix_normalname", []) if s["type_ok"]]
        nn_bad = [s for s in g.get("fix_normalname", []) if not s["type_ok"]]
        if mode == "normalName":
            if skipped is not None:
                skipped.extend(dict(s, group=g["name"]) for s in nn_bad)
            src = nn_ok
        elif mode == "auto" and nn_ok and not nn_bad:
            src = nn_ok
        else:
            src = g.get("fix_itemid", [])
        for s in src:
            # 生成器产出的建议值一律落在「**可能尚不存在**的键」上（`normalName` / 新 `itemId`）
            # ⇒ 逐条带 `"create": true`，否则会被「新建键需显式放行」的执行契约拒掉
            # （这就是「生成器与执行器脱钩」的检测点：改了执行器、忘了同步生成器，产出就跑不通）。
            ops.append({"op": "set", "path": s["path"], "value": s["suggest"], "create": True})
    return ops


_LEVEL_TAG = {
    "error": "[error] 重名 + 已被 JS 引用 —— 需处理",
    "warn": "[warn]  重名，未被 JS 引用 —— 老代码可留，新代码必须区分",
    "benign": "[ok]    重名在实践中无害",
}


def _print_group(g, lv, show_nodes=True):
    print(f"\n[{lv}] {g['name']!r} ×{g['count']}（{'/'.join(g['types'])}）")
    print(f"    {g['reason']}")
    if show_nodes:
        for nd in g["nodes"]:
            loc = "[" + ", ".join(json.dumps(x) if isinstance(x, str) else str(x)
                                  for x in nd["path"]) + "]"
            nn = nd["normalName"]
            print(f"      #{nd['index']} {nd['type']:<12} 祖先: {nd['ancestor']}")
            print(f"           位置: {loc}")
            print(f"           特征: {nd['hint']}   normalName={nn!r}")
            if nd["children"]:
                print(f"           其下: {nd['children']}")
    if g["fix_normalname"]:
        usable = all(s["type_ok"] for s in g["fix_normalname"])
        head = ("修法 A（推荐）：补 `normalName`，**不动 itemId**，零破坏 —— JS 改用 `app.<normalName>`"
                if usable else
                "修法 A（**本组不可用**：该类型不在注册表的 normalName 白名单里）：补 `normalName`")
        print("    " + head)
        for s in g["fix_normalname"]:
            flag = "" if s["type_ok"] else "  ⚠ 该类型不在注册表的 normalName 白名单里，请先确认"
            print(f"      #{s['index']} {s['type']:<12} normalName → {s['suggest']!r}   依据: {s['why']}{flag}")
    if g["fix_itemid"]:
        print("    修法 B：改 `itemId`（#1 保持原名）—— 须**同步改事件 JS 里对它们的引用**")
        for s in g["fix_itemid"]:
            print(f"      #{s['index']} {s['type']:<12} itemId → {s['suggest']!r}   依据: {s['why']}")


def cmd_itemids(args) -> int:
    """itemId 全量报告：命名规范、重名分级、候选清单与**建议值**。

    **只读** —— 不修改文件。要改，由用户确认后走 `patch`。
    """
    # 注册表事实源：一次命令上下文只加载一次（入口清身份缓存）。
    _registry_reset()
    try:
        text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2

    # 注册表加载可见性（`itemids` 侧）：给了 `--controls` 但**读不动 / 不是注册表** ⇒ ⛔ 不再**静默**回退、
    #   且来源行**不再打印用户给的坏路径**（形态与 `params` 侧同一口径）。
    #   ⚠️ 只改调用方 —— `controls_source_line` 三处复用，⛔ 不动它（否则连带 `check ⑦`）。
    _i_ctl = getattr(args, "controls", None)
    ctl = _i_ctl or discover_controls(args.file)
    _ctl_bad = bool(_i_ctl) and _registry_configs(_i_ctl) is None
    rep = audit_itemids(obj, controls_path=ctl)
    groups = rep["groups"]

    def _emit_reserved(stream):
        for line in rep.get("reserved_notes") or []:
            print("[note] " + line, file=stream)

    def _emit_slot_issues(stream):
        for issue in rep.get("slot_issues") or []:
            print("[warn] ⑪ " + issue["message"], file=stream)
    counts = {lv: sum(1 for g in groups if g["level"] == lv) for lv in ("error", "warn", "benign")}
    names = {registry_key(x[2]) for x in rep["nodes"]}

    if args.name:
        # `--name` **也认注册键**（`normalName || itemId`）—— 命中时下面会点明"这是注册键"
        hits = itemid_hits(obj, args.name, by="registry")
        if not hits:
            if args.json:   # 机器可读路径也要给 JSON，别混纯文本
                print(json.dumps({"error": "not_found", "name": args.name,
                                  "message": "找不到注册键（normalName||itemId）== %r" % args.name},
                                 ensure_ascii=False, indent=2))
            else:
                print(f"[FAIL] 找不到注册键（normalName||itemId）== {args.name!r}")
            return 1
        if args.json:
            # 每条候选若被消费方转成 ops，路径末端多半是「建议的新键」⇒ 带 `"create": true`
            # 供其直接复用（与 `--suggest` 产出同口径），免得转出来的 ops 被执行器拒掉。
            # node 项增 `itemId`（消费方拿它无歧义定位，不依赖 `name` 的语义）。
            print(json.dumps(
                [{"index": i + 1, "type": t, "path": p, "ancestor": _anc_str(anc),
                  "hint": _node_hint(cfg), "children": _children_summary(n),
                  "normalName": cfg.get("normalName"), "itemId": cfg.get("itemId"),
                  "create": True}
                 for i, (n, t, cfg, p, anc, _c, _k) in enumerate(hits)],
                ensure_ascii=False, indent=2))
        else:
            if not itemid_hits(obj, args.name):     # 该名字没有任何节点以它为 itemId ⇒ 它是注册键
                print(f"（{args.name!r} 是**注册键**（normalName||itemId），不是 itemId —— "
                      f"组内 itemId: {sorted({h[2].get('itemId') for h in hits if h[2].get('itemId')})}）")
            print(format_itemid_candidates(args.name, hits, "文件全域", all_names=names,
                                          controls_path=ctl))
        return 0

    if args.suggest:
        skipped: list = []
        ops = recommend_fixes(rep, args.fix, skipped=skipped)
        for s in skipped:
            print("[warn] 跳过 %r 的 #%d %s —— 该类型不接受 `normalName`"
                  "（改用 `--fix itemId` 可改 itemId）" % (s["group"], s["index"], s["type"]),
                  file=sys.stderr)
        _emit_reserved(sys.stderr)
        _emit_slot_issues(sys.stderr)
        if not ops:
            print("[]")
            print("（无需改名：没有 error/warn 组，或选定的修法对本文件不适用）")
            return 0
        print(json.dumps(ops, ensure_ascii=False, indent=2))
        return 0

    if args.json:
        _emit_reserved(sys.stderr)
        _emit_slot_issues(sys.stderr)
        print(json.dumps({k: v for k, v in rep.items() if k not in ("nodes", "reserved_notes")},
                         ensure_ascii=False, indent=2))
        return 0

    print(f"=== itemids: {os.path.basename(args.file)} ===")
    print(f"含注册键的控件 {len(rep['nodes'])} 个 / 去重注册键 {len(names)} 个；"
          f"重名组 {len(groups)} 组 —— error {counts['error']} / benign {counts['benign']}")
    print(f"事件 JS 引用的名字 {len(rep['js_refs'])} 个")
    if _ctl_bad:
        print(f"[warn] 读注册表失败：{_i_ctl}（按**未找到**处理；已回退内置兜底）")
    print(controls_source_line(None if _ctl_bad else ctl))
    _emit_reserved(sys.stdout)
    _emit_slot_issues(sys.stdout)

    cols = [(n, cfg) for n, t, cfg, *_ in rep["nodes"] if t in _IID_COL_TYPES]
    if cols:
        # 列 `itemId` 默认 = 字段名；仅**同页多网格**（字段名可能跨网格重复）才需 `Col` 后缀区分。
        # 单网格页不加后缀属正常，故不按「带后缀若干」报缺口（避免恒现噪声）。
        n_grids = sum(1 for _n, _t, *_ in _iter_controls(obj) if _t in _IID_GRID_TYPES)
        ok = sum(1 for _n, c in cols if re.search(r"(_?[Cc][Oo][Ll])$", str(c.get("itemId") or "")))
        if n_grids >= 2:
            print(f"\n--- 命名规范 ---\n  列控件 itemId {len(cols)} 个，带 `Col` 后缀 {ok} 个"
                  f"（约定：默认＝字段名；同页多网格时才加 `Col` 后缀）")
        else:
            print(f"\n--- 命名规范 ---\n  列控件 itemId {len(cols)} 个"
                  f"（单网格页：列 `itemId` 默认 = 字段名，无需 `Col` 后缀）")

    if not groups:
        print("\n（无重名注册键）")
        return 0

    for lv in ("error", "warn", "benign"):
        if lv == "benign" and args.dups_only:
            continue
        gs = [g for g in groups if g["level"] == lv]
        if not gs:
            continue
        print(f"\n=== {_LEVEL_TAG[lv]}（{len(gs)} 组）===")
        limit = 5 if lv == "benign" else None
        for g in (gs if limit is None else gs[:limit]):
            _print_group(g, lv, show_nodes=(lv != "benign"))
        if limit is not None and len(gs) > limit:
            print(f"\n…（benign 组共 {len(gs)} 组，仅示 {limit} 组；全量用 --json）")

    if counts["error"] or counts["warn"]:
        print("\n--- 下一步 ---")
        print(f"  · 生成改名 ops 草稿：`xwl.py itemids <file> --suggest`"
              f"（默认修法 auto = 能补 normalName 就补，否则改 itemId；可用 --fix 指定）")
        print("  · 草稿**必须人工确认**：尤其修法 B 改 itemId 时，要同步改事件 JS 里的引用。")
        print("  · 只改真正要改的那个：用 `--name <itemId 或注册键>` 看候选清单，"
              "或 ops 里写 `\"@名字#2\"` 点名第 2 个。")
    return 0


def cmd_patch(args) -> int:
    """结构级编辑入口。槽位判断与 `itemids` 共用 `_SLOT_CTL`，命令结束即恢复。"""
    global _SLOT_CTL
    prev = _SLOT_CTL
    _SLOT_CTL = discover_controls(args.file) if getattr(args, "file", None) else None
    try:
        return _cmd_patch_locked(args)
    finally:
        _SLOT_CTL = prev


def _cmd_patch_locked(args) -> int:
    """结构级编辑：解析 → 改对象 → 用设计器算法整份重建 → 校验。

    这是「遵循设计器规则、不犯格式错」的正路：
    你不用碰续行符 / 转义 / 空白，全部由序列化器按 IDE.updateModule 的规则产生。
    """
    try:
        # 写盘读入口：strict 先试；只有**宽容面**读得动 ⇒ `wide=True` ⇒ 下面**拒写**
        #   （`patch` 整份重建，写回等于按设计器格式重排 —— 见 `load_xwl_write` 的起因）。
        text, has_bom, obj, _wide = load_xwl_write(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    if _wide:
        return _reject_non_designer("patch", args.file, text)
    if has_bom:
        print("[FAIL] 文件带 BOM；本工具不处理")
        return 2

    eol = _EOL_CHAR[pick_eol_for_auto(text)] if args.eol == "auto" else _EOL_CHAR[args.eol]

    _out0 = dumps_designer(obj, args.indent, eol)
    canonical = text == _out0
    styles = eol_styles(text)
    n_crlf = text.count(CRLF)
    bare_lf = text.count("\n") - n_crlf
    bare_cr = text.count("\r") - n_crlf
    eol_note = ""
    if args.eol == "auto" and not ANY_EOL_RE.search(text):
        # 「源连一个换行符都没有」时 auto 无从沿用 → 回退 LF（与 expand 同一条规则）。
        # 这类文件（紧凑单行源）在 CRLF 工作区里跑完 patch 会变成 LF 文件，必须说清楚。
        eol_note = "（源无换行符，auto 回退 LF）"
    print(f"源文件: {_byte_len(text)} B | 换行={eol_name(eol)}{eol_note} | "
          f"是否设计器原样排版: {'是（重排后与原文逐字节一致，diff 只含本次改动）' if canonical else '否（重排会顺带规整格式）'}")
    if not canonical:
        # 把「非原样排版」具体化 —— 三类改写各给一个整数处数（只提示、不改行为）。
        _ci, _cu, _cn = rewrite_counts(text, _out0)
        print("[note] 本次还会顺带改写：缩进 %d 处 / \\uXXXX 转义 %d 处 / 数字形态 %d 处"
              "（估算；0 仅表示本方向多重集无差异）；建议先 --dry-run 看 diff"
              % (_ci, _cu, _cn))
    if len(styles) > 1:
        # 与 `edit` 对齐：混用换行在源文件里是既有的格式问题，patch 会**静默统一**成一种，
        # 所以这里必须报出来（否则用户只能靠 diff 发现换行被动了）。
        print(f"[warn] 源文件换行混用（{n_crlf} 个 CRLF + {bare_lf} 个裸 LF + {bare_cr} 个裸 CR，"
              f"见 `check` 第 ② 项）：重排后整份统一为 {eol_name(eol)}，diff 会含换行差异")
    if args.indent != 1:
        print(f"[warn] --indent {args.indent} ≠ 设计器缩进（1 个空格）：产出与设计器不一致，"
              f"设计器下次保存会产生整份 diff。除非在做排版复刻实验，否则用默认值")
    if not canonical and not ANY_EOL_RE.search(text):
        print("[warn] 源是紧凑单行形态：重排会把它整份展开成多行（diff 是**整个文件**）。"
              "要把改动压到最小，改用 `edit` 做定点插入")

    try:
        with open(args.ops, "r", encoding="utf-8") as f:
            ops = json.load(f)
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 读 ops 失败: {exc}")
        return 2
    if isinstance(ops, dict):
        ops = [ops]

    slot_baseline = _slot_gate_snapshot(obj, _SLOT_CTL)
    style_mode = getattr(args, "style_check", None)
    style_baseline = _style_snapshot(obj, _SLOT_CTL) if style_mode in ("warn", "error") else None
    created, warned, inserted, overwrites, unknown = [], [], [], [], []
    try:
        apply_ops(obj, ops, created=created, warned=warned, inserted=inserted,
                  overwrites=overwrites, unknown=unknown,
                  allow_new_key=getattr(args, "allow_new_key", False))
    except Exception as exc:  # noqa: BLE001
        msg = str(exc)
        if "\n" in msg:  # 重名报错带候选清单，原样打印
            print("[FAIL] 应用 ops 失败:")
            print(msg)
        else:
            print(f"[FAIL] 应用 ops 失败: {msg}")
        return 2
    print(f"[ok]   已应用 {len(ops)} 个 op")
    if warned:
        # 全局逃生开关 `--allow-new-key` 放行了这批新建键（旧行为）；留一条痕，便于事后追。
        print("[warn] --allow-new-key 已放行 %d 个新建键：%s"
              % (len(warned), ", ".join(warned)))
    if inserted:
        # `insertKey` 的新建键**自授权**（无 `create` 闸门）⇒ 但**必须可见**：手滑能看见、
        # `--dry-run` 也能看见（下面会一并打印 diff）。把"手滑"的代价从闸门换成**可见性**。
        print("[note] `insertKey` 新建键 %d 个：%s" % (len(inserted), ", ".join(inserted)))
    if overwrites:
        # 容器覆盖守卫：把**已存在的容器键**（对象/数组）覆盖成**标量** ⇒ 结构损坏级动作，**必须可见**
        #   （`rc` 不变、也不改默认拒绝语义 —— 这不是"新建键"）。`--dry-run` 同样会打（在下面 return 之前）。
        print("[warn] 有 %d 个 op 把**已存在的容器键**（对象/数组）覆盖成了标量 —— 这是结构损坏级改动，"
              "请确认是本意：%s" % (len(overwrites), ", ".join(overwrites)))
    for _unk in unknown:
        print("[warn] " + _unk)

    out = dumps_designer(obj, args.indent, eol)
    try:
        if not equivalent(parse_xwl(out), obj):
            print("[FAIL] 重建结果语义不一致，已中止（不写文件）")
            return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 重建结果无法解析，已中止: {exc}")
        return 2
    print(f"[ok]   语义等价比对通过（规范化文本：含键序与值类型） | 变更后 {_byte_len(out)} B "
          f"({_byte_len(out) - _byte_len(text):+d})")
    try:
        orig_obj = loader_parse(text)
    except Exception:  # noqa: BLE001
        orig_obj = None
    node_exe = None if getattr(args, "no_js", False) else find_node(getattr(args, "node", None))
    bad_events = set()
    verdict, notes = _prewrite_gate(orig_obj, obj, node_exe, getattr(args, "no_js", False), bad_events)
    if verdict != "write":
        for line in notes:
            print(line)
        return 2 if verdict == "reject2" else 1

    slot_rc, slot_lines = _slot_write_gate(
        slot_baseline, obj, _SLOT_CTL, getattr(args, "slot_check", None))
    for line in slot_lines:
        print(line)
    style_rc, style_lines = _style_gate(style_mode, obj, _SLOT_CTL, style_baseline, bad_events=bad_events)
    for line in style_lines:
        print(line)
    if slot_rc or style_rc:
        return 1

    if args.dry_run:
        import difflib
        if not text.count("\n"):
            # 单行源整份就一行，逐行截断 diff 只会打出一行被截断 200 字符的长串（无信息量）
            # ⇒ 改打**一行摘要**，跳过逐行 diff（判据 = stdout 里 diff 段落行数）。
            print("  （单行源：整份重排为多行，diff = 整个文件）")
        else:
            # 完整 diff 预览：**不再按 40 行截断**（原 `if shown >= 40: print("  ...（略）"); break`）。
            #   起因：`--dry-run` 是「先看 diff 再落盘」的**硬闸门**；截断它 ⇒ 整树 `set` 时
            #   看不到全量 diff ⇒ 闸门形同虚设。放开后 diff 段行数＝全量。
            #   ⚠️ 只改**多行源**这条分支；单行源那条不受影响、仍恰 1 行摘要
            #   （`patch_contract` 5-12 的判据＝「单行源 diff 段落恰 1 行 / 多行源 > 1 行」）。
            a = text.splitlines()
            b = out.splitlines()
            for line in difflib.unified_diff(a, b, "before", "after", lineterm="", n=1):
                if line.startswith(("---", "+++", "@@")):
                    continue
                # 完整 diff 预览：**行宽也不再静默截断**（原 `line[:200]`）—— 与「行数放开」同理：
                #   闸门要能看全量；半行且无 `…` 标记 ＝ **静默失真**。整行原样打印。
                print("  " + line)
        if created:
            # 只列**带 create** 的新建键；不带 create 的那类走上面的 `[warn]` 预告（两条不混）。
            print('[new-key] 本次将新建 %d 个键（带 "create": true）：%s'
                  % (len(created), ", ".join(created)))
        for line in notes:
            shown = line
            if "已写入；该失败为既有" in line:
                shown = line.replace("已写入；该失败为既有", "预计保留该既有失败；未写入", 1)
            print(shown)
        print("[dry-run] 未写入")
        return 0

    if args.backup:
        bak = args.file + ".bak"
        for line in _rotate_bak(args.file, bak):
            print(line)
        write_bytes(bak, read_bytes(args.file))
        print(f"备份 -> {bak}")
    else:
        # 真跑到写盘却没让工具备份 ⇒ 只提醒一句（**只加输出，不改 rc、不改用法**）。
        # 完成态「已直接写盘」在 write_text 成功之后才报；这里只说将要写。
        print("[warn] 未使用 --backup：本次将直接写盘（建议先 --dry-run 看 diff）；"
              "恢复请使用确实存在的操作前副本或本批 before 快照")
    try:
        write_text(args.file, out)
    except XwlWriteError as exc:
        _bak_note = ""
        if args.backup:
            _bak_note = "（.bak 已生成）" if os.path.exists(args.file + ".bak") else "（.bak 未生成）"
        print("[FAIL] 写盘失败：%s%s" % (exc, _bak_note))
        return 2
    print(f"已写入: {args.file}（本次已直接写盘）")
    for line in notes:
        if ("已写入；该失败为既有" in line or line.startswith("[note] ⑥")
                or line.startswith("[note] 两处同名同渲染")):
            print(line)

    detail: dict = {}
    rc = _post_check(args.file, args, obj, detail=detail)   # 传已解析对象：省一次读盘（那条 ⑩ 预告 warn）
    _emit_post_detail(detail)
    return rc


# --------------------------------------------------------------------------- #
# schema（查设计器控件注册表）
# --------------------------------------------------------------------------- #
_SCHEMA_SKIP_DIRS = frozenset({".git", "target", "node_modules", "dist", "build"})
_SCHEMA_WALK_DEPTH = 5
_SCHEMA_DIR_BUDGET = 2000


def _schema_controls_candidates(start_dir):
    """为 `schema` 独立探测 `controls.json`（不改 `_find_upward`，不与 var.json 共用）。

    向上：只认 `wb/system/controls.json`，或同父级存在 `modules/` 的 `system/controls.json`；
    向下：深度 ≤ `_SCHEMA_WALK_DEPTH`、`sorted(dirnames)` 保确定性顺序、跳过
    `.git`/`target`/`node_modules`/`dist`/`build`，目录遍历预算 `_SCHEMA_DIR_BUDGET`
    （超限停止并由调用方报需显式 `--controls`）。
    返回 `(candidates, truncated, visited)`：候选为去重后的绝对路径。
    """
    out = []
    seen = set()

    def _add(path):
        ap = os.path.abspath(path)
        key = os.path.normcase(ap)
        if key not in seen:
            seen.add(key)
            out.append(ap)

    root = os.path.abspath(start_dir)
    d = root
    while True:
        cand = os.path.join(d, "wb", "system", "controls.json")
        if os.path.isfile(cand):
            _add(cand)
        sys_cand = os.path.join(d, "system", "controls.json")
        if os.path.isfile(sys_cand) and os.path.isdir(os.path.join(d, "modules")):
            _add(sys_cand)
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent

    visited = 0
    truncated = False
    queue = collections.deque([(root, 0)])
    while queue:
        d, depth = queue.popleft()
        visited += 1
        if visited > _SCHEMA_DIR_BUDGET:
            truncated = True
            break
        cand = os.path.join(d, "wb", "system", "controls.json")
        if os.path.isfile(cand):
            _add(cand)
        sys_cand = os.path.join(d, "system", "controls.json")
        if os.path.isfile(sys_cand) and os.path.isdir(os.path.join(d, "modules")):
            _add(sys_cand)
        if depth >= _SCHEMA_WALK_DEPTH:
            continue
        try:
            names = sorted(os.listdir(d))
        except OSError:
            continue
        for name in names:
            if name in _SCHEMA_SKIP_DIRS:
                continue
            sub = os.path.join(d, name)
            try:
                if os.path.isdir(sub) and not os.path.islink(sub):
                    queue.append((sub, depth + 1))
            except OSError:
                continue
    return out, truncated, visited


def _obs_root(controls: str, observed: str) -> str:
    """定「实测语料根」：显式 `--observed ROOT` 用 ROOT；缺省只在可推导时由 `--controls` 反推。

    仅当 `controls` 形如 `.../wb/system/controls.json`，或 `system` 的同父级存在 `modules/` 时
    才推导语料根；否则拒绝盲猜（抛 ValueError，由 `cmd_schema` 转 rc=2 提示显式 `--observed ROOT`）。
    """
    if observed and observed != "__auto__":
        return os.path.abspath(observed)
    p = os.path.abspath(controls)
    sysdir = os.path.dirname(p)
    root = os.path.dirname(sysdir)
    if (os.path.basename(sysdir).lower() == "system"
            and os.path.basename(root).lower() == "wb"):
        return root
    if os.path.isdir(os.path.join(root, "modules")):
        return root
    raise ValueError(
        "无法从 controls 路径 %s 自动推导语料根（既不是 .../wb/system/controls.json，"
        "同父级也没有 modules/）—— 拒绝盲猜，请显式给 --observed ROOT" % p)


def _scan_observed(root: str, type_name: str, reg_cfg: dict) -> dict:
    """扫 `<root>/modules/**/*.xwl`，统计 `type == type_name` 的节点**实测**用过的 configs 键 ＋ 频次。

    - **频次口径**：**含该键的节点数**（不是键的原始出现次数）。
    - 解析不过的文件只计数、跳过（`skipped`），不中断也不报错 —— 语料里本就有不可加载的文件。
    - ⚠️ 默认扫整个 wb 根、大仓会慢 ⇒ 结果带 `files` / `skipped`（可看出没挂住），
      并可用 `--observed ROOT` 限定范围。
    - 另附与注册表的差集：`not_in_registry`（实测有、注册表未声明 ⇒ 新字段 or 拼写错误）／
      `never_seen`（注册表声明、语料从未实测）。
    """
    mods = os.path.join(root, "modules")
    counts: collections.Counter = collections.Counter()
    files = 0
    skipped = 0
    sample = 0
    for dirpath, _dirs, names in os.walk(mods):
        for nm in names:
            if not nm.lower().endswith(".xwl"):
                continue
            try:
                _t, _b, obj = load_xwl(os.path.join(dirpath, nm))
            except Exception:  # noqa: BLE001 —— 语料里本就有解析不过的文件，跳过即可
                skipped += 1
                continue
            files += 1
            for _node, t, cfg, *_ in _iter_controls(obj):
                if t != type_name:
                    continue
                sample += 1
                for key in cfg:
                    counts[key] += 1
    keys = collections.OrderedDict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))
    reg_keys = set(reg_cfg)
    return collections.OrderedDict([
        ("root", root),
        ("modules", mods),
        ("files", files),
        ("skipped", skipped),
        ("sample", sample),
        ("keys", keys),
        ("not_in_registry", sorted(k for k in keys if k not in reg_keys)),
        ("never_seen", sorted(k for k in reg_keys if k not in keys)),
    ])


def _print_observed(obs: dict) -> None:
    """人读版「语料实测」段（`--observed`）—— JSON 形态见 `cmd_schema` 的 `--json` 分支。"""
    tail = f"，跳过 {obs['skipped']} 个解析失败" if obs["skipped"] else ""
    print(f"\n--- 语料实测（{obs['sample']} 个节点 / {obs['files']} 个文件{tail}；"
          f"语料根 {obs['root']}）---")
    if not obs["keys"]:
        print("  （没实测到该类型的节点 —— 语料里没用过，或 ROOT 指错了）")
        return
    n = obs["sample"] or 1
    for k, c in obs["keys"].items():
        print(f"  {k:<20} {c} / {n}")
    if obs["not_in_registry"]:
        print("  ⚠ 实测有、注册表未声明（新字段 or 拼写错误？）：" + ", ".join(obs["not_in_registry"]))
    if obs["never_seen"]:
        print("  · 注册表声明、语料从未实测：" + ", ".join(obs["never_seen"]))


def cmd_schema(args) -> int:
    """从设计器的控件注册表（wb/system/controls.json）查某控件的合法 configs / events。

    这是「新建节点该写哪些字段」的**权威来源** —— 不用猜、也不用从 IDE 反编译。

    `--json`：出机器可读形态（供工具消费）；`--observed`：再叠一层「语料里**实测**用过哪些
    configs 键 ＋ 频次」。两者都是**加法**：都不给时，输出与本子命令的默认输出**逐字节一致**。
    """
    want_json = getattr(args, "json", False)
    want_obs = getattr(args, "observed", None)   # None=未给；"__auto__"=缺省语料根；否则=显式 ROOT
    # 组合规则（详见 references/controls.md）：`--tree` 是「面板分组示意」、给人看的，v1 不出 JSON；
    # `--observed` 针对**一个具体控件类型**，不与「看全部」的 `--list` 或分组的 `--tree` 同用。
    if want_json and getattr(args, "tree", False):
        print("[FAIL] `--json` 与 `--tree` 不能同用（`--tree` 是面板分组示意，v1 不出 JSON）")
        return 2
    if want_obs is not None and (args.list or getattr(args, "tree", False)):
        print("[FAIL] `--observed` 针对一个具体控件类型，不能与 `--list` / `--tree` 同用")
        return 2
    controls = getattr(args, "controls", None)
    if controls is None:
        cands, truncated, _visited = _schema_controls_candidates(os.getcwd())
        if truncated:
            print("[FAIL] 自动探测 controls.json 时目录遍历超过预算（%d 个目录）—— 请用 --controls 显式指定%s"
                  % (_SCHEMA_DIR_BUDGET,
                     ("；已发现候选：%s" % "；".join(cands)) if cands else ""))
            return 2
        if not cands:
            print("[FAIL] 未自动找到 controls.json（向上只认 wb/system/controls.json 或同父级含 modules/ 的 "
                  "system/controls.json；向下限 5 层）—— 请用 --controls 显式指定")
            return 2
        if len(cands) > 1:
            print("[FAIL] 自动发现 %d 份 controls.json，拒绝猜测（即使内容相同也不放行）：" % len(cands))
            for _cand in cands:
                print("  - " + _cand)
            print("请用 --controls 显式指定其中一份")
            return 2
        controls = cands[0]
        print("[note] 自动定位 controls.json: %s" % controls, file=sys.stderr)
    try:
        # `utf-8-sig`：带 UTF-8 BOM 的注册表是 Windows 手工编辑的常见形态，⛔ 不该被判"读不了"。
        reg = json.load(open(controls, "r", encoding="utf-8-sig"))
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 读注册表失败: {exc}")
        return 2

    nodes: dict[str, dict] = {}

    def walk(o):
        if isinstance(o, dict):
            i = o.get("id")
            if isinstance(i, str) and i not in nodes:
                nodes[i] = o
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(reg)

    if getattr(args, "tree", False):
        def brief(n):
            g = n.get("general") or {}
            lb = (g.get("tag") or {}).get("lib")
            parts = [(" [容器]" if g.get("container") else ""),
                     " [%s]" % {1: "桌面", 2: "移动", 3: "原生"}.get(lb, "结构/服务端")]
            if g.get("design", True) is False:
                parts.append(" [内部·面板里没有]")
            return "".join(parts)
        print("设计器左侧控件面板的分组结构（括号内为库 / 是否容器）：\n")
        for child in (reg.get("children") or []):
            if child.get("children"):
                print(f"{child.get('text') or child.get('id')}")
                for c in [x for x in child["children"] if not x.get("children")]:
                    print(f"  {c['id']:<18}{brief(c)}")
                for sub in [x for x in child["children"] if x.get("children")]:
                    print(f"  {sub.get('text') or sub.get('id')}:")
                    for c in sub["children"]:
                        print(f"    {c['id']:<18}{brief(c)}")
            else:
                print(f"(根) {child['id']}{brief(child)}")
        print("\n> 每个控件「干什么 / 该挂在哪里 / 哪种情况用哪个」见 "
              "skill 的 references/controls.md。")
        return 0

    if args.list:
        ids = sorted(k for k, v in nodes.items() if "general" in v)
        if want_json:
            print(json.dumps(ids, ensure_ascii=False, indent=2))
        else:
            for k in ids:
                print(k)
        return 0

    node = nodes.get(args.type)
    if node is None:
        print(f"[FAIL] 注册表里没有 id={args.type!r}（用 `--list` 看全部）")
        return 2

    general = node.get("general") or {}
    lib = (general.get("tag") or {}).get("lib")
    libname = {1: "桌面 ExtJS", 2: "移动 Touch(t*)", 3: "原生 HTML"}.get(lib, "结构/服务端")
    cfg = node.get("configs") or {}
    ev = node.get("events") or {}
    shown = {k: v for k, v in ev.items() if not (isinstance(v, dict) and v.get("hidden"))}

    def _skeleton():
        """按注册表声明推导「该控件最小骨架」—— 只含该控件**允许**的键（不是写死 text）。"""
        sk = collections.OrderedDict()
        cfgs = collections.OrderedDict()
        cfgs["itemId"] = "<必填：工具寻址用（@itemId）>"
        for cand in ("text", "title"):          # 只加该控件**确实允许**的「显示名」键
            if cand in cfg:
                cfgs[cand] = ""
        if args.type == "window":
            # 窗口这两个键**都是非缺省**（缺省分别是「真」与 'hide'），写错代价最大 ——
            # `closeAction=destroy` 时若仍复用实例、第二次打开即空白窗 ⇒ 预填「每次重建」那一档。
            cfgs["createInstance"] = "false"
            cfgs["closeAction"] = "destroy"
        sk["configs"] = cfgs
        sk["expanded"] = False
        sk["children"] = _slot_skeleton_children(args.type)
        sk["type"] = args.type
        if "click" in shown:
            # 真实控件节点的键集合只有两种：无事件时**没有** events 键（见 SKILL 1.2）
            sk["events"] = {"click": ""}
        return sk

    obs = None
    if want_obs is not None:
        try:
            obs_root = _obs_root(controls, want_obs)
        except ValueError as exc:
            print("[FAIL] %s" % exc)
            return 2
        obs = _scan_observed(obs_root, args.type, cfg)

    if want_json:
        out = collections.OrderedDict()
        out["type"] = args.type
        out["lib"] = lib
        out["libname"] = libname
        out["xtype"] = general.get("xtype")
        out["extClass"] = general.get("type")
        out["container"] = bool(general.get("container"))
        out["inPanel"] = general.get("design", True) is not False
        if general.get("autoNames"):
            out["autoNames"] = general["autoNames"]
        out["configs"] = collections.OrderedDict(
            (k, ({"type": v.get("type"), "list": v.get("list"), "group": v.get("group")}
                 if isinstance(v, dict) else {}))
            for k, v in cfg.items())
        out["events"] = collections.OrderedDict(
            (k, ({"rename": v.get("rename")} if isinstance(v, dict) and v.get("rename") else {}))
            for k, v in shown.items())
        if args.skeleton:
            out["skeleton"] = _skeleton()
        if obs is not None:
            out["observed"] = obs
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    # ---- 人读路径（不给 --json / --observed 时，输出与本子命令默认逐字节一致）----
    print(f"type = {args.type}   [{libname}]")
    print(f"  xtype={general.get('xtype')!r}  ExtJS 类={general.get('type')!r}  "
          f"容器={bool(general.get('container'))}  "
          f"出现在面板={general.get('design', True) is not False}")
    if general.get("autoNames"):
        print(f"  自动 itemId（按父控件 type）: {json.dumps(general['autoNames'], ensure_ascii=False)}"
              "  ← 挂到哪个父控件下、自动叫什么名字")

    print(f"\n合法 configs（{len(cfg)} 个）：")
    for k, v in cfg.items():
        if isinstance(v, dict):
            t = v.get("type") or ""
            lst = v.get("list")
            extra = f"  取值={lst}" if lst else ""
            grp = f"  group={v['group']}" if v.get("group") else ""
            print(f"  {k:<20} [{t}]{grp}{extra}")
        else:
            print(f"  {k}")

    print(f"\n合法 events（{len(shown)} 个，已隐藏 hidden 项）：")
    for k, v in shown.items():
        rn = v.get("rename") if isinstance(v, dict) else None
        print(f"  {k}" + (f"  (实际名 {rn})" if rn else ""))

    if args.skeleton:
        # 骨架只含该控件允许的键（由 `_skeleton()` 从注册表声明推导）。
        sk = _skeleton()
        keys = ", ".join(sk.keys())
        print(f"\n设计器同款最小骨架（键序与设计器一致：{keys}）：")
        print(json.dumps(sk, ensure_ascii=False, indent=2))
        if not shown:
            print("\n> 该控件 events 为 0 个 —— 骨架里**不带** events 键（与真实文件形态一致）。")
        elif "click" not in shown:
            print(f"\n> 该控件没有 click 事件；可挂的是：{' / '.join(shown)} —— 需要时自己加 events 键。")
        if args.type in ("grid", "tree"):
            print(f"> 提示：configs 只放上表列出的键（共 {len(cfg)} 个）；槽位不可改。")
        else:
            print(f"> 提示：configs 只放上表列出的键（共 {len(cfg)} 个）；注册键（normalName||itemId）必须唯一。")

    if obs is not None:
        _print_observed(obs)
    return 0


# --------------------------------------------------------------------------- #
# paths：字段值预览（序 9）与重名告警归并（序 10）
# --------------------------------------------------------------------------- #
#: 预览行的**逐字**前缀（含前导 3 空格、`预览` 两侧各 3 空格）。⛔ 别动空格数 —— 有机器验收器按字面匹配。
_PATH_PREVIEW_PREFIX = "   预览   : "
#: 预览**整行**上限（含前缀）。超了就截断并带「（共 N 字符）」。
_PATH_PREVIEW_MAX = 120
#: 值里不短于这个长度就**必须**截断（与验收器的"没理由截"的界限一致）
_PATH_NO_TRUNC_LIMIT = 100


def _path_preview_body(v: str, decl_len: int) -> str:
    """把一个字段值渲染成**单行**预览**正文**（不含前缀），必要时截断。

    转义口径（本段的**选择**，⛔ 换口径要同步改验收器的期望）：
      · `\\r` / `\\n` / `\\t` → **字面两字符**（`\\r` / `\\n` / `\\t`），所以预览里**永不出现真实控制符**；
      · 其余字符原样（中文不转义、双引号不转义）—— 预览是给人看的，不是可回读的序列化。
    ⚠️ **兜底**（代价：预览有损）：若转义后超出预算、而**原值本身 ≤ `_PATH_NO_TRUNC_LIMIT`**
      （极端情形：短值里塞了一堆换行），改用**单个空格**替换 `\\r`/`\\n`/`\\t` ——
      这样"短值"一定能在 120 字符内**完整**显示（验收器对此类有硬判据：≤100 的值不许截断）。
    截断点按 `_PATH_PREVIEW_MAX - len(前缀)` 的预算算；**N 取字段行里声明的那个字符数**（不是转义后的长度）。
    """
    budget = _PATH_PREVIEW_MAX - len(_PATH_PREVIEW_PREFIX)
    esc = v.replace("\r", "\\r").replace("\n", "\\n").replace("\t", "\\t")
    if decl_len <= _PATH_NO_TRUNC_LIMIT:
        if len(esc) <= budget:
            return esc
        return v.replace("\r", " ").replace("\n", " ").replace("\t", " ")[:budget]
    suffix = "…（共 %d 字符）" % decl_len
    return esc[:max(0, budget - len(suffix))] + suffix


def cmd_paths(args) -> int:
    """列出可编辑字段的位置：sql / totalSql / serverScript / url（给 patch 的 path 用）。"""
    want_json = getattr(args, "json", False)
    try:
        text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2

    # ⚠️ 用 `_iter_controls`（**控件树语义**）而不是 `iter_nodes` —— 必须与 `patch` 的
    # `@itemId` 寻址**同源**：`iter_nodes` 会下钻 `configs` 内联对象，把那些"幻影控件"
    # 也报成可编辑字段、并推荐 `["@x","configs","sql"]` 这类路径，而 `patch` 解不开
    # （报 `ItemIdError`）。实测那些内联对象全量 1070 个、带 `itemId`/`sql` 的 = 0
    # ⇒ 统一后**不丢任何可编辑字段**。
    iid_count: dict = {}
    for _n, _t, _cfg, _p, _a, _c, _k in _iter_controls(obj):
        _i = _cfg.get("itemId")
        if isinstance(_i, str) and _i:
            iid_count[_i] = iid_count.get(_i, 0) + 1

    rows = []
    for _n, t, cfg, path, _a, _c, _k in _iter_controls(obj):
        iid = cfg.get("itemId")
        for k in ("sql", "totalSql", "serverScript", "url"):
            v = cfg.get(k)
            if not isinstance(v, str):
                continue
            # 注意必须带 "configs" 一层：iter_nodes 给出的 path 指向**节点本身**，
            # 而 sql / serverScript 是节点 `configs` 下的键。漏掉这一层时 patch 不会报错，
            # 而是把字段写到节点根上（静默语义损坏）。
            raw_path = list(path) + ["configs", k]
            raw = "[" + ", ".join(json.dumps(x) if isinstance(x, str) else str(x)
                                  for x in raw_path) + "]"
            if isinstance(iid, str) and iid:
                at = "[" + ", ".join(json.dumps(x) for x in ["@" + iid, "configs", k]) + "]"
            else:
                at = "（该节点无 itemId，只能用原路径）"
            dup = iid_count.get(iid, 0) if isinstance(iid, str) else 0
            rows.append((k, t, iid, raw, at, len(v), dup, v, raw_path))

    if not rows:
        if want_json:
            print(json.dumps({"file": args.file, "items": []}, ensure_ascii=False, indent=2))
            return 1
        print("（没有 sql / totalSql / serverScript / url 字段）")
        return 1

    if want_json:
        items = []
        for k, t, iid, _raw, _at, ln, dup, val, raw_path in rows:
            iid_ok = isinstance(iid, str) and bool(iid)
            items.append({
                "field": k,
                "type": t,
                "itemId": iid if iid_ok else None,
                "length": ln,
                "raw_path": raw_path,
                "at_path": (["@" + iid, "configs", k] if (iid_ok and dup == 1) else None),
                "dup_count": dup,
                "preview": _path_preview_body(val, ln),
            })
        print(json.dumps({"file": args.file, "items": items}, ensure_ascii=False, indent=2))
        return 0

    dup_any = False
    # ⭐ 序 10：**同一 `itemId` 只打一次**点名告警（按 itemId 归并）。
    #   起因（不这么做会漏什么）：一个重名控件往往挂 3–15 个字段 ⇒ 逐字段各打一遍三行提示，
    #     整份输出被同一段话刷屏、真正的字段位置反而被淹掉；而"信息量"并不因重复而增加。
    #   ⛔ 归并**不许降信息量**（那三条要点全部保留），⛔ 也不许给后续行新造"无推荐"的第三种形态
    #     （那会被 `@写法 : 需点名` 之外的标记误伤）—— 后续行就是**什么都不打**。
    dup_warned: set = set()
    for k, t, iid, raw, at, ln, dup, val, _raw_path in rows:
        print(f"{k}  ({t}, itemId={iid!r}, {ln} 字符)")
        print(f"   原路径 : {raw}")
        print(_PATH_PREVIEW_PREFIX + _path_preview_body(val, ln))
        if dup > 1:
            dup_any = True
            if iid in dup_warned:
                continue                      # 同一 itemId：已经点过名，不再重复
            dup_warned.add(iid)
            print(f"   ⚠ @写法 : 需点名 —— itemId {iid!r} 在全文件出现 {dup} 次，`@` 寻址不猜顺序")
            print(f"             · 若目标就是第 1 个：`@{iid}#1`（序号从 1 起）")
            print("             · 否则跑 `xwl.py itemids <file> --dups-only` 看候选清单（含建议改名）")
            print("             · 或路径里串联 `@` 段缩小范围：[\"@父级itemId\", \"@%s\"]" % iid)
        else:
            print(f"   推荐   : {at}")
    print("\n把上方与目标对应的实际路径（或点名的原路径）复制到 op.path，")
    print("按需填写 value；完整 ops 语法见 `xwl.py patch --help`。")
    if dup_any:
        print("注意：上面标 ⚠ 的条目 itemId 不唯一 —— 用 `@名字#N` 点名第 N 个候选，")
        print("      或直接看 `xwl.py itemids <file>` 的候选清单与建议改名（工具不猜顺序）。")
    return 0


# --------------------------------------------------------------------------- #
# new（从零生成一个 xwl 文件）
# --------------------------------------------------------------------------- #
# 顶层页面钥匙的**真实键序** —— 实测样本工程绝大多数文件都是这个顺序，
# 且**独立页面与被引用的 SQL 载体一样**。
# 序列化按 dict 插入序输出 ⇒ 键序写错，产出即与设计器不一致（下次被设计器保存就产生额外 diff）。
_PAGE_KEYS = ("hidden", "children", "roles", "title", "iconCls", "inframe", "pageLink")
_PAGE_DEFAULTS = collections.OrderedDict([
    ("hidden", False), ("children", []), ("roles", {}), ("title", ""),
    ("iconCls", ""), ("inframe", False), ("pageLink", ""),
])

# SQL 载体的 serverScript 骨架：取参数用 app.get('名')（**serverScript 里禁止写 {#…#}**），
# 拼好的条件通过 request.setAttribute('sql', …) 交给 dataprovider 的 {#sql#}。
_SQL_SERVER_SCRIPT = "var sql = '';\nrequest.setAttribute('sql', sql);"
# 种子 `sql` 是**示例占位、非业务表**：表名 `WB_MISC` 只为让生成物可解析，
# 使用者**必须替换**成真实业务 SQL 后再用（`new --kind sql` 会显式提示这一点）。
_SQL_BODY = "select * from WB_MISC\nwhere 1=1\n{#sql#}"


def _page_obj(title: str, roles: dict, children: list):
    """按设计器真实键序构造页面顶层对象。"""
    o = collections.OrderedDict()
    o["hidden"] = False
    o["children"] = children
    o["roles"] = roles
    o["title"] = title
    o["iconCls"] = ""
    o["inframe"] = False
    o["pageLink"] = ""
    return o


def _ctl(ntype: str, configs: dict, expanded: bool = False, children=None):
    """按设计器键序（configs, expanded, children, type）构造控件节点。"""
    n = collections.OrderedDict()
    n["configs"] = configs
    n["expanded"] = expanded
    n["children"] = [] if children is None else children
    n["type"] = ntype
    return n


def skeleton_page(title: str = "", roles: dict | None = None) -> dict:
    """独立页面骨架：顶层 7 把钥匙 + 一个空的 `module` 节点。"""
    return _page_obj(title, {"default": 1} if roles is None else roles,
                     [_ctl("module", {"itemId": "module"})])


def skeleton_sql(title: str = "", roles: dict | None = None) -> dict:
    """SQL 载体骨架：`module(serverScript)` → `dataprovider(sql)`。

    就是被页面用 `store.configs.url = 'm?xwl=…'` 引用的那种文件（惯用路径 `…/xxxSql/queryXxx`）。
    """
    dp = _ctl("dataprovider", collections.OrderedDict([
        ("itemId", "dataprovider"),
        ("sql", _SQL_BODY),
    ]))
    mod = _ctl("module", collections.OrderedDict([
        ("itemId", "module"),
        ("serverScript", _SQL_SERVER_SCRIPT),
    ]), expanded=True, children=[dp])
    return _page_obj(title, {"default": 1} if roles is None else roles, [mod])


def _parse_roles(spec) -> dict:
    """`"default"` → `{"default": 1}`；`""` → `{}`；支持逗号分隔多个角色。"""
    return {n: 1 for n in (x.strip() for x in (spec or "").split(",")) if n}


def _reorder_page_keys(obj: dict):
    """把顶层键按设计器真实键序重排；缺失的页面钥匙按默认值补齐。

    返回 `(new_obj, added_keys, extra_keys)`。
    缺 `inframe` / `pageLink` 这类键时，`check` 依然 ALL OK（格式合法），
    但**设计器/框架的行为会不一致** —— 所以这里显式补齐并回报。
    """
    out = collections.OrderedDict()
    added = []
    for k in _PAGE_KEYS:
        if k in obj:
            out[k] = obj[k]
        else:
            out[k] = _PAGE_DEFAULTS[k]
            added.append(k)
    extra = [k for k in obj if k not in _PAGE_KEYS]     # 非标准顶层键（如 url）原样保留
    for k in extra:
        out[k] = obj[k]
    return out, added, extra


def cmd_new(args) -> int:
    """**从零生成**一个 xwl 文件 —— 不依赖任何「种子文件」。

    为什么要这个子命令：`patch` / `expand` / `check` 的第一步都是**读已有文件**，
    所以「新建」在工具层原本没有入口，只能靠「复制一个文件当种子、再整树重写」。
    而种子是**继承式**的：

      · 顶层没被显式覆盖的键会**静默残留**（种子的 `roles:{"demo":1}` 会带进新页面）；
      · 顶层缺 `inframe` / `pageLink` 的种子（工程里确实存在这类文件）产出的页面
        **缺钥匙而 `check` 不告警**。

    本命令把「设计器真实顶层键序 + 键序齐全」固化成内置骨架，从构造上消掉这两类问题。
    """
    dest = args.out
    if os.path.exists(dest) and not args.force:
        print(f"[FAIL] 目标已存在：{dest}")
        print("       要改已有文件请用 `xwl.py patch`（结构级编辑，diff 最小）；")
        print("       确实要整份覆盖再加 --force。")
        return 2

    added: list = []
    extra: list = []
    if args.from_json:
        try:
            with open(args.from_json, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] 读 --from-json 失败: {exc}")
            return 2
        if not isinstance(raw, dict):
            print("[FAIL] --from-json 的顶层必须是对象（xwl 顶层是一棵树，不是数组）")
            return 2
        obj, added, extra = _reorder_page_keys(raw)
        if not isinstance(obj.get("children"), list):
            print("[FAIL] children 必须是数组")
            return 2
        kind = f"from-json({os.path.basename(args.from_json)})"
    else:
        roles = None if args.roles is None else _parse_roles(args.roles)
        obj = (skeleton_sql(args.title, roles) if args.kind == "sql"
               else skeleton_page(args.title, roles))
        kind = args.kind

    eol = "\n" if args.eol == "lf" else CRLF
    eol_name = "LF" if eol == "\n" else "CRLF"
    out = dumps_designer(obj, args.indent, eol)

    # 语义等价比对（**规范化文本**，必须过，否则不写盘）
    try:
        if not equivalent(parse_xwl(out), obj):
            print("[FAIL] 重建结果语义不一致，已中止（不写文件）")
            return 2
    except Exception as exc:  # noqa: BLE001
        print(f"[FAIL] 重建结果无法解析，已中止: {exc}")
        return 2

    top = list(obj.keys())
    print(f"骨架: {kind} | 顶层 {len(top)} 键，键序 = {top}")
    if kind == "sql":
        print("[note] 种子 `sql` 为**示例占位**（表名 `WB_MISC` 非业务表）—— **必须替换**成真实 SQL 后再用。")
    if added:
        print(f"[note] 已按设计器默认值补齐缺失的页面钥匙：{added}")
        print("       缺这些键的文件 `check` 也是 ALL OK（只查格式），但设计器/框架行为会不一致。")
    if extra:
        print(f"[note] 保留了非标准顶层键（原样追加在末尾）：{extra}")
    print(f"[ok]   语义等价比对通过（规范化文本：含键序与值类型） | {_byte_len(out)} B | 换行={eol_name}")
    slot_rc, slot_lines = _slot_write_gate(
        [], obj, discover_controls(dest), getattr(args, "slot_check", None),
        quiet_clean=True)
    for line in slot_lines:
        print(line)
    style_mode = getattr(args, "style_check", None)
    bad_events = set()
    if style_mode in ("warn", "error") and not getattr(args, "no_js", False):
        style_node = find_node(getattr(args, "node", None))
        if style_node:
            events = _event_map(obj) or {}
            results = _js_verdicts(style_node, list(events.values()))
            bad_events = {key for key, result in zip(events, results) if result.startswith("bad:")}
    style_rc, style_lines = _style_gate(style_mode, obj, discover_controls(dest) if style_mode else None,
                                        bad_events=bad_events)
    for line in style_lines:
        print(line)
    if slot_rc or style_rc:
        return 1

    if args.dry_run:
        print("\n--- 将写入的内容 ---")
        print(out)
        print("[dry-run] 未写入")
        return 0

    write_text(dest, out)
    print(f"已写入: {dest}")

    rc = _post_check(dest, args, obj)     # 传已解析对象：省一次读盘（用于那条 ⑩ 预告 warn）
    if rc == 0:
        print("> 新建之后必做：")
        print(f"  1) 设计器导航树里看不到它 → 跑 `xwl.py folders {dest}` 看 folder.json 登记情况")
        print("  2) 若这是 SQL 载体 → 跑 `xwl.py sqlrefs`；若是引用它的页面 → 跑 `xwl.py params`")
        print("  3) 要被用户打开还需在数据库 WB_MENU 里挂菜单（在 xwl 工具范围外）")
        print("  4) 若这是 SQL 载体 → **必须替换**种子 `sql`：表名 `WB_MISC` 是**示例占位、非业务表**")
    return rc


# --------------------------------------------------------------------------- #
# folders（folder.json：设计器导航树索引的一致性检查 / 登记）
# --------------------------------------------------------------------------- #
_FOLDER_NAME = "folder.json"

# `folder.json` 的**读入分层**：读不动／JSON 坏／结构不合法／缺文件必须分开 ——
#   「读不到」既不能算通过、也不能与「磁盘有文件未登记」或「确认悬空」混成一句。
_FJ_ABSENT = "absent"          # 文件不存在（良性缺索引，不是损坏）
_FJ_UNREADABLE = "unreadable"  # 存在但读不动（I/O、权限、解码）⇒ 无法判断
_FJ_BAD_JSON = "bad_json"      # 可读，但不是合法 JSON
_FJ_BAD_STRUCT = "bad_struct"  # 合法 JSON，但结构不合法（顶层非对象／index 非数组／元素非字符串）
_FJ_OK = "ok"


def _read_folder_json(d: str):
    """读 `<d>/folder.json`，返回 `(state, data, path, why)`。

    `state` ∈ `{ok, absent, unreadable, bad_json, bad_struct}`：
      · `absent`     ＝ 文件不存在（**良性**：不是损坏，也不是"全部未登记"）；
      · `unreadable` ＝ 存在但读不动（I/O／权限／解码）⇒ **无法判断**（⛔ 不许当成"损坏"或"跳过"）；
      · `bad_json`   ＝ 可读但不是合法 JSON；
      · `bad_struct` ＝ 合法 JSON 但结构不合法：顶层非对象／`index` 不是数组／`index` 元素不是字符串。
    `data` 仅当 `state=="ok"` 时为解析后的 dict；`why` 是 `state!="ok"` 时的人读原因。
    """
    p = os.path.join(d, _FOLDER_NAME)
    if not os.path.exists(p):
        return _FJ_ABSENT, None, p, "文件不存在"
    try:
        with open(p, "rb") as fh:
            raw = fh.read()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return _FJ_UNREADABLE, None, p, "%s: %s" % (type(exc).__name__, exc)
    try:
        data = json.loads(text)
    except ValueError as exc:  # json.JSONDecodeError 是 ValueError 子类
        return _FJ_BAD_JSON, None, p, "JSON 语法错误（%s）" % exc
    if not isinstance(data, dict):
        return _FJ_BAD_STRUCT, None, p, "顶层不是对象（%s）" % type(data).__name__
    idx = data.get("index")
    if not isinstance(idx, list):
        return _FJ_BAD_STRUCT, None, p, "`index` 不是数组（%s）" % type(idx).__name__
    _not_str = [x for x in idx if not isinstance(x, str)]
    if _not_str:
        return _FJ_BAD_STRUCT, None, p, "`index` 有非字符串元素 %r" % (_not_str[:3],)
    return _FJ_OK, data, p, ""


def _register_one(target: str, args) -> int:
    """把文件名追加到所在目录 `folder.json` 的 `index` 末尾（保留原键序与单行形态）。"""
    d = os.path.dirname(target)
    name = os.path.basename(target)
    if not os.path.exists(target):
        print(f"[FAIL] 文件不存在：{target}")
        return 2
    state, data, jp, why = _read_folder_json(d)
    if state == _FJ_ABSENT:
        print(f"[FAIL] {d} 下没有 {_FOLDER_NAME} —— 该目录未被设计器管理，")
        print("       请先在设计器里建这个目录（或确认路径是否写错）。")
        return 2
    if state == _FJ_UNREADABLE:
        print(f"[FAIL] {jp} 读不动（{why}）—— 无法判断其结构，本工具不动它")
        return 2
    if state in (_FJ_BAD_JSON, _FJ_BAD_STRUCT):
        print(f"[FAIL] {jp} 结构不合法（{why}），本工具不动它")
        return 2
    idx = data["index"]
    if name in idx:
        print(f"[ok]   {name} 已登记在 {jp} 的 index 第 {idx.index(name) + 1} 项，无需改动")
        return 0

    text, has_bom = decode(jp)
    if has_bom:
        print(f"[FAIL] {jp} 带 BOM，本工具不动它（先手工去掉 BOM）")
        return 2
    eol = CRLF if text.count(CRLF) else ("\n" if "\n" in text else "")
    tail = eol if text.endswith(("\n", "\r")) else ""
    idx.append(name)
    out = json.dumps(data, ensure_ascii=False, separators=(",", ":")) + tail

    print(f"将追加 index 项 {name!r} → {safe_relpath(jp)}（登记后共 {len(idx)} 项）")
    if args.dry_run:
        print(f"  before: {text.rstrip()[:140]}")
        print(f"  after : {out.rstrip()[:140]}")
        print("[dry-run] 未写入")
        return 0

    bak = jp + ".bak"
    write_bytes(bak, read_bytes(jp))
    write_text(jp, out)
    print(f"备份 -> {bak}")
    print(f"已写入: {jp}")
    print("> index 的顺序 = 设计器导航树里的显示顺序（追加在末尾）。")
    return 0


def cmd_folders(args) -> int:
    """检查 `folder.json`（设计器导航树的目录索引）与实际文件是否一致。

    `folder.json` 形如 `{"hidden":false,"index":[…],"title":"…","iconCls":"…"}`；
    **`index` 里带 `.xwl` 后缀的是文件，不带后缀的才是子目录**。
    新建一个 xwl 后，只有需要设计器导航树展示或打开编辑时才登记进直接父 `folder.json`。

    `--register` **只认文件路径**（给目录会被拒绝：一个目录里可能有好几个文件，工具不知道登记哪个）；
    所在目录还没有 `folder.json` 时**不会替你创建**（会报错退出 2）。
    默认**只读**；只有 `--register` 才写（把该文件名追加到 index 末尾）。

    检查是**分层**的（码值 2／1／0；⛔ 不再把「读不动」「结构坏了」与「磁盘有文件未登记」混成一句）：
      · 索引**读不动**（I/O／权限／解码）⇒ `rc=2`（无法判断：既不算通过、也不算"不一致"）；
      · JSON 或结构不合法（顶层非对象／`index` 非数组／元素非字符串）⇒ `rc=1`；
      · `index` 悬空项**确认存在**（已登记、盘上确实没有）⇒ `rc=1`；
      · 良性未登记（盘上有 `.xwl`、索引没登记）⇒ 只进明细，`rc=0`；
      · 目录里没有 `folder.json`（只读）⇒ `rc=0` ＋ `[note] 未发现 folder.json，本次未执行索引检查`。
    多目标聚合取**最高严重度**（2 > 1 > 0）；每个坏目录点名相对路径与原因。
    只读扫描的**应检索引面**：含 `folder.json` **或**含 `.xwl` 的目录都纳入 —— 连「只有 `folder.json`、
    没有任何 `.xwl`」的子目录也会被枚举（否则它的悬空项永远看不见）。
    """
    target = os.path.abspath(args.path)
    if os.path.isfile(target):
        if not target.lower().endswith(".xwl"):
            print(f"[FAIL] 不是 .xwl 文件：{target}")
            return 2
        if args.register is not None:
            return _register_one(target, args)
        jobs = [(os.path.dirname(target), [os.path.basename(target)])]
        base = os.path.dirname(target)
        recursive = False
    elif os.path.isdir(target):
        if args.register is not None:
            # 原来这里会**静默忽略** --register、只做只读扫描并以 0 退出 —— 用户以为登记了、其实没有。
            hint = (os.path.join(target, args.register) if args.register
                    else os.path.join(target, "<文件名>.xwl"))
            print(f"[FAIL] --register 要指到具体文件上：给一个目录，工具不知道该登记哪一个。")
            print(f"       正确写法：xwl.py folders {hint} --register")
            return 2
        jobs_by_dir: dict[str, set[str]] = {}
        base = target
        recursive = True
        for d, subs, files in os.walk(target):
            xs = [x for x in files if x.endswith(".xwl")]
            # 直接父索引要同时覆盖文件项与直接子目录项；目录目标的上层目录只检查
            # “本目录是否登记在父索引”，不继续枚举父目录的其他子树。
            names = set(xs) | set(subs)
            if _FOLDER_NAME in files or xs or subs:
                jobs_by_dir.setdefault(d, set()).update(names)
        _parent = os.path.dirname(target)
        if _parent and _parent != target:
            jobs_by_dir.setdefault(_parent, set()).add(os.path.basename(target))
        jobs = [(d, sorted(names)) for d, names in sorted(jobs_by_dir.items())]
        if not jobs:
            print(f"[FAIL] {target} 下没有可检查的目录"
                  f"（既无 {_FOLDER_NAME} 也无 .xwl 文件）")
            return 2
    else:
        print(f"[FAIL] 路径不存在：{target}")
        return 2

    n_dir = n_fj = n_unreg = n_dangling = n_bad = n_unread = n_missing_idx = 0
    level = 0                  # 最高严重度：读不动 2 ＞ 结构损坏／确认悬空 1 ＞ 0
    detail: list = []
    registered_at = None
    _has_fj = False   # 目录索引提示：本轮是否见过「可用的 folder.json」（决定建议 `--register` 还是「先建 folder.json」）
    for d, names in sorted(jobs):
        n_dir += 1
        rel = safe_relpath(d, base) if recursive else os.path.basename(d)
        state, data, jp, why = _read_folder_json(d)
        if state == _FJ_ABSENT:
            n_missing_idx += 1
            if names:
                detail.append(("直接父索引不存在（未核对）", rel,
                               "需要核对 %s" % ", ".join(names)))
            continue
        if state == _FJ_UNREADABLE:
            n_unread += 1
            level = 2          # 读不动 ⇒ 无法判断：最高严重度（⛔ 不许与"确认悬空"同格）
            detail.append(("读不动（无法判断）", rel, why))
            continue
        if state in (_FJ_BAD_JSON, _FJ_BAD_STRUCT):
            n_bad += 1
            level = max(level, 1)
            detail.append(("folder.json 损坏", rel, why))
            continue
        # state == ok
        n_fj += 1
        _has_fj = True   # 目录索引提示：该目录有可用的 folder.json ⇒ `--register` 才可能成功
        idx = data["index"]
        miss = [x for x in names if x not in idx]
        if miss:
            n_unreg += len(miss)
            shown = ", ".join(miss[:6]) + ("…" if len(miss) > 6 else "")
            detail.append(("未登记", rel, shown))
        elif not recursive and names:
            registered_at = (names[0], jp, idx.index(names[0]) + 1)
        # 悬空：index 项在磁盘上既不是文件也不是子目录（文件/目录被删了但登记还留着）
        for it in idx:
            if it and not os.path.exists(os.path.join(d, it)):
                n_dangling += 1
                level = max(level, 1)
                detail.append(("index 悬空（已登记、盘上无）", rel, it))

    # 结论行：**确认的问题**（悬空／损坏）与**无法判断**（读不动）分列；「未登记」只进明细、不上结论行
    #   —— 实测"未登记"约一成、且多是"被引用的片段页"（本就不该进导航树）⇒ 上结论行会恒亮。
    print(f"目录 {n_dir} 个（有 folder.json {n_fj} 个） | index 悬空项 {n_dangling} 个 | "
          f"folder.json 损坏 {n_bad} 个 | 读不动 {n_unread} 个")
    if detail:
        print("\n明细（最多 40 条）：")
        for kind, rel, info in detail[:40]:
            print(f"  [{kind}] {rel}/  {info}")
        if len(detail) > 40:
            print(f"  ...（另有 {len(detail) - 40} 条）")
    elif registered_at:
        nm, jp, pos = registered_at
        print(f"[ok]   {nm} 已登记在 {safe_relpath(jp)} 的 index 第 {pos} 项。")
    elif n_fj:
        print("[ok]   index 与实际文件一致。")
    if n_fj == 0 and n_unread == 0 and n_bad == 0:
        # 只读、且整个应检面里没有任何文件夹索引可读 ⇒ 明确"未执行"，⛔ 不得宣称一致
        print(f"[note] 未发现 {_FOLDER_NAME}，本次未执行索引检查")
    if n_missing_idx:
        print(f"[note] 直接父 folder.json 不存在，本次未执行父索引检查：{n_missing_idx} 个目录")
        if n_fj == 0:
            print("[note] 该目标目录还没有 folder.json；请先在设计器里建这个目录，"
                  "或补上 folder.json 后再登记。")
    if n_unreg and not recursive:
        if _has_fj:
            print(f"\n登记：xwl.py folders {safe_relpath(target)} --register {os.path.basename(target)}")
        else:
            print(f"\n登记：该目录还没有 {_FOLDER_NAME} —— 请先在**设计器里建这个目录**（或手动补 {_FOLDER_NAME}），再跑 `xwl.py folders {safe_relpath(target)} --register`。")
    if n_unreg:
        print("\n> index 里带 `.xwl` 的是文件、不带后缀的是子目录；顺序 = 导航树显示顺序。")
    return level


# --------------------------------------------------------------------------- #
# diffguard（相对 git 基线，检测「多行内容被压平」这种静默语义损坏）
# --------------------------------------------------------------------------- #
# 为什么需要它：把「反斜杠 + 换行」直接删掉（"合并行"）之后，文件**依然是合法 JSON**、
# `check` 十项全绿、`node --check` 也可能返回 0。本命令用精确、最长行、相似度三档
# 在提交前提示新发生的压平；三档仍受阈值、覆盖度和预算限制，不能替代完整人工复核。
#
# 判据为什么不能只看"续行符变少"：
#   · 合法地删掉一段多行 JS / 删一个控件，续行符**也会**净减少 —— 只看数量必然误报；
#   · 压平的稳定指纹是「原来好几行的内容挤进了同一行」。
#   精确拼接、最长行粗筛与相似度档分别覆盖原样压平、最长行暴增与压平同时改内容。
#   三者都不是唯一入口：任一命中即疑似，不能把某一种路径当成完整定义。
_FLAT_RATIO = 1.5      # 最长行至少变成原来的 1.5 倍
_FLAT_DELTA = 40       # 且绝对增量至少 40 字符（避免短行上比值虚高）

# 判据三（相似度档）的参数 —— 补的是「**压平的同时还把内容改了**」这一档：
#   判据一要求拼接结果与工作区该行**逐字相等**，改过内容就拼不出等式；
#   判据二只在"最长行暴增"时亮（改完仍不长 ⇒ 不亮）。
#   故第三档：把基线里**连续 ≥2 行**的去续行符拼接，与工作区该行比相似度，够像就判疑似。
#   ⛔ 必须 ≥2 行：1 行对 1 行的相似只是"改了内容"，不是压平。
#
# ⚠️ **长度门槛只许当性能优化，不许当"短行不可能压平"的判据**（本仓踩过的真缺陷）：
#   原实现给**单行**设 40 字符下限（`if len(ln) >= 40` / `if a_len >= 40`），注释还写着理由
#   「压平必然造长行」—— 那句是**错的**：三行短内容并成一行，合并后依然短（实测 18 字符）。
#   于是「短行 + 压平 + 同时改了内容」这一格**永久静默漏报**（默认与 `--strict` 都 rc=0）。
#   现改为两道**与行长无关**的闸：
#     ① 窗口**总长度**下限 `_SIM_MIN_TOTAL`（多行拼接后的总长，⛔ 不是单行长度）；
#     ② **逐行覆盖度** `_SIM_LINE_COV`：窗口里**每一行**都得有足够字符在工作区那一行里被对齐上。
#   ② 才是"短行 ratio 不稳"那个真问题的正解 —— 它直接问「这行内容到底进没进到那一行里去」：
#     · 真压平 ⇒ 每一行都被对齐上（覆盖率≈1）；
#     · 「只改了内容、结构没动」⇒ 工作区那行只等于窗口里的**第一行**，第二行覆盖率≈0 ⇒ 不报
#       （这类由调用方的**基线变更行**闸挡掉，这里是第二道保险）。
_SIM_MIN_TOTAL = 12    # 窗口（连续 ≥2 行去掉续行符后拼接）的**总长度**下限
_SIM_LINE_COV = 0.5    # 窗口内**每一行**至少要有这么大比例被对齐上（见上 ⚠️ ②）
_FLAT_SIM = 0.9        # 相似度阈值（difflib.SequenceMatcher.ratio）
_SIM_GATE = 0.5        # 3-gram Jaccard **松门**：只用来省掉昂贵比较（ratio ≥ 0.9 的对照远高于它）
_SIM_MAX_CMP = 50000   # 昂贵比较（SequenceMatcher）次数硬上限；触顶打 [note]，⛔ 不静默
_SIM_MAX_GATE = 400000 # 松门求交次数硬上限（同性质的有界手段：放开长度门槛后候选变多，得有兜底）；触顶同样打 [note]

# 精确/相似度两档被「只认新发生的合并」的闸挡下时的原因文案（供 `[note]` 用）：
#   unchanged ＝ 续行组**整组**本次未改（内容移动/复制或极短行拼接巧合）
#   partial   ＝ 续行组**仍有行本次未改**（只改组首/组尾或组内个别行，不是新压平）
#   existing  ＝ 命中位置是**基线里既有的同文本行**（本次没有新压出该行）
_SKIP_WHY = {
    "unchanged": "对应基线行**本次未改**（内容移动/复制或极短行拼接巧合）",
    "partial": "续行组**仍有行本次未改**（只改组内个别行，不是新压平）",
    "existing": "命中位置是**基线里既有的同文本行**（本次没有新压出该行）",
}


def _char_grams(s: str, k: int = 3) -> set:
    """字符串的 `k`-gram 集合（`len < k` 时退化成单元素集合）。"""
    if len(s) < k:
        return {s}
    return {s[i:i + k] for i in range(len(s) - k + 1)}


def _line_coverage(sm, segs) -> float:
    """窗口内**每一行**被匹配块覆盖的**最小**比例（0..1）。`segs` ＝ 每行在拼接串里的 `(起, 止)`。

    只数 `get_matching_blocks()` 的**真匹配段**（`size > 0`），不数 gap —— 于是"内容只是**顺序上**
    相似"不会被算成覆盖。空行（`n <= 0`）跳过，不参与取最小。
    """
    _blocks = [(a, a + sz) for a, _b, sz in sm.get_matching_blocks() if sz]
    worst = 1.0
    for s, e in segs:
        n = e - s
        if n <= 0:
            continue
        cov = 0
        for s2, e2 in _blocks:
            lo, hi = (s if s > s2 else s2), (e if e < e2 else e2)
            if hi > lo:
                cov += hi - lo
        r = cov / n
        if r < worst:
            worst = r
    return worst


def _diff_line_maps(head_text: str, wd_text: str) -> tuple:
    """返回 `(changed_head, new_wd)` 两个 1-based 行号集合（`difflib` **行级**比对，一次算完）。

    · `changed_head` ＝ **基线里被本次改动覆盖**的行号（`replace` / `delete` 的基线侧）——
      供精确/相似度两档判断"这组续行是不是本次新动过"；
    · `new_wd` ＝ **工作区里由 `insert` / `replace` 产出的行号**（"新行"）——
      ⭐ 命中位置必须在其中：命中若落在 `equal` 的工作区行，那只是**基线既有行**
      （「只改组首/组尾＋别处多出同文本」与「组内改一字但命中基线既有近似行」两类误报就是这么来的），
      不是本次新压平出来的行。

    `autojunk=False` 必须显式给 —— 行级列表里重复行很常见，默认 autojunk 会把高频行当垃圾跳过，
    于是"改过的行"漏判、闸失效。
    """
    hl = ANY_EOL_RE.split(head_text)
    wl = ANY_EOL_RE.split(wd_text)
    sm = difflib.SequenceMatcher(None, hl, wl, autojunk=False)
    changed: set = set()
    new_wd: set = set()
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag in ("replace", "delete"):
            changed.update(range(i1 + 1, i2 + 1))
        if tag in ("insert", "replace"):
            new_wd.update(range(j1 + 1, j2 + 1))
    return changed, new_wd


def _similar_merge_hits(head_text: str, wd_text: str, exact_hits=(),
                        changed_lines=None, new_wd=None):
    """判据三（相似度档）：基线里**连续 ≥2 行**被压成工作区一行、**但内容已改**（逐字不等）。

    返回 `(hits, n_cmp, capped)`：`hits` ＝ `[(起始行号, 结束行号, 工作区行号, 该行开头, 相似度)]`。

    为什么要这一档：判据一（`_merged_line_hits`）判的是"**原样**压平"（拼接与工作区该行逐字相等）；
    一旦压平时又顺手改了内容（补个分号、改个变量名），等式就拼不出来 —— 实测正是这一档**两头都不亮**。
    判据二要求"最长行显著变长"，被压的内容若本来不长、或文件里已有更长的行，也不亮。

    ⛔ **必须 ≥2 行**：单行对单行的相似属于"改了内容"，不是压平 —— 那类改动本就不该被 diffguard 拦。

    **与精确判据同权（同一组闸，口径一字不差）**：
      · 窗口内**每一行**都必须是基线变更行（`changed_lines`）—— 只要还有一行本次未改，该组就
        不是"新压平"（只改别处/组首组尾的既有组会在这里被挡下，不再借相似度档复活）；
      · **命中位置必须是工作区新行**（`new_wd`：`insert`/`replace` 产出的行）—— 命中的若是与基线
        某行 `equal` 的既有物理行，那只是**基线里本来就有的近似同文本行**（「组内只改一字、基线已有逐字同文本行」的窄误报），不是新合并。

    **有界**（⛔ 不做全对全）：
      · 只枚举"**以续行符结尾的行**"作起点、且只取**完整组**（组尾是不带续行符的行）—— 与判据一同一个几何；
      · 窗口**总长度**过 `_SIM_MIN_TOTAL` 才进比较（`_SIM_MIN_TOTAL` 是**多行拼接后的总长**，⛔ 不是单行长度）；
        工作区行按**长度分桶**（每 8 字符一桶），只对长度落在 `[0.75, 1.35]` 倍区间
        （ratio ≥ 0.9 的必要条件）的候选做比较；
      · ⭐ **两级闸**：先算 3-gram 集合的 Jaccard（`_SIM_GATE`，O(n)）作松门，过了才跑
        `SequenceMatcher.ratio()`（O(n·m) 那一步才是贵的：最大样本上单跑 ratio 就要 ~1ms/对）；
      · ⭐ **逐行覆盖闸**（`_SIM_LINE_COV`）：ratio 过线后还要问"窗口里**每一行**的内容到底进没进到
        那一行里去" —— 覆盖率不够就否决（这是"短行 ratio 不稳"的正解，见文件上方 ⚠️）；
      · 同一工作区行**只报最长的那一处**（首个命中即收，避免"同一组的不同起点"重复刷屏）；
      · **内容去重**：同一份内容的多行只留一行当代表（结论只取决于内容）—— 大文件里成片的重复
        结构行不再让候选数乘上重复倍数；
      · 总体昂贵比较次数有 `_SIM_MAX_CMP` 硬上限、松门求交次数有 `_SIM_MAX_GATE` 硬上限
        （任一触顶置 `capped`，由调用方打 `[note]`，⛔ 不静默）。⭐ `capped` 是**独立的预算/完成度状态**：
        它与"过滤后还剩几条命中"无关，调用方必须**无条件保存并报告**（触顶即"该文件没检查完"），
        ⛔ 不得因 `hits` 为空而丢弃 —— 丢了就会让没查完的文件被报成完整通过。

    与判据一**不重复报**：已在 `exact_hits` 里的（同 起始/结束/工作区行）跳过。
    """
    hl = ANY_EOL_RE.split(head_text)
    wl = ANY_EOL_RE.split(wd_text)
    if not hl or not wl:
        return [], 0, False

    # 工作区行按长度分桶：桶号 = 长度 // 8。⛔ 不再按单行长度筛掉短行（见文件上方 ⚠️）——
    #   短行正是要抓的那一格；省算力交给"总长下限 ＋ 长度区间 ＋ 两级闸 ＋ 硬上限"。
    #   仅排除**零长行**（空行当候选只会白跑 ratio）。
    # ⭐ **内容去重**（放开长度门槛后必须做的事）：ratio / 逐行覆盖**只取决于内容**，
    #   同一份内容的多行结论完全相同 ⇒ 只留最先出现的那一行当代表。
    #   实测收益：重复的 `    "text": "xxxx…"` 行去重后，每窗口候选数大幅收缩。
    bucket: dict = {}
    dups: dict = {}                           # 内容 → 该内容的全部行号（1-based，首行在首位）
    for k, ln in enumerate(wl, 1):
        if not ln:
            continue
        _seen = dups.get(ln)
        if _seen is not None:
            _seen.append(k)
            continue
        dups[ln] = [k]
        bucket.setdefault(len(ln) // 8, []).append(k)
    _wg: dict = {}                            # 工作区行的 3-gram 缓存（同一行会被多个窗口比到）
    _wgl: dict = {}                           # 同上：`len(3-gram 集合)` 缓存（粗筛要用，别反复算）

    def _wgrams(k):
        if k not in _wg:
            _wg[k] = _char_grams(wl[k - 1])
            _wgl[k] = len(_wg[k])
        return _wg[k]

    done = {(a, b, k) for a, b, k, _h in exact_hits}
    done_pairs = {(a, b) for a, b, _k in done}
    hits: list = []
    hit_k: set = set()
    n_cmp = 0
    n_gate = 0
    capped = False
    n = len(hl)
    max_w = max((len(ln) for ln in wl), default=0)
    for i in range(n - 1):
        if not hl[i].endswith("\\"):
            continue                          # 起点必须是续行（字符串内部的多行）
        acc = hl[i][:-1]
        segs = [(0, len(acc))]                # 每行在 `acc` 里的 `(起, 止)` —— 供逐行覆盖闸用
        for j in range(i + 1, n):
            _seg = hl[j][:-1] if hl[j].endswith("\\") else hl[j]
            _s0 = len(acc)
            acc = acc + _seg
            segs.append((_s0, _s0 + len(_seg)))
            if hl[j].endswith("\\"):
                # 组还没结束：太长就没必要再拼（只会更长）
                if len(acc) > max_w * 1.35:
                    break
                continue
            # 组结束 ⇒ 该起点**唯一**的候选窗口就是这一段（与判据一同一个几何，
            # ⛔ 不把"字符串后面的结构行"也拼进来 —— 那会造出永远不该成立的窗口）。
            # ⭐ 闸①（与精确判据同口径）：窗口内**每一行**都必须是基线变更行；任一未改 ⇒ 不是新压平。
            if changed_lines is not None and not all(
                    (ln + 1) in changed_lines for ln in range(i, j + 1)):
                break
            a_len = len(acc)
            if a_len >= _SIM_MIN_TOTAL and (i + 1, j + 1) not in done_pairs:
                _ga = None
                lo, hi = int(a_len * 0.75) // 8, int(a_len * 1.35) // 8 + 1
                for bno in range(lo, hi + 1):
                    for k in bucket.get(bno, ()):
                        if k in hit_k:
                            continue
                        wl_len = len(wl[k - 1])
                        if not (0.75 * a_len <= wl_len <= 1.35 * a_len):
                            continue
                        # ⭐ 闸②：命中位置必须是工作区**新行**（insert/replace 产出）——
                        #   落在 equal 行上只是"基线既有近似同文本行"（组内改一字、基线已有逐字同文本行），不是新压平。
                        if new_wd is not None and k not in new_wd:
                            continue
                        if _ga is None:
                            _ga = _char_grams(acc)
                        _gb = _wgrams(k)
                        n_gate += 1
                        if n_gate > _SIM_MAX_GATE:
                            capped = True
                            break
                        # 松门：`|∩| < 0.5·|∪|` ⇔ `3·|∩| < |a|+|b|`（代数等价，且省一次并集分配）
                        _ia = _ga.intersection(_gb)
                        if 3 * len(_ia) < len(_ga) + _wgl[k]:
                            continue          # 松门没过 ⇒ 省掉昂贵比较
                        n_cmp += 1
                        if n_cmp > _SIM_MAX_CMP:
                            capped = True
                            break
                        _sm = difflib.SequenceMatcher(None, acc, wl[k - 1],
                                                      autojunk=False)
                        r = _sm.ratio()
                        if r < _FLAT_SIM:
                            continue
                        # 逐行覆盖闸：窗口里每一行都得真进到这一行里去（见文件上方 ⚠️ ②）。
                        # ⚠️ 用同一个 `SequenceMatcher` 的匹配块，不另起一次比较（省一半）。
                        if _line_coverage(_sm, segs) < _SIM_LINE_COV:
                            continue
                        hits.append((i + 1, j + 1, k, wl[k - 1][:70], r))
                        hit_k.update(dups[wl[k - 1]])   # 同内容的行一并算已报（内容相同 ⇒ 结论相同）
                        break
                    if capped:
                        break
            break                             # 处理完这一段就该换下一个起点了
        if capped:
            break
    return hits, n_cmp, capped


def _merged_line_hits(head_text: str, wd_text: str, changed_lines=None,
                      skipped=None, new_wd=None) -> list:
    """精确判据：找出「基线里**连续多行**被拼成了工作区的某一行」的位置。

    这是"压平"的**定义本身** —— 压平就是删掉「续行符 + 换行」，
    于是基线里 `line_i\\` `line_{i+1}\\` … `line_j` 会原样变成工作区的一条物理行：
        工作区该行 == (line_i 去掉续行符) + (line_{i+1} 去掉续行符) + … + line_j

    返回 [(起始行号, 结束行号, 工作区行号, 该行开头), …]（行号均 1-based）。
    同一拼接文本在工作区出现**多处**时逐处返回（行号表存"文本→全部行号"），由调用方按
    `(起始, 结束, 工作区行)` 去重并做有界展示。

    为什么不能只用「最长行长度」当指纹（这是本函数存在的理由，实测两个漏报面）：
      · 被压平的内容若**短于文件里已有的最长行** ⇒ 最长行纹丝不动 ⇒ 完全看不见；
      · 压平增量 < 最长行 × 0.5 ⇒ 被 ratio 门槛吃掉。
    这两个漏报面的实测数字见 SKILL.md §2.6（这里只留结论，不拷贝第二份）。

    为什么不会误报「合法删减」与「单行改长」：
      · 起点必须是**以续行符结尾**的行（只有多行字符串内部的续行才长这样，
        JSON 结构行永远不会）；
      · 必须**至少跨过一条续行**（拼接 ≥2 行）才判；
      · 拼接结果必须与工作区的**某条物理行逐字相同** —— 删行会少内容、单行改长会多内容，
        两者都拼不出这条等式。

    三条「只认新发生的合并」的闸（缺一条就会把既有内容当新压平，或漏掉真压平）：
      ① `changed_lines` 给了时，续行组**每一行**都必须是基线变更行 —— 只要还有一行本次未改，
         该组就不是新压平（「只改组首/组尾＋别处多出同文本行」正是这一格）；
      ② `new_wd` 给了时，命中位置必须是工作区**新行**（`insert`/`replace` 产出的行）——
         命中落在 `equal` 行上只是基线里本来就有的同文本行，不是新合并（「只改组首/组尾」误报的另一半）；
         被这条挡下时只丢该位置，不丢整个组。
      ③ ⛔ **不再有「出现次数必须多于基线」这道闸**：真压平**同时删掉**基线里那处既有同文本行时，
         工作区出现次数与基线相同（「真压平＋删掉既有同文本行」漏报的根因）—— 是否新合并由 ①② 判定，不由计数判定。
    被闸掉的候选写进 `skipped`（若给了列表）：`(起始, 结束, 工作区行或 0, why)`，
    `why` ∈ `"unchanged"`（组内整组未改）/`"partial"`（组内只有部分行被改）/`"existing"`
    （命中位置全是既有行），由调用方打 `[note]` 说明原因，⛔ 不静默丢。
    """
    hl = ANY_EOL_RE.split(head_text)
    wl = ANY_EOL_RE.split(wd_text)
    if not hl or not wl:
        return []
    # ⭐ 行号表：文本 → **全部**行号（不是只留首个）—— 同一拼接在工作区出现多处时逐处报。
    #   raw / rstrip 两张表并存：命中判定允许用 `acc.rstrip()`（工作区该行可能带尾随空白），
    #   行号必须按**命中的那张表**取 ⇒ 行号恒为真实物理行，不会落哨兵 0。
    wpos: dict = {}
    wpos_r: dict = {}
    for k, l in enumerate(wl, 1):
        wpos.setdefault(l, []).append(k)
        wpos_r.setdefault(l.rstrip(), []).append(k)
    max_w = max((len(l) for l in wl), default=0)

    hits = []
    seen: set = set()
    n = len(hl)
    for i in range(n - 1, -1, -1):          # 倒序：便于"跳过已合并组"的剪枝
        if not hl[i].endswith("\\"):
            continue                        # 起点必须是续行（字符串内部）
        acc = hl[i][:-1]                    # 去掉续行符
        for j in range(i + 1, n):
            acc += hl[j][:-1] if hl[j].endswith("\\") else hl[j]
            if len(acc) > max_w:
                break                       # 工作区不可能有这么长的行
            if acc in wpos:                 # raw 命中 → raw 行号表
                want = wpos[acc]
            elif acc.rstrip() and acc.rstrip() in wpos_r:   # rstrip 命中（工作区该行带尾随空白）→ rstrip 表
                want = wpos_r[acc.rstrip()]
            else:
                want = None
            if want is not None:
                # 闸①：组内**每一行**都必须是本次改过的基线行（与相似度档同一口径）。
                if changed_lines is not None:
                    _hit_n = sum(1 for ln in range(i + 1, j + 2) if ln in changed_lines)
                    if _hit_n != j - i + 1:
                        if skipped is not None:
                            why = "unchanged" if _hit_n == 0 else "partial"
                            skipped.append((i + 1, j + 1, want[0], why))
                        break
                # 闸②：命中位置必须是工作区**新行**（insert/replace 产出），否则只是既有同文本行。
                if new_wd is not None:
                    want = [k for k in want if k in new_wd]
                    if not want:
                        if skipped is not None:
                            skipped.append((i + 1, j + 1, 0, "existing"))
                        break
                for k in want:              # 多位置：逐处返回，按 (起, 止, 工作区行) 去重
                    if (i + 1, j + 1, k) in seen:
                        continue
                    seen.add((i + 1, j + 1, k))
                    hits.append((i + 1, j + 1, k, acc[:70]))
                break
            if not hl[j].endswith("\\"):
                break                       # 组到头了（这一行没有续行符）
    return hits


def _norm_lf(text: str) -> str:
    """换行归一成 LF —— 只用于"两侧是否同一份内容"的比较。

    必须归一：git index 存 LF、工作区可能是 CRLF（`core.autocrlf`），
    不归一会把"仅仅换了行尾"误报成"内容变了"。
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _longest_line(text: str) -> tuple:
    """返回 (最长行的长度, 该行的 1-based 行号)。"""
    best, best_no = 0, 0
    for i, ln in enumerate(ANY_EOL_RE.split(text), 1):
        if len(ln) > best:
            best, best_no = len(ln), i
    return best, best_no


# ⭐ 同形面收口：`_cap_run` 的返回值 —— 只暴露调用点用到的四属性（`subprocess.run` 的最小替身）。
_Cap = collections.namedtuple("_Cap", ("returncode", "stdout", "stderr", "timed_out"))


def _cap_run(cmd, *, cwd=None, timeout=None, env=None, input=None, binary=False):
    """跑子进程：`stdout`/`stderr` 落**临时文件**（⛔ 不是管道）＋ `timeout` ⇒ **有界返回**。

    ⭐ 为什么弃 `capture_output=True`（本仓"同形面"病灶）：管道下**后代进程**可能一直持着写端
      ⇒ 收尾等 EOF **永不返回** —— 连 `timeout` 都卡在"等管道"那一步（对照实测：`capture_output`
      被阻塞时**不返回**）。改落临时文件后只等**直子**退出，后代持不持都不阻塞 ⇒ `timeout` 到即返回。
    ⭐ 超时 ⇒ `subprocess.run` 杀掉子进程、`timed_out=True`、`returncode=None`，并把原因**显式**
      写进 `.stderr` 开头（⛔ 不静默降级 —— 本仓判据：静默一律算缺陷）。
    ⚠️ `stdout`/`stderr` **两路分开**（⛔ 不合并）：合并会污染 `stdout` 上的判据
      （如 `stdout.strip() == "true"` 一类）。
    返回 `_Cap(returncode, stdout, stderr, timed_out)`：`binary=False` ⇒ 二者为 `str`
      （`utf-8` ＋ `errors="replace"` ＋ 通用换行，与 `text=True` **同口径**）；`binary=True` ⇒ `bytes`。
    """
    with tempfile.TemporaryFile() as _fo, tempfile.TemporaryFile() as _fe:
        _kw = {"cwd": cwd, "env": env, "stdout": _fo, "stderr": _fe, "timeout": timeout}
        if input is not None:      # `input` ⇒ `subprocess.run` 自会置 `stdin=PIPE`（此处别显式传 stdin）
            _kw["input"] = input.encode("utf-8") if isinstance(input, str) else input
        try:
            _rc, _to = subprocess.run(cmd, **_kw).returncode, False
        except subprocess.TimeoutExpired:
            _rc, _to = None, True
        _fo.seek(0)
        _out = _fo.read()
        _fe.seek(0)
        _err = _fe.read()
    if not binary:
        _out = _out.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        _err = _err.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    if _to:
        _m = "[TIMEOUT] 子进程超过 %ss 未退出，已终止" % timeout
        if binary:      # ⛔ binary 档 `_err` 仍为 bytes：超时提示也须编码成 bytes（str＋bytes ⇒ TypeError 崩块）
            _m = _m.encode("utf-8")
            _nl = b"\n"
        else:
            _nl = "\n"
        _err = (_m + _nl + _err) if _err else _m
    return _Cap(_rc, _out, _err, _to)


# ⭐ 超时哨兵：git 探针**超时**与**否定结果**（不在仓库 / rev 坏）在上层必须**可区分**。
#   ⚠️ 否则二者会被折成 `None`（`_git_prefix`）/ `False`（`_git_has_rev`），`cmd_diffguard`
#   据此把「超时」**误诊**成「不在 git 仓库里（或调不到 git）」/「基线 `HEAD` 不存在」。
#   修法只动**超时路径**：成功 / 否定路径的返回类型与取值**一字未动**（⛔ 不动对外判定面）。
_GIT_TIMEOUT = object()

# `_git_show_batch` 的 `why` 哨兵：把"必须报 `[FAIL]` 的基线不可用"从"跳过并说明"里分出来
#   （⛔ 内部哨兵，不是给用户看的文案；`cmd_diffguard` 见到它自行打印中文）。
#   `"BADREV"`      ＝ `--rev` 本身解析不了（用法错）。
#   `_GIT_REV_TIMEOUT` ＝ `git rev-parse` **超时**（⛔ 不是用法错，但同样"无法确认基线" ⇒ 保 rc=2）。
_GIT_REV_TIMEOUT = "GITREVTIMEOUT"

# 批量取内容的 `why` 哨兵：**批量超时／应答解析不了**时无法逐文件归因 ⇒ 走**显式降级**
#   （一次红灯 ＋ `k/N` ＋ 未处理清单 ＋ 重跑命令，rc=2）。⛔ 不许把它混进"缺对象"或"不在仓库"。
_BATCH_FAIL = "BATCHFAIL"


@functools.lru_cache(maxsize=None)
def _git_prefix(cwd: str):
    """返回 `cwd` **相对仓库根**的路径（仓库根处为 `""`）；不在仓库 / 调不到 git ⇒ `None`；
    **git 调用超时** ⇒ `_GIT_TIMEOUT`（与"不在仓库"可区分，⛔ 不再折成 `None`）。

    **为什么不让 Python 自己算相对路径**：`git rev-parse --show-toplevel` 给出的绝对
    路径与 `os.path.abspath` **不一定同源**。Windows 上 `TEMP` 常是 8.3 短名
    （`C:\\Users\\RUNNER~1\\…`），git 却把仓库根归一成长名 —— 前缀对不上时
    `os.path.relpath` 会算出 `..\\..\\XWL_SH~1\\…` 这种"绕行路径"。
    实测：那种路径以 `..` 开头，被 `cmd_diffguard` 当成"逃逸"**静默跳过**，
    于是 diffguard 整组断言在 `windows-latest` 上全挂（ubuntu 正常）。
    让 **git 自己报**相对路径之后，盘符 / 短名 / MSYS 风格 / 大小写全都不再相关。

    按 `cwd` 缓存：批量跑时同一目录的文件只起一次 git 进程。
    """
    try:
        p = _cap_run(["git", "rev-parse", "--show-prefix"], cwd=cwd,
                     timeout=30, binary=True)
    except (OSError, subprocess.SubprocessError):
        return None
    if p.timed_out:                 # ⭐ 超时 ≠ 不在仓库：哨兵上传，由调用方鉴别
        return _GIT_TIMEOUT
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8", "replace").strip()


@functools.lru_cache(maxsize=None)
def _git_has_rev(rev: str, cwd: str):
    """`rev` 在这个仓库里能否解析（`True` / `False`）；调不到 git / 不在仓库 ⇒ `False`；
    **git 调用超时** ⇒ `_GIT_TIMEOUT`（与"rev 坏"可区分，⛔ 不再折成 `False`）。

    按 `(rev, cwd)` 缓存：`diffguard` 会遍历整个目录，而 `rev` 对同一仓库是常量 ——
    不缓存的话每个文件都要多起一次 git 进程。
    """
    try:
        p = _cap_run(["git", "rev-parse", "--verify", "--quiet", rev],
                     cwd=cwd, timeout=30, binary=True)
    except (OSError, subprocess.SubprocessError):
        return False
    if p.timed_out:                 # ⭐ 超时 ≠ rev 不存在：哨兵上传，由调用方鉴别
        return _GIT_TIMEOUT
    return p.returncode == 0


def _git_show_batch(rev: str, rels: list, cwd: str, timeout: int = 60):
    """一次 `git cat-file --batch` 取**多个** `<rev>:<rel>` 的内容（N 次 spawn → 1 次）。

    `_git_show` 的批量形态：逐个文件起 `git show` 时，`rel` 每文件不同 ⇒ 缓存**无解**。
    本函数把 N 个 `<rev>:<rel>` 一次问完。

    ⭐ **只合并进程、不合并语义**：三个状态**逐文件**交回给调用方，本函数不下结论：
      · 命中 ⇒ `results[rel] = <bytes>`；
      · **该 rev 里没有这个文件** ⇒ `results[rel] = None`（新增文件？）；
      · 超时／解析不出 ⇒ `why` 非 `None`（调用方按**显式降级**处理，⛔ 不许混进上面两态）。
    ⚠️ **`--rev` 本身坏**（`BADREV`）与**不在仓库**这两态**不在这里判** —— 前者的判据是
      `_git_has_rev`（按 `(rev, cwd)` 缓存、不新增 spawn 面），后者的判据是 `_git_prefix`。
      本函数保持"只答内容问题"，调用方的 rc 语义（`BADREV`／超时 ⇒ rc=2）**一字未变**。

    返回 `(results: dict, why: str|None, done: int)`；`done` ＝ **已问完**的条数（超时降级报 `k/N` 用）。
    `why` 只有两种取值来源（都**不可**逐文件归因，故由调用方统一降级）：
      · `"超时（已终止）"` —— 批量请求超时；
      · `"输出不可解析（git 版本？）"` —— 应答头不是 `<oid> <type> <size>` / `<name> missing`。
    """
    if not rels:
        return {}, None, 0
    try:
        got = _cap_run(["git", "cat-file", "--batch"], cwd=cwd, timeout=timeout, binary=True,
                       input="".join("%s:%s\n" % (rev, r) for r in rels))
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, "调不到 git（%s）" % type(exc).__name__, 0
    data = got.stdout if isinstance(got.stdout, (bytes, bytearray)) else b""
    out: dict = {}
    pos = 0
    why = None
    for rel in rels:
        nl = data.find(b"\n", pos)
        if nl < 0:                      # 应答没读全（超时被杀 / git 提前退出）
            why = "超时（已终止）" if got.timed_out else "输出不可解析（git 版本？）"
            break
        head = bytes(data[pos:nl]).decode("utf-8", "replace")
        parts = head.split(" ")
        if len(parts) == 3 and parts[2].isdigit():
            size = int(parts[2])
            start = nl + 1
            end = start + size
            if end > len(data):         # 内容被截断
                why = "超时（已终止）" if got.timed_out else "输出不可解析（git 版本？）"
                break
            out[rel] = bytes(data[start:end])
            pos = end + 1               # 跳过内容后的那个换行
        elif head.endswith(" missing") or head.endswith(" ambiguous"):
            out[rel] = None
            pos = nl + 1
        else:
            why = "输出不可解析（git 版本？）"
            break
    return out, why, len(out)


def _expand_targets(targets: list) -> tuple:
    """把入参（文件或目录）摊平成 .xwl 文件清单。返回 (files, errors)。"""
    files: list[str] = []
    errors: list[str] = []
    for t in targets:
        if os.path.isdir(t):
            for dp, dn, fn in os.walk(t):
                dn[:] = [d for d in dn if d not in (".git", "__pycache__")]
                files.extend(os.path.join(dp, f) for f in sorted(fn) if f.endswith(".xwl"))
        elif os.path.isfile(t):
            files.append(t)
        else:
            errors.append(f"读不到 {t}")
    return files, errors


def cmd_diffguard(args) -> int:
    """相对 git 基线，检测工作区文件里**多行内容被压平**的迹象。

    它回答的是一个只有 git 才能回答的问题：「这份文件相对上次提交，有没有
    **悄悄把多行字符串挤成一行**」。这类改动**格式校验查不出**（压平后自洽），
    所以是 `check` 之外的一道独立防线（见 SKILL.md 2.3）。

    默认只告警（rc=0）；`--strict` 时才把"疑似压平"当成失败（rc=1），供 CI / pre-commit 用。
    """
    files, errors = _expand_targets(args.targets)
    if errors:
        for e in errors:
            print(f"[FAIL] {e}")
        return 2
    if not files:
        print(f"[FAIL] 没找到可检查的 .xwl（{len(args.targets)} 个入参里没有文件）")
        return 2

    # ⭐ **先把基线内容一次问完**，再进逐文件循环。
    #   逐文件起 `git show` 时 `rel` 每件不同 ⇒ 缓存无解；
    #   改成**按目录一次 `git cat-file --batch`**：同一目录下 N 个文件共用 **1 次**进程。
    #   ⚠️ 按 `cwd` 分组（不是全局一次）：入参可能跨目录／跨仓库，`cat-file` 只能在一个工作树里解析
    #     `<rev>:<rel>`；分组后仍是"每目录 1 次"，不会退化成每文件 1 次。
    #   ⚠️ **本阶段只取内容、不下结论、不打印任何行** ⇒ 逐文件的判定顺序与文案**逐字未变**。
    _meta: dict = {}
    _groups: dict = {}
    for _p in files:
        _ap = os.path.abspath(_p)
        _cw = os.path.dirname(_ap) or "."
        # 仓库内路径 = 「仓库根 → cwd」由 **git 自己**给出（带尾斜杠） + 文件名。
        # `basename` 只涉及同一个字符串，不可能算出 `..`；盘符/短名一概不相关。
        _pf = _git_prefix(_cw)
        _rel = (f"{_pf}{os.path.basename(_ap)}"
                if (_pf is not None and _pf is not _GIT_TIMEOUT) else "")
        _meta[_p] = (_cw, _pf, _rel)
        if _rel and not _rel.startswith(".."):     # 纯防御：rel 由 git 给出，正常不会含 ..
            _groups.setdefault(_cw, []).append(_rel)
    _got: dict = {}          # (cwd, rel) -> bytes | None（None ＝ 该 rev 里没有这个文件）
    _batch_bad: dict = {}    # cwd -> (why, done, total)
    for _cw, _rels in _groups.items():
        _r, _why, _done = _git_show_batch(args.rev, _rels, _cw)
        for _rel2, _val in _r.items():
            _got[(_cw, _rel2)] = _val
        if _why:
            _batch_bad[_cw] = (_why, _done, len(_rels))

    n_suspect = n_skip = n_clean = 0
    n_incomplete = 0        # 相似度档预算触顶 ⇒ 该文件**没检查完**（与"有没有命中"无关）
    for path in files:
        name = os.path.basename(path)
        try:
            wd_text, _bom = decode(path)
        except (OSError, UnicodeDecodeError) as exc:
            print(f"=== diffguard: {safe_relpath(path)}")
            print(f"  [note] 跳过：读不出 UTF-8 文本（{getattr(exc, 'strerror', None) or exc}）")
            n_skip += 1
            continue

        cwd, prefix, rel = _meta[path]
        if prefix is _GIT_TIMEOUT:      # ⭐ 超时 ≠ 不在仓库：显式诊断，⛔ 不当成"不是仓库"
            ok, head_bytes, why = False, None, "git 调用超时（已终止）"
        elif prefix is None:
            ok, head_bytes, why = False, None, "不在 git 仓库里（或调不到 git）"
        elif not rel or rel.startswith(".."):
            ok, head_bytes, why = False, None, "路径不在该仓库内"
        else:
            # `--rev` 是否存在：判据与逐文件版**同一处**（`_git_has_rev` 按 `(rev, cwd)` 缓存 ⇒
            # 同一目录只 1 次 spawn）⇒「`BADREV` 直接 rc=2」「rev 探针超时也 rc=2」**一字未变**。
            _has = _git_has_rev(args.rev, cwd)
            if _has is _GIT_TIMEOUT:
                ok, head_bytes, why = False, None, _GIT_REV_TIMEOUT
            elif not _has:
                ok, head_bytes, why = False, None, "BADREV"
            elif cwd in _batch_bad:
                ok, head_bytes, why = False, None, _BATCH_FAIL
            elif (cwd, rel) in _got:
                _val = _got[(cwd, rel)]
                if _val is None:
                    ok, head_bytes, why = False, None, f"在 `{args.rev}` 里没有这个文件（新增文件？）"
                else:
                    ok, head_bytes, why = True, _val, None
            else:
                ok, head_bytes, why = False, None, f"在 `{args.rev}` 里没有这个文件（新增文件？）"

        print(f"=== diffguard: {safe_relpath(path)}")
        if why == "BADREV":
            print(f"[FAIL] 基线 `{args.rev}` 不存在（或不是一个能解析的 revision）")
            return 2
        if why == _GIT_REV_TIMEOUT:      # ⭐ 超时 ≠ 基线不存在：文案说"超时"，但**仍 rc=2**（severity 未变）
            print(f"[FAIL] 调 git 校验基线超时（已终止） —— 无法确认基线 `{args.rev}` 是否存在")
            return 2
        if why == _BATCH_FAIL:
            # ⭐ 批量下**不可逐文件归因** ⇒ **显式降级**：一次红灯 ＋ `k/N` ＋ 未处理清单 ＋ 可粘贴重跑命令。
            #   ⛔ 不混进「缺对象」/「不在仓库」；⛔ 不做逐文件自动重跑（60 件最坏挂 1 小时）；`rc=2`。
            _why_b, _done_b, _tot_b = _batch_bad[cwd]
            _left = files[files.index(path):]
            print(f"[FAIL] 批量取基线内容{_why_b}：本目录已问完 {_done_b}/{_tot_b} 个 —— "
                  f"其余**无法逐文件归因**（⛔ 既不是「缺对象」也不是「不在仓库」）")
            print(f"        未处理文件（{len(_left)} 个）：")
            for _x in _left[:20]:
                print(f"          - {safe_relpath(_x)}")
            if len(_left) > 20:
                print(f"          …另有 {len(_left) - 20} 个（完整清单即本目录入参的展开结果）")
            print("        重跑：%s --rev %s%s"
                  % (cmd_hint("diffguard " + " ".join(quote_arg(_t) for _t in args.targets)),
                     quote_arg(args.rev),
                     " --strict" if args.strict else ""))
            return 2
        if not ok:
            print(f"  [note] 跳过：{why} —— 无法与基线 `{args.rev}` 比对")
            n_skip += 1
            print("  -> 跳过")
            continue

        try:
            head_text = head_bytes.decode("utf-8")
        except UnicodeDecodeError:
            print(f"  [note] 跳过：`{args.rev}` 里的版本不是 UTF-8")
            n_skip += 1
            print("  -> 跳过")
            continue

        if _norm_lf(head_text) == _norm_lf(wd_text):
            print("  [ok]   与基线逐字节一致（忽略行尾差异），无压平迹象")
            n_clean += 1
            print("  -> OK")
            continue

        c_head, c_wd = count_cont(head_text), count_cont(wd_text)
        m_head, _n1 = _longest_line(head_text)
        m_wd, line_no = _longest_line(wd_text)
        n_head = len(ANY_EOL_RE.split(head_text))
        n_wd = len(ANY_EOL_RE.split(wd_text))

        # ⭐ 基线变更行对齐（`difflib` 行级）：精确/相似度两档共用同一组"本次改动动过的基线行"，
        #    以及**工作区新行集**（命中位置必须落在其中）。
        changed, new_wd = _diff_line_maps(head_text, wd_text)
        # 判据一（精确，主判据）：基线里连续多行被拼成了工作区的某一行 —— "压平"的定义本身。
        #    只认**新发生的合并**：组内每一行须是本次改过的基线行、且命中位置须是工作区新行；
        #    被闸挡下的候选进 `skipped`，只在下面给 `[note]`，⛔ 不静默丢。
        skipped: list = []
        hits = _merged_line_hits(head_text, wd_text, changed, skipped, new_wd)
        # 净计数（续行符 / 行数）只作**说明**：它们同时反映"合法删减"，不能当否决条件 ——
        # 拿它当否决就会漏报「补偿式压平」（别处新增续行把净计数抵消掉的真压平）。
        pressed = (c_wd < c_head) or (n_wd < n_head)
        # 判据二（粗筛，补充）：续行符净减少 **且** 最长行显著变长。
        # 保留它是因为它能抓到"精确判据拼不出等式"的形态（例如压平**同时**还改了内容）；
        # 但它单独用会有两个漏报面（见 `_merged_line_hits` 注释），所以只当补充。
        grew = m_wd >= max(m_head * _FLAT_RATIO, m_head + _FLAT_DELTA)
        coarse = c_wd < c_head and grew
        # 判据三（相似度，补「压平**且**改了内容」）：与精确判据**同权** —— 同受基线变更行约束
        #    （窗口不涉及变更行就不是新压平），⛔ 不再以净计数为前置条件。
        sim_hits, sim_cmp, sim_capped = _similar_merge_hits(
            head_text, wd_text, hits, changed, new_wd)
        suspect = bool(hits) or coarse or bool(sim_hits)
        # ⭐ 预算状态**独立保存**：`sim_capped` ＝「该文件没检查完」，与"过滤后是否还有命中"无关。
        #   ⛔ 不得因 `hits` / `sim_hits` 为空而丢掉 —— 丢了就会让触顶的文件仍被报成完整通过。
        incomplete = bool(sim_capped)
        if incomplete:
            n_incomplete += 1
        _capped_note = (f"相似度档触及有界上限（松门求交 {_SIM_MAX_GATE} 次 / 昂贵比较 "
                        f"{_SIM_MAX_CMP} 次）⇒ 本文件**未完成**（可能还有未报的命中），不算完整通过")

        stat = (f"续行符 {c_head} → {c_wd}（{c_wd - c_head:+d}）| "
                f"最长行 {m_head} → {m_wd} 字符 | 行数 {n_head} → {n_wd}")
        if suspect:
            n_suspect += 1
            _whys = []
            if hits:
                _whys.append("精确命中")
            if sim_hits:
                _whys.append("相似度命中（压平＋内容被改）")
            if coarse and not hits and not sim_hits:
                _whys.append("粗筛命中")
            why = "、".join(_whys)
            print(f"  [warn] 疑似把多行内容压平（{why}）—— {stat}")
            for a, b, k, head70 in hits[:3]:
                print(f"         基线第 {a}–{b} 行（{b - a + 1} 行）被合并成工作区第 {k} 行："
                      f"{head70!r}")
            if len(hits) > 3:
                print(f"         （另有 {len(hits) - 3} 处精确命中）")
            for a, b, k, head70, ratio in sim_hits[:3]:
                print(f"         基线第 {a}–{b} 行（{b - a + 1} 行）被压成工作区第 {k} 行，"
                      f"**且内容不再逐字相同**（相似度 {ratio:.2f}）：{head70!r}")
            if len(sim_hits) > 3:
                print(f"         （另有 {len(sim_hits) - 3} 处相似度命中）")
            if incomplete:
                print(f"         [note] {_capped_note}")
            if not hits and not sim_hits:
                print(f"         第 {line_no} 行突然变长，开头是："
                      f"{wd_text.splitlines()[line_no - 1][:70]!r}")
            print("         这类改动**格式校验查不出**（压平后仍是合法 JSON）："
                  "`check` 会全绿、`node --check` 也可能返回 0，但字符串里的换行已经没了。")
            print(f"         复核：`git diff -w {safe_relpath(path)}`；确认误改后，"
                  "从确实存在的操作前副本或本批 before 快照恢复")
            print("  -> FAIL" if args.strict else "  -> OK（仅告警；加 `--strict` 可让它阻塞）")
        else:
            n_clean += 1
            print(f"  [ok]   与基线有差异，但无压平迹象 —— {stat}")
            if incomplete:
                print(f"  [note] {_capped_note}")
            if skipped:
                _why_txt = "；".join(
                    _SKIP_WHY[w] for w in _SKIP_WHY
                    if any(_s[3] == w for _s in skipped))
                _net = (f"续行符 {c_head}→{c_wd}、行数 {n_head}→{n_wd}"
                        + ("（至少一项减少）" if pressed else "（都没减少）"))
                print(f"  [note] 另有 {len(skipped)} 处「内容与基线相邻几行的拼接相同」，"
                      f"但{_why_txt} ⇒ 不计入告警（净计数只作说明：{_net}）")
            if c_wd < c_head and not grew:
                print("         续行符变少而最长行没变长 ⇒ 像是**正常删减**（删多行代码 / 删控件），"
                      "不是「把多行合并成一行」")
            print("  -> OK（未完成：相似度档预算触顶）" if incomplete else "  -> OK")

    _cnt = (f"疑似压平 {n_suspect} / 无迹象 {n_clean} / 跳过 {n_skip}"
            + (f" / 未完成 {n_incomplete}" if n_incomplete else ""))
    _complete = (n_suspect == 0 and n_incomplete == 0 and n_skip == 0)
    if n_suspect and args.strict:
        print(f"=== 结果: FAIL（{_cnt}）")
    elif n_incomplete:
        # 默认档 rc 仍为 0，但**不得**标完整 `ALL OK`（没查完 ≠ 通过）。
        print(f"=== 结果: 未完成（{_cnt}）—— "
              + ("`--strict` 下不能算通过" if args.strict
                 else "默认只告警（rc=0），但不能当成完整通过"))
    else:
        print(f"=== 结果: ALL OK（{'完整通过；' if _complete else ''}{_cnt}）")
    if n_suspect and not args.strict:
        print("> 有疑似压平项，但默认只告警（rc=0）。要让它阻塞请加 `--strict`。")
    if n_incomplete and not args.strict:
        print("> 有文件未检查完（相似度档预算触顶）：默认只告警（rc=0），但这不等于完整通过。")
    # 退出码优先级（`--strict` 下）：**可疑压平 1 > 未完成 2 > 跳过**；默认档：未完成仍 0。
    #   理由：可疑压平是"真的可能改坏了"；未完成是"没查完"（既不能算过、也不该冒充有问题）。
    if n_suspect and args.strict:
        return 1
    if args.strict and n_incomplete:
        return 2
    # 跳过不是"有问题"、也不是"没查完"：有可判定文件时 `--strict` 不因跳过而红
    #   （否则带新增文件的 CI 会永远红）；只有"一个文件都没比成"时才算前置条件不满足（rc=2）。
    if n_skip and args.strict and not (n_clean + n_suspect):
        print("[FAIL] --strict 下至少要有一个文件能比对：本次全部跳过（"
              f"{n_skip} 个），先把原因解决掉（git 仓库 / 基线里有该文件）")
        return 2
    if n_skip and args.strict:
        print(f"[note] 另有 {n_skip} 个文件无法比对（已跳过）—— "
              "`--strict` 下这不阻塞，但别把它们当成「已检查通过」")
    return 0


# --------------------------------------------------------------------------- #
# sqlrefs（SQL 文件：serverScript ↔ dataprovider 的引用检查）
# --------------------------------------------------------------------------- #
_HASH_RE = re.compile(r"\{#([^}]{1,64})#\}")
_PARAM_RE = re.compile(r"\{\?([^}]{1,64})\?\}")
_SQLREFS_BOUNDARY_NOTE = (
    "[note] 本检查仅作文件内静态供给集合核对；不证明供给调用必经执行、消费前时序、分支或"
    "跨 module 生命周期有效。"
)
# `request.setAttribute('名', …)` 的**本文件内静态集合**识别。
# 判据（四条，均由 `_scan_setattr_supply` 词法级落实）：①只认代码层调用（注释与字符串内容里的
# 伪调用不算）；②接收者须为 `request`（`foo.setAttribute`、裸 `setAttribute` 不算）；
# ③首参为字符串字面量才进入本文件集合，其余只算「可能提供」；④方法与括号之间允许空白。
_SETATTR_METHOD = "setAttribute"
# 框架内置变量前缀的**内置兜底**。有文件来源的那部分由 `builtin_prefixes()` 从
# `wb/system/var.json` 顶层键推导后并进来 —— **必须取并集**：
#   · 只认内置 ⇒ 工程若在 `var.json` 加自定义命名空间（如 `myapp.`），`{?myapp.x?}` 会被判成 miss（假阳）；
#   · 只取文件 ⇒ 实测 8 个工程里只有 7 个有 `var.json`，会在整整一个根上崩。
# `Str.` 来自框架类 `Str.java`（`Str.format(request, key)`），**没有**工程文件来源
# （`wb/script/locale/**` 与 `wb/system/language.json` 里没有任何 `Str.*` 形态的键）⇒ 只能内置。
_BUILTIN_PREFIX = ("sys.", "Str.")

# 「类型前缀」白名单 —— 权威来源是框架 `DbUtil.sqlTypes` 的 **36 个 JDBC 类型名**，大小写不敏感。
# ⚠️ 只有 `params` 用它剥前缀；`sqlrefs` **绝不使用** —— `{#…#}` 是框架变量、没有类型前缀这回事，
#    套上会把 `{#timestamp.x#}` 误剥。
# ⚠️ 不要混进 `wb/system/database/types.json` 里那 7 个 DDL 名字：`DATETIME` **不在** JDBC 表里，
#    误剥会把 `{?datetime.start?}` 改成 `start`，而框架 `getFieldType("datetime")` 返回 null、
#    仍按整名 `datetime.start` 取 ⇒ 两侧不一致。
_SQL_TYPE_NAMES = frozenset("""
    BIT TINYINT SMALLINT INTEGER BIGINT FLOAT REAL DOUBLE NUMERIC DECIMAL CHAR VARCHAR
    LONGVARCHAR DATE TIME TIMESTAMP BINARY VARBINARY LONGVARBINARY NULL OTHER JAVA_OBJECT
    DISTINCT STRUCT ARRAY BLOB CLOB REF DATALINK BOOLEAN ROWID NCHAR NVARCHAR LONGNVARCHAR
    NCLOB SQLXML
""".split())


def builtin_prefixes(start_file: str | None = None):
    """框架内置变量前缀白名单 = `wb/system/var.json` 顶层键推导 ∪ 内置兜底。

    返回 `(前缀元组, 读失败)`：`读失败 = (路径, 原因)` 或 `None`。
    `var.json` **三分**处理：
      · **未发现**（可选资源缺席）⇒ 不算失败，只退回内置兜底；
      · **合法字典**（含空字典）⇒ 顶层键并进白名单；
      · **存在但读不出／JSON 坏／顶层不是对象** ⇒ 记录失败（由调用方报告并计入"本次核对不完整"），
        ⛔ 不静默退回内置 —— 那会把"读不到"伪装成"没这个东西"。
    """
    pref = set(_BUILTIN_PREFIX)
    fail = None
    if start_file:
        vp = _find_upward(start_file, os.path.join("system", "var.json"))
        state, data, why = _read_optional_json(vp, "var.json")
        if state == "ok":
            if isinstance(data, dict):
                pref |= {"%s." % k for k in data if isinstance(k, str) and k}
            else:
                fail = (vp, "顶层不是对象（%s）" % type(data).__name__)
        elif state == "failed":
            fail = (vp, why)
    return tuple(sorted(pref)), fail


def strip_sql_type_prefix(name: str, provided) -> str:
    """`{?timestamp.endDate?}` → `endDate`（只在确定是类型前缀时才剥）。

    三条规则都是实测定的：
    ① **只按 36 个 JDBC 类型名剥** —— 不复刻框架源码里"纯数字也算类型"那条分支；
    ② **精确匹配优先**：原名已在 `provided` 里就**不剥**（工程里确实存在带点的参数名），
       否则会出现"剥前缀反而新增 miss"；
    ③ 大小写不敏感（框架是 `equalsIgnoreCase`）。
    """
    if "." not in name or name in provided:
        return name
    head, _sep, tail = name.partition(".")
    if tail and head.upper() in _SQL_TYPE_NAMES:
        return tail
    return name


def iter_nodes(obj):
    """产出 (type, configs, path) 三元组（**下钻 `configs`**）。

    ⚠️ **用途边界**：它会把 `configs` 里的**内联配置对象**也当成"节点"吐出来 ——
    那些对象**没有 `itemId` / `sql`**（实测全量 1070 个、可编辑字段 0 个），
    对 `patch` 的 `@itemId` 寻址来说它们是**幻影控件**。
    ⇒ 只在确实需要看 `configs` 内嵌套结构时使用（如 `sqlrefs`）；
    一切"控件"判断请用 `_iter_controls`（见其 docstring 的用途边界）。
    """
    def walk(o, path):
        if isinstance(o, dict):
            t = o.get("type")
            if isinstance(t, str):
                yield t, (o.get("configs") if isinstance(o.get("configs"), dict) else {}), path
            for k, v in o.items():
                yield from walk(v, path + [str(k)])
        elif isinstance(o, list):
            for i, v in enumerate(o):
                yield from walk(v, path + [i])

    yield from walk(obj, [])


def _scan_setattr_supply(js: str) -> tuple:
    """从一段 serverScript 里识别字面量 `request.setAttribute('名', …)` 的集合项。

    返回 `(proven, possible)` —— 两个 `set[str]` 形态的集合：
      · `proven`   —— 首参是**字符串字面量**的调用名字集合；
      · `possible` —— 首参**不是字面量**（运行时才定，如 `request.setAttribute(name, …)`）⇒ 只算
                     「可能提供」，**不加入已提供集合**、不抵消外部引用（序2 用户裁定口径）。

    识别规则（四条，见 `_SETATTR_METHOD` 上方注释）：
      ① **剥注释**：先 `strip_js_comments`，注释里的调用不算供给；
      ② **只在代码层**：字符串字面量**内容**里的 `request.setAttribute(...)` 是伪调用，不算
         （词法扫描时处于引号内的文本直接跳过，不做匹配）；
      ③ **限定接收者**：只认 `request` 这一个对象的 `.setAttribute(...)`（`foo.setAttribute`、
         裸 `setAttribute(...)` 都不算）；
      ④ **允许方法与括号间空白**：`request.setAttribute ('名',…)` 也算真实调用。

    ⚠️ 这是**本文件内**集合近似：只识别代码层字面量调用，不证明调用必经执行、消费前时序、
    分支或跨 module 生命周期有效（docstring 与实现同口径，见 `cmd_sqlrefs`）。
    """
    s = strip_js_comments(js)
    proven: set = set()
    possible: set = set()
    i, n = 0, len(s)
    # 接收者前缀的匹配串：`request` ＋ 可选空白 ＋ `.` ＋ 可选空白 ＋ `setAttribute` ＋ 可选空白 ＋ `(`
    _recv_re = re.compile(r"request\s*\.\s*" + _SETATTR_METHOD + r"\s*\(")
    while i < n:
        ch = s[i]
        # 跳过字符串字面量（单／双／反引号），其中的伪调用不识别；引号内转义按 `\\x` 两字符前进。
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < n:
                if s[i] == "\\":
                    i += 2
                    continue
                if s[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        m = _recv_re.match(s, i)
        if m:
            j = m.end()               # 指向 `(` 之后
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in ("'", '"'):
                # 首参是字面量 ⇒ proven（读到配对的收引号为止）
                q = s[j]
                k = j + 1
                buf = []
                while k < n:
                    if s[k] == "\\" and k + 1 < n:
                        buf.append(s[k + 1])
                        k += 2
                        continue
                    if s[k] == q:
                        break
                    buf.append(s[k])
                    k += 1
                if k < n:              # 收引号存在 ⇒ 是完整字面量
                    proven.add("".join(buf))
                    i = k + 1
                    continue
            # 首参不是字面量（变量／表达式）或字面量不完整 ⇒ 可能提供（名字未知）
            possible.add(True)
            i = m.end()
            continue
        i += 1
    return proven, possible


def cmd_sqlrefs(args) -> int:
    """按本文件内集合近似核对 SQL 引用与 serverScript 的字面量调用。

    - dataprovider.sql / totalSql 里的 `{#name#}` 只与**本文件各 module serverScript** 中字面量
      `request.setAttribute("name", …)` 的名字集合近似比对；这些调用不证明必经执行、先后、
      分支或跨 module 生命周期有效（`{#sys.*#}` / `{#Str.*#}` 是框架内置，不用提供）；
    - `{?name?}` 是绑定参数（由 Query 解析成 PreparedStatement 参数），只做清点；
    - **serverScript 里不允许出现 `{#…#}`**（ServerScript 会直接报错）。
    """
    try:
        text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2

    nodes = list(iter_nodes(obj))
    modules = [(c, p) for t, c, p in nodes if t == "module" and isinstance(c.get("serverScript"), str)]
    dprovs = [(c, p) for t, c, p in nodes if t == "dataprovider"]

    print(f"文件: {args.file}")
    print(f"  module(带 serverScript): {len(modules)}   dataprovider: {len(dprovs)}")

    problems: list[str] = []
    warnings: list[str] = []

    # serverScript 侧
    #   只把**代码层**、接收者为 `request`、首参为**字面量**的
    #   `request.setAttribute('名', …)` 收进本文件静态集合（`provided`）；首参非字面量的调用只算
    #   **可能提供**（`possible`），不进 `provided`、不抵消外部引用。注释／纯字符串里的伪调用、
    #   其他接收者的调用都**不算**供给。
    provided: set[str] = set()
    possible_supply = False
    for cfg, path in modules:
        ss = cfg["serverScript"]
        proven, possible = _scan_setattr_supply(ss)
        provided.update(proven)
        if possible:
            possible_supply = True
        # serverScript 里禁止 `{#…#}`：在**剥注释后的同一口径**上判，避免注释里写示例而误报。
        if "{" + "#" in strip_js_comments(ss):
            problems.append(
                "serverScript 里出现了 `{#…#}`（ServerScript 不支持该写法，"
                "应用 `app.get(param)`；见 controls.ServerScript 的报错原文）"
            )
        _shown = sorted(proven)
        if possible:
            _shown.append("（另有首参非字面量的 setAttribute 调用 ⇒ 仅「可能提供」）")
        print(f"  serverScript @ {'/'.join(str(x) for x in path)}: setAttribute {_shown or '（无）'}")

    # dataprovider 侧
    used: dict[str, int] = {}
    params: dict[str, int] = {}
    for cfg, path in dprovs:
        sqls = {k: cfg[k] for k in ("sql", "totalSql") if isinstance(cfg.get(k), str) and cfg.get(k).strip()}
        if not sqls:
            continue
        print(f"  dataprovider @ {'/'.join(str(x) for x in path)} (itemId={cfg.get('itemId')!r}):")
        for k, s in sqls.items():
            hs = _HASH_RE.findall(s)
            ps = _PARAM_RE.findall(s)
            for h in hs:
                used[h] = used.get(h, 0) + 1
            for p in ps:
                params[p] = params.get(p, 0) + 1
            print(f"    {k}: {len(s)} 字符, {{#…#}} {len(hs)} 处, {{?…?}} {len(ps)} 处")

    # 逐个判定 {#name#}
    # 内置前缀白名单**按本文件所在工程推导**（`wb/system/var.json` 顶层键 ∪ 内置），
    # 而不是拿硬编码的常量 —— 工程自定义命名空间也要认（见 `builtin_prefixes`）。
    # ⭐ 依赖读失败必须留缺口：`var.json` 存在却读不出/结构不合 ⇒ 本入口的「框架内置变量」判定不完整。
    prefixes, _pref_fail = builtin_prefixes(args.file)
    if _pref_fail is not None:
        print(f"  [FAIL] 读依赖失败：{_pref_fail[0]}（{_pref_fail[1]}）—— "
              "「框架内置变量」判定不完整（已按内置兜底继续，但本次核对**未完成**）")
    missing = []
    for name, cnt in sorted(used.items(), key=lambda kv: -kv[1]):
        if name in provided:
            # 输出保留既有稳定文案；其含义是本文件静态集合中命中了该名字，不是运行时证明。
            print(f"  [ok]   {{#{name}#}} × {cnt}  ← serverScript 已提供")
        elif name.startswith(prefixes):
            print(f"  [ok]   {{#{name}#}} × {cnt}  ← 框架内置变量")
        elif "." in name:
            # 带点疑似内置：保持原告警分支，**不升级为 missing**（序2 用户裁定：只修供给证据，
            # 不扩展原应要求供给的名称集合）。
            warnings.append(f"{{#{name}#}} × {cnt} 未在 serverScript 里设置，名字带点（疑似内置变量，请确认）")
        else:
            missing.append(f"{{#{name}#}} × {cnt} 在 dataprovider.sql 里使用，但 serverScript 没有 setAttribute(\"{name}\", …)")

    # 序2：可能供给只列提示、不抵消缺供给（本身不改 rc）。
    if possible_supply:
        warnings.append("serverScript 存在首参非字面量的 `request.setAttribute(…)` 调用 ⇒ 仅「可能提供」，"
                        "不计入已证明供给（不抵消任何引用）")

    for w in warnings:
        print(f"  [warn] {w}")
    for m in missing:
        print(f"  [FAIL] {m}")

    if params:
        top = ", ".join(f"{k}({v})" for k, v in sorted(params.items(), key=lambda kv: -kv[1])[:10])
        print(f"  [info] {{?param?}} 共 {len(params)} 个名字，Top: {top}")

    # 按**适用内容**判空（不是按引用数、也不是按数据库查询零行）。
    #   适用对象 = 非空的 dataprovider.sql / totalSql，或非空的 module.serverScript。
    has_target = bool(used) or bool(params) or any(
        isinstance(c.get("serverScript"), str) and c.get("serverScript").strip() for c, _p in modules
    ) or any(
        isinstance(c.get(k), str) and c.get(k).strip() for c, _p in dprovs for k in ("sql", "totalSql")
    )
    if not has_target:
        print("  [FAIL] 无适用检查内容（无 module.serverScript、也无非空 sql/totalSql）⇒ 无从检查")
        print("=== 结果: FAIL（无适用检查内容）")
        return 1

    if problems:
        # 序3：problems 必须**逐条**具体打印（不只汇总 FAIL）。
        for p in problems:
            print(f"  [FAIL] {p}")

    # 适用内容与可用诊断均已输出；在统一结果汇总前只提示一次。
    print(_SQLREFS_BOUNDARY_NOTE)

    if problems:
        print("=== 结果: FAIL")
        return 1
    if missing:
        print("=== 结果: FAIL")
        return 1
    # 依赖读失败（默认与 `--strict` 同为"不能检查完"⇒ 2）；已确认内容失败（problems/missing/无适用内容）
    #   的优先级更高，已在上面以 1 返回并已逐条列出读取失败。
    if _pref_fail is not None:
        print("=== 结果: FAIL（检查未完成：依赖读不出）")
        return 2
    print("=== 结果: OK" + ("（有警告）" if warnings else ""))
    return 0


# --------------------------------------------------------------------------- #
# params（页面 → SQL 的传参链路检查）
# --------------------------------------------------------------------------- #
# 页面把值送出去有**两条通路**（框架源码实测，完整规则见 references/sql-fragments.md）：
#   ① out    —— store.load({out: app.tbar}) / Wb.request({out: …}) / Wb.upload
#               容器内所有「取值控件」的值由框架自动整包送出，**不用枚举控件**。
#   ② params —— store.load({params:{名:值}}) / params: Wb.getValue(app.tbar)
#               显式写出「参数名 → 值」。
# 同名参数的合并优先级（框架源码实测，均为第二实参 config 覆盖第三实参 defaults）：
#   store.load ：调用时 params > out > store 自身配置的 params
#   Wb.request ：params > out
_OUT_KEY_RE = re.compile(r"\bout\s*:")
_PARAMS_KEY_RE = re.compile(r"\bparams\s*:")
_GETVALUE_RE = re.compile(r"Wb\.getValue\s*\(")
_CALL_EXPR_RE = re.compile(
    r"(?<![.\w$])((?:Wb\.(?:request|upload|open)|app\.[A-Za-z_$][\w$]*\."
    r"(?:load|reload))|[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*\.(?:load|reload))\s*\(")
_REGISTRY_NAME_FIELDS = ("normalName", "itemId")
# ⚠️ app-ref 正则**不在本段另立副本** —— 直接用 `js_refs_of` 侧共享的
#   `_APP_REF_BARE` / `_APP_REF_GET` / `_APP_REF_BRACKET`（同源化：三处复用同一批符号）。
#   曾因这里各存一份，导致 `app['名']` 在 `params` 下认不出、与 `itemids` 判定漂移。
_OBJ_KEY_RE = re.compile(r"([A-Za-z_$][\w$]*)\s*:")
_REQ_URL_RE = re.compile(r"url\s*:\s*['\"]([^'\"]*m\?xwl=[^'\"]*)['\"]")
# 有 getValue() 的控件 = 会被 out 收集的。权威来源是 wb/system/controls.json
# （general.type 以 `Ext.form.field.` 开头的那些）；这里是内置兜底名单。
_FIELD_FALLBACK = ("check", "combo", "date", "datetime", "displayfield", "file",
                   "hidden", "htmleditor", "number", "picker", "radio", "text",
                   "textarea", "time")
_SKIP_KEYS = {"out", "add", "callback", "scope", "success", "failure", "async",
              "url", "method", "bean", "params", "waitMsg", "timeout", "extraParams"}


def field_types(controls_path: str | None = None) -> tuple:
    """取值控件类型集合 = **注册表推导 ∪ 内置兜底**。

    ⚠️ **必须并集，只取注册表会出现「能找到注册表反而更不准」** —— 实测同一页面：
    有注册表 → 页面送出 5 个 / miss 40；用内置兜底 → 32 个 / miss 14。
    根因：那个工程把 `text` 注册成 `Ext.form.field.*` 之外的命名空间
    ⇒ 纯注册表推导会把**最高频的取值控件整类丢掉**，
    容器内 text 控件的 itemId 全部从 `provided` 消失 ⇒ 凭空多出假阳 miss。

    语义论证：这份清单回答的是"**某类型节点出现时算不算取值控件**"，
    而不是"该工程有没有这个控件" ⇒ 某类型不在页面里时清单有没有它对结论毫无影响
    ⇒ **union 无副作用**，而"更宽的清单"只会**少报** miss（安全方向）。
    """
    ids: set[str] = set(_FIELD_FALLBACK)
    rec = _registry_load(controls_path)
    if rec["state"] == "ok":
        reg = rec["data"]

        def walk(o):
            if isinstance(o, dict):
                g = o.get("general")
                if (isinstance(g, dict) and isinstance(g.get("type"), str)
                        and g["type"].startswith("Ext.form.field.")
                        and isinstance(o.get("id"), str)):
                    ids.add(o["id"])
                for v in o.values():
                    walk(v)
            elif isinstance(o, list):
                for v in o:
                    walk(v)

        walk(reg)
    return tuple(sorted(ids))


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


def _style_tokens(code):
    """Return significant tokens with source offsets and balanced group links."""
    tokens, links, stack = [], {}, []
    expression_operators = set(
        "+ - * / % ** & | ^ ~ < > <= >= << >> >>> == === != !== = ! ? : , ; ( [ { "
        "+= -= *= /= %= **= &= |= ^= <<= >>= >>>= && || ?? &&= ||= ??= => ...".split()
    )
    operators = sorted(expression_operators | {"++", "--"}, key=lambda token: (-len(token), token))
    alternatives = "|".join(re.escape(token) for token in operators)
    pattern = re.compile(r"\s+|//[^\n]*|/\*|[A-Za-z_$][\w$]*|\d+(?:\.\d+)?|" + alternatives + r"|.", re.S)

    def quoted(pos):
        delimiter = code[pos]
        pos += 1
        while pos < len(code):
            char = code[pos]
            if char == "\\":
                pos += 2
                continue
            if char == delimiter:
                return pos + 1
            if delimiter == "\x60" and code.startswith("${", pos):
                pos = template_expression(pos + 2)
                continue
            if delimiter != "\x60" and char in "\r\n":
                break
            pos += 1
        raise ValueError("unterminated literal")

    def template_expression(pos):
        depth = 1
        previous = "{"
        while pos < len(code):
            token, end = read(pos, previous)
            if token == "{":
                depth += 1
            elif token == "}":
                depth -= 1
                if depth == 0:
                    return end
            if token:
                previous = token
            pos = end
        raise ValueError("unterminated interpolation")

    regex_prefix = expression_operators | {
        "", "return", "throw", "case", "delete", "void", "typeof", "in", "instanceof",
        "new", "else", "do", "of", "yield", "await",
    }

    def read(pos, previous):
        m = pattern.match(code, pos)
        token, end = m[0], m.end()
        if token.isspace() or token.startswith("//"):
            return "", end
        if token == "/*":
            close = code.find("*/", end)
            if close < 0:
                raise ValueError("unterminated comment")
            return "", close + 2
        if token in ("'", '"', "\x60"):
            return "<literal>", quoted(pos)
        if token in ("/", "/=") and previous in regex_prefix:
            regex = re.match(r"/(?:\\.|\[(?:\\.|[^\\\]\r\n])*\]|[^/\\[\r\n])+/[a-z]*", code[pos:])
            if regex is None:
                raise ValueError("ambiguous slash")
            return "<literal>", pos + regex.end()
        if token in ("/", "/=") and previous in (")", "}"):
            raise ValueError("ambiguous slash")
        return token, end

    try:
        pos, previous = 0, ""
        while pos < len(code):
            token, end = read(pos, previous)
            if token:
                index = len(tokens)
                if token in ("(", "[", "{"):
                    stack.append((token, index))
                elif token in (")", "]", "}"):
                    if not stack or stack[-1][0] != {")": "(", "]": "[", "}": "{"}[token]:
                        return None
                    _, start = stack.pop()
                    links[start] = index
                tokens.append((token, pos, end))
                previous = token
            pos = end
    except (ValueError, RecursionError):
        return None
    return None if stack else (tokens, links)


_STYLE_SQL_CLAUSE = re.compile(r"\b(?:WHERE|JOIN|CASE|GROUP\s+BY|ORDER\s+BY|UNION)\b", re.I)
_STYLE_REPAIRS = {
    "single-line-multi-stmt": "将语句拆行",
    "compressed-line": "拆分压缩行",
    "single-line-complex-sql": "按 SQL 子句拆行",
    "braceless-if": "为分支添加花括号",
}


def _style_sql_clauses(code):
    clean = strip_sql_comments(code, block_spacing="space")
    keywords = re.sub(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|\{[#?].*?[#?]\}", " ", clean, flags=re.S)
    return keywords, {" ".join(m.upper().split()) for m in _STYLE_SQL_CLAUSE.findall(keywords)}


def _style_scope(words, links, start, end):
    while start < end:
        yield start
        start = links.get(start, start) + 1


def _style_tag_methods(words, links):
    if not words or words[0] != "{" or links.get(0) != len(words) - 1:
        return None
    end = len(words) - 1
    index, methods = 1, []
    while index < end:
        start = index
        if (index + 2 >= end or not re.fullmatch(r"[A-Za-z_$][\w$]*|\d+|<literal>", words[index])
                or words[index + 1] != ":"):
            return None
        value = index + 2
        if words[value:value + 2] == ["function", "("]:
            body = links[value + 1] + 1
            if words[body] != "{":
                return None
            methods.append((start, body, links[body]))
            index = links[body] + 1
        else:
            if words[value] in ("+", "-"):
                value += 1
            if value >= end:
                return None
            if value not in links and not re.fullmatch(r"[A-Za-z_$][\w$]*|\d+(?:\.\d+)?|<literal>", words[value]):
                return None
            index = links.get(value, value) + 1
        if index < end:
            if words[index] != ",":
                return None
            index += 1
    return methods


def style_scan_code(code, kind, *, first_line_inline=False):
    """Return line-local style findings and a flag for uncertain syntax."""
    findings = []
    lines = code.split("\n")

    def line(pos):
        return code.count("\n", 0, pos) + 1

    def add(rule, number, fingerprint, excerpt=None):
        findings.append(dict(rule=rule, line=number, excerpt=(lines[number - 1].strip() if excerpt is None else excerpt)[:80],
                             fp=" ".join(fingerprint.split())))

    if kind == "sql":
        body = strip_sql_comments(code, block_spacing="space").strip()
        keywords, clauses = _style_sql_clauses(body)
        if ("\n" not in body and len(body) >= 160 and clauses
                and re.search(r"\bSELECT\b.*\bFROM\b", keywords, re.I | re.S)):
            layout = strip_sql_comments(code, block_spacing="lines")
            real_sql = layout.lstrip()
            first_line = layout.count("\n", 0, len(layout) - len(real_sql)) + 1
            add("single-line-complex-sql", first_line, keywords, excerpt=real_sql.split("\n", 1)[0].strip())
        return findings, False

    parsed = _style_tokens(code)
    if parsed is None:
        return findings, True
    tokens, links = parsed
    words = [token for token, _, _ in tokens]
    if not words:
        return findings, False
    numbers = [line(start) for _, start, _ in tokens]

    def fragment(indices):
        return " ".join(code[tokens[i][1]:tokens[i][2]] for i in indices)

    if kind == "tag":
        methods = _style_tag_methods(words, links)
        if methods is None:
            return findings, True
        by_line = {}
        for start, body, end in methods:
            number = numbers[start]
            by_line[number] = by_line.get(number, 0) + 1
            nested, _ = style_scan_code(code[tokens[body][2]:tokens[end][1]], "client",
                                        first_line_inline=True)
            for finding in nested:
                finding["line"] += numbers[body] - 1
                findings.append(finding)
        for number, count in by_line.items():
            if count >= 2:
                add("single-line-multi-stmt", number, fragment(i for i, n in enumerate(numbers) if n == number))
        return findings, False

    scopes = [list(_style_scope(words, links, 0, len(words)))]
    scopes.extend(list(_style_scope(words, links, start + 1, end))
                  for start, end in links.items() if words[start] == "{")
    single = "\n" not in code.strip()
    compressed = False
    if single:
        for scope in scopes:
            semi = any(words[i] == ";" for i in scope[:-1])
            blocks = sum(words[i] == "{" and i > 0 and words[i - 1] in (")", "else", "try", "finally", "do")
                         for i in scope)
            bare_block = (words[0] == "{" and links[0] == len(words) - 1
                          and scope and scope[0] == 1 and any(words[i] == ";" for i in scope))
            if semi or blocks >= 2 or bare_block:
                add("single-line-multi-stmt", numbers[0], fragment(range(len(words))))
                compressed = True
                break
    else:
        by_line = {}
        for scope in scopes:
            for i in scope:
                if words[i] == ";":
                    by_line[numbers[i]] = by_line.get(numbers[i], 0) + 1
        for number, count in sorted(by_line.items()):
            if count >= 3 and len(lines[number - 1]) >= 160:
                add("compressed-line", number, fragment(i for i, n in enumerate(numbers) if n == number))

    for i, word in enumerate(words):
        if word not in ("if", "else") or (i and words[i - 1] == "."):
            continue
        after_else = i > 0 and words[i - 1] == "else"
        body = i + 1
        if body >= len(words) or words[body] == ":":
            continue
        if word == "if":
            if words[body] != "(":
                continue
            body = links[body] + 1
        if body >= len(words) or words[body] == "{" or (word == "else" and words[body] == "if"):
            continue
        stop = body
        for j in _style_scope(words, links, body, len(words)):
            if numbers[j] != numbers[body] or words[j] in ("}", "else"):
                break
            stop = links.get(j, j)
            if words[j] == ";":
                break
        if (kind == "client" and word == "if" and not after_else and not compressed
                and words[body] in ("return", "continue", "break")
                and (not first_line_inline or numbers[i] > 1)
                and (not i or numbers[i - 1] < numbers[i])
                and words[stop] == ";" and numbers[i] == numbers[stop]
                and (stop + 1 == len(words)
                     or (numbers[stop + 1] > numbers[stop] and words[stop + 1] != "else"))):
            continue
        start = i - 1 if after_else else i
        # Fingerprint the header and the full first body line, independent of the early-return test.
        body_end = body + 1
        while body_end < len(words) and numbers[body_end] == numbers[body]:
            body_end += 1
        add("braceless-if", numbers[i], fragment(range(start, body_end)))
    return findings, False


def style_collect_fields(obj, controls_path):
    registry = (_registry_configs(controls_path) or {}) if controls_path else {}
    fields = []
    owners = {(): obj}
    for node, typ, configs, path, *_ in _iter_controls(obj):
        owners[tuple(path)] = node
        js = {"renderer", "serverScript", "handler", "validator"} | registry.get(typ, {}).get("js", set())
        for name, value in configs.items():
            if not isinstance(value, str) or not value.strip():
                continue
            if name in ("sql", "totalSql"):
                cls = "sql"
            elif name in js:
                cls = "server" if name == "serverScript" else "client"
            else:
                continue
            fields.append(dict(node=node, path=tuple(path), relative=(), section="configs",
                               field=name, value=value, cls=cls))
    for path, name, value in _iter_events(obj):
        if not value.strip():
            continue
        root = tuple(path)
        while root not in owners:
            root = root[:-1]
        fields.append(dict(node=owners[root], path=tuple(path), relative=tuple(path[len(root):]),
                           section="events", field=name, value=value,
                           cls="tag" if name == "tagEvents" else "client"))
    return fields


def _style_snapshot(obj, controls_path):
    nodes = [(node, tuple(path), cfg.get("itemId")) for node, _, cfg, path, *_ in _iter_controls(obj)]
    if obj is not None and not any(not path for _, path, _ in nodes):
        nodes.insert(0, (obj, (), None))
    return nodes, style_collect_fields(obj, controls_path)


def _style_worsened(old, new, cls):
    if len(re.sub(r"\s", "", new)) - len(re.sub(r"\s", "", old)) >= 20:
        return True
    if cls == "sql":
        return bool(_style_sql_clauses(new)[1] - _style_sql_clauses(old)[1])

    def statements(code):
        parsed = _style_tokens(code)
        if parsed is None:
            return 0
        tokens, links = parsed
        words = [word for word, _, _ in tokens]
        count, start = 0, 0
        block_heads = {"{", "if", "for", "while", "switch", "try", "do", "function", "class"}
        for i in _style_scope(words, links, 0, len(words)):
            token = words[i]
            if token == ";":
                count += 1
                start = i + 1
            elif token == "{" and words[start] in block_heads:
                after = links[i] + 1
                continuation = {"else", "catch", "finally"}
                if words[start] == "do":
                    continuation = {"while"}
                if after == len(words) or words[after] not in continuation:
                    count += 1
                    start = after
        return count + (start < len(words))

    return statements(new) > statements(old)


def _style_gate(mode, obj, controls_path, baseline=None, pairing="identity", bad_events=()):
    from collections import Counter

    if mode is None:
        return 0, []
    if mode == "off":
        return 0, ["[note] style 已按 --style-check off 跳过"]
    if obj is None:
        return 0, []
    nodes, fields = _style_snapshot(obj, controls_path)
    old_nodes, old_fields = baseline or ([], [])
    old_ids = Counter(iid for _, _, iid in old_nodes if isinstance(iid, str) and iid)
    new_ids = Counter(iid for _, _, iid in nodes if isinstance(iid, str) and iid)
    by_id = {iid: id(node) for node, _, iid in old_nodes if isinstance(iid, str) and old_ids[iid] == 1}
    by_path = {path: id(node) for node, path, _ in old_nodes}
    old_identity = {id(node) for node, _, _ in old_nodes}
    previous = {(id(f["node"]), f["relative"], f["section"], f["field"]): f["value"] for f in old_fields}
    pairs = {}
    retained = {id(node) for node, _, _ in nodes}
    claimed = {by_id[iid] for _, _, iid in nodes
               if isinstance(iid, str) and new_ids[iid] == 1 and iid in by_id}
    for node, path, iid in nodes:
        key = id(node)
        unique = isinstance(iid, str) and new_ids[iid] == 1 and iid in by_id
        if pairing == "identity" and key in old_identity:
            pairs[key] = key, False
        elif unique and (pairing == "path" or by_id[iid] not in retained):
            pairs[key] = by_id[iid], pairing == "identity"
        elif pairing == "path" and by_path.get(path) not in claimed:
            pairs[key] = by_path.get(path), False

    lines, count = [], 0
    prefix = "[FAIL]" if mode == "error" else "[warn]"
    classes = {"client": "客户端 JS", "tag": "事件对象 JS", "server": "服务端 JS", "sql": "SQL"}
    for field in fields:
        section, name, cls, value = (field[k] for k in ("section", "field", "cls", "value"))
        if section == "events" and (field["path"], name) in bad_events:
            continue
        old_key, exact_only = pairs.get(id(field["node"]), (None, False))
        old = previous.get((old_key, field["relative"], section, name))
        if value == old:
            continue
        issues, _ = style_scan_code(value, cls)
        path = _fmt_keypath(list(field["path"]) + [section, name])
        configs = field["node"].get("configs") if isinstance(field["node"], dict) else None
        iid = configs.get("itemId") if isinstance(configs, dict) else None
        if isinstance(iid, str) and iid:
            path += f" (@{iid})"
        if old is not None and not exact_only and issues:
            before, _ = style_scan_code(old, cls)
            if (any(i["rule"] in ("single-line-multi-stmt", "single-line-complex-sql") for i in before)
                    and "\n" not in old.strip() and "\n" not in value.strip()):
                if not _style_worsened(old, value, cls):
                    lines.append(f"[note] style {path} 既有单行内容微调，建议拆行")
                    continue
            else:
                remaining = Counter((issue["rule"], issue["fp"]) for issue in before)
                added = []
                for issue in issues:
                    fingerprint = issue["rule"], issue["fp"]
                    if remaining[fingerprint]:
                        remaining[fingerprint] -= 1
                    else:
                        added.append(issue)
                if len(added) != len(issues):
                    lines.append(f"[note] style {path} 保留既有可读性问题")
                issues = added
        for issue in issues:
            rule = issue["rule"]
            lines.append(f'{prefix} style({rule}) {classes[cls]} {path} L{issue["line"]} '
                         f'{issue["excerpt"]} → {_STYLE_REPAIRS[rule]}')
            count += 1
    if count:
        hint = ("--style-check warn 降级为告警" if mode == "error"
                else "--style-check error 阻止违规")
        lines.append(f"{prefix} style 汇总：净新增 {count}，可用 {hint}")
    return int(mode == "error" and count > 0), lines





def strip_sql_comments(sql: str, *, block_spacing="") -> str:
    """去掉 SQL 的 `--` / `#` 行注释与 `/* */` 块注释（**引号内不动**）—— SQL 注释剥离用。

    `block_spacing="space"` 用空格分隔相邻 token，`"lines"` 额外保留块注释中的换行，供诊断定位。

    ⚠️ **为什么不能直接复用 `strip_js_comments`**（SQL 注释剥离验证实测）：
      `strip_js_comments` 是**面向 JS** 的剥离器 —— 它认 `//` 行注释，**不认** SQL 的 `--` 行注释；
      而 SQL 里的 `//` **不是**注释（可能是 `'jdbc:mysql://…'` 一类串里的 `//`）⇒ 口径不对。
      实测：对 `"select a -- {?x?}\\nfrom t"`，`strip_js_comments` **原样返回**（`{?x?}` 仍在）
      ⇒ 反例不通过 ⇒ **改设计**：SQL 侧走本函数（剥 `--` / `#`），JS 侧（`serverScript`）仍走
      `strip_js_comments`。
    ⚠️ 引号保护**保留**（正例）：`'http://h/a'` 一类串里的 `//` 不被误切。
    ⚠️ **`#` 是 MySQL 行注释**（本后端确为 MySQL）—— 从 `#` 到行尾整段剥除（引号内不动）。
      ⛔ **不剥会导致误报**：`# {?x?}` 一类被注释掉的引用会残留 `{?x?}` ⇒ 被 `find_sql_refs`
      当成真实引用计入。
    ⚠️ SQL 模板定界符保护：**`{#…#}` 是模板定界符、不是注释** ⇒ 遇 `{#` 先**整块保留**（跳到配对的 `#}`）、
      再走 `#` 行注释分支。⛔ 否则 `select {#cols#} … {?real?}` 同行里的 `{?real?}` 会被吞
      ⇒ `params` 假阴性（本条修的就是「同行 `{#…#}` 在 `{?…?}` **之前**」这一形态）。
    ⚠️ 本函数**自实现** `/* */` 块注释（SQL 标准块注释、**不嵌套**）——⛔ **不再委托
      `strip_js_comments`**：那是 **JS 口径**，会把 `//` 也当行注释切掉（SQL 里 `//` 不是注释）
      ⇒ 委托等于把 JS 语义偷带进 SQL、口径不纯。
    """
    out: list[str] = []
    i, n, quote = 0, len(sql), None
    while i < n:
        ch = sql[i]
        if quote:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(sql[i + 1])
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
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "{" and i + 1 < n and sql[i + 1] == "#":
            # SQL 模板定界符保护：平台 SQL ＝ MySQL **＋ `{#…#}` 模板语法** —— 此处 `#` 是**定界符、不是注释**
            #   ⇒ 整个 `{# … #}` **原样保留**。⛔ 不保护的话 `#` 会被当行注释、**吞掉同行其后的
            #   `{?名?}`** ⇒ `params` 假阴性（漏报绑定参数）。未闭合 `{#` ⇒ 余下原样（不吞）。
            _j = sql.find("#}", i + 2)
            if _j < 0:
                out.append(sql[i:])
                break
            out.append(sql[i:_j + 2])
            i = _j + 2
            continue
        if ch == "#":
            # MySQL `#` 行注释：从 `#` 到行尾（不含换行，换行保留 ⇒ 原样交给后续按行处理）。
            while i < n and sql[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            # SQL 标准块注释 `/* … */`（**不嵌套**）——自实现，与 JS 口径解耦。
            start = i
            i += 2
            while i + 1 < n and not (sql[i] == "*" and sql[i + 1] == "/"):
                i += 1
            i += 2
            if block_spacing:
                out.append(" ")
                if block_spacing == "lines":
                    out.append("\n" * sql.count("\n", start, i))
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def read_expr(js: str, i: int) -> str:
    """从 js[i] 起读一个表达式：括号配平，遇顶层 `,` / `}` 或收尾括号即停。"""
    depth = 0
    buf: list[str] = []
    while i < len(js):
        ch = js[i]
        if ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
            buf.append(ch)
        elif depth == 0 and ch in ",}":
            break
        else:
            buf.append(ch)
        i += 1
    return "".join(buf)


def obj_keys(inner: str) -> list[str]:
    """取对象字面量里的**顶层**键名（跳过字符串与嵌套层）。"""
    keys: list[str] = []
    i, depth, quote = 0, 0, None
    while i < len(inner):
        ch = inner[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in "'\"":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif depth == 0:
            m = _OBJ_KEY_RE.match(inner, i)
            if m:
                k = m.group(1)
                if k not in _SKIP_KEYS:
                    keys.append(k)
                i = m.end()
                continue
        i += 1
    return keys


def _extract_app_refs(expr: str, filtered: bool = True) -> list:
    """按可执行代码区提取 `app` 控件引用，保留出现顺序。

    字符串与模板字面量在匹配前按同长度空格掩码；因此普通字符串里的
    `app.X` 不产生引用，而 `app.get('X')` / `app['X']` 的调用起点仍可识别。
    """
    clean = strip_js_comments(expr)
    masked = _js_mask_strings(clean)
    names: list[str] = []
    for regex in (_APP_REF_BARE, _APP_REF_GET, _APP_REF_BRACKET):
        for match in regex.finditer(clean):
            if masked[match.start()] == " ":
                continue
            name = match.group(1)
            if regex is _APP_REF_BARE and name == "get":
                continue
            names.append(name)
    if filtered:
        names = [name for name in names if name not in _APP_REF_RESERVED]
    return names


def _app_refs_in(expr: str) -> list:
    """从一段 JS 表达式里取所有真实 `app` 容器引用（**与 `js_refs_of` 同源**）。

    `params` 侧不再自带正则副本 —— 复用 `js_refs_of` 用的同一批符号，保证
    「`params` 认定被引用的容器」与「`itemids` 认定被引用」对 `app['名']` 的判断一致。
    """
    return _extract_app_refs(expr, filtered=False)


def find_transfers(js: str, field_set) -> list[tuple]:
    """从一段 JS 里提取传参点。

    返回 [(通路, 容器 itemId 列表, 显式参数名列表, 原文片段)]，
    通路 ∈ {"out", "params=Wb.getValue", "params=对象"}。
    （无目标的兼容包装：丢弃 `find_transfers_with_target` 的第 5 元「请求目标」。）
    """
    return [(k, c, ks, raw) for (k, c, ks, raw, *_rest)
            in find_transfers_with_target(js, field_set)]


def _top_level_fields(js: str, span) -> list[tuple[str, str, int]]:
    """列出对象字面量 `span` 顶层的 `(键, 表达式, 键偏移)`，不进入嵌套对象或函数体。"""
    if not span:
        return []
    start, end = span
    fields: list[tuple[str, str, int]] = []
    depth = 0
    i = start + 1
    while i < end:
        ch = js[i]
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            while i < end:
                if js[i] == "\\":
                    i += 2
                    continue
                if js[i] == quote:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
        elif depth == 0:
            match = _OBJ_KEY_RE.match(js, i)
            if match:
                key = match.group(1)
                fields.append((key, read_expr(js, match.end()).strip(), match.start()))
                i = match.end()
                continue
        i += 1
    return fields


def _object_target(js: str, span) -> str | None:
    """从一个对象字面量顶层的 `url:` 取 `m?xwl=` 目标（去首尾空白；空目标返回 `None`）。"""
    for key, expr, _pos in _top_level_fields(js, span):
        if key != "url":
            continue
        if len(expr) < 2 or expr[0] not in ("'", '"') or expr[-1] != expr[0]:
            return None
        raw = expr[1:-1]
        if "m?xwl=" not in raw:
            return None
        target = raw.split("m?xwl=")[-1].split("&")[0].strip()
        return target or None
    return None


def _call_object_span(js: str, pos: int):
    """取静态调用 `pos`（`(` 之后）的第一个对象字面量实参 `(start, end)`。"""
    index = pos
    while index < len(js) and js[index] in " \t\r\n":
        index += 1
    if index >= len(js) or js[index] != "{":
        return None
    end = _matching_brace(js, index)
    return (index, end) if end is not None else None


def _js_call_kind(js: str, obj_start: int) -> tuple[str | None, str | None]:
    """取静态调用主体的形态与静态目标名；找不到调用主体时返回 ``(None, None)``。"""
    index = obj_start - 1
    while index >= 0 and js[index] in " \t\r\n":
        index -= 1
    if index >= 0 and js[index] == "(":
        index -= 1
        while index >= 0 and js[index] in " \t\r\n":
            index -= 1
    end = index + 1
    while index >= 0 and (js[index].isalnum() or js[index] in "_.$"):
        index -= 1
    chain = js[index + 1:end]
    parts = chain.split(".")
    if (len(parts) >= 4 and parts[-4] == "app" and parts[-2] == "store"
            and parts[-1] in ("load", "reload")):
        return ("grid." + parts[-1], parts[-3])
    if (len(parts) >= 3 and parts[-3] == "app"
            and parts[-1] in ("load", "reload")):
        return (parts[-1], parts[-2])
    if len(parts) >= 2 and parts[-2] == "Wb" and parts[-1] in ("request", "upload", "open"):
        return ("Wb." + parts[-1], None)
    return (None, None)


def _js_call_markers(js: str) -> list[tuple[int, str | None, str | None]]:
    """标记一段 JS 内每个静态调用点，供 ``out`` / ``params`` 按源码位置归请求。"""
    markers = []
    for match in _CALL_EXPR_RE.finditer(js):
        kind, owner = _js_call_kind(js, match.end())
        markers.append((match.end(), kind, owner))
    return markers


def find_transfers_with_target(js: str, field_set) -> list[tuple]:
    """同 `find_transfers`，但第 5 元起附**请求目标与静态调用位置**。

    返回 [(通路, 容器列表, 键列表, 原文, 目标键或 None, 接收者名或 None,
           传参点偏移, 调用形态, 字段位置, 动态 params, 静态调用身份, 调用对象是否写了 url)]。
    供给只从静态调用第一个对象实参的顶层字段解析；嵌套对象、回调体与嵌套函数体不附着外层。
    静态目标明确的空参调用仍产生独立身份，嵌套函数内的真实静态调用也独立列出。
    字符串/模板字面量里的调用标记只当数据，不产生请求身份或供给。
    """
    js = strip_js_comments(js)
    masked = _js_mask_strings(js)
    found: list[tuple] = []
    for marker_pos, call_kind, call_owner in _js_call_markers(js):
        if masked[marker_pos] == " ":
            continue  # 起点在字符串/模板字面量内：数据不是调用
        span = _call_object_span(js, marker_pos)
        if span is None:
            continue
        call_target = _object_target(js, span)
        has_url = any(key == "url" for key, _expr, _pos in _top_level_fields(js, span))
        ck_label = call_kind or "静态调用"
        call_identity = (span[0], ck_label, call_owner or None, call_target)
        rows = 0
        for field, expr, _pos in _top_level_fields(js, span):
            if field not in ("out", "params"):
                continue
            dynamic_params = field == "params" and not (
                _GETVALUE_RE.match(expr) or expr.startswith("{"))
            transfer_kind = field if field == "out" else (
                "params=Wb.getValue" if _GETVALUE_RE.match(expr) else
                ("params=对象" if expr.startswith("{") else "params=动态"))
            conts = (_app_refs_in(expr)
                     if field == "out" or _GETVALUE_RE.match(expr) else [])
            keys = obj_keys(expr[1:-1]) if transfer_kind == "params=对象" else []
            if not conts and not keys and not dynamic_params:
                continue
            found.append((transfer_kind, conts, keys, expr, call_target,
                          call_owner or None, span[0], call_kind, None,
                          dynamic_params, call_identity, has_url))
            rows += 1
        if not rows and (call_target is not None or call_owner is not None):
            found.append(("无传参", [], [], "", call_target, call_owner or None,
                          span[0], call_kind, None, False, call_identity, has_url))
    return found


def _matching_brace(js: str, open_pos: int) -> int | None:
    """从 `js[open_pos]`（须为 `{`）起配平括号，返回配对的闭合 `}` 偏移；不配平返回 ``None``。

    跳过字符串字面量里的括号；供"对象开 `{` 已知、只需找闭合 `}`"的场景（如空参调用建占位请求）。
    """
    if open_pos >= len(js) or js[open_pos] != "{":
        return None
    depth = 0
    i, n = open_pos, len(js)
    while i < n:
        ch = js[i]
        if ch in ("'", '"', "`"):
            q = ch
            i += 1
            while i < n:
                if js[i] == "\\":
                    i += 2
                    continue
                if js[i] == q:
                    i += 1
                    break
                i += 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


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


def _collect_name_islands(obj, container, field_set):
    """容器内所有「取值控件」的 itemId（`out:` 收集时它们就是参数名）。"""
    ids = []
    for t, cfg, _p in iter_nodes(container):
        if t in field_set and isinstance(cfg.get("itemId"), str):
            ids.append(cfg["itemId"])
    return ids


# --------------------------------------------------------------------------- #
# params · 直属 beforeload 的有效键
#
# 平台取证（seq2/平台语义.md，ext-all-debug.js SHA256
# 61634a4a…081d6e）：Store.load 先合并 store 静态 params，再以
# `fireEvent('beforeload', me, operation)` 传入当前 operation；事件后
# `proxy.read(operation)` 消费同一个 operation.params。Ext.apply 的第三参数
# defaults 先写、第二参数 config 后写覆盖。
#
# 本组函数只回答「事件后哪些键仍确定存在」，不判断值、业务合法性或请求是否
# 实际发出；条件、动态整体赋值、别名与未建语义的辅助函数一律不给确定键集合。
# --------------------------------------------------------------------------- #

def _js_mask_strings(js: str) -> str:
    """把 JS 字符串/模板字面量内容替换为空格（保持长度），供词法定位。"""
    out = list(js)
    i, n = 0, len(js)
    while i < n:
        ch = js[i]
        if ch not in ("'", '"', "`"):
            i += 1
            continue
        quote = ch
        out[i] = " "
        i += 1
        while i < n:
            if js[i] == "\\":
                out[i] = " "
                if i + 1 < n:
                    out[i + 1] = " "
                i += 2
                continue
            if js[i] == quote:
                out[i] = " "
                i += 1
                break
            if js[i] not in "\r\n":
                out[i] = " "
            i += 1
    return "".join(out)


def _matching_paren_back(text: str, close_pos: int) -> int | None:
    """从 `text[close_pos]`（须为 `)`）向前找配对 `(`；不配平返回 None。"""
    if close_pos < 0 or close_pos >= len(text) or text[close_pos] != ")":
        return None
    depth = 0
    for i in range(close_pos, -1, -1):
        ch = text[i]
        if ch == ")":
            depth += 1
        elif ch == "(":
            depth -= 1
            if depth == 0:
                return i
    return None


def _nested_function_bodies(masked: str) -> list[tuple[int, int]]:
    """列出未执行嵌套函数（含箭头函数）的函数体范围；IIFE 与整体包装函数除外。"""
    bodies: list[tuple[int, int]] = []
    first = len(masked) - len(masked.lstrip())
    wrapper = None
    _fn = re.match(r"function\s*([A-Za-z_$][\w$]*)?\s*\(", masked[first:])
    _anon_fn = _fn is not None and not _fn.group(1)
    if _anon_fn or re.match(r"\([^)]*\)\s*=>", masked[first:]):
        body = masked.find("{", first)
        if body >= 0:
            end = _matching_brace(masked, body)
            if end is not None and not masked[end + 1:].strip(" \t\r\n;"):
                wrapper = (body, end)

    for match in re.finditer(r"\bfunction\b", masked):
        body = masked.find("{", match.end())
        if body < 0:
            continue
        end = _matching_brace(masked, body)
        if end is None:
            continue
        if wrapper is not None and body == wrapper[0]:
            continue
        if _executed_iife(masked, end):
            continue  # 立即执行的函数体会执行，不按未执行嵌套函数处理
        bodies.append((body, end))

    for match in re.finditer(r"=>\s*\{", masked):
        body = masked.find("{", match.start())
        if body < 0:
            continue
        end = _matching_brace(masked, body)
        if end is None:
            continue
        if wrapper is not None and body == wrapper[0]:
            continue
        if _executed_iife(masked, end):
            continue
        bodies.append((body, end))
    return bodies


def _js_mask_nested_functions(masked: str) -> str:
    """屏蔽未执行的嵌套函数体；整个事件串本身就是函数表达式时保留其函数体。"""
    chars = list(masked)
    for body, end in _nested_function_bodies(masked):
        for k in range(body, end + 1):
            if chars[k] not in "\r\n":
                chars[k] = " "
    return "".join(chars)


def _nested_body_mutates_params(body: str) -> bool:
    """嵌套函数体是否可能出现对 operation.params 的改写（读取不算）。"""
    return bool(
        re.search(r"operation\s*\.\s*params\s*=(?!=|>)", body)
        or re.search(r"operation\s*\.\s*params\s*\.\s*[A-Za-z_$][\w$]*\s*"
                     r"(?:\+|-|\*|/|%|\|\||&&|\?\?)?=(?!=|>)", body)
        or re.search(r"operation\s*\.\s*params\s*\[\s*[^\]]+\]\s*"
                     r"(?:\+|-|\*|/|%|\|\||&&|\?\?)?=(?!=|>)", body)
        or re.search(r"(?:Wb|Ext)\.apply\s*\(\s*operation\s*\.\s*params\b", body)
        or re.search(r"\bdelete\s+operation\s*\.\s*params\b", body)
        or re.search(r"=\s*operation\s*\.\s*params\b(?!\s*[.\[])", body)
    )


def _nearest_open_brace(text: str, pos: int) -> int | None:
    depth = 0
    for i in range(pos - 1, -1, -1):
        ch = text[i]
        if ch == "}":
            depth += 1
        elif ch == "{":
            if depth == 0:
                return i
            depth -= 1
    return None


def _statement_condition(masked: str, pos: int) -> str | None:
    """返回包住 `pos` 的最近 `if/for/while/switch/catch/else` 条件文本。"""
    i = pos - 1
    while i >= 0 and masked[i] in " \t\r\n":
        i -= 1
    if i >= 0 and masked[i] == ")":
        open_pos = _matching_paren_back(masked, i)
        if open_pos is not None:
            pre = masked[:open_pos].rstrip()
            if re.search(r"\b(?:if|for|while|switch|catch)\s*$", pre):
                return masked[open_pos + 1:i].strip()

    block = _nearest_open_brace(masked, pos)
    if block is not None:
        pre = masked[:block].rstrip()
        if re.search(r"\belse\s*$", pre):
            return "else"
        if pre.endswith(")"):
            open_pos = _matching_paren_back(pre, len(pre) - 1)
            if open_pos is not None:
                head = pre[:open_pos].rstrip()
                if re.search(r"\b(?:if|for|while|switch|catch)\s*$", head):
                    return pre[open_pos + 1:-1].strip()

    start = max(masked.rfind(";", 0, pos), masked.rfind("{", 0, pos),
                masked.rfind("}", 0, pos))
    segment = masked[start + 1:pos].strip()
    match = re.match(r"^if\s*\((.*)\)\s*$", segment, re.S)
    if match:
        return match.group(1).strip()
    if re.match(r"^else\b", segment):
        return "else"
    return None


def _guard_never(condition: str | None) -> bool:
    """`operation.params` 在 beforeload 时已由 Store.load 置为 `{}`，假值守卫恒不执行。"""
    if not condition:
        return False
    compact = re.sub(r"\s+", "", condition)
    return compact in {
        "!operation.params",
        "operation.params==null",
        "operation.params===null",
        "operation.params==undefined",
        "operation.params===undefined",
    }


def _read_stmt_expr(js: str, i: int) -> str:
    """从 `js[i]` 读一个赋值右侧表达式：括号配平，遇顶层 `;` / `,` / `}` 停。"""
    depth = 0
    buf: list[str] = []
    while i < len(js):
        ch = js[i]
        if ch in "([{":
            depth += 1
            buf.append(ch)
        elif ch in ")]}":
            if depth == 0:
                break
            depth -= 1
            buf.append(ch)
        elif depth == 0 and ch in ";,":
            break
        else:
            buf.append(ch)
        i += 1
    return "".join(buf)


def _split_call_args(text: str, open_pos: int) -> tuple[list[str], int | None]:
    """拆分 `text[open_pos]`（须为 `(`）起的调用实参，返回 (实参文本, 闭合 `)` 偏移)。"""
    if open_pos < 0 or open_pos >= len(text) or text[open_pos] != "(":
        return [], None
    args: list[str] = []
    start = open_pos + 1
    depth = 0
    quote = None
    i = start
    while i < len(text):
        ch = text[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            if ch == ")" and depth == 0:
                args.append(text[start:i].strip())
                return args, i
            depth -= 1
        elif ch == "," and depth == 0:
            args.append(text[start:i].strip())
            start = i + 1
        i += 1
    return args, None


def _params_names(aliases=()) -> tuple:
    """possibly-aliased receiver names that refer to `operation`（`operation` 恒在）。"""
    return tuple(["operation"] + sorted(set(aliases) - {"operation"}))


def _params_ref_pattern(aliases=()) -> str:
    names = "|".join(re.escape(name) for name in _params_names(aliases))
    return r"(?<![.\w$])(?:%s)\s*\.\s*params\b" % names


def _is_params_ref(expr: str, aliases=()) -> bool:
    text = expr.strip().rstrip(";").strip()
    names = "|".join(re.escape(name) for name in _params_names(aliases))
    return re.fullmatch(r"(?<![.\w$])(?:%s)\s*\.\s*params" % names, text) is not None


def _collect_operation_aliases(masked: str) -> set[str]:
    """按源码顺序收集整对象接收者别名，支持括号右值与已知简单别名链。"""
    aliases: set[str] = set()
    pattern = (
        r"(?:(?:var|let|const)\s+)?(?<![.\w$])"
        r"([A-Za-z_$][\w$]*)\s*=\s*(\(*)\s*"
        r"([A-Za-z_$][\w$]*)\s*(\)*)\s*(?=[;,\n]|$)")
    for match in re.finditer(pattern, masked):
        name, opens, rhs, closes = match.groups()
        if len(opens) != len(closes) or name == rhs:
            continue
        if name != "operation":
            if rhs == "operation" or rhs in aliases:
                aliases.add(name)
            else:
                aliases.discard(name)
    return aliases


_RECEIVER_SCALAR_RE = re.compile(
    r"(?:true|false|null|undefined|NaN|[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
    r"(?:[eE][-+]?\d+)?)\Z")


def _strip_wrapping_parens(text: str) -> str:
    """去掉完整包住整个表达式的成对圆括号。"""
    text = text.strip()
    while len(text) >= 2 and text[0] == "(" and text[-1] == ")":
        depth = 0
        wrapped = False
        for index, char in enumerate(text):
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    wrapped = index == len(text) - 1
                    break
            if depth < 0:
                break
        if not wrapped:
            break
        text = text[1:-1].strip()
    return text


def _skip_rhs_leading_space(masked: str, start: int) -> int:
    """跳过赋值号后的空白（含换行，右值换行书写仍属同一表达式）。"""
    pos = start
    while pos < len(masked) and masked[pos] in " \t\r\n":
        pos += 1
    return pos


def _read_receiver_rhs(masked: str, start: int) -> int:
    """返回赋值右值在 `masked` 中的结束位置（深度 0 的逗号、分号或换行）。"""
    depth = 0
    index = start
    limit = len(masked)
    while index < limit:
        char = masked[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if depth == 0:
                break
            depth -= 1
        elif depth == 0 and char in ",;\n":
            break
        index += 1
    return index


def _classify_receiver_rhs(rhs: str, state: dict) -> str:
    """把右值判定为 operation 别名、明确独立对象或来源未知。"""
    text = _strip_wrapping_parens(rhs)
    if not text:
        return "independent"
    if text[0] in "'\"`":
        return "independent"
    if text[0] in "{[":
        return "independent"
    if _RECEIVER_SCALAR_RE.match(text):
        return "independent"
    if re.fullmatch(r"[A-Za-z_$][\w$]*", text):
        if text == "operation" or state.get(text) == "operation":
            return "operation"
        if state.get(text) == "independent":
            return "independent"
    return "unknown"


def _receiver_state_events(masked: str, code: str) -> list:
    """按源码顺序给出局部接收者状态：`operation` / `independent` / `unknown`。

    `masked` 用于定位声明与赋值，`code` 用于判定右值形态（字符串仍可见）。
    无初始化的声明只在名字尚未建立状态时记为未知，后续赋值按源码顺序覆盖。
    """
    raw: list = []
    declared_init_pos: set[int] = set()
    for decl in re.finditer(r"\b(?:var|let|const)\s+", masked):
        pos = decl.end()
        while pos < len(masked):
            name_match = re.match(r"([A-Za-z_$][\w$]*)", masked[pos:])
            if name_match is None:
                break
            name = name_match.group(1)
            name_pos = pos
            pos += len(name)
            while pos < len(masked) and masked[pos] in " \t":
                pos += 1
            if (pos < len(masked) and masked[pos] == "="
                    and masked[pos:pos + 2] not in ("==", "=>")):
                rhs_start = _skip_rhs_leading_space(masked, pos + 1)
                rhs_end = _read_receiver_rhs(masked, rhs_start)
                raw.append((name_pos, name, rhs_start, rhs_end))
                declared_init_pos.add(name_pos)
                pos = rhs_end
                while pos < len(masked) and masked[pos] in " \t":
                    pos += 1
            else:
                raw.append((name_pos, name, None, None))
            if pos < len(masked) and masked[pos] == ",":
                pos += 1
                while pos < len(masked) and masked[pos] in " \t":
                    pos += 1
                continue
            break
    for match in re.finditer(
            r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*=(?!=|>)", masked):
        if match.start() in declared_init_pos:
            continue
        name = match.group(1)
        if name == "operation":
            continue
        rhs_start = _skip_rhs_leading_space(masked, match.end())
        rhs_end = _read_receiver_rhs(masked, rhs_start)
        raw.append((match.start(), name, rhs_start, rhs_end))
    state: dict = {}
    timeline: list = []
    for pos, name, rhs_start, rhs_end in sorted(raw, key=lambda item: item[0]):
        if name == "operation":
            continue
        if rhs_start is None:
            state.setdefault(name, "unknown")
        else:
            state[name] = _classify_receiver_rhs(
                code[rhs_start:rhs_end], state)
        timeline.append((pos, name, state[name]))
    return timeline


def _receiver_state_at(timeline, name: str, pos: int) -> str | None:
    """返回 `pos` 之前最近一次赋给 `name` 的状态；从未局部赋值时为 None。"""
    current = None
    for event_pos, event_name, event_state in timeline:
        if event_pos >= pos:
            break
        if event_name == name:
            current = event_state
    return current


def _uncertain_params_writes(masked: str, code: str,
                             timeline) -> list[tuple[int, str, int]]:
    """未知来源局部接收者整体改写 params 的位置（点式/括号式）。"""
    found: list[tuple[int, str, int]] = []
    patterns = (
        r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\.\s*params\s*=(?!=|>)",
        r"(?<![.\w$])([A-Za-z_$][\w$]*)\s*\[\s*(['\"])params\2\s*\]\s*=(?!=|>)",
    )
    for pattern in patterns:
        for match in re.finditer(pattern, code):
            name = match.group(1)
            if masked[match.start()] == " ":
                continue
            if _receiver_state_at(timeline, name, match.start()) != "unknown":
                continue
            found.append((match.start(), name, match.end()))
    return sorted(set(found))


def _beforeload_status(present: set[str], unknown_keys: set[str],
                       residual_unknown: bool, key: str) -> str:
    if key in present:
        return "present"
    if key in unknown_keys or residual_unknown:
        return "unknown"
    return "absent"


def _beforeload_merge(base: tuple[set[str], set[str], bool],
                      branch: tuple[set[str], set[str], bool],
                      ) -> tuple[set[str], set[str], bool]:
    """合并“分支可能执行/不执行”两套逐键状态。"""
    base_present, base_unknown, base_residual = base
    branch_present, branch_unknown, branch_residual = branch
    present = set(base_present) & set(branch_present)
    unknown: set[str] = set()
    for key in (set(base_present) | set(branch_present)
                | set(base_unknown) | set(branch_unknown)):
        if key in present:
            continue
        if (_beforeload_status(base_present, base_unknown, base_residual, key)
                == "absent"
                and _beforeload_status(branch_present, branch_unknown,
                                       branch_residual, key) == "absent"):
            continue
        unknown.add(key)
    return present, unknown, bool(base_residual or branch_residual)


def _canon_params_brackets(code: str, aliases=()) -> str:
    """把 `operation['params']` / `op["params"]` 等长改写为 `operation.params` + 空格。"""
    names = "|".join(re.escape(name) for name in _params_names(aliases))
    pattern = re.compile(
        r"(?<![.\w$])((?:%s))\s*\[\s*(['\"])params\2\s*\]" % names)

    def _repl(match):
        base = match.group(1) + ".params"
        return base + " " * (len(match.group(0)) - len(base))

    return pattern.sub(_repl, code)


def _executed_iife(masked: str, body_end: int) -> bool:
    """函数体后直接 `(` 调用，或 `(function(){…})()` / `(()=>{…})()` 形态。"""
    tail = masked[body_end + 1:].lstrip(" \t\r\n")
    if tail.startswith("("):
        return True
    if tail.startswith(")"):
        return tail[1:].lstrip(" \t\r\n").startswith("(")
    return False


def _object_literal_keys(inner: str) -> list[str]:
    """对象字面量顶层键（支持标识符键与带引号键；跳过嵌套对象/数组/函数体）。"""
    keys: list[str] = []
    i, depth, quote = 0, 0, None
    while i < len(inner):
        ch = inner[i]
        if quote:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        prev = i - 1
        while prev >= 0 and inner[prev] in " \t\r\n":
            prev -= 1
        at_member_start = depth == 0 and (prev < 0 or inner[prev] in "{,")
        if at_member_start:
            quoted = re.match(r"(['\"])(.*?)\1\s*:", inner[i:], re.S)
            if quoted:
                keys.append(quoted.group(2))
                i += quoted.end()
                continue
            bare = re.match(r"([A-Za-z_$][\w$]*)\s*:", inner[i:])
            if bare:
                keys.append(bare.group(1))
                i += bare.end()
                continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        i += 1
    return keys


def _js_literal_keys(expr: str) -> set[str] | None:
    """对象字面量的顶层键集合；非纯字面量或含未知展开返回 None。"""
    text = expr.strip().rstrip(";").strip()
    if not text.startswith("{"):
        return None
    end = _matching_brace(text, 0)
    if end is None or text[end + 1:].strip():
        return None
    inner = text[1:end]
    if "..." in inner:
        return None
    if re.search(r"\[\s*[^\]]+\s*\]\s*:", inner):
        return None  # 计算键：键名不是静态字面量
    return set(_object_literal_keys(inner))


def _js_apply_result(expr: str, present: set[str],
                     aliases=()) -> tuple[set[str], bool] | None:
    """`Ext.apply/Wb.apply(...)` 的确定键集合与「旧键是否可能整体丢失」；非 apply 返回 None。

    apply 只写入 object：结果键集合是全部实参键的并集，实参里的未知对象只会追加
    未知键，不会删除已知键。只有结果对象本身不含 `operation.params` 时，旧键才可能
    在整体替换中丢失（此时未知实参才置 unknown）。
    """
    text = expr.strip().rstrip(";").strip()
    match = re.match(r"(?:Ext|Wb)\.apply\s*\(", text)
    if not match:
        return None
    open_pos = text.find("(", match.start())
    args, close_pos = _split_call_args(text, open_pos)
    if close_pos is None:
        return set(), True

    def _arg_keys(arg: str) -> tuple[set[str], bool]:
        literal = _js_literal_keys(arg)
        if literal is not None:
            return literal, False
        if _is_params_ref(arg, aliases):
            return set(present), False
        return set(), True

    if not args:
        return set(), True
    base, base_unknown = _arg_keys(args[0])
    keys = set(base)
    includes_old = _is_params_ref(args[0], aliases)
    has_unknown_arg = base_unknown
    for idx in (1, 2):
        if idx >= len(args):
            continue
        part, part_unknown = _arg_keys(args[idx])
        keys |= part
        has_unknown_arg = has_unknown_arg or part_unknown
        includes_old = includes_old or _is_params_ref(args[idx], aliases)
    if len(args) > 3:
        has_unknown_arg = True
    return keys, bool(has_unknown_arg and not includes_old)


def _eval_beforeload_rhs(rhs: str, present: set[str],
                         aliases=()) -> tuple[set[str], bool, str]:
    """整体赋值右侧的键集合与原因；未知时返回空集合 + unknown。"""
    literal = _js_literal_keys(rhs)
    if literal is not None:
        return set(literal), False, "整体替换 operation.params"
    if _is_params_ref(rhs, aliases):
        return set(present), False, "保留 operation.params 原键"
    if re.match(r"^%s\s*\|\|" % _params_ref_pattern(aliases), rhs):
        return set(present), False, "保留 operation.params 原键（假值回退不执行）"
    applied = _js_apply_result(rhs, present, aliases)
    if applied is not None:
        keys, unknown = applied
        return set(keys), unknown, "按 Ext.apply 方向合并 operation.params"
    return set(), True, "动态整体赋值 operation.params"


def _whole_object_use_mutates(masked: str, start: int, end: int) -> bool:
    """判断整对象 `operation.params` 是否被别名保存或传给未建语义的辅助函数。"""
    before = masked[:start].rstrip()
    after = masked[end:].lstrip()
    if not after:
        return False
    prev = before[-1:] if before else ""
    nxt = after[:1]
    if prev == "=" and nxt in ";,)":
        if len(before) >= 2 and before[-2] in "=!<>":
            return False
        return True
    if prev in "(," and nxt in "),;":
        match = re.search(r"([A-Za-z_$][\w$]*)\s*\($", before)
        if match and match.group(1) in {"if", "while", "switch", "for", "catch", "with"}:
            return False
        return True
    return False


def _covering_apply_call(masked: str, code: str, pos: int):
    """返回包住 `pos` 的最近 `Ext.apply/Wb.apply(...)`：`(起点, 实参, 闭合括号)`。"""
    last = None
    for cand in re.finditer(r"(?<![.\w$])(?:Ext|Wb)\.apply\s*\(", masked[:pos]):
        last = cand
    if last is None:
        return None
    open_pos = masked.find("(", last.start())
    args, close_pos = _split_call_args(code, open_pos)
    if close_pos is None or close_pos < pos:
        return None
    return last.start(), args, close_pos


def _beforeload_param_effect(js: str, initial: set[str]) -> tuple[set[str], set[str], bool, list[str]]:
    """按源码顺序计算直属 beforeload 后的逐键状态。

    返回 `(确定保留的键, 确定未核对的键, 其余键是否未知, 原因)`：
    不在前两项的键，第三项为假时是确定缺失，为真时是未核对。
    `initial` 是事件前由 store 静态 params、调用 params 与 out 已证明的键。
    """
    code = strip_js_comments(js or "")
    aliases = _collect_operation_aliases(_js_mask_strings(code))
    code = _canon_params_brackets(code, aliases)
    strings_masked = _js_mask_strings(code)
    nested_mutates = any(
        _nested_body_mutates_params(strings_masked[start:end + 1])
        for start, end in _nested_function_bodies(strings_masked))
    masked = _js_mask_nested_functions(strings_masked)
    timeline = _receiver_state_events(masked, _js_mask_nested_functions(code))
    present = set(initial)
    unknown_keys: set[str] = set()
    residual_unknown = False
    notes: list[str] = []
    skip_until = -1
    events: list[tuple[int, str, object]] = [
        (match.start(), "ref", match)
        for match in re.finditer(_params_ref_pattern(aliases), masked)
    ]
    events += [(pos, "uncertain", (name, rhs_start))
               for pos, name, rhs_start in _uncertain_params_writes(
                   masked, _js_mask_nested_functions(code), timeline)]
    events.sort(key=lambda item: item[0])

    for pos, kind, payload in events:
        if pos < skip_until:
            continue
        if kind == "uncertain":
            name, rhs_start = payload
            rhs = _read_stmt_expr(code, rhs_start).strip()
            present = set()
            unknown_keys = set()
            residual_unknown = True
            notes.append(
                "直属 beforeload 对未识别接收者 %s 整体改写 params，键集合未核对"
                % name)
            skip_until = rhs_start + len(rhs)
            continue
        match = payload
        receiver_match = re.match(
            r"([A-Za-z_$][\w$]*)\s*\.\s*params\b", masked[pos:])
        receiver = receiver_match.group(1) if receiver_match else "operation"
        if receiver != "operation":
            receiver_state = _receiver_state_at(timeline, receiver, pos)
            if receiver_state != "operation":
                if receiver_state == "unknown":
                    present = set()
                    unknown_keys = set()
                    residual_unknown = True
                    notes.append(
                        "直属 beforeload 出现未识别接收者 %s 的 params 引用，"
                        "键集合未核对" % receiver)
                continue
        rest = masked[match.end():]
        rest_code = code[match.end():]

        # delete operation.params.K / operation.params['K']：确定性移除
        if re.search(r"\bdelete\s*$", masked[:pos]):
            condition = _statement_condition(masked, pos)
            del_dot = re.match(r"\s*\.\s*([A-Za-z_$][\w$]*)", rest)
            del_bracket = re.match(r"\s*\[\s*(['\"])(.*?)\1\s*\]", rest_code, re.S)
            del_key = del_dot.group(1) if del_dot else (del_bracket.group(2) if del_bracket else None)
            if del_key is None:
                # 动态 delete 只能删除键，不能新增；已存在的键都可能被删。
                unknown_keys |= present
                present = set()
                notes.append("直属 beforeload 的动态 delete，键集合未核对")
            elif condition is not None and not _guard_never(condition):
                present, unknown_keys, residual_unknown = _beforeload_merge(
                    (present, unknown_keys, residual_unknown),
                    (present - {del_key}, unknown_keys - {del_key},
                     residual_unknown))
                notes.append("直属 beforeload 的条件删除固定键 %s，未核对" % del_key)
            else:
                present.discard(del_key)
                unknown_keys.discard(del_key)
                notes.append("直属 beforeload 删除固定键 %s" % del_key)
            semi = masked.find(";", match.end())
            skip_until = semi + 1 if semi >= 0 else len(masked)
            continue

        # 独立调用 Wb.apply(operation.params, ...) / Ext.apply(...)：
        # 只有第一实参是 params 时才原地合并；结果丢弃的 `Ext.apply({}, ...)` 不改键。
        covering = _covering_apply_call(masked, code, pos)
        if covering is not None:
            _call_start, args, close_pos = covering
            if close_pos is None:
                present = set()
                unknown_keys = set()
                residual_unknown = True
                notes.append("直属 beforeload 的 Ext.apply 调用不完整，键集合未核对")
                continue
            condition = _statement_condition(masked, pos)
            if condition is not None and _guard_never(condition):
                notes.append("直属 beforeload 的 !operation.params 守卫分支不执行")
            else:
                target_is_params = bool(args) and _is_params_ref(args[0], aliases)
                if target_is_params:
                    new_present = set(present)
                    unknown_arg = False
                    for idx in (1, 2):
                        if idx >= len(args):
                            continue
                        literal = _js_literal_keys(args[idx])
                        if literal is not None:
                            new_present |= literal
                        elif _is_params_ref(args[idx], aliases):
                            continue
                        else:
                            # apply 只追加/覆盖键，不删除已有键；未知实参追加的键未核对。
                            unknown_arg = True
                    applied = (new_present, unknown_keys - new_present,
                               residual_unknown or unknown_arg)
                    if condition is not None:
                        present, unknown_keys, residual_unknown = _beforeload_merge(
                            (present, unknown_keys, residual_unknown), applied)
                        notes.append("直属 beforeload 的条件 Ext.apply 合并，键集合未核对")
                    else:
                        present, unknown_keys, residual_unknown = applied
                        notes.append("直属 beforeload 按 Ext.apply 方向合并固定键")
                        if unknown_arg:
                            notes.append("直属 beforeload 的未知实参只追加未知键，已有键保留")
                else:
                    notes.append("直属 beforeload 的 Ext.apply 结果未写回 operation.params")
            skip_until = close_pos + 1
            continue

        # 整体赋值 operation.params = ...
        assign = re.match(r"\s*=(?!=|>)", rest)
        if assign:
            rhs_start = match.end() + assign.end()
            rhs = _read_stmt_expr(code, rhs_start).strip()
            condition = _statement_condition(masked, pos)
            if condition is not None and _guard_never(condition):
                notes.append("直属 beforeload 的 !operation.params 守卫分支不执行")
                skip_until = rhs_start + len(rhs)
                continue
            new_present, rhs_unknown, reason = _eval_beforeload_rhs(rhs, present, aliases)
            if reason.startswith("整体替换"):
                applied = (set(new_present), set(), False)
            elif reason.startswith("保留 operation.params 原键"):
                applied = (set(present), set(unknown_keys), residual_unknown)
            elif reason.startswith("按 Ext.apply"):
                applied = (set(new_present), set(unknown_keys) - set(new_present),
                           residual_unknown or rhs_unknown)
            else:
                applied = (set(), set(), True)
            if condition is not None:
                present, unknown_keys, residual_unknown = _beforeload_merge(
                    (present, unknown_keys, residual_unknown), applied)
                notes.append("直属 beforeload 的条件整体/动态赋值，键集合未核对")
            else:
                present, unknown_keys, residual_unknown = applied
                notes.append("直属 beforeload %s" % reason)
            skip_until = rhs_start + len(rhs)
            continue

        # 固定键：operation.params.K = ... / operation.params['K'] = ...
        dot_key = re.match(
            r"\s*\.\s*([A-Za-z_$][\w$]*)\s*(?:\+|-|\*|/|%|\|\||&&|\?\?)?=(?!=|>)", rest)
        if dot_key:
            key = dot_key.group(1)
            condition = _statement_condition(masked, pos)
            if condition is not None and _guard_never(condition):
                notes.append("直属 beforeload 的 !operation.params 守卫分支不执行")
            elif condition is not None:
                present, unknown_keys, residual_unknown = _beforeload_merge(
                    (present, unknown_keys, residual_unknown),
                    (present | {key}, unknown_keys - {key}, residual_unknown))
                notes.append("直属 beforeload 的条件固定键 %s，未核对" % key)
            else:
                present.add(key)
                unknown_keys.discard(key)
                notes.append("直属 beforeload 追加固定键 %s" % key)
            rhs_start = match.end() + dot_key.end()
            rhs = _read_stmt_expr(code, rhs_start).strip()
            skip_until = rhs_start + len(rhs)
            continue

        bracket_key = re.match(
            r"\s*\[\s*(['\"])(.*?)\1\s*\]\s*(?:\+|-|\*|/|%|\|\||&&|\?\?)?=(?!=|>)",
            rest_code, re.S)
        if bracket_key:
            key = bracket_key.group(2)
            condition = _statement_condition(masked, pos)
            if condition is not None and _guard_never(condition):
                notes.append("直属 beforeload 的 !operation.params 守卫分支不执行")
            elif condition is not None:
                present, unknown_keys, residual_unknown = _beforeload_merge(
                    (present, unknown_keys, residual_unknown),
                    (present | {key}, unknown_keys - {key}, residual_unknown))
                notes.append("直属 beforeload 的条件固定键 %s，未核对" % key)
            else:
                present.add(key)
                unknown_keys.discard(key)
                notes.append("直属 beforeload 追加固定键 %s" % key)
            rhs_start = match.end() + bracket_key.end()
            rhs = _read_stmt_expr(code, rhs_start).strip()
            skip_until = rhs_start + len(rhs)
            continue

        dynamic_key = re.match(r"\s*\[\s*[^'\"\]]+\s*\]\s*=(?!=|>)", rest)
        if dynamic_key:
            # 动态键赋值只能新增/覆盖键，不能删除已有键。
            residual_unknown = True
            notes.append("直属 beforeload 的动态键赋值，键集合未核对")
            rhs_start = match.end() + dynamic_key.end()
            rhs = _read_stmt_expr(code, rhs_start).strip()
            skip_until = rhs_start + len(rhs)
            continue

        compound = re.match(r"\s*(?:\+|-|\*|/|%|\|\||&&|\?\?)=(?!=|>)", rest)
        if compound:
            present = set()
            unknown_keys = set()
            residual_unknown = True
            notes.append("直属 beforeload 对 operation.params 的整体复合赋值，键集合未核对")
            continue

        if _whole_object_use_mutates(masked, pos, match.end()):
            present = set()
            unknown_keys = set()
            residual_unknown = True
            notes.append("直属 beforeload 将 operation.params 传给未建语义的辅助函数/别名，键集合未核对")

    # 去重但保持首次出现顺序
    seen: set[str] = set()
    unique_notes = [note for note in notes if not (note in seen or seen.add(note))]
    if nested_mutates:
        present = set()
        unknown_keys = set()
        residual_unknown = True
        unique_notes.append("直属 beforeload 的嵌套函数可能改写 operation.params，键集合未核对")
    return present, unknown_keys, residual_unknown, unique_notes


# --------------------------------------------------------------------------- #
# `params` 末尾的两段附加输出（只在开了 `--upstream` 时出现；默认关 ⇒ 不出现这两段，输出与冻结基线**逐字一致** —— 只对"无 miss 的页面"成立，有 miss 且未开 `--strict` 时 §4.2 的留痕规则本就多一行 `[note]`）
#   ① `[外部可传入]` —— 跨页反查：谁以 `m?xwl=` 打开本页、传了哪些键；
#   ② 载入侧“未纳入核对”汇总行 —— 永远是输出的最后一行。
# --------------------------------------------------------------------------- #
# 为什么 ① 的键**不**并进 `provided`：
#   同一页常被多处以**不同键**打开 —— “能被某个调用方传进来” ≠ “这页总是拿得到值”。
#   一旦并进 `provided`，`params` 的 miss 判定被**静默放松**、真缺参被掩盖。
# ⇒ 只做**独立分组**展示：不并进 `provided`、也不改 rc。
#
# 为什么 ② 也要挂在这里：本条要求“不开 `--upstream` 时输出与冻结基线**逐字一致**”，而它只对"无 miss 的页面"成立（有 miss 且未开 `--strict` 时，§4.2 的留痕规则本就多一行 `[note]`）；
#   汇总行只要**无条件**多打一行就破坏这条 ⇒ ② 与 ① **同进同出**（都在末尾、② 在最后）。
_WBOPEN_RE = re.compile(r"\bWb\.open\b")
_URL_KEY_RE = re.compile(r"\burl\s*:")


def _iter_js_strings(obj) -> list:
    """产出对象里全部 JS 文本（每个带 `configs` / `events` 的节点各出若干段）。"""
    out: list = []

    def _walk(o):
        if isinstance(o, dict):
            out.extend(_js_of(o))
            for v in o.values():
                _walk(v)
        elif isinstance(o, list):
            for v in o:
                _walk(v)

    _walk(obj)
    return out


def _page_ref_key(page_file: str, root: str) -> str:
    """本页的 `m?xwl=` 引用键：相对模块根、无扩展名、`/` 分隔、无前导斜杠。

    例：`<root>/agtesth/tstudent.xwl` → `agtesth/tstudent`。
    本页不在根内时退回文件名（去扩展名）。
    """
    try:
        rel = os.path.relpath(os.path.abspath(page_file), os.path.abspath(root))
    except ValueError:  # 跨盘符等 —— 退回文件名
        rel = os.path.basename(page_file)
    rel = rel.replace(os.sep, "/")
    if rel.lower().endswith(".xwl"):
        rel = rel[:-4]
    return rel.lstrip("/")


def _mxwl_target(url: str):
    """从 `m?xwl=xxx&yyy` 取**原样**目标 `xxx`（不做斜杠归一，与 `cmd_params` 主循环同口径）。

    不含 `m?xwl=` 返回 `None`。匹配本页引用键时调用方自行 `lstrip("/")`。
    """
    if "m?xwl=" not in url:
        return None
    return url.split("m?xwl=")[-1].split("&")[0]


def _classify_mxwl_target(tgt: str) -> str:
    """取数 url 完整性：对取数 url 目标键的分类：`placeholder` / `framework` / `dangling`。

    · `placeholder` —— **显式占位**（`<…>` 角括号 / `…` 省略号）：有意待定，**永不判红**；
    · `framework`   —— **框架端点**（首段 `common`）：平台自带、非业务载体；
    · `dangling`    —— 其余**具体键**：盘上若没这个文件 ⇒ **真·悬空**（整条取数链断掉）。
    ⭐ 依据（本仓「去项目化」守卫原文）：「`m?xwl=` 后面必须是占位符（`<…>` / `…`），只有框架端点 `common/` 例外」
    ⇒ 占位 / 框架端点**必须豁免**（否则批量页面对占位写法即大规模误判）。

    ⚠️ **`__MODULE__` 不在这里判**（把它与 `<…>`/`…` 一起折成 `placeholder` 会⇒ 永不判红）：
    它**有可解析的语义**（＝当前页所在模块目录），能解析到真实目录时就该被看见 ——
    故改走 `_resolve_module_placeholder()` 的**两段判**。本函数只留"没有可解析语义"的两类。

    ⚠️ **已知逃逸面**（⛔ 别宣称"占位都查干净了"）：`__MODULE__/x` 这类取数目标在多数执行上下文下
    **不指向真文件**（框架运行期才替换，且替换成什么取决于调用方）；工具只能按
    「**当且仅当**能解析到真实目录时才判悬空」处理，解析不到就退回显式占位。
    """
    if "…" in tgt or "..." in tgt or ("<" in tgt and ">" in tgt):
        return "placeholder"
    if tgt.replace("\\", "/").split("/")[0].lower() == "common":
        return "framework"
    return "dangling"


def _uses_module_placeholder(tgt: str) -> bool:
    """目标键里是否含 `__MODULE__` 段（含即走两段判，见 `_resolve_module_placeholder`）。"""
    return "__MODULE__" in tgt


def _resolve_module_placeholder(root, page_file, tgt, root_state):
    """`__MODULE__` 的**两段判** → `(state, fp, why)`。

    · `("resolved", fp, sub_dir)` —— 能把 `__MODULE__` 换成**真实目录**并据此定位到目标文件
      （`fp` 是否存在由调用方 `os.path.exists` 判：存在 ⇒ 正常载体；不存在 ⇒ **真悬空**，
      与普通 `m?xwl=` 同口径，`--strict` 下 `rc=1`）；
    · `("unresolved", None, why)` —— 解析不到 ⇒ 调用方按**显式占位**（`[note]`）处理，
      `why` 写明"为什么放过"（⛔ 不许只说"占位"不交代原因）。

    语义（本工具的建模，**保守**）：`__MODULE__` ＝ **当前页所在目录**（相对模块根）。
    故 `__MODULE__/x` ⇒ `<root>/<当前页目录>/x.xwl`。
    ⚠️ 这是**推断**、不是框架文档的承诺：真机上 `__MODULE__` 由运行期替换、可能指向调用方模块，
    ⛔ 所以只在"能解析到真实目录"时才敢下"悬空"的结论。

    起因（不这么做会漏什么）：若把 `__MODULE__` 与 `<…>`/`…` 一起折成 `placeholder` ⇒
    `__MODULE__/xxx` 这类目标指向一个**真实存在的模块目录下并不存在的文件**时，
    整条取数链断掉却**永不判红**（`--strict` 也放过）—— 那是个静默面。
    ⛔ 反过来也不行：无条件判悬空会在"没给模块根 / 根给错 / 页不在根下"时**批量冤枉**判红，
    所以必须分成两支、并把"解析不到"的原因打到输出里。

    解析失败的**五种**原因（都会原样回给调用方）：
      ① 没给 `--module-root`（或它不是目录）；② 给了但**不像**模块根（`_module_root_state` ≠ ok）；
      ③ 拿不到当前页路径 / 页不在模块根之下（`..`）；④ `__MODULE__` 不在首段、或其后没有子路径；
      ⑤ `__MODULE__` 之后的段本身是**显式占位**（`<…>`／`…`）⇒ 按占位放过（判据与 `_classify_mxwl_target` 同口径、
         永不判红）—— ⛔ 否则 `<abc>` 在 Windows 下因非法文件名字符**恒**判悬空、把"有意待定"确定性判红。
    """
    if not tgt.startswith("__MODULE__"):
        return "unresolved", None, "`__MODULE__` 不在**首段** ⇒ 无法按「当前页所在模块」定位"
    rest = tgt[len("__MODULE__"):].lstrip("/")
    if not rest:
        return "unresolved", None, "`__MODULE__` 之后没有子路径 ⇒ 定位不到具体文件"
    # `rest` 本身是**显式占位**（判据与 `_classify_mxwl_target` 逐字同口径，⛔ 别自创一套）⇒ 与整键占位同样放过。
    #   不判的话：`__MODULE__/<abc>` 会走到 `resolved`，而 Windows 下 `<`/`>` 是非法文件名字符 ⇒
    #   `os.path.exists` 恒 False ⇒ 必进 `dangling_targets` ⇒ `--strict` 把"有意待定"确定性判红。
    if "…" in rest or "..." in rest or ("<" in rest and ">" in rest):
        return "unresolved", None, (
            "`__MODULE__` 之后的 `%s` 是**显式占位**（`<…>`／`…`）⇒ 有意待定，按占位放过" % rest)
    if not root or not os.path.isdir(root):
        return "unresolved", None, "未定位模块根（没给 `--module-root`，或它不是一个目录）"
    if root_state != "ok":
        return "unresolved", None, "模块根不像模块根：%s" % root
    if not page_file:
        return "unresolved", None, "拿不到当前页路径 ⇒ 无法把 `__MODULE__` 换成它的目录"
    pdir = os.path.dirname(os.path.abspath(page_file))
    sub = os.path.relpath(pdir, os.path.abspath(root))
    if sub.startswith(".."):
        return "unresolved", None, "当前页不在模块根之下（%s）⇒ 无法替换" % pdir
    subdir = os.path.abspath(root) if sub == "." else os.path.join(os.path.abspath(root), sub)
    if not os.path.isdir(subdir):
        return "unresolved", None, "替换后的目录不存在：%s" % subdir
    return "resolved", os.path.join(subdir, rest.replace("/", os.sep) + ".xwl"), subdir


def _module_root_state(root) -> str:
    """模块根校验：`--module-root` 的状态 —— `"missing"`（未给 / 不存在）/ `"suspect"`（存在但**不像**模块根）/ `"ok"`。

    ⚠️ **只用于"避免谎报"**：`"suspect"` 时 `store.url` / `direct` 两处打「**未核对**」＋原因，
    ⛔ **不进取数 url 完整性分类**（否则把"根给错"误报成"载体悬空"⇒ `--strict` 下冤枉判红）。
    判据（**保守**）：目录名为 `modules`，**或**浅层（≤300 个条目）能找到 ≥1 个 `.xwl`。
    ⚠️ 本函数返回 `"missing"` 的两支**在 `params` 路径上不可达**（如实拆分；原「既有实现已覆盖」
      的表述不实 —— `elif not root:` 只覆盖「**没给**」、不覆盖「**给了但路径不可用**」）：
        · **未给**（`root is None`）⇒ 由 `cmd_params` 的 `if not root:` 分支接走（⇒「未定位模块根」）；
        · **给了但不可用**（非目录）⇒ 由 `cmd_params` 开头的**用法错守卫**接走（⇒ `rc=2`）。
      ⟹ `"missing"` 只对**直接调用本函数**可达；⛔ 两个 `return "missing"` 分支**保留**、⛔ 不改行为。
    """
    if not root or not os.path.isdir(root):
        return "missing"
    if os.path.basename(os.path.normpath(root)).lower() == "modules":
        return "ok"
    seen = 0
    for _dp, _dn, _fns in os.walk(root):
        for _f in _fns:
            seen += 1
            if _f.endswith(".xwl"):
                return "ok"
            if seen >= 300:
                return "suspect"
    return "suspect"


def _emit_mxwl_target_notes(args, dangling_targets, placeholder_targets, module_placeholder_notes=None) -> None:
    """取数 url 完整性判失败形态（`--strict` 下才出）：真·悬空取数 url **单列为失败项**。

    · `[warn]` —— 真·悬空取数 url（载体文件不存在）⇒ ⭐ **`--strict` 下判失败（rc=1）**；
      ⚠️ `__MODULE__` **能解析到真实目录**但目标文件不在 ⇒ 也走这一支（与普通 `m?xwl=` 同口径），
      **除非该段（`__MODULE__` 之后的段）本身是显式占位** ⇒ 那样按下一句的 `[note]` 放过、⛔ 不进本支；
    · `[note]` —— 显式占位（`<…>` / `…`），**永不判红**；
    · `[note]`（另一句）—— `__MODULE__` **未落到具体载体**（目录解析不到，**或**其后是显式占位）
      ⇒ 按**显式占位**处理，并逐条写出"为什么放过"（`module_placeholder_notes`：`(目标, 原因)`）。
      起因：只写"占位"而不交代原因，会让读者以为工具"验过了"，实际是"没敢判"。
    ⚠️ 本函数只负责**打印**；把 rc 抬到 1 的是两个出口（末行 ＋ 早返各一处）——
      两个 `return` 路径都调本函数 ⇒ 信号不因分支漏掉（⛔ 但 rc 必须在**出口**处理）。
    """
    if not getattr(args, "strict", False):
        return
    if dangling_targets:
        print("\n  [warn] 取数 url 的载体不存在：%d 处（整条取数链断掉）：%s"
              % (len(dangling_targets), ", ".join(sorted(set(dangling_targets)))))
        print("         ⚠️ `--strict` 下**判失败**（rc=1）；不加 `--strict` 时**本行不打印**（该项只在 `--strict` 下检查），rc 也不变。")
    if placeholder_targets:
        print("\n  [note] 取数 url 为显式占位：%d 处（`<…>` / `…`，有意待定）"
              "⇒ 只提示、**永不判红**：%s"
              % (len(placeholder_targets), ", ".join(sorted(set(placeholder_targets)))))
    if module_placeholder_notes:
        print("\n  [note] 取数 url 为显式占位：%d 处 `__MODULE__` **未落到具体载体 ⇒ 按显式占位处理**"
              "（不是「验过了」，是「没敢判」）：" % len(module_placeholder_notes))
        for _t, _why in module_placeholder_notes:
            print("         · %s —— %s" % (_t, _why))
        print("         ⚠️ 已知逃逸面：`__MODULE__` 在多数执行上下文下由框架运行期替换、不指向真文件；"
              "工具只在**能解析到真实目录**时才判悬空。")


def _is_sql_carrier(obj) -> bool:
    """判定文件是否为 **SQL 载体**（`new --kind sql` 骨架形态）。

    判据（**结构**，与 `cmd_sqlrefs` 同源）：**顶层** `children` 里的**根 `module`**，其**直接子节点**里
    有 `dataprovider`，且**不含** `store` / `grid`（页面/网格的标志）。
    页面即便内嵌网格，其 `dataprovider` 也挂在**网格子树**里、**不是根 `module` 的直接子**；载体的根 `module`
    则**直接**托着 `dataprovider`、且**无** store/grid（见 `skeleton_sql`）。⛔ 不靠路径名 / 引用方判 ——
    载体可能是**孤儿**（无引用可依）。
    ⚠️ **只看顶层、不再全树递归**：递归到子树里的**任意** `module` ⇒ 会把"网格里嵌套的 `module`
       及其子 `dataprovider`"误判成载体（页面**假阳性**、进而把普通页面的 `--upstream` 文案错判成载体口径）
       ⇒ 收窄为**根 `module`**。
    ⚠️ 直接走节点结构（`type` / `children` 在节点层），**不用 `iter_nodes`** —— 后者吐的是 `configs`、没有 `children`。
    """
    if not isinstance(obj, dict):
        return False
    for node in obj.get("children") or []:
        if not isinstance(node, dict) or node.get("type") != "module":
            continue
        kids = node.get("children")
        if not isinstance(kids, list):
            continue
        if any(isinstance(x, dict) and x.get("type") in ("store", "grid") for x in kids):
            continue
        if any(isinstance(x, dict) and x.get("type") == "dataprovider" for x in kids):
            return True
    return False


def _scan_upstream(root: str, page_file: str, field_set, target_key: str | None = None,
                   collect_bare: bool = False) -> dict:
    """扫**单根**，找所有指向目标（默认＝本页）的上游调用（只读、不写盘）。

    `target_key` ＝ 要被反查的引用键（`m?xwl=<target_key>`）；**默认** ＝ 本文件的键
    （`_page_ref_key`）—— 目标为**页面**时即"谁调用本页"，目标为**SQL 载体**时即"谁引用本载体"，
    两者**同一套匹配**（`⛔ 不新增 CLI 参数`）。
    `collect_bare`：命中本键、但该处**既无字面量 `params` 键、也无 `out:`** 时——默认计入 `n_none`（页面口径，
    保持既有输出）；置真时**仍把引用方文件列进 `calls`**（键为空 list）—— 载体常经 `store.configs.url` 这类
    **纯 url 字符串**被引用（`find_transfers` 在该串上取不到键）⇒ 载体口径要把"哪个页面引用了我"列出来。

    返回：`n_files`（扫了多少个 `.xwl`，不含本文件）；`n_ok`／**`n_failed`**（成功解析／读取失败的文件数）
    与 **`failed`**（`[(相对路径, 原因)]`）；`calls` = [(调用方相对路径, 传入键 list)]，
    只含能展开的**字面量** `params` 键；`n_out` / `n_dyn` / `n_none` = 三类“未展开”的处数：
    `out:` 形态 / url 为运行时拼接 / 命中目标但既无字面量键也无 `out:`。
    ⚠️ 读取失败的文件**不静默丢**：计入 `n_failed`／`failed`，调用方据此把"反查覆盖"标**未完成**
    （否则"0 处调用"与"读不出所以没看到"不可区分）。
    """
    page_abs = os.path.abspath(page_file)
    page_key = target_key if target_key is not None else _page_ref_key(page_file, root)
    # 引用键可出现在**任意键**下（`url:` / `file:` / store 的 `url` 字符串…）
    # ⇒ 直接按 `m?xwl=<本页键>` 匹配，并卡右边界，免得把更长的路径前缀误当本页。
    _ref_re = re.compile(r"m\?xwl=" + re.escape(page_key) + r"(?![A-Za-z0-9_.\-/])")
    calls: list = []
    n_files = n_ok = n_failed = n_out = n_dyn = n_none = 0
    failed: list = []
    for dirpath, _dirs, files in os.walk(root):
        for fn in sorted(files):
            if not fn.lower().endswith(".xwl"):
                continue
            fp = os.path.join(dirpath, fn)
            if os.path.abspath(fp) == page_abs:
                continue
            n_files += 1
            caller_rel = os.path.relpath(fp, root).replace(os.sep, "/")
            try:
                # ⭐ 复用**公共加载入口**（宽容面，与 `params` 本文件同口径）：BOM／单引号键等
                #   宽容写法也能读；失败抛 `XwlLoadError`（不进静默分支）。
                _t, _b, obj = load_xwl(fp, loader=True)
            except XwlLoadError as exc:  # 坏文件不该让整轮反查崩掉，但**必须留缺口**
                n_failed += 1
                failed.append((caller_rel, str(exc)))
                continue
            n_ok += 1
            for js in _iter_js_strings(obj):
                if not _ref_re.search(js):
                    # 页面路径以字面量出现、但 `m?xwl=` 目标被运行时拼出来 ⇒ 计入“未展开·动态”
                    if page_key in js and (_WBOPEN_RE.search(js) or _URL_KEY_RE.search(js)):
                        n_dyn += 1
                    continue
                keys: set = set()
                has_out = False
                for kind, _c, _k, _r in find_transfers(js, field_set):
                    if kind == "params=对象":
                        keys |= set(_k)
                    elif kind == "out":
                        has_out = True
                if keys:
                    calls.append((caller_rel, sorted(keys)))
                elif has_out:
                    n_out += 1
                elif collect_bare:
                    calls.append((caller_rel, []))   # 载体口径：纯 url 命中（无可展开键）也列出引用方
                else:
                    n_none += 1
    return {"n_files": n_files, "n_ok": n_ok, "n_failed": n_failed, "failed": failed,
            "calls": calls, "n_out": n_out, "n_dyn": n_dyn, "n_none": n_none}


# 起因：出现级统计的 `url:` 里，除裸引号字面量（`url: 'm?xwl=…'`）外，真实工程还有一种
#   **转义引号**写法 —— `url: \"m?xwl=…\"`（整段 JS 嵌在外层 JSON 字符串里 ⇒ 其中的真引号写成 `\"`）。
#   该形态**磁盘上是字面量、静态可解析**，但只认裸引号的判据把它整个落进「动态（静态不可能解析）」
#   ⇒ 属**分类错误**：在载入侧汇总行的用户可见输出里**低报覆盖率、误导用户**
#   （本批实测 8 个 wb 根共 731 处：含 `m?xwl=` 645 / 不含 86）。
#   故 `\` 后紧跟引号时，把该引号当「开引号」，收尾找同形的 `\` + 同一引号，内容取二者之间。
def _appearance_url_counts(text: str) -> tuple:
    """全文口径统计 `url:` 的**写法形态**。

    返回 `(字面量含 m?xwl=, 非 m?xwl 字面量, 真变量·表达式)` —— 供载入侧汇总行按**出现级**报数。

    字面量识别**两种开引号**：裸引号（`'` / `"`）与转义引号（`\'` / `\"`，见上方起因注释）。
    """
    n_lit_m = n_lit_other = n_dyn = 0
    for _m in _URL_KEY_RE.finditer(text):
        j = _m.end()
        while j < len(text) and text[j] in " \t":
            j += 1
        if j + 1 < len(text) and text[j] == "\\" and text[j + 1] in "'\"":
            # 转义引号：开 / 收引号都是 `\` + 同一引号（外层 JSON 字符串里的真引号）。
            q = text[j + 1]
            k = j + 2
            while k + 1 < len(text) and not (text[k] == "\\" and text[k + 1] == q):
                k += 1
            body = text[j + 2:k]
        elif j < len(text) and text[j] in "'\"":
            q = text[j]
            k = j + 1
            while k < len(text) and text[k] != q:
                k += 2 if text[k] == "\\" else 1
            body = text[j + 1:k]
        else:
            n_dyn += 1
            continue
        if "m?xwl=" in body:
            n_lit_m += 1
        else:
            n_lit_other += 1
    return n_lit_m, n_lit_other, n_dyn


def _print_params_tail(args, root, text, stores, field_set, target_is_carrier=False):
    """`params` 末尾两段附加输出（只在开了 `--upstream` 时出现）。

    ① 反查分组（目标为**页面** ⇒ `[外部可传入]`；目标为 **SQL 载体** ⇒ `[引用本载体的页面]`）；
    ② 载入侧“未纳入核对”汇总行（**永远是最后一行**）。
    默认关 ⇒ 本函数直接 `return`；调用方输出**逐字不变**，而它只对"无 miss 的页面"成立（有 miss 且未开 `--strict` 时，§4.2 的留痕规则本就多一行 `[note]`；保住 `params` 的量级）。
    ⚠️ 目标是**页面**时，本段输出**逐字节不变**（`_scan_upstream` 目标键参数化、默认 ＝ 本文件键）。
    返回 `_scan_upstream` 的结果（含 `n_ok`／`n_failed`／`failed`，供调用方把「反查覆盖未完成」计入码值）；
    未开 `--upstream` 或定位不到模块根时返回 `None`（此时没有反查，也就没有"未完成"）。
    """
    if not getattr(args, "upstream", False):
        return None
    if not root or not os.path.isdir(root):
        print("\n[note] --upstream：未找到模块根（用 --module-root 指定）⇒ 跳过跨页反查")
        return None
    # 上游目标上下文：目标键**参数化**（默认 ＝ 本文件键）。目标为**页面** ⇒ "谁调用本页"（输出不变）；
    #   目标为 **SQL 载体** ⇒ "谁引用本载体"（`target_is_carrier` 由 `cmd_params` 按结构判出，文案分场景）。
    #   ⛔ 不新增 CLI 参数 —— 载体经"页面 ＋ 载体"成对工作流直接把载体文件传给 `params --upstream`。
    target_key = _page_ref_key(args.file, root)
    info = _scan_upstream(root, args.file, field_set, target_key=target_key,
                          collect_bare=target_is_carrier)
    n_all = len(info["calls"]) + info["n_out"] + info["n_dyn"] + info["n_none"]
    if target_is_carrier:
        print("\n=== [引用本载体的页面] ===")
        print("  本载体被 %d 处引用（列出引用方文件；只展开 `m?xwl=` 命中方，"
              "`out:` 与运行时拼接的 url 只计数、不展开）" % n_all)
        _seen_upstream_targets: set = set()
        for _caller, _keys in info["calls"]:
            if _caller in _seen_upstream_targets:
                continue
            _seen_upstream_targets.add(_caller)
            print("    %s  → 传入键 %s" % (_caller, _keys or "（无字面量键）"))
    else:
        print("\n=== [外部可传入] ===")
        print("  本页被 %d 处上游调用（只展开 `params: {名:值}` 字面量键；"
              "`out:` 与运行时拼接的 url 只计数、不展开）" % n_all)
        for _caller, _keys in info["calls"]:
            print("    %s  → 传入键 %s" % (_caller, _keys))
    print("  [未展开] `out: app.<容器>` %d 处 / 动态 url %d 处 / 命中但无字面量键 %d 处"
          % (info["n_out"], info["n_dyn"], info["n_none"]))
    print("  （扫描范围：本根 %d 个 .xwl；成功解析 %d / 读取失败 %d；本工具只判本根，跨工程引用看不到）"
          % (info["n_files"], info["n_ok"], info["n_failed"]))
    if info["n_failed"]:
        # ⛔ 读不出不等于"没调用"：必须把反查覆盖标**未完成**，并逐条列失败路径（有界展示）。
        print("  [warn] 反查覆盖**未完成**：%d 个文件读不出（`m?xwl=` 是否在里面本工具看不到）——"
              % info["n_failed"])
        for _rel, _why in info["failed"][:10]:
            print("        · %s：%s" % (_rel, _why))
        if len(info["failed"]) > 10:
            print("        ...（另有 %d 个读取失败）" % (len(info["failed"]) - 10))
    # ---- ② 载入侧“未纳入核对”汇总行（最后一行）----
    # 节点级：本页 `store` 里带 `url` 的节点，按“能否在本根解析到文件”分两类。
    # ⚠️ 更细的“同根命中 / 跨工程 / 全根不存在”三分口径需**多根**；运行时只有单根
    #    ⇒ 这里只给本根口径，细口径与量纲示例见 references/measured-data.md。
    n_hit = n_miss = n_other = 0
    for _cfg in stores:
        _url = _cfg.get("url")
        if not isinstance(_url, str):
            continue
        _tgt = _mxwl_target(_url)
        if _tgt is None:
            n_other += 1
            continue
        _fp = os.path.join(root, _tgt.replace("/", os.sep) + ".xwl")
        if os.path.exists(_fp):
            n_hit += 1
        else:
            n_miss += 1
    _n_lit_m, _n_lit_other, _n_dyn_url = _appearance_url_counts(text)
    print("  载入侧未纳入核对 —— 节点级（本页 store.url，单根口径）：同根命中 %d 处 / 本根未找到 %d 处"
          " / 非 m?xwl 的 url %d 处（跨工程 · 全根不存在的三分细口径需多根，见 references/measured-data.md）；"
          "出现级（全文 `url:` 写法）：动态写法 %d 处 / 非 m?xwl 字面量 %d 处"
          % (n_hit, n_miss, n_other, _n_dyn_url, _n_lit_other))
    return info


def cmd_params(args) -> int:
    """检查「页面 → store → SQL 文件」的传参链路（静态交叉核对）。

    **两条通路**（都能用，推荐 out）：

    ① `out`（推荐）—— `store.load({out: app.tbar})` / `Wb.request({out: …})`
       框架自动把容器内**全部取值控件**的值打包送出（`Wb.getValue` 递归整个子树）。
       好处：增删条件控件**不用改 JS**，挂在容器上就自动生效。

    ② `params` —— `store.load({params: {名: 值}})` / `params: Wb.getValue(app.tbar)`
       显式写出参数名；适合值不来自控件（如取当前行 `record.data.X`）或只需少数几个参数。

    同名参数的合并优先级（框架源码实测，均为第二实参 config 覆盖第三实参 defaults）：
      · `store.load`  ：调用时 `params` > `out` > store 自身配置的 `params`
      · `Wb.request`  ：`params` > `out`

    SQL 侧需求：`{?名字?}`（sql / totalSql / serverScript 里都算）与 `app.get('名字')`。
    """
    # 注册表事实源：一次命令上下文只加载一次（入口清身份缓存；字段类型/注册表派生共用同一份）。
    _registry_reset()
    field_set = field_types(getattr(args, "controls", None))
    if getattr(args, "list_fields", False):
        _lf_ctl = getattr(args, "controls", None)
        if _lf_ctl:
            _lf_state = _registry_state(_lf_ctl)
            if _lf_state["state"] != "ok":
                print("[warn] 读注册表失败：%s（按**未找到**处理；已回退内置兜底）"
                      % _lf_ctl, file=sys.stderr)
        print(f"取值控件类型（{len(field_set)} 种）:")
        for t in field_set:
            print(f"  {t}")
        return 0

    if not args.file:
        print("[FAIL] 需要给出页面文件路径（或改用 --list-fields）")
        return 2

    try:
        # `loader=True`：`params` 是**只读**命令 ⇒ 与 `check` ④ / `dump` 走同一份宽容面；写盘命令（patch/edit/expand）**不切**。
        text, _has_bom, obj = load_xwl(args.file, loader=True)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2

    root = args.module_root
    # 模块根校验／**用法错**：给了 `--module-root` 但**指向不存在的路径 /
    #   不是目录** ⇒ 直接判**用法错** `rc=2`，⛔ **不受 `--strict` 影响**（给不给 `--strict` 都 `rc=2`）。
    #   ⭐ 有了这条守卫，`_module_root_state()` 返回 `"missing"` 的情形**只剩** `root is None`
    #   （未给且推导不到）；而 `root is None` 已被下方 `if not root:` 的分支接走 ⟹ 模块根校验的
    #   `== "suspect"` 两处（store 支 / direct 支）**不必**改。
    #   ⚠️ **边界**：本守卫落在 `--list-fields` 早返**之后** ⇒ `params --list-fields --module-root <坏路径>`
    #      **不触发**（该模式不使用模块根 ⇒ 故不校验；实测 `rc=0`）。⛔ **不把守卫前移** —— 那会新增一个
    #      "校验一个未被使用的参数"的失败面。
    if root and not os.path.isdir(root):
        print(f"[FAIL] --module-root 指向的路径不存在或不是目录：{root}")
        return 2
    if not root:
        d = os.path.dirname(os.path.abspath(args.file))
        while d and os.path.basename(d).lower() != "modules":
            nd = os.path.dirname(d)
            if nd == d:
                d = None
                break
            d = nd
        root = d

    print(f"页面: {args.file}")
    print(f"模块根: {root or '（未找到 modules 目录，请用 --module-root 指定）'}")
    print(f"取值控件类型（{len(field_set)} 种）: {', '.join(field_set)}")
    # 注册表来源 —— 与 `itemids` / `check ⑦` 逐字同一句（三处复用 controls_source_line）
    # 注册表加载可见性：给了 `--controls` 但**读不动/不是注册表**时，⛔ **不再把用户给的坏路径当"来源"打印**
    #   （那读起来像"真的读到了它"、且是**静默回退**）；对齐 `check` 的诚实做法：先说读失败、来源按「**未找到**」。
    #   ⚠️ 只改**调用方**（`controls_source_line` 三处复用，⛔ 不动它，否则连带 `check ⑦`）。
    _p_ctl = getattr(args, "controls", None)
    if _p_ctl and _registry_configs(_p_ctl) is None:
        print(f"[warn] 读注册表失败：{_p_ctl}（按**未找到**处理；已回退内置兜底）")
        _p_ctl = None
    print(controls_source_line(_p_ctl))

    stores: list[tuple] = []           # (configs, 页面结构位置, store 节点身份)
    # (通路, 容器列表, 键列表, 原文, 来源页面位置, 目标键或None, 调用接收者名或None,
    #  传参点偏移, 调用形态, 字段身份, 动态params, 静态调用身份, 调用对象是否写了url)
    transfers: list[tuple] = []
    store_nodes_by_identity: dict[tuple, dict] = {}
    store_beforeload_by_cfg: dict[int, str] = {}
    direct: list[str] = []        # Wb.request({url:'m?xwl=…'}) 直接调用的 SQL 文件

    def scan(node, path=()):
        if isinstance(node, dict):
            c = node.get("configs")
            if isinstance(c, dict) and node.get("type") == "store":
                store_identity = ("/".join(str(x) for x in path), id(node))
                node_label = "store[%s]" % (registry_key(c) or "?")
                stores.append((c, node_label, store_identity))
                store_nodes_by_identity[store_identity] = c
                events = node.get("events")
                if (isinstance(events, dict)
                        and isinstance(events.get("beforeload"), str)
                        and events["beforeload"].strip()):
                    store_beforeload_by_cfg[id(c)] = events["beforeload"]
            for field, js in _js_fields(node):
                location = "/".join(str(x) for x in path) + "#" + field
                for (kind, conts, keys, raw, tgt, owner, pos,
                     call_kind, _unused_field,
                     dynamic_params, call_identity,
                     has_url) in find_transfers_with_target(js, field_set):
                    transfers.append((kind, conts, keys, raw, location, tgt, owner,
                                      pos, call_kind, field, dynamic_params, call_identity,
                                      has_url))
                _masked_js = _js_mask_strings(js)
                for m in _REQ_URL_RE.finditer(js):
                    if _masked_js[m.start()] == " ":
                        continue  # 字符串/模板字面量里的 url 键不是真实请求
                    tgt = m.group(1).split("m?xwl=")[-1].split("&")[0].strip()   # 取数 url 完整性：去首尾空白（空目标视为无引用）
                    if tgt and tgt not in direct:
                        direct.append(tgt)
            for k, v in node.items():
                scan(v, path + (k,))
        elif isinstance(node, list):
            for i, v in enumerate(node):
                scan(v, path + (i,))

    scan(obj)
    # 上游目标上下文：目标为 SQL 载体时，`--upstream` 文案分场景（"引用本载体的页面"）。
    _target_is_carrier = _is_sql_carrier(obj)

    print(f"\n=== store（{len(stores)} 个）===")
    # SQL 载体去重：`sql_files` 驱动下面「SQL 侧」段的打印。**同一载体被多 store 引用**时，若不合并则每 store 各
    #   `append` 一次 ⇒ 同一段打印 N 次（噪音）。改为**合并**（每载体只留一次、保首现序）＋ 另记
    #   **引用计数** `sql_ref_count` ⇒ 打印时标 `（同载体 ×N）`。⛔ **不裸去重**（会丢掉"被 N 处引用"
    #   这个信号）；⚠️ 落默认面 ⇒ 列入本段声明的**默认面变更清单**。
    sql_files: list[tuple[str, str]] = []
    sql_ref_count: dict[str, int] = {}
    # 取数 url 完整性：收集"真·悬空"与"显式占位"的取数 url 目标（提示块在下方；⛔ 不改 rc）。
    dangling_targets: list[str] = []
    placeholder_targets: list[str] = []
    # 取数 url 完整性／`__MODULE__` 两段判：**解析不到**模块目录的那些（`(目标, 原因)`）—— 单独一句 `[note]`。
    module_placeholder_notes: list[tuple] = []
    # SQL 载体去重：`sql_files` 去重键从**原样字符串 `tgt`** 改为**物理文件身份**
    #   （`os.path.normcase(os.path.abspath(fp))`）—— 同一载体经不同文本形式（`a/b` vs `./a//b`、
    #   大小写差异）命中时，按原样字符串去重 ⇒ 会**重复登记同一段**、且引用计数**裂成多份**。
    #   `sql_files` 仍存 `(显示名, fp)`（显示名取**首现文本**，保证输出稳定）；`_phys_display`
    #   记 物理键 → 显示名，供计数回填。`Wb.request` 侧也走同一收集 ⇒ 修掉"已由 store 登记过就不再
    #   计数"的漏计（SQL 载体去重的引用计数口径）。
    _phys_display: dict[str, str] = {}
    # ⭐ 读依赖（SQL 载体／`var.json`／反查扫描）失败必须**留缺口**（路径＋原因）：
    #   ⛔ 不再 `except Exception: continue` 静默吞 —— 读不出会让"需要集合"不完整却仍显示无问题。
    carrier_failed: list = []

    def _add_carrier(tgt: str, fp: str) -> None:
        """把一个**存在**的载体纳入 `sql_files`（按物理文件去重）并累计引用计数（store / `Wb.request` 同口径）。"""
        pk = os.path.normcase(os.path.abspath(fp))
        disp = _phys_display.get(pk)
        if disp is None:
            _phys_display[pk] = tgt
            sql_files.append((tgt, fp))
            disp = tgt
        sql_ref_count[disp] = sql_ref_count.get(disp, 0) + 1

    # 模块根校验：模块根状态**只算一次**（`missing` / `suspect` / `ok`）—— `suspect` 时下面两处改「未核对」。
    root_state = _module_root_state(root)
    for cfg, _store_label, _store_identity in stores:
        url, iid = cfg.get("url"), cfg.get("itemId")
        line = f"  itemId={iid!r} autoLoad={cfg.get('autoLoad')!r}"
        if isinstance(cfg.get("params"), (dict, list)) and cfg.get("params"):
            line += f"  自身params配置={cfg['params']!r}(store.load 合并链默认层，params > out 覆盖它)"
        if isinstance(url, str) and "m?xwl=" in url:
            tgt = url.split("m?xwl=")[-1].split("&")[0].strip()   # 取数 url 完整性：去首尾空白（空目标视为无引用）
            if not tgt:
                # 取数 url 完整性：`m?xwl=` 目标为空 ⇒ 视为**无引用**（⛔ 不判 `dangling`、不产生假提示）。
                line += "\n      url=(m?xwl= 目标为空) → 视为无引用，跳过分类"
            elif _uses_module_placeholder(tgt):
                # ⭐ `__MODULE__` **两段判**（见 `_resolve_module_placeholder`）：能解析到真实目录 ⇒ 与普通 `m?xwl=` 同口径；
                #   解析不到 ⇒ 按显式占位（`[note]`，并写明原因）。本支必须排在 `elif not root:` **之前** ——
                #   否则"没给模块根"会被下面那句"未计入取数 url 完整性提示"吞掉，连"为什么放过"都不说。
                state, path, reason = _resolve_module_placeholder(root, getattr(args, "file", None), tgt, root_state)
                if state != "resolved":
                    line += f"\n      url={tgt} → **按显式占位处理**（{reason}）"
                    module_placeholder_notes.append((tgt, reason))
                else:
                    ok = os.path.exists(path)
                    line += (f"\n      url={tgt} → {'存在' if ok else '未找到'}"
                             f"（`__MODULE__` → {reason}）")
                    if ok:
                        _add_carrier(tgt, path)
                    else:
                        dangling_targets.append(tgt)      # 能解析到目录、目标却不在 ⇒ **真悬空**
            elif not root:
                # 取数 url 完整性：**未定位模块根** ⇒ 无从判定载体是否存在 ⇒ ⛔ 不谎报"未找到/不存在"、
                #   ⛔ 不进取数 url 完整性分类（若在此 `fp=None ⇒ ok=False` 落 `dangling` ⇒ 全量假 `[warn]`）。
                line += f"\n      url={tgt} → 未定位模块根，无法判定是否存在（未计入取数 url 完整性提示）"
            elif root_state == "suspect" and not os.path.exists(
                    os.path.join(root, tgt.replace("/", os.sep) + ".xwl")):
                # 模块根校验：模块根**存在但不像模块根**（如误指向 webapp 根而非 `…/wb/modules`）⇒
                #   ⛔ **不谎报「未找到」**（那是"载体悬空"的意思、还会在 `--strict` 下冤枉判红）
                #   ⇒ 改「**未核对**」＋原因；⛔ 不进取数 url 完整性分类。
                line += f"\n      url={tgt} → **未核对**（模块根不像模块根：{root}）"
            else:
                fp = os.path.join(root, tgt.replace("/", os.sep) + ".xwl")
                ok = os.path.exists(fp)
                line += f"\n      url={tgt} → {'存在' if ok else '未找到'}"
                if ok:
                    _add_carrier(tgt, fp)
                else:
                    kind = _classify_mxwl_target(tgt)
                    if kind == "placeholder":
                        placeholder_targets.append(tgt)
                    elif kind == "dangling":
                        dangling_targets.append(tgt)
        else:
            line += (f"\n      url={url!r}（非 m?xwl：可能是 Java bean / 其它数据源，"
                     f"也可能是「捷径 url」—— 框架支持、表在 wb/system/url.json；本工具不解析捷径）")
        print(line)

    if direct:
    # 取数 url 引用分组：**名不再误标** —— 该清单由 `_REQ_URL_RE`（只看 `url:` ＋ `m?xwl=`、
        #   **不区分调用方**）喂 ⇒ 里面 `Wb.request` / `Wb.open` / `store.load` 三处**都有**。
        #   ⚠️ ⛔ **不含** store 的 `configs.url` 键 —— 该正则要求 `url` 后**直接**接 `:`，
        #   而 store 的 JSON 键形态 `"url":` **不匹配**（store 配置的 url 走另一条收集路径）。
        #   ⛔ 本段**只承诺"名不再误标"**、⛔ **不承诺"来源可分"**（那需要引入"调用方判定"＝结构改造）。
        print(f"\n=== `url:'m?xwl=…'` 引用的 m?xwl（{len(direct)} 个；**不区分调用方**）===")
        for tgt in direct:
            if _uses_module_placeholder(tgt):
                # 与 store 支**同口径**的两段判（`direct` 里这条可能是 `store.load` / `Wb.request` / `Wb.open`）。
                state, path, reason = _resolve_module_placeholder(root, getattr(args, "file", None), tgt, root_state)
                if state != "resolved":
                    print(f"  {tgt}.xwl → **按显式占位处理**（{reason}）")
                    module_placeholder_notes.append((tgt, reason))
                    continue
                ok = os.path.exists(path)
                print(f"  {tgt}.xwl → "
                      f"{'存在（纳入核对）' if ok else '未找到（`__MODULE__` 已解析到真实目录）'}")
                if ok:
                    _add_carrier(tgt, path)
                else:
                    dangling_targets.append(tgt)
                continue
            if not root:
                # 取数 url 完整性：未定位模块根 ⇒ 无法判定 ⇒ ⛔ 不谎报"未找到"、⛔ 不进取数 url 完整性分类。
                print(f"  {tgt}.xwl → 未定位模块根，无法判定（未计入取数 url 完整性提示）")
                continue
            fp = os.path.join(root, tgt.replace("/", os.sep) + ".xwl")
            ok = os.path.exists(fp)
            if root_state == "suspect" and not ok:
                # 模块根校验（`direct` 支，与 `store` 支**同口径**）：模块根**存在但不像模块根** ⇒ ⛔ 不谎报「未找到」。
                print(f"  {tgt}.xwl → **未核对**（模块根不像模块根：{root}）")
                continue
            print(f"  {tgt}.xwl → {'存在（纳入核对）' if ok else '未找到（可能是框架端点，如 common/save-all）'}")
            if ok:
                # SQL 载体去重：走统一收集 ⇒ 已由 store 登记过的载体**也累计**引用计数（若在此 `all(...)`
                #   为假就整段跳过 ⇒ `（同载体 ×N）` 漏计 `Wb.request` 那一份）。
                _add_carrier(tgt, fp)
            else:
                kind = _classify_mxwl_target(tgt)
                if kind == "placeholder":
                    placeholder_targets.append(tgt)
                elif kind == "dangling":
                    dangling_targets.append(tgt)

    def _phys(fp: str) -> str:
        return os.path.normcase(os.path.abspath(fp))

    # ---- 请求级归属基础：把每个 store 的**注册键**映射到它自身配置的 url 目标物理键 ----
    # 供 `app.<store>.load({…})`（对象内无 `url:`）回退到「该 store 自身 url」作请求目标。
    store_url_by_name: dict[str, str] = {}
    store_url_candidates: dict[str, list[str]] = {}
    for cfg, _store_label, _store_identity in stores:
        _u = cfg.get("url")
        if isinstance(_u, str) and "m?xwl=" in _u:
            _t = _u.split("m?xwl=")[-1].split("&")[0].strip()
            if not _t or not root:
                continue
            _fp = os.path.join(root, _t.replace("/", os.sep) + ".xwl")
            if os.path.exists(_fp):
                _rk = registry_key(cfg)
                if _rk:
                    store_url_candidates.setdefault(_rk, []).append(_phys(_fp))
    for _name, _targets in store_url_candidates.items():
        if len(set(_targets)) == 1:
            store_url_by_name[_name] = _targets[0]

    def _store_url(cfg) -> str | None:
        _u = cfg.get("url")
        if not (isinstance(_u, str) and "m?xwl=" in _u and root):
            return None
        _t = _u.split("m?xwl=")[-1].split("&")[0].strip()
        if not _t:
            return None
        _fp = os.path.join(root, _t.replace("/", os.sep) + ".xwl")
        return _phys(_fp) if os.path.exists(_fp) else None

    class _Request:
        def __init__(self, identity, label, location, carrier, kind, store_node=None):
            self.identity = identity
            self.label = label
            self.location = location
            self.carrier = carrier
            self.kind = kind
            self.store_node = store_node
            self.supplies: set = set()
            self.unknown: set = set()
            self.notes: list[str] = []
            self.calls: list[int] = []
            self.incomplete = False

    requests: list[_Request] = []
    requests_by_identity: dict[tuple, _Request] = {}
    ambiguous_store_names: set[str] = set()
    ambiguous_store_configs: list[dict] = []
    unresolved_store_cfg_ids: set[int] = set()
    unattrib: set[str] = set()

    def _request(identity, label, location, carrier, kind, store_node=None):
        found = requests_by_identity.get(identity)
        if found is None:
            found = _Request(identity, label, location, carrier, kind, store_node)
            found.calls = [] if store_node is not None else [-1]
            requests.append(found)
            requests_by_identity[identity] = found
        return found

    store_requests: dict[tuple, _Request] = {}
    for cfg, store_label, store_identity in stores:
        carrier_key = _store_url(cfg)
        auto_load = cfg.get("autoLoad")
        auto_load_on = isinstance(auto_load, str) and auto_load.strip().lower() in ("true", "1")
        if auto_load_on or carrier_key is not None:
            request_kind = "初始化 autoLoad" if auto_load_on else "条件性 store 配置契约"
            store_label = "%s#%s" % (store_label, "/".join(str(part)
                                                             for part in store_identity[0]))
            request = _request(store_identity, store_label + " · " + request_kind,
                               store_label, carrier_key, request_kind, cfg)
            request.calls = []
            store_requests[store_identity] = request
            if auto_load is None or (isinstance(auto_load, str)
                                     and not auto_load.strip().lower() in ("true", "1")):
                request.notes.append("autoLoad 未配置或为 false：不证明请求已发生，也不证明永不加载")

    def _store_request(owner, location, pos, call_kind, carrier, has_url):
        """把已取证的 store 调用关联到唯一 store 节点；歧义时记未核对。

        支持 `app.<store>.load/reload` 与 `app.<grid>.store.load/reload`。
        后者只认 grid 注册键唯一、直接子节点恰有一个 `type=store,itemId=store`
        的静态槽位形态；别名、动态链、多 store 与非槽位均不猜。
        """
        if owner is None:
            return (None, None)
        if call_kind in ("grid.load", "grid.reload"):
            grids = [
                (node, cfg)
                for node, typ, cfg, *_rest in _iter_controls(obj)
                if typ in _IID_GRID_TYPES and registry_key(cfg) == owner
            ]
            def _mark_grid_stores_unresolved(grid_nodes):
                for grid_node, _grid_cfg in grid_nodes:
                    children = grid_node.get("children")
                    if not isinstance(children, list):
                        continue
                    for _node, node_type, cfg, *_rest in _iter_controls(children):
                        if node_type in ("store", "tstore"):
                            unresolved_store_cfg_ids.add(id(cfg))

            if len(grids) != 1:
                ambiguous_store_names.add(owner)
                _mark_grid_stores_unresolved(grids)
                return (None, None)
            grid_node, _grid_cfg = grids[0]
            children = grid_node.get("children")
            direct_stores = [
                child for child in (children if isinstance(children, list) else [])
                if isinstance(child, dict) and child.get("type") == "store"
            ]
            if (len(direct_stores) != 1
                    or (direct_stores[0].get("configs") or {}).get("itemId") != "store"):
                ambiguous_store_names.add(owner)
                _mark_grid_stores_unresolved(grids)
                return (None, None)
            store_cfg = direct_stores[0].get("configs")
            match = next((item for item in stores if item[0] is store_cfg), None)
            if match is None:
                return (None, None)
            cfg, label, identity = match
            req_carrier = carrier if (carrier is not None or has_url) else _store_url(cfg)
            request = _request((location, pos, call_kind, identity),
                               label + " · grid→store 显式调用 #" + str(pos),
                               location, req_carrier, "显式调用", cfg)
            request.calls.append(pos)
            return (request, cfg)
        if call_kind not in ("load", "reload"):
            return (None, None)
        matches = [(label, identity, cfg)
                   for cfg, label, identity in stores if registry_key(cfg) == owner]
        if len(matches) == 1:
            label, identity, cfg = matches[0]
            req_carrier = carrier if (carrier is not None or has_url) else _store_url(cfg)
            request = _request((location, pos, call_kind, identity),
                               label + " · 显式调用 #" + str(pos), location,
                               req_carrier, "显式调用", cfg)
            request.calls.append(pos)
            return (request, cfg)
        if len(matches) > 1:
            ambiguous_store_names.add(owner)
        return (None, None)

    def _resolve_transfer_target(tgt, owner, has_url=False) -> str | None:
        """把一笔传参点的**请求目标**解析成载体物理键；解析不到返回 `None`（⇒ 该供给「未核对」）。"""
        if tgt is not None and root:
            _fp = os.path.join(root, tgt.replace("/", os.sep) + ".xwl")
            if os.path.exists(_fp):
                return _phys(_fp)
            return None
        if has_url:
            return None  # 调用对象写了 url 但目标解析不到：不静默回退 store 自身 url
        if owner is not None and owner in store_url_by_name:
            return store_url_by_name[owner]
        return None

    def _carrier_display(carrier_key):
        return _phys_display.get(carrier_key, carrier_key or "（目标未核对）")

    def _request_location(request, location, pos):
        return "%s @%s#%d" % (request.label, location, pos)

    def _add_names(request, names, location, pos):
        if names:
            request.supplies.update(names)
            provided.update(names)
            print("      %16s → 请求: %s  供给键 %s"
                  % ("", _request_location(request, location, pos), sorted(names)))

    def _add_unknown(request, names, location, pos, reason):
        request.unknown.update(names)
        request.notes.append(reason)
        print("      %16s → 请求: %s  [未核对] %s（%s）"
              % ("", _request_location(request, location, pos), sorted(names), reason))

    n_out = sum(1 for t in transfers if t[0] == "out")
    n_pm = len(transfers) - n_out
    print(f"\n=== 传参点（{len(transfers)} 处）: out {n_out} 处 / params {n_pm} 处 ===")

    # 每个请求按结构位置、事件/配置字段、静态调用位置与 store 节点身份单独持有供给集合。
    # SQL 物理路径仍用于读取需求与展示载体，但不再充当请求身份。
    unattached: list[tuple] = []
    provided: set[str] = set()        # 全页**已证明**送出名字的并集（仅用于展示「页面送出」）
    for (kind, conts, keys, raw, where, tgt, owner, pos,
         call_kind, field, dynamic_params, call_identity, has_url) in transfers:
        tag = {"out": "[out 推荐]", "params=Wb.getValue": "[params·等价out]",
               "params=对象": "[params·显式键]", "params=动态": "[params·动态]"}
        head = f"  {tag.get(kind, kind):18s}"
        _req_key = _resolve_transfer_target(tgt, owner, has_url)
        _names: set = set()
        if conts:
            detail = []
            for a in conts:
                # 先按**注册键** `normalName || itemId` 找容器：同一页多个 toolbar 常共用
                # itemId="tbar"、靠 normalName 区分，而事件 JS 引用的正是 normalName
                # ⇒ 只按 itemId 找会假报「找不到容器」、进而在下面凭空多出假「缺来源」。
                locs = [(h[5], h[6]) for h in itemid_hits(obj, a, by="registry")]
                if not locs:
                    locs = _find_all_by_itemid(obj, a)   # itemId 兜底（硬要求，别删）
                if not locs:
                    detail.append(f"app.{a} → [warn] 页面里找不到注册键（normalName||itemId）== {a!r} 的容器")
                    continue
                dup = f"（同注册键 ×{len(locs)}，附着未知）" if len(locs) > 1 else ""
                if len(locs) == 1:
                    ids = _collect_name_islands(obj, locs[0][0][locs[0][1]], field_set)
                    _names |= set(ids)
                    detail.append(f"app.{a} → 容器内取值控件 {ids or '（无）'}")
                else:
                    detail.append(f"app.{a}{dup} → 容器内取值控件不任选其一")
            print(head + "; ".join(detail))
        else:
            _names |= set(keys)
            print(head + f"显式参数名 {keys}")
        _store_node = None
        if call_kind in ("load", "reload", "grid.load", "grid.reload"):
            _request_obj, _store_node = _store_request(
                owner, where, pos, call_kind, _req_key, has_url)
            if _request_obj is not None and pos not in _request_obj.calls:
                _request_obj.calls.append(pos)
        else:
            _call_identity = (where, field, pos, call_identity)
            _request_obj = _request(_call_identity,
                                    (call_kind or "静态调用") + " #" + str(pos),
                                    where, _req_key,
                                    "Wb.request 直调" if (call_kind or "").startswith("Wb.")
                                    else "显式调用")
        if _request_obj is None:
            unattached.append((where, pos, _req_key, _names))
            print(f"      {'':16s} 原始: {raw[:150]}  → [未核对] 无法关联到唯一 store 节点")
            continue
        if _request_obj.carrier is None:
            _request_obj.carrier = _req_key
        if dynamic_params:
            _request_obj.incomplete = True
            _request_obj.notes.append("动态 params 的键无法静态核对")
            _add_unknown(_request_obj, set(), where, pos,
                         "动态 params 的键无法静态核对")
        elif _req_key is None and _request_obj.carrier is None:
            _request_obj.incomplete = True
            if _names:
                _add_unknown(_request_obj, set(), where, pos,
                             "请求目标无法静态关联")
                _request_obj.unknown.update(_names)
            if has_url:
                _request_obj.notes.append("请求目标无法静态关联")
            _request_obj.carrier = None
            if not requests:
                unattrib.update(_names)
        else:
            _add_names(_request_obj, _names, where, pos)
        print(f"      {'':16s} 原始: {raw[:150]}")

    # ---- 把 **store 自身 `configs.params`** 的键归属到**该 store 自己那次请求** ----
    # 形态实测（全量 32519 个 store）：缺失 22755 / **对象字面量字符串** 9752 /
    # 其它字符串 12（全是 `'20'`）/ dict 0 / list 0 ⇒ **只按字符串形态解析**，
    # 只认 `{…}`、其余忽略并 note（`'20'` 这类天然被 `obj_keys` 挡掉）。
    store_keys: set[str] = set()
    ignored_store_params: list[tuple] = []
    store_params_records: list[tuple] = []
    for cfg, _store_label, store_identity in stores:
        raw_p = cfg.get("params")
        if not isinstance(raw_p, str) or not raw_p.strip():
            continue
        s = raw_p.strip()
        if s.startswith("{") and s.endswith("}"):
            _ks = set(obj_keys(s[1:-1]))
            store_keys |= _ks
            store_params_records.append((cfg, _store_label, store_identity, _ks))
        else:
            ignored_store_params.append((cfg.get("itemId"), s))

    # ---- `needed` **按载体**收集（请求级归属需要逐载体判定）----
    # `need_sql` = dataprovider 的 sql / totalSql 里的 `{?名?}`；`need_req` = serverScript 的
    # `{?名?}` / `app.get(名)`（框架 `Query.java` 一律从 request 取值，与写在哪个字段无关）。
    need_sql: set[str] = set()
    need_req: set[str] = set()
    carrier_needs: dict[str, set] = {}     # phys 载体键 → 该载体需要的名字集合
    for tgt, fp in sql_files:
        _ck = _phys(fp)
        carrier_needs.setdefault(_ck, set())
        try:
            # ⭐ 复用**公共加载入口**（宽容面，与 `params` 本文件同口径）：BOM／单引号键等宽容写法
            #   也能读；失败抛 `XwlLoadError` ⇒ 记入失败清单，⛔ 不再静默 `continue`。
            so = load_xwl(fp, loader=True)[2]
        except XwlLoadError as exc:
            carrier_failed.append((tgt, str(exc)))
            print(f"\n=== SQL 侧 {tgt}.xwl 读取失败: {exc}")
            continue
        _reference_count = sql_ref_count.get(tgt, 1)
        _reference_count_suffix = ("（同载体 ×%d）" % _reference_count) if _reference_count > 1 else ""
        print(f"\n=== SQL 侧: {tgt}.xwl{_reference_count_suffix} ===")
        for t, cfg, _p in iter_nodes(so):
            if t == "module" and isinstance(cfg.get("serverScript"), str):
                # SQL 注释剥离：需求侧提取前**先剥 JS 注释**（`//`）—— 与来源侧同口径。
                ss = strip_js_comments(cfg["serverScript"])
                g, hs = _APP_REF_GET.findall(ss), _PARAM_RE.findall(ss)
                print(f"  serverScript: app.get(名)={g or []}  {{?名?}}={hs or []}")
                need_req |= set(g) | set(hs)
                carrier_needs[_ck] |= set(g) | set(hs)
            if t == "dataprovider":
                for k in ("sql", "totalSql"):
                    if isinstance(cfg.get(k), str):
                        # SQL 注释剥离：SQL 侧提取前**先剥 SQL 注释**（`--` ＋ `/* */`）。
                        ps = _PARAM_RE.findall(strip_sql_comments(cfg[k]))
                        print(f"  {k}: {{?名?}} = {ps or []}")
                        need_sql |= set(ps)
                        carrier_needs[_ck] |= set(ps)

    needed = need_sql | need_req
    _incomplete_before_clear = False
    if not needed:
        _incomplete_before_clear = any(request.incomplete for request in requests)
        requests = []
        requests_by_identity.clear()
        unattrib.clear()
    explicit_store_nodes = {id(request.store_node) for request in requests
                            if request.kind == "显式调用" and request.store_node is not None}
    suppressed_store_nodes = {id(request.store_node) for request in requests
                              if (request.kind == "条件性 store 配置契约"
                                  and id(request.store_node) in explicit_store_nodes)}
    requests[:] = [request for request in requests
                   if not (request.kind == "条件性 store 配置契约"
                           and (id(request.store_node) in explicit_store_nodes
                                or id(request.store_node) in unresolved_store_cfg_ids))]
    print("\n=== 请求身份（%d 个）===" % len(requests))
    _ambiguous_requests: set = set()
    for request in requests:
        print("  · %s @%s  载体=%s  位置=%s"
              % (request.label, request.location,
                 _carrier_display(request.carrier), request.kind))
        for note in request.notes:
            print("      [note] %s" % note)

    for where, pos, _req_key, names in unattached:
        unattrib.update(names)
        print("      %16s → [未核对] @%s#%d 无法关联到唯一 store 节点：%s"
              % ("", where, pos, sorted(names)))
    for request in requests:
        if request.carrier is None and request.unknown:
            unattrib.update(request.unknown)
            for other in requests:
                if other.kind == "条件性 store 配置契约":
                    other.unknown.update(request.unknown)

    unresolved_targets = [request for request in requests
                          if any(note in ("请求目标无法静态关联",
                                          "动态 params 的键无法静态核对")
                                 for note in request.notes)]
    for request in unresolved_targets:
        request.unknown.update(needed)
        print("      %16s → 请求: %s @%s  [未核对] 目标或动态参数附着未知"
              % ("", request.label, request.location))

    for cfg, store_label, store_identity, keys in store_params_records:
        suppressed = id(cfg) in suppressed_store_nodes
        request = store_requests.get(store_identity)
        if request is None:
            request = _request(("store_params", store_identity),
                               store_label + " · 条件性 store 配置契约", store_label,
                               _store_url(cfg), "条件性 store 配置契约", cfg)
            request.calls = []
        if not suppressed and request not in requests:
            requests.append(request)
        if any(registry_key(other[0]) == registry_key(cfg)
               and other[2] != store_identity for other in stores):
            ambiguous_store_configs.append(cfg)
            continue
        # store 静态 params 是每次 load 的 defaults：autoLoad/条件契约与同 store
        # 的每个显式 load 都要合并；有显式调用时条件占位已被抑制，不再重复计。
        targets = [item for item in requests if item.store_node is cfg]
        if not targets:
            targets = [request]
        for target in targets:
            for call in (target.calls or [-1]):
                print("      %16s → 请求: %s @%s#%d  供给键 %s"
                      % ("", target.label, store_label, call, sorted(keys)))
                target.supplies.update(keys)
                provided.update(keys)
    for cfg in ambiguous_store_configs:
        for request in requests:
            if request.store_node is not cfg:
                continue
            if request not in _ambiguous_requests:
                _ambiguous_requests.add(request)
                request.unknown.update(needed)
                request.supplies.clear()
                request.notes.append("注册名对应多个 store 节点，不任选其一")
            print("      %16s → 请求: %s @%s  [未核对] 注册名有歧义"
                  % ("", request.label, request.location))
    for request in requests:
        if any("注册名" in note for note in request.notes):
            print("      %16s → 请求: %s @%s  [未核对] 注册名有歧义：%s"
                  % ("", request.label, request.location, sorted(request.unknown)))

    # ---- 直属 beforeload 后的有效键：按源码顺序覆盖/追加/合并，结果只作用于所属请求 ----
    _beforeload_removed: set[str] = set()
    for request in requests:
        js = (store_beforeload_by_cfg.get(id(request.store_node))
              if request.store_node is not None else None)
        if not js:
            continue
        _before = set(request.supplies)
        _beforeload_need = carrier_needs.get(request.carrier, needed)
        _present, _unknown_keys, _residual_unknown, _notes = _beforeload_param_effect(
            js, _before)
        request.supplies = set(_present)
        # 逐键：确定未知的键 + 其余键未知时，所有未证明保留的需求键都未核对。
        _uncertain = {key for key in _unknown_keys if key in _beforeload_need}
        if _residual_unknown:
            _uncertain.update(key for key in _beforeload_need
                              if key not in _present)
        request.unknown.update(_uncertain)
        for note in _notes:
            request.notes.append(note)
        _removed = sorted(key for key in _before - _present
                          if not _residual_unknown and key not in _unknown_keys)
        _beforeload_removed.update(_removed)
        print("      %16s → 请求: %s @%s  直属 beforeload 有效键 %s"
              % ("", request.label, request.location, sorted(_present)))
        if _removed:
            print("      %16s    └ 事件前键未保留: %s" % ("", _removed))
        for note in _notes:
            print("      %16s    └ %s" % ("", note))
        if _uncertain:
            print("      %16s    └ [未核对] 直属 beforeload 后的键集合不完整" % "")

    # 事件后已无任何请求保留的键，不再计入「页面送出」与「store 自身 params 提供」。
    for _key in sorted(_beforeload_removed):
        if not any(_key in request.supplies for request in requests):
            provided.discard(_key)
            store_keys.discard(_key)

    if carrier_failed:
        # ⛔ 读不出 ≠ "载体没需求"：逐条列路径与原因，并标明本次核对未完成（码值在下方出口统一给）
        print("\n  [FAIL] SQL 载体读取失败 %d 处 ⇒ 本次核对**未完成**（缺参与未核对结论不完整）："
              % len(carrier_failed))
        for _t, _w in carrier_failed[:10]:
            print("         · %s.xwl：%s" % (_t, _w))
        if len(carrier_failed) > 10:
            print("         ...（另有 %d 处读取失败）" % (len(carrier_failed) - 10))

    # 真白名单：`sys.*` / `Str.*`（以及工程在 `wb/system/var.json` 里自定义的命名空间）
    # **不计 miss** —— 它们由框架往 request 里塞，不需要页面提供。
    # ⭐ **一次上下文只读一次**：下面前后两个出口（`needed` 为空的早返／末行）复用同一结果；
    #   读失败必须进入两边的 `_read_fail` —— 否则「页面无参数需求 ＋ var.json 读不出」的早返会把
    #   失败漏掉、rc 假绿（复核退回项）。
    prefixes, _pref_fail = builtin_prefixes(args.file)
    if _pref_fail is not None:
        print(f"  [FAIL] 读依赖失败：{_pref_fail[0]}（{_pref_fail[1]}）—— "
              "「框架内置变量」判定不完整（已按内置兜底继续，但本次核对**未完成**）")
    if not needed:
    # 空 store 与无参数之别："页面**压根没有 store**"与"**有 store、但 SQL 侧无 `{?名?}`／`app.get`**"是两种
        #   不同处境，合并成一句 `（SQL 侧没有 {?…?} / app.get，跳过交叉核对）` ⇒ 易被读成
        #   "已核对完成" ⇒ **拆成两句**（本行属**默认面输出变更**，已列入本段声明的**默认面变更清单**）。
    # 警告级别前缀：这两句**无条件**前置 `[warn] ` 级别前缀 —— 原**无级别前缀** ⇒ 与"已核对完成"肉眼难分。
        #   ⚠️ `rc` 在**默认面**不变（不给 `--strict` 时本分支恒 `return 0`）；⭐ **但给了 `--strict`
        #     且确悬空时**，本分支会由下方早返出口 `return 1`（原写「恒 `return 0`」与下方早返 `return 1` 出口矛盾，已改正）。
        #   ⭐ 本行**是**默认面输出变更 ⇒ 已列入本段声明的**默认面变更清单**。
        if stores:
            print("\n[warn] （有 %d 个 store，但 SQL 侧没有 {?…?} / app.get，跳过交叉核对）" % len(stores))
        else:
            print("\n[warn] （未发现 store，跳过交叉核对）")
        _emit_mxwl_target_notes(args, dangling_targets, placeholder_targets, module_placeholder_notes)
        _tail = _print_params_tail(args, root, text, [cfg for cfg, _l, _i in stores], field_set,
                                   target_is_carrier=_target_is_carrier)
        # 读依赖失败（载体／`var.json`／反查扫描）⇒ 本次核对未完成：默认与 `--strict` 均 rc=2；
        #   但 `--strict` 下若另有**已确认内容失败**（确悬空）⇒ 汇总 rc=1（上面已逐条列出读取失败）。
        #   ⚠️ `_pref_fail` 必须并入本出口：无 needed 的页面同样可能读不出 var.json（复核退回项）。
        _read_fail = list(carrier_failed)
        if _pref_fail is not None:
            _read_fail.append((_pref_fail[0], _pref_fail[1]))
        if _tail and _tail.get("n_failed"):
            _read_fail += list(_tail["failed"])
        if _read_fail:
            print("  [FAIL] 依赖读取失败 %d 处 ⇒ 本次核对**未完成**（缺参/未核对结论不完整）：%s"
                  % (len(_read_fail), "、".join(str(_p) for _p, _w in _read_fail[:8])))
        # 取数 url 完整性判失败（⭐ **早返出口**）：**"悬空-only"页**（页面无参数需求、只悬空）走的正是本出口
        #   ⇒ ⛔ 只改末行 ⇒ 该形态仍 `rc=0`。⚠️ 上方那两条「跳过交叉核对」的 `[warn]` **原文案一字不动**
        #   （它们是**默认面**）⇒ 本出口只在 `--strict` 且**确悬空**时**追加一句**、并把 rc 抬到 1。
        if dangling_targets and getattr(args, "strict", False):
            print("         ⚠️ 已跳过交叉核对，**但存在 %d 处悬空取数 url**，按 `--strict` 判失败（rc=1）。"
                  % len(dangling_targets))
            return 1
        if getattr(args, "strict", False) and _incomplete_before_clear:
            print("         ⚠️ 已跳过交叉核对，**但存在请求目标或动态参数附着未知**，"
                  "按 `--strict` 判未核对（rc=2）。")
            return 2
        if _read_fail:
            return 2
        return 0

    # 真白名单 `prefixes`（含 `var.json` 读失败 `_pref_fail`）已在 `if not needed` 之前**一次读入并上报**，
    # 本段直接复用，⛔ 不再重复读第二遍。
    # ---- 逐请求、逐名字判定：已提供 / 内置 / 带点疑似内置 / 未核对 / 确缺参 ----
    miss_by_carrier: dict[str, list] = {}     # 载体显示名 → 确缺参名字列表
    unknown_by_carrier: dict[str, list] = {}  # 载体显示名 → 未核对名字列表
    request_ok: list[_Request] = []
    for request in requests:
        _needset = (set() if request.carrier is None
                    else carrier_needs.get(request.carrier, needed))
        call_positions = request.calls or [-1]
        for call_pos in call_positions:
            _disp = _request_location(request, request.location, call_pos)
            _local_miss: list[str] = []
            _local_unknown: list[str] = []
            for n in sorted(_needset):
                if n.startswith(prefixes):
                    continue
                if "." in n:
                    continue
                # 未知影响优先于已证明供给：helper/别名/未执行函数可能整体替换或删除键，
                # 已存在的供给不能把 unknown 遮成 [ok]。
                if (n in request.unknown
                        or (n in unattrib and request.kind == "条件性 store 配置契约")
                        or any("无法静态核对" in note for note in request.notes)):
                    _local_unknown.append(n)
                    unknown_by_carrier.setdefault(_disp, []).append(n)
                    continue
                if n in request.supplies:
                    continue
                _local_miss.append(n)
                miss_by_carrier.setdefault(_disp, []).append(n)
            if _local_miss:
                print("  [缺参] %s：%s" % (_disp, sorted(_local_miss)))
            elif _local_unknown:
                print("  [未核对] %s：%s" % (_disp, sorted(_local_unknown)))
            elif request.incomplete:
                print("  [未核对] %s：请求目标或动态参数附着未知（未完成）" % _disp)
            else:
                print("  [ok] %s：需求键 %s 均有本请求供给" % (_disp, sorted(_needset)))
                request_ok.append(request)

    # 展示口径：`provided`（全页已证明送出并集）与 `needed`（全页需求并集）
    miss = sorted({n for ns in miss_by_carrier.values() for n in ns})
    unknown = sorted({n for ns in unknown_by_carrier.values() for n in ns})
    # 兼容既有「页面送了但 SQL 未用到」：用剥离类型前缀后的比较集
    need_cmp = {strip_sql_type_prefix(n, provided) for n in needed
                if not n.startswith(prefixes)}
    extra = sorted(n for n in provided if n not in need_cmp)
    print("\n=== 交叉核对 ===")
    print(f"  页面送出 {len(provided)} 个: {sorted(provided)}")
    if store_keys:
        print(f"    └ 其中 **store 自身 params 提供 {len(store_keys)} 个**: {sorted(store_keys)}")
    if ignored_store_params:
        print(f"    [note] {len(ignored_store_params)} 个 store 的 `params` 不是对象字面量，已忽略: "
              + ", ".join("itemId=%s %r" % (i, v) for i, v in ignored_store_params[:3]))
    print(f"  SQL 侧需要 {len(needed)} 个 —— 按来源分桶：")
    print(f"    · dataprovider sql/totalSql 的 `{{?名?}}`: {sorted(need_sql)}")
    print(f"    · serverScript 的 `{{?名?}}` / `app.get(名)`（**请求级参数**）: {sorted(need_req)}")
    print("  （归属口径：每笔供给只给**同一请求身份**背书；跨 store／调用点不互相顶替）")
    if miss:
        print(f"  [warn] SQL 需要但页面未发现来源（确缺参）: {miss}")
        for _d, _ns in sorted(miss_by_carrier.items()):
            print(f"         · {_d} 需要但无本请求供给: {sorted(_ns)}")
        print("         可能来自：上级容器 / 其它请求（Wb.request）/ sys.* 等框架内置变量；"
              "**由调用方页面传入**的那一类本工具不核对")
        print("         能力边界：只看**这一个页面**静态可见的来源。`Wb.open({params})` 传进本页的键"
              "写在调用方页面里，要核对请到调用方页面去跑")
        # 缺来源留痕（**终态口径**）：`params` 缺来源**默认只告警（rc=0）**；要阻塞须显式加 `--strict`（rc=1）。
        if getattr(args, "strict", False):
            print("         [note] 已按 `--strict` 判失败（rc=1）—— 要不阻塞就不加它。")
        else:
            print("         [note] 默认只告警（rc=0）；要让它阻塞请加 `--strict`。")
    else:
        if (not unknown and not any(request.unknown for request in requests)
                and len(request_ok) == len(requests)):
            print("  [ok]   SQL 需要的参数在页面侧都能找到来源")
    if unknown:
        print(f"  [note] 无法静态核对的参数（未核对）: {unknown}")
        for _d, _ns in sorted(unknown_by_carrier.items()):
            print(f"         · {_d} 需要、仅存在无法归属的供给: {sorted(_ns)}")
        print("         ⚠️ 这些名字存在供给，但供给无法静态关联到具体请求目标 ⇒ 既不能判绿也不能判缺。")
    if extra:
        print(f"  [info] 页面送了但 SQL 未用到: {extra}")
    print("\n  提示：参数名 = 控件 `itemId`；改了 itemId 或把控件移出容器都会**静默失效**（取到空值）。")
    _emit_mxwl_target_notes(args, dangling_targets, placeholder_targets, module_placeholder_notes)
    _tail = _print_params_tail(args, root, text, [cfg for cfg, _l, _i in stores], field_set,
                               target_is_carrier=_target_is_carrier)
    # 读依赖失败（SQL 载体／`var.json`／反查扫描）⇒ 本次核对未完成：
    #   默认与 `--strict` 均 rc=2；`--strict` 下若另有**已确认内容失败**（确缺参／确悬空）⇒ 汇总 rc=1，
    #   并同时列出读取失败；默认档原本仅告警的缺参**不因并存而升级**（是否 2 只看读失败本身）。
    _read_fail = list(carrier_failed)
    if _pref_fail is not None:
        _read_fail.append((_pref_fail[0], _pref_fail[1]))
    if _tail and _tail.get("n_failed"):
        _read_fail += list(_tail["failed"])
    if _read_fail:
        print("  [FAIL] 依赖读取失败 %d 处 ⇒ 本次核对**未完成**（缺参/未核对结论不完整）：%s"
              % (len(_read_fail), "、".join(str(_p) for _p, _w in _read_fail[:8])))
    # 取数 url 完整性判失败（⭐ **末行出口**）：已确认缺参（`miss`）／真·悬空 url ⇒ `--strict` 下 rc=1；
    #   仅「未核对」⇒ `--strict` 下 rc=2（输入不可静态判定，非内容判据失败）；否则 rc=0。
    #   ⛔ 显式占位不计入 `dangling_targets`（分类见 `_classify_mxwl_target`）⇒ 占位豁免继续生效。
    if getattr(args, "strict", False):
        if miss or dangling_targets:
            return 1
        if unknown or unattached:
            return 2
        if _incomplete_before_clear or any(request.incomplete for request in requests):
            return 2
        if _read_fail:
            return 2
        return 0
    if _read_fail:
        return 2
    return 0


# --------------------------------------------------------------------------- #
# dump / sql / events
# --------------------------------------------------------------------------- #
def cmd_dump(args) -> int:
    try:
        # `loader=True`：`dump` 是**只读**命令 ⇒ 与 `check` ④ / `params` 走同一份宽容面。
        _text, _has_bom, obj = load_xwl(args.file, loader=True)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    print(json.dumps(obj, ensure_ascii=False, indent=2))
    return 0


def cmd_sql(args) -> int:
    try:
        _text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    items = collect_sql(obj)
    if not items:
        print("(未找到含 'sql' 的键)", file=sys.stderr)
        return 1
    for i, (key, sql) in enumerate(items, 1):
        print(f"----- [{i}/{len(items)}] key={key} -----")
        print(sql)
    return 0


# 事件导出的**文件名**只由「序号 + 安全标签」构成（标签由事件键清洗而来）：
#   · 保留 `[A-Za-z0-9_-]`，其余**逐字符**替换成 `_`；截断到 60 字符（防超长名撞系统上限）；
#   · 全被替换（如纯中文键）⇒ 标签退化为空 ⇒ 文件名只留序号：`event_<序号>.js`。
#   ⚠️ `.` **不保留** —— 这样不必再单独判"以点开头的段"（`..` 之类压根成不了标签）。
_EVENT_TAG_BAD = re.compile(r"[^A-Za-z0-9_-]")
_EVENT_TAG_MAX = 60


def _event_file_tag(name: str) -> str:
    """把事件键清洗成文件名里的**安全标签**；空串表示"没有可用标签"（省略标签段）。

    ⚠️ 不做 `str(name)` 兜底：`events` 的键来自 JSON，恒为 `str`；留着转换只会把
    "上游给了非串"这件事**静默转成看起来正常**（与清单侧 `str(it)` 同族的病）。
    """
    tag = _EVENT_TAG_BAD.sub("_", name)[:_EVENT_TAG_MAX]
    if not tag or set(tag) == {"_"}:
        return ""
    return tag


def _ensure_within(outdir: str, fp: str, out_real: str | None = None) -> None:
    """校验 `fp` 的**真实落点**仍在 `outdir` 之内；越界抛 `XwlWriteError`。

    为什么"名字已白名单化"还要这道校验：清洗管的是**输入**（名字里没有分隔符），管不了
    **平台行为** —— 大小写折叠、8.3 短名、符号链接（`outdir` 自身是链接，或目录里那个"安全名"
    其实是通向别处的链接）都会让同一个名字落到目录外。两者防的是不同层，⛔ 不能互相替代。

    `out_real` 是**可选的预计算值**（`realpath(abspath(outdir))`）：`outdir` 在一次运行内不变，
    批量导出时每文件重算是纯浪费。默认 `None` ⇒ 在本函数内算（保持单点直调时的自足性），
    ⚠️ 但调用方**必须**把校验留在每个 `fp` 上——⛔ 不许"缓存了 outdir 就把校验也跳过"。

    ⚠️ ⛔ 不许用 `str.startswith` 判前缀：它比的是**字符串**、不是**路径**（`/out` 与 `/out2`
    这种近邻前缀，以及大小写/短名/链接，都能骗过它）。
    """
    if out_real is None:
        out_real = os.path.realpath(os.path.abspath(outdir))
    fp_real = os.path.realpath(os.path.abspath(fp))
    try:
        rel = os.path.relpath(fp_real, out_real)
    except ValueError:
        # 跨盘：`realpath` 解析后落在**另一个驱动器**上（如 outdir 里那个安全名是指向 D: 的链接）
        #   ⇒ `relpath` 抛 ValueError。这一支不是死代码，按越界处理。
        raise XwlWriteError("导出落点越界：%s（outdir=%s）" % (fp, outdir)) from None
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        raise XwlWriteError("导出落点越界：%s（outdir=%s）" % (fp, outdir))


def cmd_events(args) -> int:
    try:
        _text, _has_bom, obj = load_xwl(args.file)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    events = collect_events(obj)
    if not events:
        print("(无 events 节点)", file=sys.stderr)
        return 1
    if args.outdir:
        # 建目录**也**走统一写盘出口：原来这句是裸调用，`main()` 只 catch `XwlWriteError`
        #   ⇒ `--outdir` 指到普通文件／无权限目录时会甩一段 Python traceback（本仓明令禁止）。
        try:
            os.makedirs(args.outdir, exist_ok=True)
        except OSError as exc:
            # 措辞与 `_write_file` 同形（`getattr(exc, "strerror", None) or exc`），且必须点名「导出目录」——
            #   断言要看"红的是这一条"，不能只判"非零"（别的失败也非零）。
            raise XwlWriteError("无法创建导出目录 %s：%s"
                                % (args.outdir, getattr(exc, "strerror", None) or exc)) from None
        written = []
        # `outdir` 在一次运行内不变 ⇒ `realpath` 在**循环外**算一次；每个 `fp` 的那次仍逐文件算。
        _out_real = os.path.realpath(os.path.abspath(args.outdir))
        for i, (name, code) in enumerate(events, 1):
            tag = _event_file_tag(name)
            fname = f"event_{i}_{tag}.js" if tag else f"event_{i}.js"
            fp = os.path.join(args.outdir, fname)
            _ensure_within(args.outdir, fp, _out_real)   # 落点**独立**校验（⛔ 不靠"名字已清洗"）
            # 只有写入成功后才能宣称覆盖；失败由统一写盘出口返回 rc=2。
            had_existing = os.path.exists(fp)
            write_text(fp, code.replace(CRLF, "\n"))
            if had_existing:
                print("[note] 已存在、已覆盖：%s" % fname)
            written.append((fp, name))
        print(f"已导出 {len(written)} 个事件 JS -> {args.outdir}")
        for fp, name in written:
            print(" ", fp)
            # 文件名与事件键**可能不是同一个串**（键已被清洗成标签）⇒ 紧跟一行原键。
            #   位置选"导出清单"而不是 `--help`／`references/`：这是"用 `--outdir` 就一定看得见"的地方。
            print("   ← 原事件键：%s" % json.dumps(name, ensure_ascii=False))
    else:
        for i, (name, code) in enumerate(events, 1):
            print(f"----- [{i}/{len(events)}] events.{name} -----")
            print(code)
    return 0


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
# `--help` 纪律（与 references/workflow-notes.md 的落点分流表同源）：
#   1. `help=` 保持 ≤1 短行；细节进参数 help 或 `epilog`；
#   2. `epilog` 不进顶层 `--help` ⇒ 用法示例一律走 `epilog`；
#   3. 永不为"承载内容"新增选项（那会成为新的对外能力）；
#   4. 超出的长示例 → `references/` 或 `examples/README.md`（已在）。
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="xwl.py", description="WebBuilder .xwl 文件处理工具"
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check",
                       help="十项校验：8 项判定 + 2 项默认只提示（⑧ 加载链 / ⑪ 槽位供给与重复列；"
                            "⑪ --strict 升级）；--controls 另校 ⑨")
    c.add_argument("files", nargs="+", help="一个或多个 .xwl 文件")
    c.add_argument("--node", help="node 可执行文件路径")
    c.add_argument("--no-js", action="store_true", help="跳过事件 JS 语法校验")
    c.add_argument("--no-itemid", action="store_true", help="跳过注册键重名分级检查")
    c.add_argument("--no-cfgtype", action="store_true",
                   help="跳过 ⑩ configs 值类型校验（本项默认即最严档：FAIL、进 rc）")
    c.add_argument("--strict", action="store_true",
                   help="⑪ 槽位供给与重复列改为 FAIL 并进 rc（默认只警告，不进 rc）")
    c.add_argument("--controls", metavar="CONTROLS",
                   help="设计器控件注册表路径（wb/system/controls.json）；**给了才**校 configs 键 "
                        "与 configs 内联 [js]（缺省不校、也不自动找）")
    c.add_argument("--style-check", choices=["warn", "error"],
                   help="代码可读性检查（warn 提示，error 拒绝违规）")
    c.set_defaults(func=cmd_check)

    e = sub.add_parser("edit", help="文本级安全替换（锚点按目标换行归一、断言出现次数、拍平多行时警示）")
    e.add_argument("target", help="要就地修改的 .xwl 文件")
    e.add_argument("--old-file", required=True, help="锚点文本文件（要替换掉的那段）")
    e.add_argument("--new-file", required=True, help="替换文本文件（替换成的内容）")
    e.add_argument("--expect", type=int, default=1, help="期望锚点出现次数（默认 1）")
    e.add_argument("--dry-run", action="store_true",
                   help="不写盘；仍执行锚点断言、锚点/替换文件读取、候选解析、拍平提示"
                        "和事件 JS 写前门禁")
    e.add_argument("--backup", action="store_true", help="写 <target>.bak")
    e.add_argument("--node", help="node 可执行文件路径（缺省从 NODE_BIN 与 PATH 找）")
    e.add_argument("--no-js", action="store_true", help="跳过写盘后的事件 JS 语法校验")
    e.add_argument("--style-check", choices=["warn", "error", "off"], default="warn",
                   help="代码可读性检查（warn 提示，error 拒绝违规）")
    e.set_defaults(func=cmd_edit)

    pt = sub.add_parser("patch", help="结构级编辑：改对象 + 按设计器规则整份重建（推荐）。"
                                      "产出**永远是设计器原样**（所以没有 --safe）",
                        formatter_class=argparse.RawDescriptionHelpFormatter,
                        epilog="ops.json 是操作数组，path 是「键 / 数组下标」的列表，六种 op：\n"
                               "  [\n"
                               "    {\"op\": \"set\", \"path\": [\"title\"], \"value\": \"新标题\"},\n"
                               "    {\"op\": \"set\", \"path\": [\"@dataprovider\", \"configs\", \"sql\"],\n"
                               "     \"value\": \"select 1 from dual\"},\n"
                               "    {\"op\": \"insert\", \"path\": [\"children\"], \"index\": 0,\n"
                               "     \"value\": {\"configs\": {\"itemId\": \"firstBtn\"}, \"expanded\": false,\n"
                               "               \"children\": [], \"type\": \"button\"}},\n"
                               "    {\"op\": \"append\", \"path\": [\"children\", 0, \"children\"],\n"
                               "     \"value\": {\"configs\": {\"itemId\": \"newBtn\"}, \"expanded\": false,\n"
                               "               \"children\": [], \"type\": \"button\"}},\n"
                               "    {\"op\": \"delete\", \"path\": [\"children\", 0, \"children\"], \"index\": 3},\n"
                               "    {\"op\": \"insertKey\", \"path\": [\"@panel1\", \"configs\", \"itemId\"],\n"
                               "     \"value\": \"p1\", \"before\": \"hidden\"},\n"
                               "    {\"op\": \"strReplace\", \"path\": [\"@btn1\", \"events\", \"click\"],\n"
                               "     \"old\": \"旧文案\", \"new\": \"新文案\", \"expect\": 1},\n"
                               "    {\"op\": \"set\", \"path\": [\"@panel1\", \"configs\", \"newKey\"],\n"
                               "     \"value\": \"v\", \"create\": true}\n"
                               "  ]\n"
                               "insertKey 把对象键插到指定位置（before/after/index 三选一，缺省末尾）：键已存在则改值并移到该位置，键不存在则建在该位置（自授权，新建的键会以 [note] 列出来可见）。⚠️ 拼块（多条 insertKey）用 before:<固定兄弟>（正序）或 index 递增；⛔ 别共用 after:／同一 index（会逆序）。\n"
                               "strReplace 对已存在的字符串字段做局部替换：old 非空、new 可为 \"\" 删除、expect 缺省 1（正整数或 \"all\"）；old==new 幂等；精确匹配不做 \\r\\n→\\n 改写，归一后可命中会在报错中提示换行差异。\n"
                               "ops 按顺序执行，path 按执行到那一步时的结构解释。\n"
                               "set 到**原本不存在的键**默认被拒绝（rc=2）：要么给该 op 加 \"create\": true（这是逃生开关，逐条放行）、要么命令行加 --allow-new-key（全局放行）；写到已存在的键上不受影响。\n"
                               "\n"
                               "path 里的对象键优先用 @itemId（数组元素仍用下标），重名时不猜顺序：\n"
                               "  [\"@名字#N\"]              点名第 N 个（N 从 1 起）\n"
                               "  [\"@外\", \"@内\", …]          串联 @，后一段只在上一段子树里找\n"
                               "  [\"@名字\", \"children\", 0]     按父子关系只改真正要改的那个")
    pt.add_argument("file", help="要修改的 .xwl 文件")
    pt.add_argument("--ops", required=True,
                    help="ops JSON 文件：set/insertKey/insert/append/delete/strReplace 的数组")
    pt.add_argument("--indent", type=int, default=1, help="缩进因子（设计器固定用 1，一般不用改）")
    pt.add_argument("--eol", choices=["auto", "lf", "crlf"], default="auto",
                    help="换行：auto=沿用原文件（只有一种换行就沿用它；混用时只在 CRLF/LF 取多数、"
                         "等量取 CRLF、CR 不投票；无换行回退 lf）；lf / crlf=指定")
    pt.add_argument("--dry-run", action="store_true", help="只显示将产生的 diff，不写入")
    pt.add_argument("--backup", action="store_true", help="写盘前先备份为 <file>.bak")
    pt.add_argument("--allow-new-key", action="store_true",
                    help="这是逃生开关：全局放行新建键，恢复旧行为（不给则新建键默认被拒绝、rc=2）")
    pt.add_argument("--slot-check", choices=["warn", "error"], default="error",
                    help="写前 ⑪：warn=告警并继续；error=本次新增即 rc=1（default: error）")
    pt.add_argument("--node", help="node 可执行文件路径（缺省从 NODE_BIN 与 PATH 找）")
    pt.add_argument("--no-js", action="store_true", help="跳过写盘后的事件 JS 语法校验")
    pt.add_argument("--style-check", choices=["warn", "error", "off"], default="error",
                   help="代码可读性检查（default: error；warn 仅提示放行，off 跳过留痕）")
    pt.set_defaults(func=cmd_patch)

    pm = sub.add_parser("params", help="检查「页面 → store → SQL 文件」的传参链路（参数名交叉核对）")
    pm.add_argument("file", nargs="?", help="页面 xwl（配 --list-fields 时可省略）")
    pm.add_argument("--module-root", help="wb/modules 的绝对路径（缺省从文件位置向上找）")
    pm.add_argument("--controls", help="wb/system/controls.json；给了就从注册表推导「取值控件」类型")
    pm.add_argument("--list-fields", action="store_true", help="只打印取值控件类型清单后退出")
    pm.add_argument("--upstream", action="store_true",
                    help="跨页反查（默认关）：扫模块根；候选不并入已证明供给。缺参/悬空 0/1，"
                         "读取失败 2/2，读取失败并存 2/1，仅未核对 0/2（默认/strict）；"
                         "未定位模块根则跳过；上游候选仅供展示")
    pm.add_argument("--strict", action="store_true",
                    help="确缺参或确悬空 rc=1；仅未核对、依赖读取失败 rc=2；"
                         "读取失败与已确认内容失败并存 rc=1。默认缺参只告警，依赖读取失败仍 rc=2")
    pm.set_defaults(func=cmd_params)

    pa = sub.add_parser("paths", help="列出可编辑字段位置（sql / totalSql / serverScript / url），供 patch 用")
    pa.add_argument("file", help="要列出可编辑字段的 .xwl 文件")
    pa.add_argument("--json", action="store_true",
                    help="以 JSON 输出（file 与 items；每项含 field/type/itemId/length/raw_path/at_path/"
                         "dup_count/preview）")
    pa.set_defaults(func=cmd_paths)

    n = sub.add_parser("new", help="从零生成一个 xwl 文件（内置设计器骨架，不需要种子文件）")
    n.add_argument("out", help="输出路径；默认拒绝覆盖已存在文件（除非 --force，或改用 patch）")
    n.add_argument("--kind", choices=["page", "sql"], default="page",
                   help="page=独立页面（顶层 + 空 module）；sql=SQL 载体（module→dataprovider）")
    n.add_argument("--from-json", dest="from_json",
                   help="改用这个 JSON 文件的顶层对象（给了它则忽略 --kind / --title / --roles）")
    n.add_argument("--title", default="", help="页面标题（title）")
    n.add_argument("--roles", default=None,
                   help='角色权限，逗号分隔（如 "default" / "default,developer"）；给空串得到 {}')
    n.add_argument("--eol", choices=["lf", "crlf"], default="lf",
                   help="换行：lf=设计器写在服务器上的产物形态（默认）；crlf=Windows 工作区形态"
                        "（new 无 auto —— 新文件没有源可沿用，直接选一种）")
    n.add_argument("--indent", type=int, default=1, help="缩进因子（设计器固定用 1，一般不用改）")
    n.add_argument("--force", action="store_true", help="允许覆盖已存在的文件")
    n.add_argument("--slot-check", choices=["warn", "error"], default="error",
                   help="写前 ⑪：warn=告警并继续；error=发现问题即 rc=1（default: error）")
    n.add_argument("--dry-run", action="store_true", help="只打印将写入的内容，不写盘")
    n.add_argument("--node", help="node 可执行文件路径（缺省从 NODE_BIN 与 PATH 找）")
    n.add_argument("--no-js", action="store_true", help="跳过写盘后的事件 JS 语法校验")
    n.add_argument("--style-check", choices=["warn", "error", "off"], default="error",
                   help="代码可读性检查（default: error；warn 仅提示放行，off 跳过留痕）")
    n.set_defaults(func=cmd_new)

    fld = sub.add_parser("folders", help="folder.json（设计器导航树索引）一致性检查 / 登记")
    fld.add_argument("path", help=".xwl 文件，或要递归检查的目录")
    fld.add_argument("--register", nargs="?", const="", default=None, metavar="NAME",
                     help="写操作：把文件登记到所在目录 folder.json 的 index 末尾。"
                          "可裸用（--register）；NAME 值在 path 已指到文件时会被忽略，仅为兼容保留")
    fld.add_argument("--dry-run", action="store_true", help="只打印 before/after，不写盘")
    fld.set_defaults(func=cmd_folders)

    ii = sub.add_parser("itemids", help="注册键重名分级报告（按 normalName||itemId；候选清单 + 建议值），只读",
                        formatter_class=argparse.RawDescriptionHelpFormatter,
                        epilog="常用三个选项（另有 --fix / --controls / --json）：\n"
                               "  --dups-only   只列重名组（长报告时用）\n"
                               "  --name NAME   只看一个名字的全部候选（itemId 或注册键）\n"
                               "  --suggest     生成改名 ops 草稿（需人工确认后再 patch）")
    ii.add_argument("file", help="要检查的 .xwl 文件")
    ii.add_argument("--name", help="只点名一个 itemId 或注册键（normalName||itemId），打印候选清单与建议值")
    ii.add_argument("--dups-only", action="store_true", help="benign 组不展开（长报告时用）")
    ii.add_argument("--suggest", action="store_true", help="输出「改名 ops 草稿」JSON（需人工确认后再 patch）")
    ii.add_argument("--fix", choices=["auto", "normalName", "itemId"], default="auto",
                    help="--suggest 用哪种修法：auto=能补 normalName 就补（默认）")
    ii.add_argument("--controls", help="wb/system/controls.json；缺省从文件位置向上自动找")
    ii.add_argument("--json", action="store_true",
                    help="机器可读输出（groups[] 的 name=注册键，另含 itemIds/registryName）")
    ii.set_defaults(func=cmd_itemids)

    sr = sub.add_parser("sqlrefs", help="检查 SQL 文件里 serverScript ↔ dataprovider 的引用是否自洽")
    sr.add_argument("file", help="要检查自洽性的 SQL 载体 .xwl 文件")
    sr.set_defaults(func=cmd_sqlrefs)

    dg = sub.add_parser("diffguard",
                        help="相对 git 基线检测「多行内容被压平」（格式校验查不出的那类损坏）")
    dg.add_argument("targets", nargs="+", metavar="PATH", help=".xwl 文件，或要递归检查的目录（可给多个）")
    dg.add_argument("--rev", default="HEAD", help="比对基线（默认 HEAD；也可给 origin/main 等）")
    dg.add_argument("--strict", action="store_true",
                    help="疑似优先 rc=1；仅检查未完成或全部跳过 rc=2；部分跳过只记 note；"
                         "默认疑似仍只告警（rc=0）")
    dg.set_defaults(func=cmd_diffguard)

    sc = sub.add_parser("schema", help="查设计器控件注册表：某控件合法的 configs / events",
                        formatter_class=argparse.RawDescriptionHelpFormatter,
                        epilog="标准控件节点的键集合只有两种（键序固定）：\n"
                               "  [\"configs\", \"expanded\", \"children\", \"type\"]\n"
                               "  [\"configs\", \"expanded\", \"children\", \"type\", \"events\"]\n"
                               "少写 expanded / children 通常有默认值兜底，但会与设计器产物不一致；\n"
                               "用 --skeleton 生成骨架最稳。itemId 是工具寻址用的（@itemId）；运行时 app.<名> 取的是注册键（normalName||itemId）、必须唯一。\n"
                               "\n"
                               "例：\n"
                               "  xwl.py schema button --controls <工程>/wb/system/controls.json --skeleton")
    sc.add_argument("type", nargs="?", help="控件 id，如 button / grid / store；省略需配 --list")
    sc.add_argument("--controls",
                    help="设计器控件注册表路径（工程里是 wb/system/controls.json）；"
                         "省略时从 cwd 向上/向下有限探测，命中唯一一份才用、多份冲突拒绝猜测")
    sc.add_argument("--list", action="store_true", help="列出全部控件 id")
    sc.add_argument("--tree", action="store_true", help="按设计器面板分组打印控件树（含库/容器标记）")
    sc.add_argument("--skeleton", action="store_true", help="顺便输出设计器同款最小骨架节点")
    sc.add_argument("--json", action="store_true",
                    help="以 JSON 输出（供工具消费；与 --observed 同用时含实测段）")
    sc.add_argument("--observed", metavar="ROOT", nargs="?", const="__auto__",
                    help="统计该控件类型在语料里**实测**用过的 configs 键＋频次"
                         "（缺省语料根由 --controls 推出；可显式给 ROOT）")
    sc.set_defaults(func=cmd_schema)

    d = sub.add_parser("dump", help="按加载器规则解析后美化输出（拿不准嵌套层级时用它核对）")
    d.add_argument("file", help="要解析并美化输出的 .xwl 文件")
    d.set_defaults(func=cmd_dump)

    x = sub.add_parser("expand", help="规范成设计器同款多行形态（解析→按设计器算法重排，含语义等价比对）")
    x.add_argument("file", help="要规范成设计器形态的 .xwl 文件")
    x.add_argument("--out", help="输出到另一个文件（缺省原地覆盖）")
    x.add_argument("--indent", type=int, default=1, help="缩进因子（设计器固定用 1，一般不用改）")
    x.add_argument("--eol", choices=["auto", "lf", "crlf"], default="auto",
                   help="换行符：auto=沿用原文件（默认）。只有一种换行就沿用它；混用时只在 CRLF/LF "
                        "取多数、等量取 CRLF（CR 不投票）；连一个换行符都没有时回退 lf。"
                        "lf=设计器写在服务器上的产物形态（换行随服务器而定，Linux 上为 LF）；"
                        "crlf=Windows 工作区形态")
    x.add_argument("--safe", action="store_true",
                   help="安全模式：不动值里的「字面反斜杠 + n」。与默认模式**语义等价**，"
                        "差异只在字节形态 —— 产出与设计器不一致，别用于要提交的文件")
    x.add_argument("--dry-run", action="store_true",
                   help="不写盘，只执行解析、重建和语义等价比对；"
                        "不执行写后复检（含事件 JS）")
    x.add_argument("--backup", action="store_true", help="原地覆盖时写 <file>.bak")
    x.add_argument("--node", help="node 可执行文件路径（缺省从 NODE_BIN 与 PATH 找）")
    x.add_argument("--no-js", action="store_true", help="跳过写盘后的事件 JS 语法校验")
    x.set_defaults(func=cmd_expand)

    s = sub.add_parser("sql", help="抽取 SQL 文本")
    s.add_argument("file", help="要抽取 SQL 文本的 .xwl 文件")
    s.set_defaults(func=cmd_sql)

    v = sub.add_parser("events", help="抽取事件 JS")
    v.add_argument("file", help="要抽取事件 JS 的 .xwl 文件")
    v.add_argument("--outdir", help="导出目录（缺省则打印到标准输出）")
    v.set_defaults(func=cmd_events)

    return p


def main(argv: list[str] | None = None) -> int:
    ensure_utf8_stdio()
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except XwlWriteError as exc:
        # 写盘失败属「前置条件不满足」——给可读提示 + 退出码 2，而不是抛 traceback
        print(f"[FAIL] {exc}")
        print("       可能原因：目标只读 / 所在目录不存在 / 路径过长 / 磁盘只读；")
        print("       若目标正被编辑器或同步工具占用，先关掉再试。")
        return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        # 下游提前关管道（如 `xwl.py dump big.xwl | head -1`）：不吐 traceback、按 0 退出。
        # ⚠️ 射程仅「**先读走一行**再关」这一种时序：Windows 上「一行都不读就 close」抛的是
        #    `OSError: [Errno 22]`、**不是** `BrokenPipeError` ⇒ 本条不覆盖它（⛔ 别扩到 catch
        #    `OSError`：那会把真错误一起吞掉）。
        # 先把 stdout 接回 devnull —— 否则解释器退出时再次 flush 会抛「Exception ignored」。
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except OSError:
            pass
        sys.exit(0)
