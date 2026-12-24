# -*- coding: utf-8 -*-
"""params 请求参数核对命令。"""
from __future__ import annotations

import os
import sys

from wb_xwl.beforeload import _beforeload_param_effect, _js_mask_strings
from wb_xwl.codec import XwlLoadError, load_xwl
from wb_xwl.controls import (
    _APP_REF_GET,
    _IID_GRID_TYPES,
    _registry_configs,
    _registry_reset,
    _registry_state,
    controls_source_line,
    field_types,
)
from wb_xwl.itemids import registry_key
from wb_xwl.js import _js_fields, strip_js_comments
from wb_xwl.requests_xwl import (
    _REQ_URL_RE,
    _classify_mxwl_target,
    _collect_name_islands,
    _emit_mxwl_target_notes,
    _is_sql_carrier,
    _module_root_state,
    _print_params_tail,
    _resolve_module_placeholder,
    _uses_module_placeholder,
    find_transfers_with_target,
    obj_keys,
)
from wb_xwl.sqlrefs import (
    _PARAM_RE,
    builtin_prefixes,
    strip_sql_comments,
    strip_sql_type_prefix,
)
from wb_xwl.tree import (
    _find_all_by_itemid,
    _iter_controls,
    itemid_hits,
    iter_nodes,
)

class _ParamRequest:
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


def _phys_path(fp: str) -> str:
    return os.path.normcase(os.path.abspath(fp))


def _request_location(request: _ParamRequest, location: str, pos: int) -> str:
    return "%s @%s#%d" % (request.label, location, pos)


def _locate_module_root(file_path: str, explicit_root: str | None) -> str | None:
    if explicit_root:
        return explicit_root
    cur = os.path.dirname(os.path.abspath(file_path))
    while cur and os.path.basename(cur).lower() != "modules":
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent
    return cur


def _handle_list_fields(args, field_set) -> int:
    if args.file:
        print("[FAIL] 参数冲突：--list-fields 不能同时传入页面文件", file=sys.stderr)
        return 2
    if getattr(args, "module_root", None) or getattr(args, "upstream", False) or getattr(args, "strict", False):
        print("[FAIL] 参数冲突：--list-fields 不能与 --module-root / --upstream / --strict 同用", file=sys.stderr)
        return 2
    lf_ctl = getattr(args, "controls", None)
    if lf_ctl:
        lf_state = _registry_state(lf_ctl)
        if lf_state["state"] != "ok":
            print("[FAIL] 读注册表失败：%s（显式指定的 --controls 不可读，未完成）" % lf_ctl, file=sys.stderr)
            return 2
    print(f"取值控件类型（{len(field_set)} 种）:")
    for t in field_set:
        print(f"  {t}")
    return 0


def _scan_page_entities(obj, field_set):
    """扫描页面内的 store、beforeload 事件、传参点和直连 m?xwl 目标。"""
    stores: list[tuple] = []
    transfers: list[tuple] = []
    store_beforeload_by_cfg: dict[int, str] = {}
    direct: list[str] = []

    def _walk(node, path=()):
        if isinstance(node, dict):
            cfg = node.get("configs")
            if isinstance(cfg, dict) and node.get("type") == "store":
                store_identity = ("/".join(str(x) for x in path), id(node))
                node_label = "store[%s]" % (registry_key(cfg) or "?")
                stores.append((cfg, node_label, store_identity))
                events = node.get("events")
                if (isinstance(events, dict)
                        and isinstance(events.get("beforeload"), str)
                        and events["beforeload"].strip()):
                    store_beforeload_by_cfg[id(cfg)] = events["beforeload"]
            for field, js in _js_fields(node):
                location = "/".join(str(x) for x in path) + "#" + field
                for (kind, conts, keys, raw, tgt, owner, pos,
                     call_kind, _unused_field,
                     dynamic_params, call_identity,
                     has_url) in find_transfers_with_target(js, field_set):
                    transfers.append((kind, conts, keys, raw, location, tgt, owner,
                                      pos, call_kind, field, dynamic_params, call_identity,
                                      has_url))
                masked_js = _js_mask_strings(js)
                for match in _REQ_URL_RE.finditer(js):
                    if masked_js[match.start()] == " ":
                        continue
                    tgt = match.group(1).split("m?xwl=")[-1].split("&")[0].strip()
                    if tgt and tgt not in direct:
                        direct.append(tgt)
            for key, val in node.items():
                _walk(val, path + (key,))
        elif isinstance(node, list):
            for idx, val in enumerate(node):
                _walk(val, path + (idx,))

    _walk(obj)
    return stores, store_beforeload_by_cfg, transfers, direct


def _collect_sql_carriers(stores, direct, root, root_state, page_file):
    """汇总 store url 与直接 url 引用的 SQL 载体并分类悬空/占位目标。"""
    print(f"\n=== store（{len(stores)} 个）===")
    sql_files: list[tuple[str, str]] = []
    sql_ref_count: dict[str, int] = {}
    dangling_targets: list[str] = []
    placeholder_targets: list[str] = []
    module_placeholder_notes: list[tuple] = []
    phys_display: dict[str, str] = {}

    def _add_carrier(tgt: str, fp: str) -> None:
        pk = _phys_path(fp)
        disp = phys_display.get(pk)
        if disp is None:
            phys_display[pk] = tgt
            sql_files.append((tgt, fp))
            disp = tgt
        sql_ref_count[disp] = sql_ref_count.get(disp, 0) + 1

    for cfg, _store_label, _store_identity in stores:
        url, iid = cfg.get("url"), cfg.get("itemId")
        line = f"  itemId={iid!r} autoLoad={cfg.get('autoLoad')!r}"
        if isinstance(cfg.get("params"), (dict, list)) and cfg.get("params"):
            line += f"  自身params配置={cfg['params']!r}(store.load 合并链默认层，params > out 覆盖它)"
        if isinstance(url, str) and "m?xwl=" in url:
            tgt = url.split("m?xwl=")[-1].split("&")[0].strip()
            if not tgt:
                line += "\n      url=(m?xwl= 目标为空) → 视为无引用，跳过分类"
            elif _uses_module_placeholder(tgt):
                state, path, reason = _resolve_module_placeholder(root, page_file, tgt, root_state)
                if state != "resolved":
                    line += f"\n      url={tgt} → **按显式占位处理**（{reason}）"
                    module_placeholder_notes.append((tgt, reason))
                else:
                    ok = os.path.exists(path)
                    line += f"\n      url={tgt} → {'存在' if ok else '未找到'}（`__MODULE__` → {reason}）"
                    if ok:
                        _add_carrier(tgt, path)
                    else:
                        dangling_targets.append(tgt)
            elif not root:
                line += f"\n      url={tgt} → 未定位模块根，无法判定是否存在（未计入取数 url 完整性提示）"
            elif root_state == "suspect" and not os.path.exists(os.path.join(root, tgt.replace("/", os.sep) + ".xwl")):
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
        print(f"\n=== `url:'m?xwl=…'` 引用的 m?xwl（{len(direct)} 个；**不区分调用方**）===")
        for tgt in direct:
            if _uses_module_placeholder(tgt):
                state, path, reason = _resolve_module_placeholder(root, page_file, tgt, root_state)
                if state != "resolved":
                    print(f"  {tgt}.xwl → **按显式占位处理**（{reason}）")
                    module_placeholder_notes.append((tgt, reason))
                    continue
                ok = os.path.exists(path)
                print(f"  {tgt}.xwl → {'存在（纳入核对）' if ok else '未找到（`__MODULE__` 已解析到真实目录）'}")
                if ok:
                    _add_carrier(tgt, path)
                else:
                    dangling_targets.append(tgt)
                continue
            if not root:
                print(f"  {tgt}.xwl → 未定位模块根，无法判定（未计入取数 url 完整性提示）")
                continue
            fp = os.path.join(root, tgt.replace("/", os.sep) + ".xwl")
            ok = os.path.exists(fp)
            if root_state == "suspect" and not ok:
                print(f"  {tgt}.xwl → **未核对**（模块根不像模块根：{root}）")
                continue
            print(f"  {tgt}.xwl → {'存在（纳入核对）' if ok else '未找到（可能是框架端点，如 common/save-all）'}")
            if ok:
                _add_carrier(tgt, fp)
            else:
                kind = _classify_mxwl_target(tgt)
                if kind == "placeholder":
                    placeholder_targets.append(tgt)
                elif kind == "dangling":
                    dangling_targets.append(tgt)

    return {
        "sql_files": sql_files,
        "sql_ref_count": sql_ref_count,
        "phys_display": phys_display,
        "dangling_targets": dangling_targets,
        "placeholder_targets": placeholder_targets,
        "module_placeholder_notes": module_placeholder_notes,
    }


def _store_url_phys(cfg, root) -> str | None:
    url = cfg.get("url")
    if not (isinstance(url, str) and "m?xwl=" in url and root):
        return None
    tgt = url.split("m?xwl=")[-1].split("&")[0].strip()
    if not tgt:
        return None
    fp = os.path.join(root, tgt.replace("/", os.sep) + ".xwl")
    return _phys_path(fp) if os.path.exists(fp) else None


def _build_store_url_map(stores, root) -> dict[str, str]:
    candidates: dict[str, list[str]] = {}
    for cfg, _label, _identity in stores:
        phys = _store_url_phys(cfg, root)
        if phys is None:
            continue
        rk = registry_key(cfg)
        if rk:
            candidates.setdefault(rk, []).append(phys)
    return {name: targets[0] for name, targets in candidates.items() if len(set(targets)) == 1}


def _resolve_store_call(
    obj, stores, root, owner, location, pos, call_kind, carrier, has_url,
    request_fn, ambiguous_store_names, unresolved_store_cfg_ids,
):
    if owner is None:
        return (None, None)
    if call_kind in ("grid.load", "grid.reload"):
        grids = [
            (node, cfg)
            for node, typ, cfg, *_rest in _iter_controls(obj)
            if typ in _IID_GRID_TYPES and registry_key(cfg) == owner
        ]
        def _mark_unresolved(grid_nodes):
            for grid_node, _grid_cfg in grid_nodes:
                children = grid_node.get("children")
                if not isinstance(children, list):
                    continue
                for _node, node_type, cfg, *_rest in _iter_controls(children):
                    if node_type in ("store", "tstore"):
                        unresolved_store_cfg_ids.add(id(cfg))
        if len(grids) != 1:
            ambiguous_store_names.add(owner)
            _mark_unresolved(grids)
            return (None, None)
        children = grids[0][0].get("children")
        direct_stores = [
            child for child in (children if isinstance(children, list) else [])
            if isinstance(child, dict) and child.get("type") == "store"
        ]
        if (len(direct_stores) != 1
                or (direct_stores[0].get("configs") or {}).get("itemId") != "store"):
            ambiguous_store_names.add(owner)
            _mark_unresolved(grids)
            return (None, None)
        store_cfg = direct_stores[0].get("configs")
        match = next((item for item in stores if item[0] is store_cfg), None)
        if match is None:
            return (None, None)
        cfg, label, identity = match
        req_carrier = carrier if (carrier is not None or has_url) else _store_url_phys(cfg, root)
        req = request_fn((location, pos, call_kind, identity),
                         label + " · grid→store 显式调用 #" + str(pos),
                         location, req_carrier, "显式调用", cfg)
        req.calls.append(pos)
        return (req, cfg)
    if call_kind not in ("load", "reload"):
        return (None, None)
    matches = [(label, identity, cfg) for cfg, label, identity in stores if registry_key(cfg) == owner]
    if len(matches) == 1:
        label, identity, cfg = matches[0]
        req_carrier = carrier if (carrier is not None or has_url) else _store_url_phys(cfg, root)
        req = request_fn((location, pos, call_kind, identity),
                         label + " · 显式调用 #" + str(pos), location,
                         req_carrier, "显式调用", cfg)
        req.calls.append(pos)
        return (req, cfg)
    if len(matches) > 1:
        ambiguous_store_names.add(owner)
    return (None, None)


def _collect_requests_and_transfers(obj, stores, transfers, field_set, root, store_url_by_name):
    """为 store 默认/显式调用与 Wb.request 构建独立请求身份并收集供给键。"""
    requests: list[_ParamRequest] = []
    requests_by_identity: dict[tuple, _ParamRequest] = {}
    ambiguous_store_names: set[str] = set()
    unresolved_store_cfg_ids: set[int] = set()
    unattrib: set[str] = set()
    unattached: list[tuple] = []
    provided: set[str] = set()

    def _get_request(identity, label, location, carrier, kind, store_node=None):
        found = requests_by_identity.get(identity)
        if found is None:
            found = _ParamRequest(identity, label, location, carrier, kind, store_node)
            found.calls = [] if store_node is not None else [-1]
            requests.append(found)
            requests_by_identity[identity] = found
        return found

    store_requests: dict[tuple, _ParamRequest] = {}
    for cfg, store_label, store_identity in stores:
        carrier_key = _store_url_phys(cfg, root)
        auto_load = cfg.get("autoLoad")
        auto_load_on = isinstance(auto_load, str) and auto_load.strip().lower() in ("true", "1")
        if auto_load_on or carrier_key is not None:
            request_kind = "初始化 autoLoad" if auto_load_on else "条件性 store 配置契约"
            full_label = "%s#%s" % (store_label, "/".join(str(part) for part in store_identity[0]))
            req = _get_request(store_identity, full_label + " · " + request_kind,
                               full_label, carrier_key, request_kind, cfg)
            req.calls = []
            store_requests[store_identity] = req
            if auto_load is None or (isinstance(auto_load, str) and not auto_load_on):
                req.notes.append("autoLoad 未配置或为 false：不证明请求已发生，也不证明永不加载")

    def _resolve_target(tgt, owner, has_url=False) -> str | None:
        if tgt is not None and root:
            fp = os.path.join(root, tgt.replace("/", os.sep) + ".xwl")
            return _phys_path(fp) if os.path.exists(fp) else None
        if has_url:
            return None
        if owner is not None and owner in store_url_by_name:
            return store_url_by_name[owner]
        return None

    def _add_names(req, names, location, pos):
        if names:
            req.supplies.update(names)
            provided.update(names)
            print("      %16s → 请求: %s  供给键 %s"
                  % ("", _request_location(req, location, pos), sorted(names)))

    def _add_unknown(req, names, location, pos, reason):
        req.unknown.update(names)
        req.notes.append(reason)
        print("      %16s → 请求: %s  [未核对] %s（%s）"
              % ("", _request_location(req, location, pos), sorted(names), reason))

    n_out = sum(1 for t in transfers if t[0] == "out")
    print(f"\n=== 传参点（{len(transfers)} 处）: out {n_out} 处 / params {len(transfers) - n_out} 处 ===")
    tag_map = {"out": "[out 推荐]", "params=Wb.getValue": "[params·等价out]",
               "params=对象": "[params·显式键]", "params=动态": "[params·动态]"}
    for (kind, conts, keys, raw, where, tgt, owner, pos,
         call_kind, field, dynamic_params, call_identity, has_url) in transfers:
        head = f"  {tag_map.get(kind, kind):18s}"
        req_key = _resolve_target(tgt, owner, has_url)
        names: set[str] = set()
        if conts:
            detail = []
            for a in conts:
                locs = [(h[5], h[6]) for h in itemid_hits(obj, a, by="registry")]
                if not locs:
                    locs = _find_all_by_itemid(obj, a)
                if not locs:
                    detail.append(f"app.{a} → [warn] 页面里找不到注册键（normalName||itemId）== {a!r} 的容器")
                    continue
                dup = f"（同注册键 ×{len(locs)}，附着未知）" if len(locs) > 1 else ""
                if len(locs) == 1:
                    ids = _collect_name_islands(obj, locs[0][0][locs[0][1]], field_set)
                    names |= set(ids)
                    detail.append(f"app.{a} → 容器内取值控件 {ids or '（无）'}")
                else:
                    detail.append(f"app.{a}{dup} → 容器内取值控件不任选其一")
            print(head + "; ".join(detail))
        else:
            names |= set(keys)
            print(head + f"显式参数名 {keys}")
        if call_kind in ("load", "reload", "grid.load", "grid.reload"):
            req_obj, _store_node = _resolve_store_call(
                obj, stores, root, owner, where, pos, call_kind, req_key, has_url,
                _get_request, ambiguous_store_names, unresolved_store_cfg_ids,
            )
            if req_obj is not None and pos not in req_obj.calls:
                req_obj.calls.append(pos)
        else:
            req_obj = _get_request(
                (where, field, pos, call_identity),
                (call_kind or "静态调用") + " #" + str(pos),
                where, req_key,
                "Wb.request 直调" if (call_kind or "").startswith("Wb.") else "显式调用",
            )
        if req_obj is None:
            unattached.append((where, pos, req_key, names))
            print(f"      {'':16s} 原始: {raw[:150]}  → [未核对] 无法关联到唯一 store 节点")
            continue
        if req_obj.carrier is None:
            req_obj.carrier = req_key
        if dynamic_params:
            req_obj.incomplete = True
            req_obj.notes.append("动态 params 的键无法静态核对")
            _add_unknown(req_obj, set(), where, pos, "动态 params 的键无法静态核对")
        elif req_key is None and req_obj.carrier is None:
            req_obj.incomplete = True
            if names:
                _add_unknown(req_obj, set(), where, pos, "请求目标无法静态关联")
                req_obj.unknown.update(names)
            if has_url:
                req_obj.notes.append("请求目标无法静态关联")
            req_obj.carrier = None
            if not requests:
                unattrib.update(names)
        else:
            _add_names(req_obj, names, where, pos)
        print(f"      {'':16s} 原始: {raw[:150]}")

    return {
        "requests": requests,
        "requests_by_identity": requests_by_identity,
        "store_requests": store_requests,
        "get_request": _get_request,
        "ambiguous_store_names": ambiguous_store_names,
        "unresolved_store_cfg_ids": unresolved_store_cfg_ids,
        "unattached": unattached,
        "unattrib": unattrib,
        "provided": provided,
    }


def _collect_store_static_params(stores):
    store_keys: set[str] = set()
    ignored: list[tuple] = []
    records: list[tuple] = []
    for cfg, label, identity in stores:
        raw_p = cfg.get("params")
        if not isinstance(raw_p, str) or not raw_p.strip():
            continue
        s = raw_p.strip()
        if s.startswith("{") and s.endswith("}"):
            ks = set(obj_keys(s[1:-1]))
            store_keys |= ks
            records.append((cfg, label, identity, ks))
        else:
            ignored.append((cfg.get("itemId"), s))
    return store_keys, ignored, records


def _collect_carrier_needs(sql_files, sql_ref_count):
    """按载体物理键读取 SQL 侧与 serverScript 需求集合。"""
    need_sql: set[str] = set()
    need_req: set[str] = set()
    carrier_needs: dict[str, set] = {}
    carrier_failed: list = []
    for tgt, fp in sql_files:
        ck = _phys_path(fp)
        carrier_needs.setdefault(ck, set())
        try:
            so = load_xwl(fp, loader=True)[2]
        except XwlLoadError as exc:
            carrier_failed.append((tgt, str(exc)))
            print(f"\n=== SQL 侧 {tgt}.xwl 读取失败: {exc}")
            continue
        ref_n = sql_ref_count.get(tgt, 1)
        suffix = ("（同载体 ×%d）" % ref_n) if ref_n > 1 else ""
        print(f"\n=== SQL 侧: {tgt}.xwl{suffix} ===")
        for t, cfg, _p in iter_nodes(so):
            if t == "module" and isinstance(cfg.get("serverScript"), str):
                ss = strip_js_comments(cfg["serverScript"])
                g, hs = _APP_REF_GET.findall(ss), _PARAM_RE.findall(ss)
                print(f"  serverScript: app.get(名)={g or []}  {{?名?}}={hs or []}")
                need_req |= set(g) | set(hs)
                carrier_needs[ck] |= set(g) | set(hs)
            if t == "dataprovider":
                for k in ("sql", "totalSql"):
                    if isinstance(cfg.get(k), str):
                        ps = _PARAM_RE.findall(strip_sql_comments(cfg[k]))
                        print(f"  {k}: {{?名?}} = {ps or []}")
                        need_sql |= set(ps)
                        carrier_needs[ck] |= set(ps)
    return need_sql, need_req, carrier_needs, carrier_failed


def _apply_store_defaults_and_beforeload(
    stores, root, req_ctx, store_params_records, store_beforeload_by_cfg,
    phys_display, needed, carrier_needs, store_keys,
):
    """打印请求身份、合并 store 静态 params、推导直属 beforeload 有效键。"""
    requests = req_ctx["requests"]
    provided = req_ctx["provided"]
    unattached = req_ctx["unattached"]
    unattrib = req_ctx["unattrib"]
    store_requests = req_ctx["store_requests"]
    get_request = req_ctx["get_request"]
    unresolved_store_cfg_ids = req_ctx["unresolved_store_cfg_ids"]

    explicit_store_nodes = {id(req.store_node) for req in requests
                            if req.kind == "显式调用" and req.store_node is not None}
    suppressed_store_nodes = {id(req.store_node) for req in requests
                              if req.kind == "条件性 store 配置契约" and id(req.store_node) in explicit_store_nodes}
    requests[:] = [req for req in requests
                   if not (req.kind == "条件性 store 配置契约"
                           and (id(req.store_node) in explicit_store_nodes
                                or id(req.store_node) in unresolved_store_cfg_ids))]

    print("\n=== 请求身份（%d 个）===" % len(requests))
    for req in requests:
        disp = phys_display.get(req.carrier, req.carrier or "（目标未核对）")
        print("  · %s @%s  载体=%s  位置=%s" % (req.label, req.location, disp, req.kind))
        for note in req.notes:
            print("      [note] %s" % note)

    for where, pos, _req_key, names in unattached:
        unattrib.update(names)
        print("      %16s → [未核对] @%s#%d 无法关联到唯一 store 节点：%s" % ("", where, pos, sorted(names)))
    for req in requests:
        if req.carrier is None and req.unknown:
            unattrib.update(req.unknown)
            for other in requests:
                if other.kind == "条件性 store 配置契约":
                    other.unknown.update(req.unknown)

    for req in requests:
        if any(note in ("请求目标无法静态关联", "动态 params 的键无法静态核对") for note in req.notes):
            req.unknown.update(needed)
            print("      %16s → 请求: %s @%s  [未核对] 目标或动态参数附着未知" % ("", req.label, req.location))

    ambiguous_store_configs: list[dict] = []
    for cfg, store_label, store_identity, keys in store_params_records:
        suppressed = id(cfg) in suppressed_store_nodes
        req = store_requests.get(store_identity)
        if req is None:
            req = get_request(("store_params", store_identity),
                              store_label + " · 条件性 store 配置契约", store_label,
                              _store_url_phys(cfg, root), "条件性 store 配置契约", cfg)
            req.calls = []
        if not suppressed and req not in requests:
            requests.append(req)
        if any(registry_key(other[0]) == registry_key(cfg) and other[2] != store_identity for other in stores):
            ambiguous_store_configs.append(cfg)
            continue
        targets = [item for item in requests if item.store_node is cfg] or [req]
        for target in targets:
            for call in (target.calls or [-1]):
                print("      %16s → 请求: %s @%s#%d  供给键 %s" % ("", target.label, store_label, call, sorted(keys)))
                target.supplies.update(keys)
                provided.update(keys)

    ambiguous_requests: set = set()
    for cfg in ambiguous_store_configs:
        for req in requests:
            if req.store_node is not cfg:
                continue
            if req not in ambiguous_requests:
                ambiguous_requests.add(req)
                req.unknown.update(needed)
                req.supplies.clear()
                req.notes.append("注册名对应多个 store 节点，不任选其一")
            print("      %16s → 请求: %s @%s  [未核对] 注册名有歧义" % ("", req.label, req.location))
    for req in requests:
        if any("注册名" in note for note in req.notes):
            print("      %16s → 请求: %s @%s  [未核对] 注册名有歧义：%s" % ("", req.label, req.location, sorted(req.unknown)))

    beforeload_removed: set[str] = set()
    for req in requests:
        js = store_beforeload_by_cfg.get(id(req.store_node)) if req.store_node is not None else None
        if not js:
            continue
        before = set(req.supplies)
        bl_need = carrier_needs.get(req.carrier, needed)
        present, unknown_keys, residual_unknown, notes = _beforeload_param_effect(js, before)
        req.supplies = set(present)
        uncertain = {key for key in unknown_keys if key in bl_need}
        if residual_unknown:
            uncertain.update(key for key in bl_need if key not in present)
        req.unknown.update(uncertain)
        req.notes.extend(notes)
        removed = sorted(key for key in before - present if not residual_unknown and key not in unknown_keys)
        beforeload_removed.update(removed)
        print("      %16s → 请求: %s @%s  直属 beforeload 有效键 %s" % ("", req.label, req.location, sorted(present)))
        if removed:
            print("      %16s    └ 事件前键未保留: %s" % ("", removed))
        for note in notes:
            print("      %16s    └ %s" % ("", note))
        if uncertain:
            print("      %16s    └ [未核对] 直属 beforeload 后的键集合不完整" % "")

    for key in sorted(beforeload_removed):
        if not any(key in req.supplies for req in requests):
            provided.discard(key)
            store_keys.discard(key)


def _evaluate_requests(requests, carrier_needs, needed, prefixes, unattrib):
    miss_by_carrier: dict[str, list] = {}
    unknown_by_carrier: dict[str, list] = {}
    request_ok: list[_ParamRequest] = []
    for req in requests:
        needset = set() if req.carrier is None else carrier_needs.get(req.carrier, needed)
        for call_pos in (req.calls or [-1]):
            disp = _request_location(req, req.location, call_pos)
            local_miss: list[str] = []
            local_unknown: list[str] = []
            for name in sorted(needset):
                if name.startswith(prefixes) or "." in name:
                    continue
                if (name in req.unknown
                        or (name in unattrib and req.kind == "条件性 store 配置契约")
                        or any("无法静态核对" in note for note in req.notes)):
                    local_unknown.append(name)
                    unknown_by_carrier.setdefault(disp, []).append(name)
                    continue
                if name in req.supplies:
                    continue
                local_miss.append(name)
                miss_by_carrier.setdefault(disp, []).append(name)
            if local_miss:
                print("  [缺参] %s：%s" % (disp, sorted(local_miss)))
            elif local_unknown:
                print("  [未核对] %s：%s" % (disp, sorted(local_unknown)))
            elif req.incomplete:
                print("  [未核对] %s：请求目标或动态参数附着未知（未完成）" % disp)
            else:
                print("  [ok] %s：需求键 %s 均有本请求供给" % (disp, sorted(needset)))
                request_ok.append(req)
    return miss_by_carrier, unknown_by_carrier, request_ok


def _emit_cross_check_and_rc(
    args, root, text, stores, field_set, target_is_carrier, carrier_ctx,
    requests, provided, store_keys, ignored_store_params, need_sql, need_req,
    needed, prefixes, pref_fail, carrier_failed, miss_by_carrier,
    unknown_by_carrier, request_ok, unattached, incomplete_before_clear,
) -> int:
    dangling_targets = carrier_ctx["dangling_targets"]
    placeholder_targets = carrier_ctx["placeholder_targets"]
    module_placeholder_notes = carrier_ctx["module_placeholder_notes"]
    miss = sorted({n for ns in miss_by_carrier.values() for n in ns})
    unknown = sorted({n for ns in unknown_by_carrier.values() for n in ns})
    need_cmp = {strip_sql_type_prefix(n, provided) for n in needed if not n.startswith(prefixes)}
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
        for d, ns in sorted(miss_by_carrier.items()):
            print(f"         · {d} 需要但无本请求供给: {sorted(ns)}")
        print("         可能来自：上级容器 / 其它请求（Wb.request）/ sys.* 等框架内置变量；"
              "**由调用方页面传入**的那一类本工具不核对")
        print("         能力边界：只看**这一个页面**静态可见的来源。`Wb.open({params})` 传进本页的键"
              "写在调用方页面里，要核对请到调用方页面去跑")
        if getattr(args, "strict", False):
            print("         [note] 已按 `--strict` 判失败（rc=1）—— 要不阻塞就不加它。")
        else:
            print("         [note] 默认只告警（rc=0）；要让它阻塞请加 `--strict`。")
    elif (not unknown and not any(req.unknown for req in requests) and len(request_ok) == len(requests)):
        print("  [ok]   SQL 需要的参数在页面侧都能找到来源")
    if unknown:
        print(f"  [note] 无法静态核对的参数（未核对）: {unknown}")
        for d, ns in sorted(unknown_by_carrier.items()):
            print(f"         · {d} 需要、仅存在无法归属的供给: {sorted(ns)}")
        print("         ⚠️ 这些名字存在供给，但供给无法静态关联到具体请求目标 ⇒ 既不能判绿也不能判缺。")
    if extra:
        print(f"  [info] 页面送了但 SQL 未用到: {extra}")
    print("\n  提示：参数名 = 控件 `itemId`；改了 itemId 或把控件移出容器都会**静默失效**（取到空值）。")
    _emit_mxwl_target_notes(args, dangling_targets, placeholder_targets, module_placeholder_notes)
    tail = _print_params_tail(args, root, text, [cfg for cfg, _l, _i in stores], field_set,
                              target_is_carrier=target_is_carrier)
    read_fail = list(carrier_failed)
    if pref_fail is not None:
        read_fail.append((pref_fail[0], pref_fail[1]))
    if tail and tail.get("n_failed"):
        read_fail += list(tail["failed"])
    if read_fail:
        print("  [FAIL] 依赖读取失败 %d 处 ⇒ 本次核对**未完成**（缺参/未核对结论不完整）：%s"
              % (len(read_fail), "、".join(str(p) for p, _w in read_fail[:8])))
    if getattr(args, "strict", False):
        if miss or dangling_targets:
            return 1
        if unknown or unattached:
            return 2
        if incomplete_before_clear or any(req.incomplete for req in requests):
            return 2
        if read_fail:
            return 2
        return 0
    if read_fail:
        return 2
    return 0


def cmd_params(args) -> int:
    """检查「页面 → store → SQL 文件」的传参链路（静态交叉核对编排器）。"""
    _registry_reset()
    field_set = field_types(getattr(args, "controls", None))
    if getattr(args, "list_fields", False):
        return _handle_list_fields(args, field_set)
    if not args.file:
        print("[FAIL] 需要给出页面文件路径（或改用 --list-fields）")
        return 2
    try:
        text, _has_bom, obj = load_xwl(args.file, loader=True)
    except XwlLoadError as exc:
        print(f"[FAIL] {exc}")
        return 2
    explicit_root = args.module_root
    if explicit_root and not os.path.isdir(explicit_root):
        print(f"[FAIL] --module-root 指向的路径不存在或不是目录：{explicit_root}")
        return 2
    root = _locate_module_root(args.file, explicit_root)
    print(f"页面: {args.file}")
    print(f"模块根: {root or '（未找到 modules 目录，请用 --module-root 指定）'}")
    print(f"取值控件类型（{len(field_set)} 种）: {', '.join(field_set)}")
    p_ctl = getattr(args, "controls", None)
    if p_ctl and _registry_configs(p_ctl) is None:
        print(f"[FAIL] 读注册表失败：{p_ctl}（显式指定的 --controls 不可读，未完成）")
        return 2
    print(controls_source_line(p_ctl))

    stores, store_beforeload_by_cfg, transfers, direct = _scan_page_entities(obj, field_set)
    target_is_carrier = _is_sql_carrier(obj)
    root_state = _module_root_state(root)
    carrier_ctx = _collect_sql_carriers(stores, direct, root, root_state, getattr(args, "file", None))
    store_url_by_name = _build_store_url_map(stores, root)
    req_ctx = _collect_requests_and_transfers(obj, stores, transfers, field_set, root, store_url_by_name)
    store_keys, ignored_store_params, store_params_records = _collect_store_static_params(stores)
    need_sql, need_req, carrier_needs, carrier_failed = _collect_carrier_needs(
        carrier_ctx["sql_files"], carrier_ctx["sql_ref_count"],
    )
    needed = need_sql | need_req
    incomplete_before_clear = False
    if not needed:
        incomplete_before_clear = any(req.incomplete for req in req_ctx["requests"])
        req_ctx["requests"] = []
        req_ctx["requests_by_identity"].clear()
        req_ctx["unattrib"].clear()
    _apply_store_defaults_and_beforeload(
        stores, root, req_ctx, store_params_records, store_beforeload_by_cfg,
        carrier_ctx["phys_display"], needed, carrier_needs, store_keys,
    )
    if carrier_failed:
        print("\n  [FAIL] SQL 载体读取失败 %d 处 ⇒ 本次核对**未完成**（缺参与未核对结论不完整）："
              % len(carrier_failed))
        for t, w in carrier_failed[:10]:
            print("         · %s.xwl：%s" % (t, w))
        if len(carrier_failed) > 10:
            print("         ...（另有 %d 处读取失败）" % (len(carrier_failed) - 10))

    prefixes, pref_fail = builtin_prefixes(args.file)
    if pref_fail is not None:
        print(f"  [FAIL] 读依赖失败：{pref_fail[0]}（{pref_fail[1]}）—— "
              "「框架内置变量」判定不完整（已按内置兜底继续，但本次核对**未完成**）")
    if not needed:
        if stores:
            print("\n[warn] （有 %d 个 store，但 SQL 侧没有 {?…?} / app.get，跳过交叉核对）" % len(stores))
        else:
            print("\n[warn] （未发现 store，跳过交叉核对）")
        _emit_mxwl_target_notes(args, carrier_ctx["dangling_targets"],
                                carrier_ctx["placeholder_targets"], carrier_ctx["module_placeholder_notes"])
        tail = _print_params_tail(args, root, text, [cfg for cfg, _l, _i in stores], field_set,
                                  target_is_carrier=target_is_carrier)
        read_fail = list(carrier_failed)
        if pref_fail is not None:
            read_fail.append((pref_fail[0], pref_fail[1]))
        if tail and tail.get("n_failed"):
            read_fail += list(tail["failed"])
        if read_fail:
            print("  [FAIL] 依赖读取失败 %d 处 ⇒ 本次核对**未完成**（缺参/未核对结论不完整）：%s"
                  % (len(read_fail), "、".join(str(p) for p, _w in read_fail[:8])))
        if carrier_ctx["dangling_targets"] and getattr(args, "strict", False):
            print("         ⚠️ 已跳过交叉核对，**但存在 %d 处悬空取数 url**，按 `--strict` 判失败（rc=1）。"
                  % len(carrier_ctx["dangling_targets"]))
            return 1
        if getattr(args, "strict", False) and incomplete_before_clear:
            print("         ⚠️ 已跳过交叉核对，**但存在请求目标或动态参数附着未知**，"
                  "按 `--strict` 判未核对（rc=2）。")
            return 2
        return 2 if read_fail else 0

    miss_by_carrier, unknown_by_carrier, request_ok = _evaluate_requests(
        req_ctx["requests"], carrier_needs, needed, prefixes, req_ctx["unattrib"],
    )
    return _emit_cross_check_and_rc(
        args, root, text, stores, field_set, target_is_carrier, carrier_ctx,
        req_ctx["requests"], req_ctx["provided"], store_keys, ignored_store_params,
        need_sql, need_req, needed, prefixes, pref_fail, carrier_failed,
        miss_by_carrier, unknown_by_carrier, request_ok, req_ctx["unattached"],
        incomplete_before_clear,
    )

