"""自测共享运行时上下文：路径定位、副本校验、子进程执行与基础夹具常量。"""
from __future__ import annotations

import collections
import contextlib
import importlib
import importlib.util
import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parents[1]
DEV_REPO_ROOT = TESTS_DIR.parent
WORKSPACE_ROOT = DEV_REPO_ROOT.parent
SCRIPTS_DIR = DEV_REPO_ROOT / "scripts"
SELFTEST_ENTRY_PATH = str(SCRIPTS_DIR / "selftest.py")
SUITE_DIR = TESTS_DIR / "selftest_suites"
BASELINE_PATH = str(TESTS_DIR / "baseline.json")

SKILL_ROOT = os.environ.get(
    "XWL_SKILL_ROOT",
    str(DEV_REPO_ROOT / "webbuilder-xwl-patch"),
)

CRLF = "\r\n"

VALID = (
    "{" + CRLF
    + '  "title": "测试页",' + CRLF
    + '  "children": [' + CRLF
    + "    {" + CRLF
    + '      "xtype": "button",' + CRLF
    + '      "text": "测试",' + CRLF
    + '      "events": {' + CRLF
    + '        "click": "var a = app.x.getSelection();\\' + CRLF
    + "if (!a) { return; }\\" + CRLF
    + "Wb.info('ok');\"" + CRLF
    + "      }" + CRLF
    + "    }" + CRLF
    + "  ]," + CRLF
    + '  "sql": "select 1 from dual\\' + CRLF
    + 'where 1=1"' + CRLF
    + "}" + CRLF
)

EXPECT_JS_LINES = 3
_TMP_EV_RE = re.compile(r"xwl_ev_[A-Za-z0-9_]+\.js")
_Cap = collections.namedtuple("_Cap", ("returncode", "stdout", "stderr", "timed_out"))


def _norm_abs(path: str | os.PathLike) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(str(path))))


def xwl_script_path(skill_root: str | None = None) -> str:
    root = skill_root or SKILL_ROOT
    return os.path.join(root, "scripts", "xwl.py")


def verify_module_origin(mod, expected_root: str) -> None:
    """确认已加载模块确实来自目标目录，杜绝回退到全局安装副本。"""
    mod_file = getattr(mod, "__file__", None)
    if not mod_file:
        raise ImportError(f"已加载模块缺少 __file__，无法确认来源：{mod!r}")
    real_mod = _norm_abs(mod_file)
    real_root = _norm_abs(expected_root)
    try:
        common = os.path.commonpath([real_mod, real_root])
    except ValueError as exc:
        raise ImportError(f"模块来源跨盘符不匹配：got={mod_file} expected_root={expected_root}") from exc
    if common != real_root:
        raise ImportError(f"模块来源不符（疑似回退到其他副本）：got={mod_file} expected_root={expected_root}")


def load_xwl_module(skill_root: str | None = None):
    """从目标目录加载 XWL 运行时模块并核对来源。"""
    root = skill_root or SKILL_ROOT
    scripts_dir = os.path.join(root, "scripts")
    xwl_path = os.path.join(scripts_dir, "xwl.py")
    wb_init = os.path.join(scripts_dir, "wb_xwl", "__init__.py")
    if not os.path.isfile(xwl_path):
        raise ImportError(f"找不到 xwl.py：{xwl_path}")
    if os.path.isfile(wb_init):
        if scripts_dir not in sys.path:
            sys.path.insert(0, scripts_dir)
        loaded = sys.modules.get("wb_xwl")
        if loaded is not None:
            try:
                verify_module_origin(loaded, scripts_dir)
            except ImportError:
                for k in list(sys.modules):
                    if k == "wb_xwl" or k.startswith("wb_xwl."):
                        del sys.modules[k]
        pkg = importlib.import_module("wb_xwl")
        verify_module_origin(pkg, scripts_dir)
        spec = importlib.util.spec_from_file_location("xwl_launcher", xwl_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法为 {xwl_path} 建立加载器")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        verify_module_origin(mod, scripts_dir)
        importlib.import_module("wb_xwl.cli")
        return mod, None
    spec = importlib.util.spec_from_file_location("xwl", xwl_path)
    if spec is None or spec.loader is None:
        raise ImportError("无法为 xwl.py 建立模块加载器")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    verify_module_origin(mod, scripts_dir)
    required = ("build_parser", "find_node", "cmd_hint", "discover_controls")
    missing = [name for name in required if not hasattr(mod, name)]
    if missing:
        raise ImportError("xwl.py 缺少必需入口：%s" % "、".join(missing))
    return mod, None


_XWL_IMPORT_ERROR: str | None = None
try:
    xwl, _ = load_xwl_module(SKILL_ROOT)
except Exception as _exc:  # noqa: BLE001
    _XWL_IMPORT_ERROR = "%s: %s" % (type(_exc).__name__, _exc)
    xwl = None


def ensure_utf8_stdio() -> None:
    try:
        load_wb_module("files").ensure_utf8_stdio()
        return
    except Exception:
        pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def find_node() -> str:
    try:
        return load_wb_module("js").find_node() or ""
    except Exception:  # noqa: BLE001
        return ""


def gate_note(msg: str) -> None:
    print("[note] " + msg, file=sys.stderr)


def run_check(files: list[str], node: str | None):
    buf = io.StringIO()
    ns = type("NS", (), {"files": files, "node": node, "no_js": node is None})()
    with contextlib.redirect_stdout(buf):
        code = load_wb_module("check").cmd_check(ns)
    return code, buf.getvalue()


def run(fn, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = fn(type("NS", (), kw)())
    return code, buf.getvalue()


def cap_run(cmd, *, cwd=None, timeout=None, env=None, input=None, binary=False):
    with tempfile.TemporaryFile() as fo, tempfile.TemporaryFile() as fe:
        kw = {"cwd": cwd, "env": env, "stdout": fo, "stderr": fe, "timeout": timeout}
        if input is not None:
            kw["input"] = input.encode("utf-8") if isinstance(input, str) else input
        try:
            rc, to = subprocess.run(cmd, **kw).returncode, False
        except OSError as exc:
            if getattr(exc, "winerror", None) != 1920:
                raise
            time.sleep(0.2)
            rc, to = subprocess.run(cmd, **kw).returncode, False
        except subprocess.TimeoutExpired:
            rc, to = None, True
        fo.seek(0)
        out = fo.read()
        fe.seek(0)
        err = fe.read()
    if not binary:
        out = out.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
        err = err.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "\n")
    if to:
        m = "[TIMEOUT] 子进程超过 %ss 未退出，已终止" % timeout
        if binary:
            m = m.encode("utf-8")
            nl = b"\n"
        else:
            nl = "\n"
        err = (m + nl + err) if err else m
    return _Cap(rc, out, err, to)


def run_cli(argv: list) -> tuple:
    try:
        pr = cap_run([sys.executable, "-B", xwl_script_path(), *argv], timeout=120)
        return pr.returncode, (pr.stdout or ""), (pr.stderr or "")
    except Exception as exc:  # noqa: BLE001
        return None, "", "（CLI 起不来）%s: %s" % (type(exc).__name__, exc)


def run_cli_env(argv: list, env_extra: dict) -> tuple:
    env = dict(os.environ)
    env.update({k: str(v) for k, v in env_extra.items()})
    try:
        pr = cap_run([sys.executable, "-B", xwl_script_path(), *argv], timeout=120, env=env)
        return pr.returncode, (pr.stdout or ""), (pr.stderr or "")
    except Exception as exc:  # noqa: BLE001
        return None, "", "（CLI 起不来）%s: %s" % (type(exc).__name__, exc)


def cli_text(out: str, err: str) -> str:
    err = (err or "").strip()
    return out + (("\n[stderr] " + err) if err else "")


def win_path(p: str, api: str):
    if os.name != "nt":
        return None
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        fn = getattr(ctypes.windll.kernel32, api)  # type: ignore[attr-defined]
        fn(p, buf, 32768)
    except Exception:  # noqa: BLE001
        return None
    return buf.value or None


def rmtree_force(path: str) -> None:
    def _onerr(func, p, exc):
        try:
            os.chmod(p, 0o700)
            func(p)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_onerr)
    else:
        shutil.rmtree(path, onerror=_onerr)


STATE = {
    "ALLOW_NOGIT": False,
    "REQUIRE_ALL": False,
    "SUBCHECKS": {},
}


def _ensure_wb_scripts_on_path(skill_root: str | None = None) -> str:
    root = skill_root or SKILL_ROOT
    scripts_dir = os.path.join(root, "scripts")
    pkg_init = os.path.join(scripts_dir, "wb_xwl", "__init__.py")
    if not os.path.isfile(pkg_init):
        raise ImportError(f"缺少 wb_xwl 包：{pkg_init}")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    loaded = sys.modules.get("wb_xwl")
    if loaded is not None:
        try:
            verify_module_origin(loaded, scripts_dir)
        except ImportError:
            for k in list(sys.modules):
                if k == "wb_xwl" or k.startswith("wb_xwl."):
                    del sys.modules[k]
    return scripts_dir


def load_wb_module(name: str, skill_root: str | None = None):
    """显式加载 wb_xwl.<name> 并核对模块来源目录。"""
    scripts_dir = _ensure_wb_scripts_on_path(skill_root)
    mod = importlib.import_module(f"wb_xwl.{name}")
    verify_module_origin(mod, scripts_dir)
    return mod



def ensure_wb_scripts_on_path(skill_root: str | None = None) -> str:
    return _ensure_wb_scripts_on_path(skill_root)


# 模块导入时统一完成一次目标 wb_xwl 路径引导与来源核对（避免 24 个套件各自重复调用）。
try:
    _ensure_wb_scripts_on_path(SKILL_ROOT)
except ImportError:
    pass
