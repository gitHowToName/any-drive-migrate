# -*- coding: utf-8 -*-
"""通用路径、时间、体积格式化工具与核心库兼容导入。"""

from __future__ import annotations

import os
import re
import time
from typing import Any, Optional

from . import i18n

try:
    import core as core  # type: ignore[no-redef]
    CORE_IMPORT_ERROR: Optional[Exception] = None
except Exception as exc:  # pragma: no cover
    core = None  # type: ignore[assignment]
    CORE_IMPORT_ERROR = exc

_EXTRA_ROOT_SPLIT = re.compile(r"[;；|｜\r\n]+")


def norm_path(path: str) -> str:
    """规范化路径字符串，便于作为 Treeview iid 与集合键。"""
    if not path:
        return ""
    return os.path.normpath(path.strip())


def fmt_time(value: Any) -> str:
    """将时间戳格式化为 YYYY-MM-DD HH:MM；无法解析时显示占位符。"""
    if value is None or value == "":
        return i18n.t("dash")
    if isinstance(value, str):
        return value
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(value)))
    except (TypeError, ValueError, OSError, OverflowError):
        return i18n.t("dash")


def fmt_size(size: Any, partial: bool = False, lang: Optional[str] = None,
             denied: bool = False) -> str:
    """格式化体积：无权限显示「无权限」，部分统计明确标注为下限而非最终值。"""
    if denied:
        return i18n.t("access_denied", lang=lang)
    try:
        text = core.format_size(size)
    except Exception:
        text = i18n.t("dash", lang=lang)
    if partial:
        return i18n.t("at_least_fmt", size=text, lang=lang)
    return text


def rel_of(path: str, root: str) -> str:
    """计算选中项相对浏览根目录的路径。"""
    try:
        return os.path.relpath(path, root)
    except ValueError:
        return os.path.basename(path)


def is_inside(child: str, parent: str) -> bool:
    """判断 child 是否位于 parent 之内（含相等），防止目标与源冲突。"""
    try:
        common = os.path.commonpath([os.path.abspath(child), os.path.abspath(parent)])
        return os.path.normcase(common) == os.path.normcase(os.path.abspath(parent))
    except ValueError:
        return False


def safe_str(value: Any) -> str:
    """将任意状态值转为可显示文本。"""
    if value is None or value == "":
        return i18n.t("dash")
    if isinstance(value, bool):
        return i18n.t("state_true" if value else "state_false")
    return str(value)


def split_extra_roots(raw: str) -> list[str]:
    """解析额外扫描根目录，同时支持 ; ； | ｜ 与换行分隔。"""
    return [norm_path(part) for part in _EXTRA_ROOT_SPLIT.split(raw or "") if part.strip()]
