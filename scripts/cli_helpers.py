# -*- coding: utf-8 -*-
"""CLI 通用工具：核心导入兼容、数据结构、计划恢复与校验打印。"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

BASE_DIR = Path(__file__).resolve().parent.parent
for _p in (str(BASE_DIR), str(BASE_DIR / "tools")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

def _load_core():
    """导入模块化核心引擎 core 包。"""
    try:
        import core as candidate
        required = ("APP_NAME", "APP_VERSION", "Migrator", "MigrationPlan",
                    "SelectionItem", "list_disks", "format_size")
        if all(hasattr(candidate, name) for name in required):
            return candidate
    except ImportError as exc:
        from scripts.i18n_cli import t
        print(f"[ERROR] {t('core_load_fail', error=exc)}", file=sys.stderr)
        raise SystemExit(2)
    from scripts.i18n_cli import t
    print(f"[ERROR] {t('core_load_fail', error='incomplete core package')}", file=sys.stderr)
    raise SystemExit(2)


core = _load_core()

from scripts.cli_format import (  # noqa: F401 - 便于命令模块统一导入
    dump_json, make_logger, make_progress, normalize_level,
    print_json, print_table, safe_print, setup_console,
)
from scripts.i18n_cli import t


def as_dict(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "__dict__"):
        return {k: v for k, v in vars(obj).items() if not k.startswith("_")}
    return str(obj)


def get_field(obj: Any, *names: str, default: Any = None) -> Any:
    data = as_dict(obj)
    if isinstance(data, dict):
        for name in names:
            if name in data:
                return data[name]
        lower_map = {str(k).lower(): v for k, v in data.items()}
        for name in names:
            if name.lower() in lower_map:
                return lower_map[name.lower()]
    return default


def build_dataclass(cls: type, data: dict[str, Any], **extra: Any) -> Any:
    """按 dataclass 字段构造对象，忽略未知键并补齐缺失字段。"""
    merged = dict(data)
    merged.update(extra)
    if not dataclasses.is_dataclass(cls):
        return cls(**merged)
    accepted = {f.name for f in dataclasses.fields(cls)}
    kwargs = {k: v for k, v in merged.items() if k in accepted}
    for field in dataclasses.fields(cls):
        if field.name in kwargs:
            continue
        if field.default is not dataclasses.MISSING:
            kwargs[field.name] = field.default
        elif field.default_factory is not dataclasses.MISSING:
            kwargs[field.name] = field.default_factory()
        elif field.name in {"size_bytes", "size", "file_count", "total_bytes", "free_bytes"}:
            kwargs[field.name] = 0
        elif field.name in {"is_dir", "create_junction", "rewrite_refs", "is_junction"}:
            kwargs[field.name] = False
        else:
            kwargs[field.name] = ""
    return cls(**kwargs)


def build_plan(data: dict[str, Any]) -> Any:
    selections = []
    for item in data.get("selections", []) or []:
        if not isinstance(item, dict):
            selections.append(item)
            continue
        source = item.get("source")
        relative = item.get("relative", "")
        if not source and relative:
            source = os.path.join(data.get("root", ""), relative)
        selections.append(build_dataclass(core.SelectionItem, item, source=source, relative=relative))
    return build_dataclass(core.MigrationPlan, data, selections=selections)


def load_plan_file(path: str) -> Any:
    # utf-8-sig：兼容记事本等编辑器保存的带 BOM UTF-8 计划文件
    with open(path, "r", encoding="utf-8-sig") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(t("plan_invalid"))
    plan = build_plan(data)
    # 计划文件可手工编写，加载时即做完整校验（选中项须位于 root 下、无重复/父子重叠），
    # 避免 preflight / migrate 用非 strict pairs 对 root 之外的任意路径发起迁移。
    try:
        plan.validate()
    except ValueError as exc:
        raise ValueError(f"{t('plan_invalid')}: {exc}") from exc
    return plan


def _norm(path: Any) -> str:
    return os.path.normpath(str(path or "")).rstrip("\\/").lower()


def _infer_is_dir(state: dict[str, Any], source: str, target: str) -> bool:
    """依据 state.json 的备份/链接记录与现存路径推断条目类型，避免扩展名误判。"""
    backups = state.get("backups") or []
    if isinstance(backups, list):
        for entry in backups:
            if not isinstance(entry, dict):
                continue
            if _norm(entry.get("source")) == _norm(source) or _norm(entry.get("target")) == _norm(target):
                kind = str(entry.get("link_kind", "")).lower()
                if kind == "junction":
                    return True
                if kind == "lnk":
                    return False
                backup = entry.get("backup")
                if backup and os.path.exists(backup):
                    return os.path.isdir(backup)
    for path in (source, target):
        if path and os.path.lexists(path):
            if os.path.splitext(path)[1].lower() == ".lnk" and os.path.isfile(path):
                return False
            return os.path.isdir(path)
    if str(source).endswith(("\\", "/")) or str(target).endswith(("\\", "/")):
        return True
    # 无扩展名文件在 Windows 上很常见；无证据时按文件处理，不误判为目录
    return False


def load_plan_from_state() -> Any:
    state = core.Migrator.load_state()
    if not state:
        raise RuntimeError(t("state_missing"))
    if isinstance(state, dict) and isinstance(state.get("plan"), dict):
        return build_plan(state["plan"])
    if isinstance(state, dict):
        data = dict(state)
        selections = data.get("selections")
        if not selections and data.get("pairs"):
            target_root = os.path.normpath(data.get("target_root", ""))
            selections = []
            for pair in data["pairs"]:
                if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                    continue
                source, new = pair[0], pair[1]
                try:
                    relative = os.path.relpath(new, target_root)
                except ValueError:
                    relative = os.path.basename(source)
                selections.append({
                    "source": source,
                    "relative": relative,
                    "is_dir": _infer_is_dir(data, str(source), str(new)),
                })
            data["selections"] = selections
        return build_plan(data)
    raise RuntimeError(t("state_invalid"))


def print_checks(checks: Any, log_fn: Callable[..., None]) -> bool:
    """打印 CheckResult 列表，全部通过返回 True。"""
    if not isinstance(checks, (list, tuple)):
        return True
    all_ok = True
    for check in checks:
        ok = bool(get_field(check, "ok", "passed", "success", default=True))
        name = get_field(check, "name", "title", default=t("check_default"))
        detail = get_field(check, "detail", "message", default="")
        all_ok = all_ok and ok
        mark = "PASS" if ok else "FAIL"
        tail = f": {detail}" if detail else ""
        log_fn(f"[{mark}] {name}{tail}", "INFO" if ok else "ERROR")
    return all_ok


def format_time(value: Any) -> str:
    if value is None or value == "":
        return t("na")
    if isinstance(value, (int, float)):
        if value > 1e12:
            value /= 1000.0
        try:
            return datetime.datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return str(value)
    return str(value)[:16]


def format_size(value: Any) -> str:
    if value is None:
        return t("na")
    if isinstance(value, (int, float)):
        try:
            return core.format_size(int(value))
        except Exception:
            return str(value)
    return str(value)
