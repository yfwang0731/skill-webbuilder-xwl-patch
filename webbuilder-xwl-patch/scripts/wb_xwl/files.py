# -*- coding: utf-8 -*-
"""文件读写、字节与换行检测、安全路径、原子写盘、备份与终端编码。"""
from __future__ import annotations

import errno
import json
import os
import re
import shlex
import sys
import tempfile

BOM = b"\xef\xbb\xbf"

CRLF = "\r\n"

ANY_EOL_RE = re.compile(r"\r\n|\r|\n")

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

def read_bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


class DuplicateJsonKeyError(ValueError):
    """用户输入 JSON（--ops / --from-json）中存在重复键。"""

    def __init__(self, key: str, op_index: int | None = None):
        self.key = key
        self.op_index = op_index
        if op_index is not None:
            msg = f"第 {op_index} 个操作存在重复 JSON 键：{key!r}"
        else:
            msg = f"存在重复 JSON 键：{key!r}"
        super().__init__(msg)


def _locate_dup_key_op_index(raw: str, key: str) -> int | None:
    """当顶层为 JSON 数组时，尝试找出第一个含重复键 `key` 的元素序号（1-based）。"""
    s = raw.lstrip()
    if not s.startswith("["):
        return None
    dec = json.JSONDecoder()
    pos = raw.find("[") + 1
    idx = 0
    n = len(raw)
    while pos < n:
        while pos < n and raw[pos] in " \t\r\n,":
            pos += 1
        if pos >= n or raw[pos] == "]":
            break
        idx += 1
        try:
            _val, end = dec.raw_decode(raw, pos)
        except json.JSONDecodeError:
            return idx
        chunk = raw[pos:end]
        seen: dict[str, str] = {}
        try:
            def _probe(pairs):
                d = {}
                for k, v in pairs:
                    if k in d and "hit" not in seen:
                        seen["hit"] = k
                    d[k] = v
                return d
            json.loads(chunk, object_pairs_hook=_probe)
        except Exception:
            pass
        if seen.get("hit") == key:
            return idx
        pos = end
    return None


def load_json_no_dup_keys(path: str):
    """读取用户输入 JSON 文件并拒绝重复键（不改变 XWL 加载器规则）。"""
    with open(path, "r", encoding="utf-8-sig") as f:
        raw = f.read()

    def _check_pairs(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise DuplicateJsonKeyError(k)
            obj[k] = v
        return obj

    try:
        return json.loads(raw, object_pairs_hook=_check_pairs)
    except DuplicateJsonKeyError as exc:
        op_idx = _locate_dup_key_op_index(raw, exc.key)
        if op_idx is not None:
            raise ValueError(f"{path}：第 {op_idx} 个操作存在重复 JSON 键：{exc.key!r}") from exc
        raise ValueError(f"{path}：{exc}") from exc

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

def script_entry() -> str:
    """Return absolute path to scripts/xwl.py (parent of wb_xwl/)."""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "xwl.py").replace("\\", "/")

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

