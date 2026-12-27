# -*- coding: utf-8 -*-
"""Junction / 快捷方式 / 重解析点 / 长路径 / 环境广播。"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import re
import struct
import subprocess

from .constants import (
    CREATE_NO_WINDOW, FILE_ATTRIBUTE_REPARSE_POINT, FILE_FLAG_BACKUP_SEMANTICS,
    FILE_FLAG_OPEN_REPARSE_POINT, FILE_SHARE_DELETE, FILE_SHARE_READ, FILE_SHARE_WRITE,
    FSCTL_GET_REPARSE_POINT, FSCTL_SET_REPARSE_POINT, GENERIC_READ, GENERIC_WRITE,
    HWND_BROADCAST, IO_REPARSE_TAG_MOUNT_POINT, OPEN_EXISTING, SMTO_ABORTIFHUNG,
    WM_SETTINGCHANGE,
)
from .i18n import t as T
from .paths import _has_reparse_attr, _utf16le, norm
from .state import _log


def _configure_kernel32():
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [
        wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
    ]
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.DeviceIoControl.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPVOID, wintypes.DWORD, wintypes.LPDWORD, wintypes.LPVOID,
    ]
    k32.DeviceIoControl.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    k32.GetFileAttributesW.argtypes = [wintypes.LPCWSTR]
    k32.GetFileAttributesW.restype = wintypes.DWORD
    return k32


def _win_error() -> OSError:
    return ctypes.WinError(ctypes.get_last_error())


def _get_reparse_tag(path: str) -> int | None:
    """读取路径的 reparse tag；非重解析点返回 None。"""
    k32 = _configure_kernel32()
    attrs = k32.GetFileAttributesW(ctypes.c_wchar_p(os.path.normpath(path)))
    if attrs == 0xFFFFFFFF or not (attrs & FILE_ATTRIBUTE_REPARSE_POINT):
        return None
    handle = k32.CreateFileW(
        ctypes.c_wchar_p(os.path.normpath(path)),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING,
        FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == wintypes.HANDLE(-1).value or not handle:
        return None
    try:
        out = ctypes.create_string_buffer(16384)
        returned = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            handle, FSCTL_GET_REPARSE_POINT, None, 0,
            out, len(out), ctypes.byref(returned), None,
        )
        if not ok or returned.value < 8:
            return None
        return struct.unpack_from("<I", out.raw, 0)[0]
    except Exception:
        return None
    finally:
        k32.CloseHandle(handle)


def _is_junction(path: str) -> bool:
    return _get_reparse_tag(path) == IO_REPARSE_TAG_MOUNT_POINT


def _junction_target(path: str) -> str | None:
    """解析 NTFS Junction 指向的目标路径。"""
    k32 = _configure_kernel32()
    attrs = k32.GetFileAttributesW(ctypes.c_wchar_p(os.path.normpath(path)))
    if attrs == 0xFFFFFFFF or not (attrs & FILE_ATTRIBUTE_REPARSE_POINT):
        return None
    handle = k32.CreateFileW(
        ctypes.c_wchar_p(os.path.normpath(path)),
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING,
        FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == wintypes.HANDLE(-1).value or not handle:
        return None
    try:
        out = ctypes.create_string_buffer(16384)
        returned = wintypes.DWORD(0)
        ok = k32.DeviceIoControl(
            handle, FSCTL_GET_REPARSE_POINT, None, 0,
            out, len(out), ctypes.byref(returned), None,
        )
        if not ok or returned.value < 16:
            return None
        tag, _data_len, _reserved, sub_off, sub_len, _pr_off, _pr_len = struct.unpack_from(
            "<IHHHHHH", out.raw, 0
        )
        if tag != IO_REPARSE_TAG_MOUNT_POINT:
            return None
        raw = out.raw[16 + sub_off: 16 + sub_off + sub_len]
        text = raw.decode("utf-16-le", errors="ignore").rstrip("\x00")
        if text.startswith("\\??\\"):
            text = text[4:]
        return os.path.normpath(text)
    except Exception:
        return None
    finally:
        k32.CloseHandle(handle)


def _lnk_target(lnk_path: str, preferred: str | None = None) -> str | None:
    """从 .lnk 文件中尽力提取目标路径（UTF-16LE 或 ANSI 字符串）。"""
    try:
        with open(lnk_path, "rb") as handle:
            data = handle.read()
        pattern = r"[A-Za-z]:\\[^\x00-\x1f\"<>|]{1,400}"
        candidates: list[str] = []
        for encoding in ("utf-16-le", "cp1252"):
            text = data.decode(encoding, errors="ignore")
            for match in re.findall(pattern, text):
                candidate = os.path.normpath(match.split("\x01")[0].rstrip(" \x00"))
                if len(candidate) >= 3 and candidate not in candidates:
                    candidates.append(candidate)
        if not candidates:
            return None
        if preferred:
            for candidate in candidates:
                if _same_path(candidate, preferred):
                    return candidate
        return max(candidates, key=len)
    except Exception:
        return None


def _long_path(path: str) -> str:
    """把 8.3 短路径展开为长路径，用于等价路径比较。"""
    try:
        k32 = ctypes.windll.kernel32
        k32.GetLongPathNameW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        k32.GetLongPathNameW.restype = wintypes.DWORD
        normed = os.path.normpath(path)
        size = k32.GetLongPathNameW(ctypes.c_wchar_p(normed), None, 0)
        if size:
            buf = ctypes.create_unicode_buffer(size)
            k32.GetLongPathNameW(ctypes.c_wchar_p(normed), buf, size)
            return os.path.normpath(buf.value)
    except Exception:
        pass
    return os.path.normpath(path)


def _same_path(left: str, right: str) -> bool:
    if norm(left) == norm(right):
        return True
    return norm(_long_path(left)) == norm(_long_path(right))


def _link_path_for(source: str, is_dir: bool) -> str:
    """计算原位置的链接路径：目录用原路径建 Junction，文件用 <原名>.lnk。"""
    source = os.path.abspath(os.path.normpath(source))
    if is_dir:
        return source
    if os.path.splitext(source)[1].lower() == ".lnk":
        return source
    return source + ".lnk"


def _link_points_to(link_path: str, target_path: str) -> bool:
    """判断链接（Junction 或 .lnk）是否指向 target_path。"""
    if not target_path:
        return False
    if os.path.splitext(link_path)[1].lower() == ".lnk":
        got = _lnk_target(link_path, target_path)
        if got:
            return _same_path(got, target_path)
        try:
            with open(link_path, "rb") as handle:
                data = handle.read()
            normalized = os.path.normpath(target_path)
            return (
                _utf16le(normalized).lower() in data.lower()
                or normalized.lower().encode("cp1252", errors="ignore") in data.lower()
            )
        except Exception:
            return False
    got = _junction_target(link_path)
    return bool(got and _same_path(got, target_path))


def create_junction(link_path: str, target_path: str) -> None:
    """用 DeviceIoControl(FSCTL_SET_REPARSE_POINT) 创建 NTFS Junction，等价 mklink /J。"""
    link = os.path.abspath(os.path.normpath(link_path))
    target = os.path.abspath(os.path.normpath(target_path))
    if not os.path.isdir(target):
        raise FileNotFoundError(T(f"Junction 目标目录不存在: {target}", f"Junction target directory does not exist: {target}"))
    if os.path.lexists(link):
        raise FileExistsError(T(f"链接位置已存在: {link}", f"Link location already exists: {link}"))
    parent = os.path.dirname(link)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)

    os.mkdir(link)
    k32 = _configure_kernel32()
    # REPARSE_DATA_BUFFER 中 SubstituteNameLength / PrintNameLength 均不含结尾 NUL，
    # 但 PathBuffer 里的两个名称各自需要以 UTF-16LE NUL 结尾，否则系统无法穿越 Junction。
    sub_bytes = _utf16le("\\??\\" + target)
    print_bytes = _utf16le(target)
    print_offset = len(sub_bytes) + 2
    path_buffer = sub_bytes + b"\x00\x00" + print_bytes + b"\x00\x00"
    reparse_len = 8 + len(path_buffer)
    header = struct.pack(
        "<IHHHHHH", IO_REPARSE_TAG_MOUNT_POINT, reparse_len, 0, 0,
        len(sub_bytes), print_offset, len(print_bytes),
    )
    payload = header + path_buffer

    handle = k32.CreateFileW(
        ctypes.c_wchar_p(link), GENERIC_WRITE,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None, OPEN_EXISTING,
        FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if handle == wintypes.HANDLE(-1).value or not handle:
        err = _win_error()
        _cleanup_empty_dir(link)
        raise err
    try:
        returned = wintypes.DWORD(0)
        buffer = ctypes.create_string_buffer(payload, len(payload))
        ok = k32.DeviceIoControl(
            handle, FSCTL_SET_REPARSE_POINT, buffer, len(payload),
            None, 0, ctypes.byref(returned), None,
        )
        if not ok:
            err = _win_error()
            _cleanup_empty_dir(link)
            raise err
    finally:
        k32.CloseHandle(handle)
    _log(T(f"已创建 Junction: {link} -> {target}", f"Created Junction: {link} -> {target}"))


def _cleanup_empty_dir(path: str) -> None:
    try:
        if os.path.isdir(path) and not os.path.islink(path) and not os.listdir(path):
            os.rmdir(path)
    except Exception:
        pass


def create_shortcut(lnk_path: str, target_path: str) -> None:
    """用 PowerShell WScript.Shell COM 创建 .lnk 快捷方式。"""
    lnk = os.path.abspath(os.path.normpath(lnk_path))
    target = os.path.abspath(os.path.normpath(target_path))
    if not os.path.exists(target):
        raise FileNotFoundError(T(f"快捷方式目标不存在: {target}", f"Shortcut target does not exist: {target}"))
    if os.path.lexists(lnk):
        raise FileExistsError(T(f"快捷方式位置已存在: {lnk}", f"Shortcut location already exists: {lnk}"))
    parent = os.path.dirname(lnk)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)

    def ps_quote(value: str) -> str:
        return "'" + value.replace("'", "''") + "'"

    work_dir = target if os.path.isdir(target) else os.path.dirname(target)
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$sc = $ws.CreateShortcut({ps_quote(lnk)}); "
        f"$sc.TargetPath = {ps_quote(target)}; "
        f"$sc.WorkingDirectory = {ps_quote(work_dir)}; "
        "$sc.Save()"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-Command", script],
        capture_output=True, text=True, errors="replace",
        creationflags=CREATE_NO_WINDOW, timeout=60,
    )
    if proc.returncode != 0 or not os.path.isfile(lnk):
        raise RuntimeError(T(
            f"创建快捷方式失败: {lnk}; returncode={proc.returncode}; stderr={(proc.stderr or '').strip()[:400]}",
            f"Failed to create shortcut: {lnk}; returncode={proc.returncode}; stderr={(proc.stderr or '').strip()[:400]}",
        ))
    _log(T(f"已创建快捷方式: {lnk} -> {target}", f"Created shortcut: {lnk} -> {target}"))


def remove_reparse_point(path: str) -> None:
    """仅删除本工具创建的 Junction / .lnk，绝不触碰目标内容。"""
    target = os.path.abspath(os.path.normpath(path))
    if os.path.splitext(target)[1].lower() == ".lnk":
        if os.path.isfile(target) and not _has_reparse_attr_file(target):
            os.remove(target)
            _log(T(f"已移除快捷方式: {target}", f"Removed shortcut: {target}"))
        else:
            _log(T(f"跳过非普通 .lnk 文件: {target}", f"Skipping non-regular .lnk file: {target}"), "WARN")
        return
    if _is_junction(target):
        os.rmdir(target)
        _log(T(f"已移除 Junction: {target}", f"Removed Junction: {target}"))
    else:
        _log(T(f"跳过非 Junction 路径（不执行删除）: {target}",
               f"Skipping non-Junction path (no deletion): {target}"), "WARN")


def _has_reparse_attr_file(path: str) -> bool:
    try:
        return _get_reparse_tag(path) is not None
    except Exception:
        return False


def _contains_reparse(path: str) -> list[str]:
    """递归检查目录树内是否存在 reparse point / 符号链接（含根目录本身）。"""
    found: list[str] = []
    try:
        st = os.lstat(path)
        if _has_reparse_attr(st) or os.path.islink(path):
            return [path]
        if not os.path.isdir(path):
            return found
        stack = [path]
        while stack:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        try:
                            est = entry.stat(follow_symlinks=False)
                            if _has_reparse_attr(est) or entry.is_symlink():
                                found.append(entry.path)
                            elif entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                        except OSError:
                            continue
            except OSError:
                continue
    except OSError:
        pass
    return found


def broadcast_env_change() -> None:
    """广播 WM_SETTINGCHANGE(Environment)，通知其他进程刷新环境变量。"""
    try:
        user32 = ctypes.windll.user32
        # ctypes.wintypes.DWORD_PTR 在部分 Python 版本缺失，直接用平台宽度整数类型
        user32.SendMessageTimeoutW.argtypes = [
            wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t,
            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t),
        ]
        user32.SendMessageTimeoutW.restype = ctypes.c_ssize_t
        result = ctypes.c_size_t(0)
        env_text = ctypes.create_unicode_buffer("Environment")
        user32.SendMessageTimeoutW(
            HWND_BROADCAST, WM_SETTINGCHANGE, 0,
            ctypes.cast(env_text, ctypes.c_void_p).value,
            SMTO_ABORTIFHUNG, 3000, ctypes.byref(result),
        )
    except Exception as exc:
        _log(T(f"广播环境变更失败: {exc}", f"Failed to broadcast environment change: {exc}"), "WARN")
