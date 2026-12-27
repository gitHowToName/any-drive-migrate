# -*- coding: utf-8 -*-
"""磁盘枚举、目录一层列举与带全局时间预算的目录统计。"""

from __future__ import annotations

import ctypes
import os
import queue
import threading
import time
from typing import Callable, Iterable, Optional

from .constants import (DIR_STATS_BUDGET_SECONDS, DIR_STATS_WORKERS,
                        DRIVE_FIXED, LIST_ENTRIES_BUDGET_SECONDS)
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


# ---------------------------------------------------------------------------
# 高速目录统计：优先使用 Win32 FindFirstFileExW（单次系统调用同时获取大小与属性）
# ---------------------------------------------------------------------------
_FILE_ATTRIBUTE_DIRECTORY = 0x10
_FIND_EX_INFO_BASIC = 1
_FIND_EX_SEARCH_NAME_MATCH = 0
_FIND_FIRST_EX_LARGE_FETCH = 2
_ERROR_ACCESS_DENIED = 5


class _FileTime(ctypes.Structure):
    _fields_ = [("dwLowDateTime", ctypes.c_uint32),
                ("dwHighDateTime", ctypes.c_uint32)]


class _Win32FindData(ctypes.Structure):
    # FILETIME 是两个 DWORD（4 字节对齐），不能用 c_int64，否则会多出 4 字节填充
    _fields_ = [
        ("dwFileAttributes", ctypes.c_uint32),
        ("ftCreationTime", _FileTime),
        ("ftLastAccessTime", _FileTime),
        ("ftLastWriteTime", _FileTime),
        ("nFileSizeHigh", ctypes.c_uint32),
        ("nFileSizeLow", ctypes.c_uint32),
        ("dwReserved0", ctypes.c_uint32),
        ("dwReserved1", ctypes.c_uint32),
        ("cFileName", ctypes.c_wchar * 260),
        ("cAlternateFileName", ctypes.c_wchar * 14),
    ]


def _win32_search_path(folder: str) -> str:
    """生成 FindFirstFileExW 用的 \\\\?\\ 通配符路径，支持长路径与盘根。"""
    value = os.path.abspath(folder).replace("/", "\\")
    if value.startswith("\\\\?\\"):
        base = value
    elif value.startswith("\\\\"):
        base = "\\\\?\\UNC\\" + value[2:]
    else:
        base = "\\\\?\\" + value
    return base.rstrip("\\") + "\\*"


def _dir_stats_detail(
    root: str,
    max_seconds: float,
    deadline: float | None = None,
) -> tuple[int, int, bool, bool]:
    """统计目录大小与文件数，返回 (size, file_count, partial, access_denied)。

    跳过 Junction / 符号链接，不沿重解析点穿越；超时仅把 partial 置 True，
    并把已扫描到的字节数作为**下界**返回，由界面明确标注，避免当成准确值。
    """
    limit = time.monotonic() + max(0.01, max_seconds)
    stop_at = min(limit, deadline) if deadline is not None else limit
    total_size = 0
    file_count = 0
    partial = False
    denied = False
    stack = [root]
    checked = 0

    if os.name == "nt" and hasattr(ctypes, "WinDLL"):
        try:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.FindFirstFileExW.argtypes = [
                ctypes.c_wchar_p, ctypes.c_int, ctypes.POINTER(_Win32FindData),
                ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32,
            ]
            k32.FindFirstFileExW.restype = ctypes.c_void_p
            k32.FindNextFileW.argtypes = [
                ctypes.c_void_p, ctypes.POINTER(_Win32FindData),
            ]
            k32.FindNextFileW.restype = ctypes.c_int
            k32.FindClose.argtypes = [ctypes.c_void_p]
            k32.FindClose.restype = ctypes.c_int
            invalid = ctypes.c_void_p(-1).value
            first = True
            while stack:
                if time.monotonic() > stop_at:
                    partial = True
                    break
                current = stack.pop()
                data = _Win32FindData()
                handle = k32.FindFirstFileExW(
                    _win32_search_path(current), _FIND_EX_INFO_BASIC,
                    ctypes.byref(data), _FIND_EX_SEARCH_NAME_MATCH,
                    None, _FIND_FIRST_EX_LARGE_FETCH,
                )
                if handle == invalid or not handle:
                    if first and ctypes.get_last_error() == _ERROR_ACCESS_DENIED:
                        denied = True
                    first = False
                    continue
                first = False
                try:
                    while True:
                        name = data.cFileName
                        attrs = data.dwFileAttributes
                        if name not in (".", "..") and not (attrs & 0x400):
                            if attrs & _FILE_ATTRIBUTE_DIRECTORY:
                                stack.append(os.path.join(current, name))
                            else:
                                total_size += (data.nFileSizeHigh << 32) | data.nFileSizeLow
                                file_count += 1
                        checked += 1
                        if (checked & 255) == 0 and time.monotonic() > stop_at:
                            partial = True
                            break
                        if not k32.FindNextFileW(handle, ctypes.byref(data)):
                            break
                finally:
                    k32.FindClose(handle)
                if partial or time.monotonic() > stop_at:
                    partial = True
                    break
            return total_size, file_count, partial, denied
        except (AttributeError, OSError):
            # Win32 不可用时安全回退到 os.scandir
            total_size, file_count, partial = 0, 0, False
            stack, checked = [root], 0

    # os.scandir 回退路径
    first = True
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
        except OSError as exc:
            if first and getattr(exc, "winerror", None) == _ERROR_ACCESS_DENIED:
                denied = True
            first = False
            continue
        first = False
        if partial or time.monotonic() > stop_at:
            partial = True
            break
    return total_size, file_count, partial, denied


def _walk_dir_stats(
    root: str,
    max_seconds: float,
    deadline: float | None = None,
) -> tuple[int, int, bool]:
    """兼容接口：递归统计目录大小与文件数，返回 (size, file_count, partial)。"""
    size, count, partial, _denied = _dir_stats_detail(root, max_seconds, deadline)
    return size, count, partial


def stats_batch(
    paths: Iterable[str],
    max_seconds: float = DIR_STATS_BUDGET_SECONDS,
    workers: int = DIR_STATS_WORKERS,
    on_result: Optional[Callable[[str, int, int, bool, bool], None]] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
) -> None:
    """并行统计多个目录，每目录独立时间预算，完成一个即回调刷新一行。"""
    items = list(paths)
    if not items:
        return
    tasks: "queue.Queue[str]" = queue.Queue()
    for item in items:
        tasks.put(item)
    count_lock = threading.Lock()
    finished = [0]
    total = len(items)
    worker_count = max(1, min(int(workers), total))

    def worker() -> None:
        while True:
            try:
                path = tasks.get_nowait()
            except queue.Empty:
                return
            try:
                size, files, partial, denied = _dir_stats_detail(path, max_seconds)
                if on_result is not None:
                    on_result(path, size, files, partial, denied)
            except Exception:
                pass
            finally:
                with count_lock:
                    finished[0] += 1
                    done = finished[0]
                if on_progress is not None:
                    on_progress(done, total)
                tasks.task_done()

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(worker_count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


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
                        size, file_count, partial, pending, denied = (
                            0, 0, False, True, False
                        )
                    else:
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            size, file_count, partial, denied = 0, 0, True, False
                        else:
                            size, file_count, partial, denied = _dir_stats_detail(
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
                            access_denied=denied,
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
