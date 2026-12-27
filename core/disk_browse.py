# -*- coding: utf-8 -*-
"""磁盘枚举、目录一层列举与带全局时间预算的目录统计。"""

from __future__ import annotations

import ctypes
import os
import time

from .constants import DRIVE_FIXED, LIST_ENTRIES_BUDGET_SECONDS
from .i18n import t as T
from .models import DiskInfo, EntryInfo
from .paths import _has_reparse_attr
from .state import _log


def list_disks() -> list[DiskInfo]:
    """枚举本机固定磁盘（DRIVE_FIXED），返回盘符、容量、可用空间与卷标。"""
    disks: list[DiskInfo] = []
    try:
        kernel32 = ctypes.windll.kernel32
        entries = [chr(code) + ":\\" for code in range(ord("A"), ord("Z") + 1)]
        for drive in entries:
            letter = drive.rstrip("\\").upper()
            try:
                if kernel32.GetDriveTypeW(ctypes.c_wchar_p(drive)) != DRIVE_FIXED:
                    continue
                label_buf = ctypes.create_unicode_buffer(256)
                kernel32.GetVolumeInformationW(
                    ctypes.c_wchar_p(drive), label_buf, 256, None, None, None, None, 0
                )
                free = ctypes.c_ulonglong(0)
                total = ctypes.c_ulonglong(0)
                total_free = ctypes.c_ulonglong(0)
                if not kernel32.GetDiskFreeSpaceExW(
                    ctypes.c_wchar_p(drive),
                    ctypes.byref(free),
                    ctypes.byref(total),
                    ctypes.byref(total_free),
                ):
                    continue
                disks.append(
                    DiskInfo(
                        letter=letter,
                        total=int(total.value),
                        free=int(free.value),
                        label=label_buf.value or "",
                    )
                )
            except Exception:
                continue
    except Exception as exc:
        _log(T(f"枚举磁盘失败: {exc}", f"Failed to enumerate disks: {exc}"), "WARN")
    return disks


def _walk_dir_stats(
    root: str,
    max_seconds: float,
    deadline: float | None = None,
) -> tuple[int, int, bool]:
    """递归统计目录大小与文件数，跳过 Junction/符号链接，超时返回已统计数据与 partial=True。"""
    limit = time.monotonic() + max(0.01, max_seconds)
    stop_at = min(limit, deadline) if deadline is not None else limit
    total_size = 0
    file_count = 0
    partial = False
    stack = [root]
    checked = 0
    while stack:
        if time.monotonic() > stop_at:
            partial = True
            break
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        st = entry.stat(follow_symlinks=False)
                        if _has_reparse_attr(st) or entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total_size += int(st.st_size)
                            file_count += 1
                    except OSError:
                        continue
                    checked += 1
                    if (checked & 63) == 0 and time.monotonic() > stop_at:
                        partial = True
                        break
        except OSError:
            continue
        if partial or time.monotonic() > stop_at:
            partial = True
            break
    return total_size, file_count, partial


def list_entries(
    folder: str,
    max_seconds: float | None = None,
    budget_seconds: float = LIST_ENTRIES_BUDGET_SECONDS,
    with_stats: bool = True,
) -> list[EntryInfo]:
    """只扫描 folder 一层。

    with_stats=True 时子目录统计共享全局时间预算；with_stats=False 时立即返回
    完整列表，子目录标记 stats_pending=True，供界面后台逐项异步统计。
    """
    results: list[EntryInfo] = []
    budget = float(budget_seconds if max_seconds is None else max_seconds)
    deadline = time.monotonic() + max(0.01, budget)
    try:
        top = os.scandir(folder)
    except OSError as exc:
        _log(
            T(f"读取目录失败 {folder}: {exc}", f"Failed to read directory {folder}: {exc}"),
            "WARN",
        )
        return results

    with top:
        for entry in top:
            try:
                st = entry.stat(follow_symlinks=False)
                created = float(getattr(st, "st_ctime", 0.0))
                modified = float(getattr(st, "st_mtime", 0.0))
                is_symlink = entry.is_symlink() or _has_reparse_attr(st)
                if entry.is_dir(follow_symlinks=False) and not is_symlink:
                    if not with_stats:
                        size, file_count, partial, pending = 0, 0, False, True
                    else:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            size, file_count, partial = 0, 0, True
                        else:
                            size, file_count, partial = _walk_dir_stats(
                                entry.path, remaining, deadline=deadline
                            )
                        pending = False
                    results.append(
                        EntryInfo(
                            name=entry.name,
                            path=os.path.normpath(entry.path),
                            is_dir=True,
                            size=size,
                            created=created,
                            modified=modified,
                            file_count=file_count,
                            size_partial=partial,
                            stats_pending=pending,
                        )
                    )
                else:
                    results.append(
                        EntryInfo(
                            name=entry.name,
                            path=os.path.normpath(entry.path),
                            is_dir=False,
                            size=int(st.st_size),
                            created=created,
                            modified=modified,
                            file_count=0,
                            size_partial=False,
                        )
                    )
            except OSError:
                continue
    results.sort(key=lambda x: (not x.is_dir, x.name.lower()))
    return results
