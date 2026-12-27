# -*- coding: utf-8 -*-
"""日志（含轮转）、进度回调与状态读写。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import TYPE_CHECKING

from . import constants as C
from .i18n import t as T

if TYPE_CHECKING:
    from .models import MigrationPlan

_LOG_LOCK = threading.Lock()

# 便于 selftest 等场景直接重定向
STATE_DIR = C.STATE_DIR
STATE_FILE = C.STATE_FILE
LOG_FILE = C.LOG_FILE
BACKUP_ROOT = C.BACKUP_ROOT


def _runtime_path(name: str) -> object:
    """优先读取顶层 core 包的属性，兼容在内存中重定向状态/日志路径的调用方。"""
    pkg = sys.modules.get("core")
    if pkg is not None and hasattr(pkg, name):
        return getattr(pkg, name)
    return globals().get(name, getattr(C, name))


def _rotate_log(log_path: Path) -> None:
    try:
        if not log_path.is_file() or log_path.stat().st_size < C.LOG_MAX_BYTES:
            return
        for idx in range(C.LOG_BACKUP_COUNT, 1, -1):
            src = log_path.with_name(f"{log_path.name}.{idx - 1}")
            dst = log_path.with_name(f"{log_path.name}.{idx}")
            if src.exists():
                src.replace(dst)
        log_path.replace(log_path.with_name(f"{log_path.name}.1"))
    except OSError:
        pass


def _log(msg: str, level: str = "INFO", log_fn=None) -> None:
    """同时写入 LOG_FILE 与外部回调；日志失败不影响主流程。"""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{stamp}] [{level}] {msg}"
    try:
        with _LOG_LOCK:
            log_path = Path(_runtime_path("LOG_FILE"))
            if log_path.parent:
                log_path.parent.mkdir(parents=True, exist_ok=True)
            _rotate_log(log_path)
            with open(log_path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    except Exception:
        pass
    if callable(log_fn):
        try:
            log_fn(msg, level)
        except Exception:
            pass


def _progress(progress_fn, cur: int, total: int, desc: str) -> None:
    if callable(progress_fn):
        try:
            progress_fn(cur, total, desc)
        except Exception:
            pass


def _restrict_state_permissions(path: Path) -> None:
    """尽力限制 state.json 权限，减少快照中敏感路径的暴露面。"""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _save_state(state: dict) -> None:
    """原子写入 state.json；失败时抛出异常以中止迁移，避免状态与磁盘不一致。"""
    try:
        state_dir = Path(_runtime_path("STATE_DIR"))
        state_file = Path(_runtime_path("STATE_FILE"))
        state_dir.mkdir(parents=True, exist_ok=True)
        tmp = state_file.with_suffix(".json.tmp")
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(state, handle, ensure_ascii=False, indent=2)
        _restrict_state_permissions(tmp)
        os.replace(tmp, state_file)
        _restrict_state_permissions(state_file)
    except Exception as exc:
        message = T(f"保存状态失败: {exc}", f"Failed to save state: {exc}")
        _log(message, "ERROR")
        raise RuntimeError(message) from exc


def _new_state(plan: MigrationPlan) -> dict:
    return {
        "app": C.APP_NAME,
        "version": C.APP_VERSION,
        "status": "idle",
        "timestamp": time.time(),
        "root": os.path.normpath(plan.root),
        "target_root": os.path.normpath(plan.target_root),
        "strategy": plan.strategy,
        "create_junction": bool(plan.create_junction),
        "rewrite_refs": bool(plan.rewrite_refs),
        "pairs": [[os.path.normpath(a), os.path.normpath(b)] for a, b in plan.pairs()],
        "snapshots": {"env": [], "registry": [], "config": [], "shortcut": []},
        "backups": [],
        "links": [],
        "cleanup_done": False,
    }


def _load_state_internal() -> dict | None:
    try:
        state_file = Path(_runtime_path("STATE_FILE"))
        if not state_file.is_file():
            return None
        with open(state_file, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            return None
        if data.get("app") != C.APP_NAME:
            return None
        snapshots = data.setdefault("snapshots", {})
        for bucket in ("env", "registry", "config", "shortcut"):
            snapshots.setdefault(bucket, [])
        data.setdefault("backups", [])
        data.setdefault("links", [])
        return data
    except Exception:
        return None
