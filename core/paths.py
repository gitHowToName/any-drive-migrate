# -*- coding: utf-8 -*-
"""路径规范化、磁盘空间与基础路径工具。"""

from __future__ import annotations

import ctypes
import os
import stat

from .constants import FILE_ATTRIBUTE_REPARSE_POINT


def norm(path: str) -> str:
    """统一路径用于比较：规范化 + 盘根保留反斜杠 + 小写。"""
    if not path:
        return ""
    value = os.path.normpath(path)
    drive, tail = os.path.splitdrive(value)
    # 盘根 "C:\\"（normpath 后 tail 仍是 "\\"）不能退化成 "c:"，否则与 "C:\\Users" 的父子判断会失效
    if len(drive) == 2 and drive[1] == ":" and tail in ("", "\\", "/"):
        return (drive + "\\").lower()
    return value.rstrip("\\").lower()


def is_same_or_child(path: str, parent: str) -> bool:
    """判断 path 是否与 parent 相同，或位于 parent 之下。"""
    p = norm(path)
    par = norm(parent)
    if not p or not par:
        return False
    if p == par:
        return True
    if len(par) == 3 and par[1] == ":" and par[2] == "\\":
        return p.startswith(par)
    return p.startswith(par.rstrip("\\") + "\\")


def format_size(num_bytes: int) -> str:
    """人类可读的文件大小。"""
    try:
        value = float(num_bytes)
    except (TypeError, ValueError):
        return "0 B"
    sign = "-" if value < 0 else ""
    value = abs(value)
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if value < 1024.0 or unit == "PB":
            if unit == "B":
                return f"{sign}{int(value)} B"
            return f"{sign}{value:.1f} {unit}"
        value /= 1024.0
    return f"{sign}{value:.1f} PB"


def get_drive_free_bytes(path: str) -> int:
    """返回 path 所在卷的可用字节数；path 不存在时向上寻找已存在父目录。"""
    if not isinstance(path, str) or not path:
        return 0
    probe = os.path.abspath(os.path.normpath(path))
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            return 0
        probe = parent
    if not probe:
        return 0
    try:
        free = ctypes.c_ulonglong(0)
        total = ctypes.c_ulonglong(0)
        total_free = ctypes.c_ulonglong(0)
        ok = ctypes.windll.kernel32.GetDiskFreeSpaceExW(
            ctypes.c_wchar_p(probe),
            ctypes.byref(free),
            ctypes.byref(total),
            ctypes.byref(total_free),
        )
        return int(free.value) if ok else 0
    except Exception:
        return 0


def _has_reparse_attr(st: os.stat_result) -> bool:
    return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def _path_size_quick_info(path: str, max_seconds: float = 10.0) -> tuple[int, bool]:
    """快速估算路径占用字节数，并如实返回统计是否不完整（partial）。"""
    from .disk_browse import _walk_dir_stats

    try:
        # 必须使用 lstat：stat 会跟随 Junction 进入目标目录，导致把链接当成真实目录统计
        st = os.lstat(path)
        if _has_reparse_attr(st):
            return 0, False
        if not stat.S_ISDIR(st.st_mode):
            return int(st.st_size), False
    except OSError:
        return 0, False
    size, _count, partial = _walk_dir_stats(path, max_seconds)
    return size, partial


def _path_size_quick(path: str, max_seconds: float = 10.0) -> int:
    """快速估算单个路径占用字节数（用于空间提示；预检请使用 _path_size_quick_info）。"""
    return _path_size_quick_info(path, max_seconds)[0]


def _utf16le(text: str) -> bytes:
    """UTF-16LE 编码，支持全部 Unicode 字符（含非 BMP 字符）。"""
    return text.encode("utf-16-le")
