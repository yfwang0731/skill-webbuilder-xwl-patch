"""可跟踪的脱敏夹具读取与物化助手。

避免静态验收依赖被 .gitignore 忽略的 *.xwl 文件：
原始输入保存在 `sample-task-data/*.json`，运行时按需物化到隔离目录。
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def sample_task_data_dir(repo_root: str | os.PathLike | None = None) -> Path:
    if repo_root is None:
        return Path(__file__).resolve().parents[1] / "task_acceptance_fixtures" / "sample-task-data"
    root = Path(repo_root)
    cand = root / "skill" / "tests" / "task_acceptance_fixtures" / "sample-task-data"
    if cand.is_dir():
        return cand
    return root / "tests" / "task_acceptance_fixtures" / "sample-task-data"


def load_sample_task_files(repo_root: str | os.PathLike | None = None) -> dict[str, str]:
    """读取全部 sample-task-data/*.json，返回 {filename: raw_text}。缺失或为空直接抛错。"""
    data_dir = sample_task_data_dir(repo_root)
    if not data_dir.is_dir():
        raise FileNotFoundError(f"缺少可跟踪夹具目录：{data_dir}")
    json_files = sorted(data_dir.glob("*.json"))
    if not json_files:
        raise ValueError(f"夹具目录为空：{data_dir}")
    out: dict[str, str] = {}
    for jf in json_files:
        payload = json.loads(jf.read_text(encoding="utf-8"))
        if (
            not isinstance(payload, dict)
            or not isinstance(payload.get("filename"), str)
            or not isinstance(payload.get("raw"), str)
        ):
            raise ValueError(f"夹具格式非法：{jf}")
        fname = payload["filename"]
        if not fname or "/" in fname or "\\" in fname or ".." in fname:
            raise ValueError(f"夹具文件名非法：{fname!r} ({jf})")
        if fname in out:
            raise ValueError(f"夹具文件名重复：{fname!r}")
        out[fname] = payload["raw"]
    return out


def materialize_sample_task(dst_dir: str | os.PathLike, repo_root: str | os.PathLike | None = None) -> Path:
    """将 sample-task-data/*.json 物化为目标目录下的 *.xwl 文件，返回目标目录路径。"""
    dst = Path(dst_dir)
    dst.mkdir(parents=True, exist_ok=True)
    files = load_sample_task_files(repo_root)
    for fname, raw in files.items():
        (dst / fname).write_bytes(raw.encode("utf-8"))
    return dst
