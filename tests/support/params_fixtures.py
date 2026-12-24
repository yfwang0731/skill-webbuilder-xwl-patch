# -*- coding: utf-8 -*-
"""params 与注册表测试共享夹具助手（供 new_guards_* 与 params_paths_* 显式导入）。"""
from __future__ import annotations

import os

from tests.support.runtime import (
    CRLF,
    run as _run,
)
from wb_xwl import codec as wb_codec
from wb_xwl import params as wb_params

_DEPENDENCY_CARRIER_OK = ('{"children":[{"type":"dataprovider","configs":'
                          '{"itemId":"dp","sql":"select * from t where a={?p?}"}}]}')


def _dump(obj, path):
    """按设计器格式（缩进 1、CRLF）写一份 `.xwl` 夹具；父目录自动建。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(wb_codec.dumps_designer(obj, 1, CRLF))

def _store(iid, url):
    """造一个最小 `store` 节点（`configs.itemId` ＋ `url`）。"""
    return {"configs": {"itemId": iid, "url": url}, "type": "store",
            "expanded": False, "children": []}

def _dependency_project(tmp, case):
    r = os.path.join(tmp, "dependency_cases", case)
    m = os.path.join(r, "modules")
    os.makedirs(m, exist_ok=True)
    return r, m

def _write_dependency_carrier(m, body=_DEPENDENCY_CARRIER_OK):
    p = os.path.join(m, "demo", "carrier.xwl")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        f.write(body)
    return p

def _make_dependency_page(m, *, provide=True, extra=()):
    s1 = _store("s1", "m?xwl=demo/carrier")
    if provide:
        s1["configs"]["params"] = "{p:1}"
    _dump({"title": "p", "children": [s1] + list(extra)},
          os.path.join(m, "demo", "page.xwl"))
    return os.path.join(m, "demo", "page.xwl")

def _run_dependency_params(page, m, strict=False, upstream=False):
    return _run(wb_params.cmd_params, file=page, module_root=m, controls=None,
                list_fields=False, strict=strict, upstream=upstream)

def _write_registry_fixture(ctrl, body):
    with open(ctrl, "w", encoding="utf-8", newline="") as f:
        f.write(body)

def _run_params_registry_single_load(ctrl, page, **kw):
    kw.setdefault("module_root", None)
    kw.setdefault("list_fields", False)
    kw.setdefault("upstream", False)
    kw.setdefault("strict", False)
    return _run(wb_params.cmd_params, file=page, controls=ctrl, **kw)

