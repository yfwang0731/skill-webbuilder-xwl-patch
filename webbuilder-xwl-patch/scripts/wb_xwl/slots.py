# -*- coding: utf-8 -*-
"""固定槽位识别、重复列与槽位冲突分析。"""
from __future__ import annotations

import collections
import json

from wb_xwl.tree import _iter_controls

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
    from wb_xwl.controls import _registry_load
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
    from wb_xwl.controls import _EDITOR_FALLBACK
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
    from wb_xwl.controls import _EDITOR_FALLBACK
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
    from wb_xwl.controls import _IID_JS_IDENT_RE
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
    from wb_xwl.controls import _IID_COL_TYPES, _IID_GRID_TYPES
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
    from wb_xwl.controls import _IID_GRID_TYPES, editor_types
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

